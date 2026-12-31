"""Tokens for other programs, such as a dashboard. Each opens only /v1, to read or to control.

The app's own token, in ~/.config/sayl/token, opens everything and is not one of these. Of a token
only a hash is stored: 32 random bytes cannot be guessed from one, so it needs no salt.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy.exc import IntegrityError

from daemon.events import EventBus
from daemon.models import ApiToken
from daemon.store import Store, run

PREFIX = "sayl_"  # So that secret scanners and people recognise one.
MAX_TOKENS = 50
SEEN_EVERY = timedelta(minutes=1)


class Scope(StrEnum):
    READ = "read"
    CONTROL = "control"  # Also adds, pauses and resumes.


class TokenError(ValueError):
    pass


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ApiTokens:
    def __init__(self, store: Store, bus: EventBus) -> None:
        self.store = store
        self.bus = bus
        self.known: dict[str, ApiToken] = {}  # By hash.

    async def start(self) -> None:
        self.known = {row.digest: row for row in await run(self.store.all, ApiToken)}

    def rows(self) -> list[ApiToken]:
        return sorted(self.known.values(), key=lambda row: row.created_at)

    def scope(self, token: str) -> Scope | None:
        """What this token may do. None: it is unknown, or was revoked."""
        row = self.known.get(digest(token))
        return Scope(row.scope) if row else None

    async def used(self, token: str) -> None:
        """Note when it was last used, but not on every request."""
        row, now = self.known.get(digest(token)), datetime.now(UTC)
        if row is None or (row.last_used and now - row.last_used < SEEN_EVERY):
            return
        row.last_used = now
        await run(self.store.token_used, row.id, now)

    async def create(self, name: str, scope: Scope) -> tuple[ApiToken, str]:
        """The new token. It can never be shown again."""
        if len(self.known) >= MAX_TOKENS:
            raise TokenError(f"there are {MAX_TOKENS} tokens already: revoke one first")
        token = PREFIX + secrets.token_urlsafe(32)
        row = ApiToken(name=name, scope=scope.value, digest=digest(token))
        try:
            await run(self.store.add, row)
        except IntegrityError as error:
            raise TokenError(f"there is a token named {name} already") from error
        self.known[row.digest] = row
        self.bus.publish("tokens.updated")
        return row, token

    async def revoke(self, key: str) -> bool:
        """It stops working at once, also on connections that are open."""
        row = next((row for row in self.known.values() if row.id == key), None)
        if row is None:
            return False
        del self.known[row.digest]  # First: a slow disk must not keep it alive.
        await run(self.store.remove, ApiToken, key)
        self.bus.publish("tokens.updated")
        return True
