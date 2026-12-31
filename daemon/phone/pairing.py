"""The one-time code behind the QR code: it works once, for a few minutes, and not after guesses."""

import secrets
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlencode

import segno

from daemon.phone.identity import Identity
from daemon.phone.messages import PROTOCOL, clean_name

SECONDS = 300.0
GUESSES = 5


@dataclass
class Offer:
    code: str
    until: float
    guesses: int = GUESSES


class Pairing:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.offer: Offer | None = None

    @property
    def open(self) -> bool:
        if self.offer is not None and self.clock() >= self.offer.until:
            self.offer = None
        return self.offer is not None

    def start(self) -> Offer:
        self.offer = Offer(secrets.token_urlsafe(16), self.clock() + SECONDS)
        return self.offer

    def stop(self) -> None:
        self.offer = None

    def check(self, code: str) -> bool:
        """Is this the right code? Does not use it up: `stop` does, once the phone is stored."""
        if not self.open or self.offer is None:
            return False
        if secrets.compare_digest(code.encode(), self.offer.code.encode()):
            return True
        self.offer.guesses -= 1
        if self.offer.guesses <= 0:
            self.offer = None
        return False


def computer_name() -> str:
    return clean_name(socket.gethostname())


def link(identity: Identity, offer: Offer, addresses: Sequence[str], port: int) -> str:
    """What the QR code says. Whoever reads it within the time can pair, so it is never logged."""
    return "sayl://pair?" + urlencode(
        {
            "v": PROTOCOL,
            "k": identity.fingerprint,
            "c": offer.code,
            "p": port,
            "a": ",".join(addresses[:6]),
            "n": computer_name(),
        }
    )


def qr_rows(text: str) -> list[str]:
    """The code as rows of 0 and 1, without the quiet zone: whoever draws it adds that."""
    code = segno.make_qr(text, error="m")
    return ["".join("1" if module else "0" for module in row) for row in code.matrix]
