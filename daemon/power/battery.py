"""What UPower says about the mains and the battery."""

import contextlib
import logging
from dataclasses import dataclass
from typing import Any, Protocol

from jeepney import DBusAddress, MessageType, Properties
from jeepney.io.asyncio import DBusRouter, open_dbus_router

log = logging.getLogger(__name__)

UPOWER = "org.freedesktop.UPower"
ROOT = "/org/freedesktop/UPower"
LOW = 3  # UPower's WarningLevel: 3 low, 4 critical, 5 action.


@dataclass(frozen=True)
class Battery:
    on_battery: bool | None = None  # None: nobody here can say.
    percent: int | None = None  # None without a battery.
    low: bool = False  # In UPower's own opinion.


UNKNOWN = Battery()


class Reader(Protocol):
    async def read(self) -> Battery: ...

    async def close(self) -> None: ...


class UPower:
    """Keeps one connection to the system bus, and makes a new one after a failure."""

    def __init__(self, bus: str = "SYSTEM") -> None:
        self.bus = bus
        self.context: contextlib.AbstractAsyncContextManager[DBusRouter] | None = None
        self.router: DBusRouter | None = None
        self.complained = False

    async def read(self) -> Battery:
        try:
            if self.router is None:
                self.context = open_dbus_router(self.bus)
                self.router = await self.context.__aenter__()
            root = await self._all(ROOT, UPOWER)
            device = await self._all(f"{ROOT}/devices/DisplayDevice", f"{UPOWER}.Device")
        except Exception as error:
            await self.close()
            if not self.complained:
                self.complained = True
                log.info("UPower is not available: %s", error)
            return UNKNOWN
        self.complained = False
        on = root.get("OnBattery")
        if not isinstance(on, bool):
            return UNKNOWN
        percent = device.get("Percentage")
        present = device.get("IsPresent") is True and isinstance(percent, int | float)
        warning = device.get("WarningLevel")
        return Battery(
            on,
            round(percent) if present and isinstance(percent, int | float) else None,
            on and isinstance(warning, int) and warning >= LOW,
        )

    async def _all(self, path: str, interface: str) -> dict[str, Any]:
        assert self.router is not None  # noqa: S101 - read() opened it.
        call = Properties(DBusAddress(path, UPOWER, interface)).get_all()
        reply = await self.router.send_and_get_reply(call)
        if reply.header.message_type is MessageType.error:
            return {}
        return {name: value for name, (_, value) in reply.body[0].items()}

    async def close(self) -> None:
        context, self.context, self.router = self.context, None, None
        if context is not None:
            with contextlib.suppress(Exception):
                await context.__aexit__(None, None, None)
