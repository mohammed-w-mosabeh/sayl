"""Guest mode: the invitation, the page on the local network, and who is helping.

It listens only while an invitation is open or a guest is there, only on addresses of the local
network, and only for that network. The code is in the link's fragment, which browsers do not send
in a request, so it is in no log. The page is plain HTTP, because no browser would trust a
certificate of ours: whoever can listen on the network could read the code, and with it only offer
bytes, which a hash then checks.
"""

import asyncio
import contextlib
import ipaddress
import json
import logging
import secrets
import socket
import struct
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect

from daemon.events import EventBus
from daemon.guest.messages import Back, GuestError, Join, Look, Ping, message, parse
from daemon.guest.source import GuestSource
from daemon.phone.messages import clean_name
from daemon.phone.pairing import computer_name, qr_rows
from daemon.phone.transport import Buckets, Lan, lan_addresses
from daemon.swarm.manager import SourceManager
from daemon.swarm.source import Rule

log = logging.getLogger(__name__)

INVITE_SECONDS = 600.0
ALONE_SECONDS = 120.0  # Without an invitation or a guest, until the door closes.
CHECK_SECONDS = 2.0
FIRST_MESSAGE_SECONDS = 10.0
DECIDE_SECONDS = 600.0  # For the person to read the page and agree.
SILENCE_SECONDS = 60.0  # The page pings every 20.
MAX_GUESTS = 16
MAX_FRAME = 256 * 1024 + 4
DEFAULT_QUOTA = 1024 * 1024 * 1024
PAGE = Path(__file__).parent / "page"
FILES = {
    "/": ("index.html", "text/html"),
    "/guest.js": ("guest.js", "text/javascript"),
    "/guest.css": ("guest.css", "text/css"),
    "/en.json": ("en.json", "application/json"),
    "/ar.json": ("ar.json", "application/json"),
}
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # It fetches from any website: that is its work.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src *; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


class _Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        yield  # The daemon owns the signals.


@dataclass
class Guest:
    id: str
    session: str
    address: str
    source: GuestSource
    socket: WebSocket | None = None


@dataclass
class _Door:
    server: _Server
    task: asyncio.Task[None]


@dataclass
class Invitation:
    code: str
    until: float
    quota: int = DEFAULT_QUOTA


