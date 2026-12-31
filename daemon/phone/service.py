"""Paired phones: who they are, what they send, and what they see of the queue."""

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization

from daemon.engines.base import EngineError
from daemon.events import EventBus
from daemon.i18n import language_of, t
from daemon.models import Download, Phone, PhoneLink, PhoneLinkStatus, Status, utcnow
from daemon.phone import messages, pairing
from daemon.phone.identity import Identity, fingerprint, phone_certificate
from daemon.phone.mdns import Discovery
from daemon.phone.messages import MessageError, check_link, clean_name, encode
from daemon.phone.source import HelperDevice
from daemon.phone.transport import (
    MESSAGE,
    Buckets,
    Channel,
    ChannelClosed,
    TlsTransport,
    Transport,
)
from daemon.queue import QueueManager
from daemon.store import Store, run
from daemon.swarm import netlink
from daemon.swarm.manager import SourceManager
from daemon.watchers.notify import DOWNLOAD, IGNORE, Notifier

log = logging.getLogger(__name__)

FIRST_MESSAGE_SECONDS = 10.0
SILENCE_SECONDS = 90.0  # The phone pings every 30.
PUSH_SECONDS = 1.0
MAX_ROWS = 100
RECENT = timedelta(days=7)
MESSAGE_BURST, MESSAGE_SECONDS = 40, 0.25
MAX_WAITING = 500
MAX_PHONES = 20
PAUSABLE = (Status.QUEUED, Status.PROBING, Status.ACTIVE)
RESUMABLE = (Status.PAUSED, Status.FAILED, Status.NEEDS_REFRESH)

Add = Callable[[str], Awaitable[Download]]


@dataclass(eq=False)
class Session:
    phone: Phone
    channel: Channel
    sent: bytes = b""  # The last queue, so an unchanged one is not sent again.
    mine: set[str] = field(default_factory=set)
    device: HelperDevice | None = None  # Once it has said something about its mobile data.


def row_for_phone(row: Download, mine: bool) -> dict[str, Any]:
    """Never the link itself: it may hold a token, and the phone has no use for it."""
    return {
        "id": row.id,
        "name": row.filename or urlsplit(row.url).hostname or "",
        "status": row.status.value,
        "total": row.total_bytes,
        "done": row.done_bytes,
        "speed": row.speed,
        "eta": row.eta,
        "mine": mine,
        "error": re.sub(r"\S+://\S+", "…", row.error)[:200],
    }


def answer(link: PhoneLink) -> dict[str, str]:
    return {"id": link.ref, "status": link.status.value, "download": link.download_id}


