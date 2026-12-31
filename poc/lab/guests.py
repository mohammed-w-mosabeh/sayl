"""Guest mode with a real browser: does it fetch from another site and bring the right bytes?

Usage: uv run python poc/lab/guests.py <chromium|firefox> [--out DIR]
A real sayld runs in this process, with a website that allows other pages, all on this computer.
Chromium needs PLAYWRIGHT_CORE; see chromium.mjs.
"""

import argparse
import asyncio
import contextlib
import hashlib
import ipaddress
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import firefox

from daemon.phone.transport import Lan
from daemon.swarm import engine
from daemon.swarm.interfaces import Interface, Snapshot
from tests.fake_guest import MIB, SHA256, Website
from tests.stack import Stack, running_stack

LAN = Lan("lo", 1, ipaddress.ip_address("127.0.0.1"), ipaddress.ip_network("127.0.0.0/8"))
CARD = Interface("lo", 1, "ethernet", "", primary=True, upstream="r", families=frozenset({4}))
PREFS = """
user_pref("marionette.port", {port});
user_pref("browser.shell.checkDefaultBrowser", false);
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("app.update.enabled", false);
"""


async def look() -> Snapshot:
    return Snapshot([CARD])


@contextlib.asynccontextmanager
async def chromium_guest(url: str, out: Path) -> AsyncIterator[None]:
    node = shutil.which("node")
    if node is None:
        raise SystemExit("node not found")
    process = await asyncio.create_subprocess_exec(
        *(node, str(Path(__file__).with_name("guest.mjs")), url, str(out)),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert process.stdin and process.stdout and process.stderr  # noqa: S101
    async with asyncio.timeout(60):
        line = await process.stdout.readline()
    if line != b"ready\n":
        raise SystemExit((await process.stderr.read()).decode())
    try:
        yield
    finally:
        process.stdin.close()
        errors = (await process.stderr.read()).decode()
        await process.wait()
    if errors:
        raise SystemExit(f"the page complained: {errors}")


@contextlib.asynccontextmanager
async def firefox_guest(url: str, out: Path) -> AsyncIterator[None]:
    binary = shutil.which("firefox")
    if binary is None:
        raise SystemExit("firefox not found")
    profile = Path(tempfile.mkdtemp(prefix="sayl-ff-"))
    (profile / "user.js").write_text(PREFS.format(port=firefox.MARIONETTE_PORT))
    process = await asyncio.create_subprocess_exec(
        *(binary, "--headless", "--marionette", "--no-remote", "--profile", str(profile)),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )

    def join() -> None:
        driver = firefox._connect()
        driver.call("WebDriver:NewSession")
        driver.call("WebDriver:SetTimeouts", {"implicit": 15000})
        driver.call("WebDriver:Navigate", {"url": url})
        for selector in ("#start", "#stop"):
            found = driver.call(
                "WebDriver:FindElement", {"using": "css selector", "value": selector}
            )
            element = next(iter(found.values()))
            for _ in range(100):
                shown = driver.call("WebDriver:IsElementDisplayed", {"id": element})
                if shown:
                    break
            else:
                raise SystemExit(f"{selector} never showed")
            if selector == "#start":
                driver.call("WebDriver:ElementClick", {"id": element})

    try:
        await asyncio.to_thread(join)
        yield
    finally:
        process.terminate()
        await process.wait()
        await asyncio.to_thread(shutil.rmtree, profile, True)


async def help_with(stack: Stack, website: Website) -> int:
    reply = await stack.client.post("/downloads", json={"url": website.url()})
    reply.raise_for_status()
    key = reply.json()["id"]
    async with asyncio.timeout(60):
        while (row := (await stack.client.get(f"/downloads/{key}")).json())[
            "status"
        ] != "completed":
            if row["status"] == "failed":
                raise SystemExit(row["error"])
            await asyncio.sleep(0.1)
    file = Path(row["dest_dir"]) / row["filename"]
    data = await asyncio.to_thread(file.read_bytes)
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise SystemExit("the file is not right")
    used = row["swarm"].get("used", {}).values()
    print({part["name"]: part["bytes"] for part in used} or row["swarm"])
    return sum(part["bytes"] for part in used if part["kind"] == "guest")


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("browser", choices=("chromium", "firefox"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    engine.check_link = lambda url: url  # type: ignore[attr-defined]  # The website is local here.
    guest = chromium_guest if args.browser == "chromium" else firefox_guest
    with tempfile.TemporaryDirectory(prefix="sayl-guests-") as folder:
        out = args.out or Path(folder)
        await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)
        async with (
            Website(rate=4 * MIB) as website,
            running_stack(Path(folder) / "home", look, lan=lambda: [LAN]) as stack,
        ):
            offer = (await stack.client.post("/guests", json={})).json()
            async with guest(offer["urls"][0], out):
                people = (await stack.client.get("/guests")).json()["guests"]
                if len(people) != 1:
                    raise SystemExit(f"one guest was expected: {people}")
                brought = await help_with(stack, website)
            if brought < MIB:
                raise SystemExit(f"the browser brought only {brought} bytes")
    print(f"OK: {args.browser} brought {brought} bytes")


if __name__ == "__main__":
    asyncio.run(main())