@dataclass
class GuestService:
    bus: EventBus
    sources: SourceManager
    port: int
    lan: Callable[[], list[Lan]] = lan_addresses
    clock: Callable[[], float] = time.time
    invitation: Invitation | None = None
    guests: dict[str, Guest] = field(default_factory=dict)
    doors: dict[Lan, _Door] = field(default_factory=dict)
    problem: str = ""
    alone_since: float = 0.0
    keeper: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    buckets: Buckets = field(default_factory=lambda: Buckets(20, 1.0))

    @property
    def open(self) -> bool:
        return self.keeper is not None

    @property
    def inviting(self) -> bool:
        return self.invitation is not None and self.clock() < self.invitation.until

    # For the API

    async def start(self, quota: int) -> dict[str, Any]:
        """Open the door, or make a new code. Raises RuntimeError with a short code."""
        async with self.lock:
            await self._listen()
            if not self.doors:
                raise RuntimeError(self.problem)
            self.invitation = Invitation(
                secrets.token_urlsafe(16), self.clock() + INVITE_SECONDS, quota
            )
            self.alone_since = self.clock()
            if self.keeper is None:
                self.keeper = asyncio.create_task(self._keep())
        self.announce()
        return self.describe()

    async def stop(self) -> None:
        keeper, self.keeper = self.keeper, None
        if keeper is not None and keeper is not asyncio.current_task():
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)
        async with self.lock:
            self.invitation = None
            for guest in list(self.guests.values()):
                await self._dismiss(guest, "stopped")
            for lan in list(self.doors):
                await self._shut(lan)
        self.announce()

    async def kick(self, key: str, reason: str = "kicked") -> bool:
        """Out, and the code they came with is void, or they would be back in a second."""
        guest = self.guests.get(key)
        if guest is None:
            return False
        self.invitation = None
        self.alone_since = self.clock()
        await self._dismiss(guest, reason)
        self.announce()
        return True

    def change(self, key: str, quota: int) -> bool:
        guest = self.guests.get(key)
        if guest is None:
            return False
        rule = guest.source.rule
        guest.source.apply(Rule(**{**vars(rule), "quota": quota}))
        self.announce()
        self.sources.announce()
        return True

    def describe(self) -> dict[str, Any]:
        offer = self.invitation if self.inviting else None
        urls = [f"{self._origin(lan)}/" for lan in self.doors]
        links = [f"{url}#{offer.code}" for url in urls] if offer else []
        return {
            "open": self.open,
            "problem": self.problem,
            "urls": links,
            "qr": qr_rows(links[0]) if links else [],
            "expires_at": offer.until if offer else None,
            "quota": self.invitation.quota if self.invitation else DEFAULT_QUOTA,
            "guests": [
                {
                    "id": guest.id,
                    "key": guest.source.key,
                    "name": guest.source.label,
                    "address": guest.address,
                    "connected": guest.socket is not None,
                    "quota": guest.source.rule.quota,
                    "used": guest.source.quota.used,
                }
                for guest in self.guests.values()
            ],
        }

    def announce(self) -> None:
        self.bus.publish("guest.updated")

    # The door

    def _origin(self, lan: Lan) -> str:
        host = f"[{lan.address}]" if lan.address.version == 6 else str(lan.address)
        return f"http://{host}:{self.port}"

    async def _listen(self) -> None:
        try:
            wanted = await asyncio.to_thread(self.lan)
        except OSError as error:
            log.warning("cannot read the network addresses: %s", error)
            wanted = []
        for lan, door in list(self.doors.items()):
            if lan not in wanted or door.task.done():
                await self._shut(lan)
        self.problem = "" if wanted else "no_network"
        for lan in wanted:
            if lan in self.doors:
                continue
            try:
                self.doors[lan] = self._open(lan)
            except OSError as error:
                log.warning("cannot listen for guests on %s: %s", lan.name, error)
        if wanted and not self.doors:
            self.problem = "port"

    def _open(self, lan: Lan) -> _Door:
        family = socket.AF_INET if lan.address.version == 4 else socket.AF_INET6
        listener = socket.socket(family, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.setblocking(False)
            listener.bind((str(lan.address), self.port))
        except OSError:
            listener.close()
            raise
        server = _Server(
            uvicorn.Config(
                self._app(lan),
                log_config=None,
                access_log=False,
                lifespan="off",
                proxy_headers=False,  # Else a header could claim another address.
                server_header=False,
                limit_concurrency=100,
                ws_max_size=MAX_FRAME,
                ws_per_message_deflate=False,
                timeout_graceful_shutdown=1,
            )
        )
        return _Door(server, asyncio.create_task(server.serve(sockets=[listener])))

    async def _shut(self, lan: Lan) -> None:
        door = self.doors.pop(lan)
        door.server.should_exit = True
        await asyncio.gather(door.task, return_exceptions=True)

    async def _keep(self) -> None:
        """Follow the network, and close the door when nobody needs it."""
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            before = list(self.doors)
            async with self.lock:
                await self._listen()
            if self.inviting or any(guest.socket for guest in self.guests.values()):
                self.alone_since = self.clock()
            elif self.clock() - self.alone_since > ALONE_SECONDS:
                await self.stop()
                return
            if before != list(self.doors):
                self.announce()

    def _app(self, lan: Lan) -> ASGIApp:
        origin = self._origin(lan)

        async def page(request: Request) -> Response:
            name, kind = FILES[request.url.path]
            data = await asyncio.to_thread((PAGE / name).read_bytes)
            return Response(data, media_type=kind, headers=HEADERS)

        async def talk(websocket: WebSocket) -> None:
            await self._talk(websocket, origin)

        inner = Starlette(
            routes=[*(Route(path, page) for path in FILES), WebSocketRoute("/ws", talk)]
        )

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            """Only this network, and only by this address: no other site may point a name here."""
            headers = dict(scope["headers"])
            client = scope["client"][0].split("%")[0] if scope.get("client") else ""
            allowed = (
                client
                and ipaddress.ip_address(client) in lan.network
                and headers.get(b"host", b"").decode("latin-1") == origin.removeprefix("http://")
                and self.buckets.take(client)
                and (
                    scope["type"] == "http"
                    or headers.get(b"origin", b"").decode("latin-1") == origin
                )
            )
            if allowed:
                await inner(scope, receive, send)
            elif scope["type"] == "http":
                await PlainTextResponse("no", 403)(scope, receive, send)
            else:
                await receive()
                await send({"type": "websocket.close", "code": 1008})

        return app

    # The guests

    def _invited(self, code: str) -> Invitation | None:
        offer = self.invitation if self.inviting else None
        good = offer and secrets.compare_digest(code.encode(), offer.code.encode())
        return offer if good else None

    async def _talk(self, websocket: WebSocket, origin: str) -> None:
        await websocket.accept()
        guest = None
        try:
            guest = await self._admit(websocket, origin)
            if guest is None:
                return
            await self._listen_to(guest, websocket)
        except (GuestError, TimeoutError):
            pass
        except (WebSocketDisconnect, RuntimeError):
            pass  # RuntimeError: Starlette's word for a socket that is closed already.
        finally:
            if guest is not None and guest.socket is websocket:
                self._gone(guest)
            with contextlib.suppress(Exception):
                await websocket.close()

    async def _admit(self, websocket: WebSocket, origin: str) -> Guest | None:
        async def refuse(reason: str) -> None:
            await websocket.send_json(message("bye", reason=reason))

        async with asyncio.timeout(FIRST_MESSAGE_SECONDS):
            first = parse(await websocket.receive_text())
        if isinstance(first, Back):
            guest = next(
                (
                    item
                    for item in self.guests.values()
                    if secrets.compare_digest(first.session.encode(), item.session.encode())
                ),
                None,
            )
            if guest is None:
                await refuse("expired")
                return None
            if guest.socket is not None:  # Its old connection has not noticed yet.
                old = guest.socket
                self._gone(guest)
                with contextlib.suppress(Exception):
                    await old.close()
        else:
            offer = self._invited(first.code) if isinstance(first, Look) else None
            if offer is None:
                await refuse("expired")
                return None
            await websocket.send_json(message("offer", computer=computer_name(), quota=offer.quota))
            async with asyncio.timeout(DECIDE_SECONDS):
                while isinstance(answer := parse(await websocket.receive_text()), Ping):
                    pass
            offer = self._invited(answer.code) if isinstance(answer, Join) else None
            if offer is None or not isinstance(answer, Join):
                await refuse("expired")
                return None
            if len(self.guests) >= MAX_GUESTS and not self._forget_one():
                await refuse("full")
                return None
            guest = self._welcome(answer.name, websocket, origin, offer.quota)
        guest.socket = websocket

        async def send(what: dict[str, Any]) -> None:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                await websocket.send_json(what)

        guest.source.arrive(send, origin)
        await websocket.send_json(
            message(
                "joined",
                session=guest.session,
                computer=computer_name(),
                quota=guest.source.rule.quota,
                used=guest.source.quota.used,
            )
        )
        self.sources.register(guest.source)
        self.announce()
        return guest

    def _forget_one(self) -> bool:
        gone = next((guest for guest in self.guests.values() if guest.socket is None), None)
        if gone is not None:
            del self.guests[gone.id]
        return gone is not None

    def _welcome(self, name: str, websocket: WebSocket, origin: str, quota: int) -> Guest:
        key = secrets.token_hex(6)
        wanted = clean_name(name) if name.strip() else "Guest"
        taken = {source.label for source in self.sources.sources}
        taken |= {guest.source.label for guest in self.guests.values()}
        label = next(
            text
            for text in (wanted, *(f"{wanted} {number}" for number in range(2, 1000)))
            if text not in taken
        )
        address = websocket.client.host if websocket.client else ""
        source = GuestSource(key, label, origin, quota)
        guest = Guest(key, secrets.token_urlsafe(16), address, source)
        kicks: set[asyncio.Task[bool]] = set()

        def cast_out() -> None:
            log.warning("a guest sent data that is not the file")
            task = asyncio.create_task(self.kick(key, "bad_data"))
            kicks.add(task)
            task.add_done_callback(kicks.discard)

        source.cast_out = cast_out
        self.guests[key] = guest
        return guest

    async def _listen_to(self, guest: Guest, websocket: WebSocket) -> None:
        while True:
            async with asyncio.timeout(SILENCE_SECONDS):
                event: Mapping[str, Any] = await websocket.receive()
            if event["type"] == "websocket.disconnect":
                return
            data, text = event.get("bytes"), event.get("text")
            if data is not None:
                if len(data) < 5:
                    raise GuestError("an empty frame")
                guest.source.data(struct.unpack_from(">I", data)[0], data[4:])
                continue
            found = parse(text or "")
            if isinstance(found, Ping):
                await websocket.send_json(
                    message("pong", used=guest.source.quota.used, quota=guest.source.rule.quota)
                )
            elif isinstance(found, Look | Join | Back):
                raise GuestError("already here")
            else:
                guest.source.said(found)

    def _gone(self, guest: Guest) -> None:
        guest.socket = None
        guest.source.leave()
        self.sources.unregister(guest.source.key)
        self.announce()

    async def _dismiss(self, guest: Guest, reason: str) -> None:
        self.guests.pop(guest.id, None)
        old = guest.socket
        if old is None:
            return
        self._gone(guest)
        with contextlib.suppress(Exception):
            await old.send_text(json.dumps(message("bye", reason=reason)))
            await old.close()