class PhoneService:
    def __init__(
        self,
        store: Store,
        bus: EventBus,
        queue: QueueManager,
        identity: Identity,
        port: int,
        add: Add,
        env: Mapping[str, str],
        *,
        transport: Transport | None = None,
        discovery: Discovery | None = None,
    ) -> None:
        self.store = store
        self.bus = bus
        self.queue = queue
        self.identity = identity
        self.port = port
        self.add = add
        self.env = env
        self.transport = transport or TlsTransport(identity, port)
        self.discovery = discovery or Discovery()
        self.pairing = pairing.Pairing()
        self.phones: dict[str, Phone] = {}
        self.sessions: set[Session] = set()
        self.sources: SourceManager | None = None  # Set by the daemon.
        self.devices: dict[str, HelperDevice] = {}
        self.buckets = Buckets(MESSAGE_BURST, MESSAGE_SECONDS)
        self.notifier = Notifier(self._on_action)
        self.lock = asyncio.Lock()
        self.adding = asyncio.Lock()
        self.tasks: list[asyncio.Task[None]] = []
        self.expiry: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.phones = {phone.id: phone for phone in await run(self.store.all, Phone)}
        await self.notifier.start(self.env)
        await self.apply()
        self.tasks = [
            asyncio.create_task(self._follow_network()),
            asyncio.create_task(self._push()),
        ]

    async def stop(self) -> None:
        tasks = [*self.tasks, *([self.expiry] if self.expiry else [])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks, self.expiry = [], None
        await self.discovery.stop()
        await self.transport.close()
        await self.notifier.stop()

    # Listening

    async def apply(self) -> None:
        """Listen while there is someone to listen for: a paired phone, or one about to be."""
        async with self.lock:
            if not self.phones and not self.pairing.open:
                await self.discovery.stop()
                await self.transport.close()
                return
            await self.transport.open(
                self.handle, [phone.certificate for phone in self.phones.values()]
            )
            if isinstance(self.transport, TlsTransport) and self.transport.listeners:
                await self.discovery.publish(
                    f"Sayl {self.identity.short}",
                    self.port,
                    self.transport.interfaces,
                    {"v": str(messages.PROTOCOL), "id": self.identity.short},
                )
            else:
                await self.discovery.stop()

    async def _follow_network(self) -> None:
        async for _ in netlink.changes():
            await asyncio.sleep(1)  # An address often comes in several steps.
            before = self.transport.addresses
            await self.apply()
            if self.transport.addresses != before:
                self.announce()

    def announce(self) -> None:
        self.bus.publish("phone.updated")

    # Pairing

    async def start_pairing(self) -> dict[str, Any]:
        """Open the door for one phone. Raises RuntimeError when no phone could reach it."""
        if len(self.phones) >= MAX_PHONES:
            raise RuntimeError("too_many_phones")
        offer = self.pairing.start()
        await self.apply()
        if not self.transport.addresses:
            problem = self.transport.problem or "no_network"
            await self.stop_pairing()
            raise RuntimeError(problem)
        if self.expiry is not None:
            self.expiry.cancel()
        self.expiry = asyncio.create_task(self._expire(offer))
        self.announce()
        uri = pairing.link(self.identity, offer, self.transport.addresses, self.port)
        return {"uri": uri, "qr": pairing.qr_rows(uri), "expires_at": offer.until}

    async def _expire(self, offer: pairing.Offer) -> None:
        await asyncio.sleep(max(0.0, offer.until - self.pairing.clock()))
        if self.pairing.offer is offer:
            self.pairing.stop()
        await self.apply()
        self.announce()

    async def stop_pairing(self) -> None:
        self.pairing.stop()
        await self.apply()
        self.announce()

    async def _pair(self, channel: Channel, message: messages.Pair) -> None:
        if not self.pairing.check(message.code):
            if not self.pairing.open:  # Out of guesses, or too late.
                self.announce()
            await channel.send(encode("error", code="pairing_refused"))
            return
        try:
            certificate = phone_certificate(message.der)
        except ValueError as error:
            log.warning("a phone could not be paired: %s", error)
            await channel.send(encode("error", code="bad_certificate"))
            return
        self.pairing.stop()  # Used up, before anything can wait.
        key = fingerprint(certificate)
        known = self.phones.get(key)
        phone = Phone(
            id=key,
            name=clean_name(message.name),
            certificate=certificate.public_bytes(serialization.Encoding.DER),
            auto_start=known.auto_start if known else False,
        )
        await run(self.store.put, phone)
        self.phones[key] = phone
        await self.apply()  # From here on its key opens the door.
        log.info("a phone was paired")
        self.announce()
        await channel.send(encode("paired", v=messages.PROTOCOL, name=pairing.computer_name()))

    # Paired phones

    async def change(
        self, key: str, *, name: str | None = None, auto_start: bool | None = None
    ) -> bool:
        phone = self.phones.get(key)
        if phone is None:
            return False
        if name is not None:
            phone.name = clean_name(name)
            if key in self.devices:
                self.devices[key].label = phone.name
        if auto_start is not None:
            phone.auto_start = auto_start
        await run(self.store.update_phone, key, name=phone.name, auto_start=phone.auto_start)
        for session in [item for item in self.sessions if item.phone.id == key]:
            with contextlib.suppress(ChannelClosed):
                await session.channel.send(self._welcome(phone))
        self.announce()
        return True

    async def forget(self, key: str) -> bool:
        """Its key stops working now, also for a connection that is open."""
        if self.phones.pop(key, None) is None:
            return False
        await run(self.store.forget_phone, key)
        device = self.devices.pop(key, None)
        if device is not None:
            device.gone()
        for session in [item for item in self.sessions if item.phone.id == key]:
            with contextlib.suppress(ChannelClosed):
                await session.channel.send(encode("error", code="not_paired"))
            await session.channel.close()
        await self.apply()
        self.announce()
        return True

    # One connection

    async def handle(self, channel: Channel) -> None:
        async with asyncio.timeout(None) as limit:
            limit.reschedule(asyncio.get_running_loop().time() + FIRST_MESSAGE_SECONDS)
            try:
                kind, data = await channel.receive()
            except TimeoutError:
                raise ChannelClosed("nothing was said") from None
            limit.reschedule(None)
        if kind != MESSAGE:
            raise ChannelClosed("a message has to come first")
        try:
            first = messages.parse(data)
        except MessageError:
            await channel.send(encode("error", code="bad_message"))
            return
        if isinstance(first, messages.Hello | messages.Pair) and first.v != messages.PROTOCOL:
            await channel.send(encode("error", code="version", v=messages.PROTOCOL))
            return
        if isinstance(first, messages.Pair):
            await self._pair(channel, first)
            return
        phone = self.phones.get(channel.peer) if channel.peer else None
        if phone is None:
            await channel.send(encode("error", code="not_paired"))
            return
        if isinstance(first, messages.Line):
            device = self.devices.get(phone.id)
            if device is not None:
                await device.serve(channel)
            return
        if not isinstance(first, messages.Hello):
            await channel.send(encode("error", code="bad_message"))
            return
        session = Session(phone, channel)
        # Before the first await: `forget` closes every session it can see.
        self.sessions.add(session)
        try:
            await self._seen(phone)
            await channel.send(self._welcome(phone))
            await self._send_queue(session)
            await self._converse(session)
        finally:
            self.sessions.discard(session)
            self._retire(session)
            if phone.id in self.phones:
                await self._seen(phone)
            self.announce()

    def _welcome(self, phone: Phone) -> bytes:
        return encode(
            "welcome",
            v=messages.PROTOCOL,
            name=pairing.computer_name(),
            addresses=self.transport.addresses,
            port=self.port,
            auto_start=phone.auto_start,
        )

    async def _seen(self, phone: Phone) -> None:
        phone.last_seen = utcnow()
        await run(self.store.update_phone, phone.id, last_seen=phone.last_seen)
        self.announce()

    async def _converse(self, session: Session) -> None:
        while True:
            try:
                async with asyncio.timeout(SILENCE_SECONDS):
                    kind, data = await session.channel.receive()
            except TimeoutError:
                return
            if session.phone.id not in self.phones:
                return
            if not self.buckets.take(session.phone.id):
                await session.channel.send(encode("error", code="too_fast"))
                return
            if kind != MESSAGE:
                continue
            try:
                message = messages.parse(data)
            except MessageError as error:
                log.warning("a phone sent an %s", error)
                await session.channel.send(encode("error", code="bad_message"))
                continue
            if isinstance(message, messages.Ping):
                await session.channel.send(encode("pong"))
            elif isinstance(message, messages.Add):
                results = [await self._take(session.phone, link) for link in message.links]
                await session.channel.send(encode("added", links=results))
                await self._send_queue(session)
            elif isinstance(message, messages.Control):
                await self._control(session, message)
            elif isinstance(message, messages.SourceStatus):
                self._lend(session, message)

    # Its mobile data

    def _lend(self, session: Session, status: messages.SourceStatus) -> None:
        if self.sources is None:
            return
        phone = session.phone

        async def ask(count: int) -> None:
            await session.channel.send(encode("lines", count=count))

        device = self.devices.get(phone.id)
        if device is None:
            device = self.devices[phone.id] = HelperDevice(phone.id, phone.name, ask)
        if session.device is None:  # New here, or back: the newest connection counts.
            device.ask = ask
            for other in self.sessions:
                if other.device is device:
                    other.device = None
            session.device = device
        device.update(status)
        if device.key in self.sources.others:
            self.sources.announce()
        else:
            self.sources.register(device)

    def _retire(self, session: Session) -> None:
        if session.device is None:
            return
        session.device.gone()
        if self.sources is not None:
            self.sources.unregister(session.device.key)

    async def _take(self, phone: Phone, link: messages.Link) -> dict[str, str]:
        try:
            url = check_link(link.url)
        except ValueError as error:
            return {"id": link.id, "status": "refused", "reason": str(error)}
        async with self.adding:  # Two connections may bring the same link at once.
            row = await run(self.store.phone_link, phone.id, link.id)
            if row is None:
                if not phone.auto_start and len(await self.waiting()) >= MAX_WAITING:
                    return {"id": link.id, "status": "refused", "reason": "too_many"}
                row = PhoneLink(phone_id=phone.id, ref=link.id, url=url)
                await run(self.store.put, row)
                if phone.auto_start:
                    row = await self._accept(row)
                else:
                    self.bus.publish("phone.link", id=row.id, url=url, phone=phone.name)
                    await self._offer(url, row.id, phone.name)
        return answer(row)

    async def _accept(self, link: PhoneLink) -> PhoneLink:
        download = await self.add(link.url)
        return await self._note(link, download.id)

    async def _note(self, link: PhoneLink, download_id: str) -> PhoneLink:
        row = PhoneLink(
            **{
                **link.model_dump(),
                "status": PhoneLinkStatus.ADDED,
                "download_id": download_id,
            }
        )
        await run(self.store.put, row)
        self.announce()
        return row

    async def _tell(self, link: PhoneLink) -> None:
        """What someone here decided about a link, to its phone if that is connected."""
        for session in [item for item in self.sessions if item.phone.id == link.phone_id]:
            with contextlib.suppress(ChannelClosed):
                await session.channel.send(encode("added", links=[answer(link)]))

    async def _control(self, session: Session, message: messages.Control) -> None:
        """Only for downloads this phone sent."""
        row = await run(self.store.download, message.download)
        if row is None or row.id not in await run(self.store.sent_by, session.phone.id):
            await session.channel.send(encode("error", code="not_yours", download=message.download))
            return
        pause = message.type == "pause"
        if row.status in (PAUSABLE if pause else RESUMABLE):
            try:
                await (self.queue.pause(row) if pause else self.queue.resume(row))
            except EngineError:
                await session.channel.send(
                    encode("error", code="cannot_" + message.type, download=row.id)
                )
            else:
                now = await run(self.store.download, row.id)
                if now is not None:
                    self.bus.publish("download.updated", id=now.id, status=now.status)
        await self._send_queue(session)

    # What phones see

    async def _send_queue(self, session: Session) -> None:
        session.mine = await run(self.store.sent_by, session.phone.id)
        rows = await run(self.store.phone_queue, session.mine, utcnow() - RECENT, MAX_ROWS)
        data = encode(
            "queue", downloads=[row_for_phone(row, row.id in session.mine) for row in rows]
        )
        if data != session.sent:
            session.sent = data
            await session.channel.send(data)

    async def _push(self) -> None:
        """At most once a second, and only after something changed."""
        events = self.bus.subscribe()
        try:
            while True:
                event = await events.get()
                if not event["event"].startswith("download.") or not self.sessions:
                    continue
                await asyncio.sleep(PUSH_SECONDS)
                while not events.empty():
                    events.get_nowait()
                await asyncio.gather(*(self._push_to(item) for item in list(self.sessions)))
        finally:
            self.bus.unsubscribe(events)

    async def _push_to(self, session: Session) -> None:
        try:
            await self._send_queue(session)
        except ChannelClosed:
            await session.channel.close()

    # Links that wait for a person

    async def waiting(self) -> list[PhoneLink]:
        return await run(self.store.waiting_links)

    async def accept(self, ids: Iterable[str]) -> int:
        """Start these waiting links as they are."""
        wanted, count = set(ids), 0
        async with self.adding:
            for link in await self.waiting():
                if link.id in wanted:
                    await self._tell(await self._accept(link))
                    count += 1
        return count

    async def added(self, link_id: str, download_id: str) -> None:
        """Someone added this link in the app, with choices of their own."""
        async with self.adding:
            for link in await self.waiting():
                if link.id == link_id:
                    await self._tell(await self._note(link, download_id))

    async def dismiss(self, link_id: str) -> bool:
        async with self.adding:
            link = next((item for item in await self.waiting() if item.id == link_id), None)
            if link is None:
                return False
            link.status = PhoneLinkStatus.DISMISSED
            await run(self.store.put, PhoneLink(**link.model_dump()))
        self.announce()
        await self._tell(link)
        return True

    async def _offer(self, url: str, link_id: str, phone: str) -> None:
        if self.bus.windows:
            return  # The app is open and asks with its own dialog.
        language = language_of(await run(self.store.settings))
        await self.notifier.offer(
            url,
            language,
            summary=t(language, "phone.summary", phone=phone),
            ignore=t(language, "phone.dismiss"),
            key=link_id,
        )

    async def _on_action(self, action: str, link_id: str) -> None:
        if action == DOWNLOAD:
            await self.accept([link_id])
        elif action == IGNORE:
            await self.dismiss(link_id)

    # For the API

    async def describe(self) -> dict[str, Any]:
        connected = {session.phone.id for session in self.sessions}
        names = {phone.id: phone.name for phone in self.phones.values()}
        offer = self.pairing.offer if self.pairing.open else None
        return {
            "port": self.port,
            "addresses": self.transport.addresses,
            "problem": self.transport.problem,
            "announced": self.discovery.active,
            "pairing_until": offer.until if offer else None,
            "phones": [
                {
                    "id": phone.id,
                    "name": phone.name,
                    "auto_start": phone.auto_start,
                    "connected": phone.id in connected,
                    "paired_at": phone.paired_at,
                    "last_seen": phone.last_seen,
                }
                for phone in sorted(self.phones.values(), key=lambda item: item.name)
            ],
            "links": [
                {
                    "id": link.id,
                    "url": link.url,
                    "phone": names.get(link.phone_id, ""),
                    "created_at": link.created_at,
                }
                for link in await self.waiting()
            ],
        }
