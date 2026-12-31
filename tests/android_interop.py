"""Run Sayl Helper's own client (android/, on this computer's JVM) against a real sayld.

    uv run python -m tests.android_interop

The Kotlin side is InteropTest: it pairs, shares a link, and waits until the download it caused
has finished. Then it fetches the file once more for the computer, as if over mobile data. At the
end the phone is removed here, and has to notice. Everything stays on this
machine, at its own address on the local network.
"""

import asyncio
import os
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from daemon.phone.transport import lan_addresses
from tests.stack import Stack, running_stack

ANDROID = Path(__file__).resolve().parents[1] / "android"
CONTENT = os.urandom(3_000_000)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_: object) -> None:
        pass


async def through(stack: Stack, link: str) -> None:
    """The same file again, but this time the phone fetches it for the computer."""
    rows = (await stack.client.get("/sources")).json()["sources"]
    rule = {"enabled": True, "quota": 100_000_000}
    await stack.client.put("/sources", json={"rules": {rows[0]["key"]: rule}})
    reply = await stack.client.post("/downloads", json={"url": link, "through": rows[0]["key"]})
    reply.raise_for_status()


async def main() -> int:
    lan = [item for item in lan_addresses() if item.address.version == 4][:1]
    if not lan:
        print("this machine has no local network", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="sayl-interop-") as directory:
        root = Path(directory)
        (root / "files").mkdir()
        (root / "files" / "shared.bin").write_bytes(CONTENT)
        host = str(lan[0].address)
        handler = partial(Quiet, directory=str(root / "files"))
        files = ThreadingHTTPServer((host, 0), handler)
        threading.Thread(target=files.serve_forever, daemon=True).start()
        async with running_stack(root / "home", lan=lambda: lan) as stack:
            offer = (await stack.client.post("/phones/pairing")).json()
            env = {
                **os.environ,
                "SAYL_PAIR": offer["uri"],
                "SAYL_LINK": f"http://{host}:{files.server_port}/shared.bin",
            }
            gradle = await asyncio.create_subprocess_exec(
                *("./gradlew", "--quiet", ":app:testDebugUnitTest", "--tests", "*InteropTest"),
                cwd=ANDROID,
                env=env,
            )
            # The phone cannot know that this computer would ask first, so say yes for its user.
            while gradle.returncode is None:
                state = (await stack.client.get("/phones")).json()
                if ids := [link["id"] for link in state["links"]]:
                    await stack.client.post("/phones/links/accept", json={"ids": ids})
                rows = (await stack.client.get("/downloads")).json()
                if state["phones"] and rows and all(row["status"] == "completed" for row in rows):
                    if len(rows) == 1:
                        await through(stack, env["SAYL_LINK"])
                    else:
                        await asyncio.sleep(3)  # The phone hears of the end within a second.
                        await stack.client.delete(f"/phones/{state['phones'][0]['id']}")
                await asyncio.sleep(0.2)
            files.shutdown()
            got = [path.read_bytes() for path in stack.downloads.rglob("shared*.bin")]
            if gradle.returncode or got != [CONTENT, CONTENT]:
                print(f"gradle: {gradle.returncode}, files: {len(got)}", file=sys.stderr)
                return 1
    print("OK: the app paired, shared a link, fetched a file for sayld, and saw its removal")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
