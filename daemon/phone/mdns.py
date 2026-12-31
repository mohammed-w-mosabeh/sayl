"""Announces Sayl on the local network as _sayl._tcp through Avahi, which Linux desktops run.

Without Avahi, phones still have the addresses from the QR code and from the last connection.
"""

import contextlib
import logging
from collections.abc import Iterable, Mapping
from contextlib import AsyncExitStack

from jeepney import DBusAddress, MessageType, new_method_call
from jeepney.io.asyncio import DBusRouter, open_dbus_router

log = logging.getLogger(__name__)

SERVICE = "_sayl._tcp"
AVAHI = "org.freedesktop.Avahi"
SERVER = DBusAddress("/", bus_name=AVAHI, interface=f"{AVAHI}.Server")
ANY_PROTOCOL = -1


class DiscoveryError(Exception):
    pass


class Discovery:
    """The announcement lives as long as the bus connection, so a crash takes it back too."""

    def __init__(self, bus: str = "SYSTEM") -> None:
        self.bus = bus
        self.stack: AsyncExitStack | None = None
        self.published: tuple[object, ...] = ()

    @property
    def active(self) -> bool:
        return self.stack is not None

    async def publish(
        self, name: str, port: int, interfaces: Iterable[int], text: Mapping[str, str]
    ) -> bool:
        """Announce on these interfaces only. False when there is no Avahi to ask."""
        wanted = (name, port, tuple(sorted(interfaces)), tuple(sorted(text.items())))
        if self.stack is not None and wanted == self.published:
            return True
        await self.stop()
        stack = AsyncExitStack()
        try:
            router = await stack.enter_async_context(open_dbus_router(self.bus))
            path = (await self._call(router, SERVER, "EntryGroupNew"))[0]
            group = DBusAddress(path, bus_name=AVAHI, interface=f"{AVAHI}.EntryGroup")
            records = [f"{key}={value}".encode() for key, value in text.items()]
            for index in wanted[2]:
                await self._call(
                    router,
                    group,
                    "AddService",
                    "iiussssqaay",
                    (index, ANY_PROTOCOL, 0, name, SERVICE, "", "", port, records),
                )
            await self._call(router, group, "Commit")
        except (OSError, EOFError, KeyError, ValueError, DiscoveryError) as error:
            log.info("Sayl is not announced on the network: %s", error)
            with contextlib.suppress(OSError, EOFError):
                await stack.aclose()
            return False
        self.stack, self.published = stack, wanted
        return True

    async def _call(
        self,
        router: DBusRouter,
        address: DBusAddress,
        method: str,
        signature: str | None = None,
        body: tuple[object, ...] = (),
    ) -> tuple[object, ...]:
        reply = await router.send_and_get_reply(new_method_call(address, method, signature, body))
        if reply.header.message_type is MessageType.error:
            raise DiscoveryError(str(reply.body[0]) if reply.body else method)
        found: tuple[object, ...] = reply.body
        return found

    async def stop(self) -> None:
        if self.stack is not None:
            stack, self.stack, self.published = self.stack, None, ()
            with contextlib.suppress(OSError, EOFError):  # The bus may be gone already.
                await stack.aclose()
