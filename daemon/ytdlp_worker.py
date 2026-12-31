"""One yt-dlp job in its own process, with a yt-dlp this process did not start with.

sayld cannot swap a module that running downloads are using. So once the updater has staged a
newer yt-dlp, each new job runs it here, in a fresh process, while jobs already running keep the
copy they began with. `python -m daemon.ytdlp_worker` is the child; `WorkerDownloader` is the
parent's side, and looks like a YoutubeDL to the engine.

The request goes over stdin, never argv: it can hold passwords and cookies. The child answers in
JSON lines. Closing its stdin, or sayld dying, stops it. The child must not import yt-dlp before
the staged folder is on sys.path.
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import IO, Any, cast

LOCAL = ("logger", "progress_hooks", "postprocessor_hooks")  # Callables: they stay in sayld.
STOP_SECONDS = 10.0
PROGRESS = (
    "status",
    "filename",
    "total_bytes",
    "total_bytes_estimate",
    "downloaded_bytes",
    "speed",
)


class WorkerUnavailable(Exception):
    """The staged yt-dlp did not load. The caller uses the one it already has."""


class WorkerFailed(Exception):
    """yt-dlp ran and reported an error."""


class WorkerDownloader:
    def __init__(self, options: dict[str, Any], folder: str, version: str) -> None:
        self.options = options
        self.folder = folder
        self.version = version

    def __enter__(self) -> "WorkerDownloader":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def extract_info(self, url: str, download: bool = True) -> dict[str, Any]:
        request = {
            "folder": self.folder,
            "version": self.version,
            "url": url,
            "download": download,
            "options": {k: v for k, v in self.options.items() if k not in LOCAL},
        }
        isolated = ["-I"] if sys.flags.isolated else []
        child = subprocess.Popen(  # noqa: S603 - argument list
            [sys.executable, *isolated, "-m", "daemon.ytdlp_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,  # ffmpeg and other children go down with it.
        )
        requests, answers = cast(IO[str], child.stdin), cast(IO[str], child.stdout)
        try:
            with contextlib.suppress(BrokenPipeError):  # It died: reading says so below.
                requests.write(json.dumps(request) + "\n")
                requests.flush()
            return self._follow(answers)
        finally:  # Also when a hook raises to pause or cancel.
            self._stop(child)

    def _follow(self, answers: IO[str]) -> dict[str, Any]:
        ready = False
        for line in answers:
            message = json.loads(line)
            kind, value = message["type"], message["value"]
            if kind == "ready":
                ready = True
            elif kind == "unavailable":
                raise WorkerUnavailable(value)
            elif kind == "progress":
                self._call("progress_hooks", value)
            elif kind == "postprocess":
                self._call("postprocessor_hooks", value)
            elif kind == "warning" and (logger := self.options.get("logger")):
                logger.warning(value)
            elif kind == "error":
                raise WorkerFailed(value)
            elif kind == "result":
                result: dict[str, Any] = value
                return result
        if not ready:
            raise WorkerUnavailable("the worker ended before yt-dlp loaded")
        raise WorkerFailed("yt-dlp ended without a result")

    def _call(self, hooks: str, value: dict[str, Any]) -> None:
        for hook in self.options.get(hooks, ()):
            hook(value)

    @staticmethod
    def _stop(child: subprocess.Popen[str]) -> None:
        with contextlib.suppress(OSError):
            if child.stdin is not None:
                child.stdin.close()  # The child stops at its next hook and closes its files.
        # It may still be writing: keep the pipe empty, or it would block and never exit.
        drain = threading.Thread(target=lambda: child.stdout and child.stdout.read(), daemon=True)
        drain.start()
        try:
            child.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        drain.join()
        if child.stdout is not None:
            child.stdout.close()


# The child


class _Stopped(BaseException):
    """Raised from a hook. Not an Exception: yt-dlp must not catch it and retry."""


class _Logger:
    def __init__(self, send: Callable[[str, Any], None]) -> None:
        self.send = send

    def debug(self, message: str) -> None:
        return None

    def info(self, message: str) -> None:
        return None

    def warning(self, message: str) -> None:
        self.send("warning", message)

    def error(self, message: str) -> None:
        return None


def _load(folder: str, version: str) -> Any:
    sys.path.insert(0, folder)
    import yt_dlp
    import yt_dlp.version

    if yt_dlp.version.__version__ != version or not str(yt_dlp.__file__).startswith(folder):
        raise ImportError(f"it reports version {yt_dlp.version.__version__}")
    return yt_dlp


def serve(requests: IO[str], answers: IO[str]) -> int:
    lock = threading.Lock()

    def send(kind: str, value: Any) -> None:
        with lock, contextlib.suppress(BrokenPipeError):
            answers.write(json.dumps({"type": kind, "value": value}, default=str) + "\n")
            answers.flush()

    request = json.loads(requests.readline())
    try:
        yt_dlp = _load(request["folder"], request["version"])
    except Exception as error:
        send("unavailable", str(error))
        return 1
    send("ready", request["version"])

    stop = threading.Event()

    def watch() -> None:
        requests.read()  # Returns when sayld closes the pipe, or dies.
        stop.set()

    threading.Thread(target=watch, daemon=True).start()

    def progress(update: dict[str, Any]) -> None:
        if stop.is_set():
            raise _Stopped
        send("progress", {key: update.get(key) for key in PROGRESS})

    def postprocess(update: dict[str, Any]) -> None:
        if stop.is_set():
            raise _Stopped
        path = (update.get("info_dict") or {}).get("filepath")
        send("postprocess", {"status": update.get("status"), "info_dict": {"filepath": path}})

    options = request["options"]
    if "cookiesfrombrowser" in options:
        options["cookiesfrombrowser"] = tuple(options["cookiesfrombrowser"])
    options |= {
        "logger": _Logger(send),
        "progress_hooks": [progress],
        "postprocessor_hooks": [postprocess],
    }
    try:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(request["url"], download=request["download"])
            send("result", downloader.sanitize_info(info))
    except _Stopped:
        return 0
    except Exception as error:
        send("error", str(error))
        return 1
    return 0


def main() -> None:
    # Whatever yt-dlp or a plugin prints must not end up between the answers.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    raise SystemExit(serve(sys.stdin, answers))


if __name__ == "__main__":
    main()
