"""The v1.0.0 SSL bug: with capture on, real command-line tools must see the real certificate.

Each tool runs with the variables a new GNOME Terminal would export for the live desktop setting,
against a local HTTPS origin whose CA it trusts. A request only reaches the origin if the tool
accepted the certificate it was shown, so a tool sent through sayl-capture never gets there.
"""

import http.server
import os
import shutil
import subprocess
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from daemon.capture import ca, detect
from daemon.capture.sysproxy import SystemProxy
from tests.clipboard_env import need
from tests.test_capture_passthrough import Origin, proxy_for
from tests.test_capture_sysproxy import PAC, gnome_or_skip, gsettings


class Site:
    """A threaded HTTPS server that counts the requests that got past TLS."""

    def __init__(self, origin: Origin) -> None:
        self.hits = 0
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                site.hits += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_HEAD = do_GET

            def log_message(self, format: str, *args: object) -> None:
                return None

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = origin.default.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def terminal_env(env: dict[str, str], port: int) -> dict[str, str]:
    """What GNOME Terminal adds for a new shell: only `manual` mode exports anything."""
    schema = "org.gnome.system.proxy"
    if gsettings(env, "get", schema, "mode") != "'manual'":
        return {}
    return leaked(port)


def leaked(port: int) -> dict[str, str]:
    # Without no_proxy: the origin is on loopback here, and a real site would not be listed.
    names = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
    return dict.fromkeys(names, f"http://127.0.0.1:{port}/")


def curl(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
    return ["curl", "-sSI", "--max-time", "10", f"{url}/"], {"CURL_CA_BUNDLE": str(cert)}


def git(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
    return ["git", "ls-remote", f"{url}/x.git"], {"GIT_SSL_CAINFO": str(cert)}


def pip(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
    command = ["pip3", "download", "--no-deps", "--retries", "0", "--timeout", "10"]
    return [*command, "-d", str(work), "-i", f"{url}/simple", "nothing"], {"PIP_CERT": str(cert)}


def apt(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
    source = work / "sources.list"
    source.write_text(f"deb [trusted=yes] {url}/debian x main\n")
    for name in ("lists/partial", "cache/archives/partial"):
        (work / name).mkdir(parents=True, exist_ok=True)
    options = {
        "Dir::Etc::sourcelist": source,
        "Dir::Etc::sourceparts": "-",
        "Dir::State::lists": work / "lists",
        "Dir::Cache": work / "cache",
        "Acquire::https::CAInfo": cert,
        "Acquire::Retries": 0,
    }
    flags = [part for key, value in options.items() for part in ("-o", f"{key}={value}")]
    return ["apt-get", "update", *flags], {}


def node(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
    script = f"fetch('{url}/').then(() => 0, (e) => {{ console.error(e.cause); process.exit(1) }})"
    return ["node", "-e", script], {"NODE_EXTRA_CA_CERTS": str(cert), "NODE_USE_ENV_PROXY": "1"}


Tool = Callable[[str, Path, Path], tuple[list[str], dict[str, str]]]


@asynccontextmanager
async def capture_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Origin, Site, int]]:
    origin = Origin(tmp_path)
    origin.contexts["default.test"] = origin.default
    site = Site(origin)
    async with proxy_for(tmp_path, origin, detect.DEFAULT_BYPASS, monkeypatch) as port:
        yield origin, site, port
    site.server.shutdown()


async def attempt(tool: Tool, site: Site, origin: Origin, work: Path, env: dict[str, str]) -> str:
    import asyncio

    work.mkdir(exist_ok=True)
    command, extra = tool(f"https://localhost:{site.port}", origin.ca_file, work)
    base = {"PATH": os.environ["PATH"], "HOME": str(work), "GIT_TERMINAL_PROMPT": "0"}
    done = await asyncio.to_thread(
        subprocess.run,
        command,
        env={**base, **extra, **env},
        capture_output=True,
        text=True,
        timeout=40,
        cwd=work,
        check=False,
    )
    return str(done.stdout + done.stderr)


@pytest.mark.parametrize("tool", [curl, git, pip, apt, node])
async def test_a_terminal_tool_sees_the_real_certificate(
    tool: Tool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    need({"pip": "pip3", "apt": "apt-get"}.get(tool.__name__, tool.__name__))
    env = gnome_or_skip(tmp_path)
    async with capture_on(tmp_path, monkeypatch) as (origin, site, port):
        assert SystemProxy(tmp_path / "state", env).enable(port, PAC).applied
        exported = terminal_env(env, port)
        assert exported == {}
        output = await attempt(tool, site, origin, tmp_path / "work", exported)
        assert site.hits > 0, output


@pytest.mark.parametrize("tool", [curl, git, pip, apt])
async def test_the_check_above_would_catch_the_bug(
    tool: Tool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same tools with v1.0.0's variables: all are shown Sayl's certificate and refuse it."""
    need({"pip": "pip3", "apt": "apt-get"}.get(tool.__name__, tool.__name__))
    async with capture_on(tmp_path, monkeypatch) as (origin, site, port):
        output = await attempt(tool, site, origin, tmp_path / "work", leaked(port))
        assert site.hits == 0, output
        assert "certificate" in output.lower() or "ssl" in output.lower(), output


async def test_curl_through_the_proxy_shows_the_real_issuer_for_a_passthrough_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("curl")
    sayl = ca.ensure(tmp_path / "ca")
    async with capture_on(tmp_path, monkeypatch) as (origin, site, port):

        def through(host: str) -> Tool:
            def build(url: str, cert: Path, work: Path) -> tuple[list[str], dict[str, str]]:
                both = work / "both.pem"
                both.write_bytes(cert.read_bytes() + sayl.cert_file.read_bytes())
                target = f"{host}:443:127.0.0.1:{site.port}"
                command = ["curl", "-svI", "--proxy", f"http://127.0.0.1:{port}"]
                return [*command, "--connect-to", target, f"https://{host}/"], {
                    "CURL_CA_BUNDLE": str(both)
                }

            return build

        work = tmp_path / "work"
        passed = await attempt(through("api.anthropic.com"), site, origin, work, {})
        assert "issuer: CN=Test Origin CA" in passed, passed
        captured = await attempt(through("github.com"), site, origin, work, {})
        assert sayl.name in captured, captured


def test_the_tools_are_installed_in_ci() -> None:
    if not os.environ.get("SAYL_REQUIRE_TOOLS"):
        pytest.skip("only CI must have every tool")
    assert [t for t in ("curl", "git", "pip3", "apt-get", "node") if not shutil.which(t)] == []
