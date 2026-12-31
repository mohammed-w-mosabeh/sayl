"""All database access. Every method blocks, so async callers go through `run`."""

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, TypeVar, cast

from sqlalchemy import CursorResult, Engine, delete, func, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm.exc import StaleDataError
from sqlmodel import Session, col, select

from daemon import checksum
from daemon.engines.hybrid import SegmentState
from daemon.models import (
    ApiToken,
    Category,
    Credential,
    Download,
    HostPolicy,
    JournalEntry,
    JournalState,
    Phone,
    PhoneLink,
    PhoneLinkStatus,
    PolicyReason,
    Schedule,
    Segment,
    SegmentStatus,
    Setting,
    Status,
)
from daemon.swarm.scheduler import Identity

T = TypeVar("T")


async def run[T](function: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    return await asyncio.to_thread(function, *args, **kwargs)


class Store:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def add(self, row: T) -> T:
        with Session(self.engine, expire_on_commit=False) as session:
            session.add(row)
            session.commit()
            return row

    def download(self, download_id: str) -> Download | None:
        with Session(self.engine) as session:
            return session.get(Download, download_id)

    def downloads(self, status: Status | None = None) -> list[Download]:
        with Session(self.engine) as session:
            query = select(Download).order_by(
                col(Download.priority).desc(), col(Download.created_at)
            )
            if status is not None:
                query = query.where(Download.status == status)
            return list(session.exec(query))

    def has_url(self, url: str) -> bool:
        with Session(self.engine) as session:
            query = select(Download.id).where((Download.url == url) | (Download.final_url == url))
            return session.exec(query.limit(1)).first() is not None

    def update(self, download_id: str, **fields: Any) -> Download | None:
        with Session(self.engine, expire_on_commit=False) as session:
            row = session.get(Download, download_id)
            if row is None:
                return None
            for name, value in fields.items():
                setattr(row, name, value)
            session.add(row)
            try:
                session.commit()
            except StaleDataError:
                return None  # Deleted between the read and the write.
            return row

    def update_unless(self, download_id: str, statuses: Sequence[Status], **fields: Any) -> bool:
        """Update only while the status is not one of statuses, in one statement, so a stale
        progress snapshot cannot undo a finish that another task recorded meanwhile."""
        query = (
            update(Download)
            .where(col(Download.id) == download_id, col(Download.status).not_in(statuses))
            .values(**fields)
        )
        with Session(self.engine) as session:
            result = cast(CursorResult[Any], session.execute(query))
            session.commit()
            return bool(result.rowcount)

    def import_downloads(self, rows: Sequence[Download]) -> int:
        """Insert rows whose id is new, in one transaction. Returns how many were added."""
        with Session(self.engine) as session:
            existing = set(session.exec(select(Download.id)))
            added = 0
            for row in rows:
                if row.id in existing:
                    continue
                existing.add(row.id)
                session.add(row)
                added += 1
            session.commit()
            return added

    def delete_download(self, download_id: str) -> bool:
        with Session(self.engine) as session:
            session.execute(delete(Segment).where(col(Segment.download_id) == download_id))
            row = session.get(Download, download_id)
            if row is not None:
                session.delete(row)
            session.commit()
            return row is not None

    def save_segments_sync(self, download_id: str, segments: Sequence[SegmentState]) -> None:
        """Replace the segment map in one transaction, so a crash never leaves half of one."""
        with Session(self.engine) as session:
            session.execute(delete(Segment).where(col(Segment.download_id) == download_id))
            for state in segments:
                session.add(
                    Segment(
                        download_id=download_id,
                        start=state.start,
                        end=state.end,
                        done_bytes=state.done,
                        source=state.source,
                        status=SegmentStatus.DONE if state.complete else SegmentStatus.ACTIVE,
                    )
                )
            session.commit()

    async def save_segments(self, download_id: str, segments: Sequence[SegmentState]) -> None:
        await run(self.save_segments_sync, download_id, segments)

    async def remember(
        self,
        download_id: str,
        file: Identity,
        filename: str,
        published: str = "",
        resumable: bool = True,
    ) -> None:
        """What a swarm download is of, so a later start can tell if it changed. A hash the
        server published is checked at the end, unless the person gave one."""
        row = await run(self.get, Download, download_id)
        extra: dict[str, str] = {}
        if published and row is not None and not row.checksum_expected:
            extra["checksum_algo"], extra["checksum_expected"] = checksum.parse(published)
            extra["checksum_source"] = "server"
        await run(
            self.update,
            download_id,
            total_bytes=file.total,
            etag=file.etag,
            last_modified=file.last_modified,
            resumable=resumable,
            filename=filename,
            **extra,
        )

    def segments(self, download_id: str) -> list[SegmentState]:
        with Session(self.engine) as session:
            rows = session.exec(
                select(Segment)
                .where(Segment.download_id == download_id)
                .order_by(col(Segment.start))
            )
            return [SegmentState(r.start, r.end, r.source, r.done_bytes) for r in rows]

    def policy(self, host: str) -> HostPolicy | None:
        with Session(self.engine) as session:
            return session.get(HostPolicy, host)

    async def host_blocked(self, host: str) -> bool:
        policy = await run(self.policy, host)
        return policy is not None and not policy.accelerate

    def block_host_sync(self, host: str, reason: PolicyReason) -> None:
        with Session(self.engine) as session:
            session.merge(HostPolicy(host=host, reason=reason))
            session.commit()

    async def block_host(self, host: str, reason: PolicyReason) -> None:
        await run(self.block_host_sync, host, reason)

    def clear_host_policy(self) -> None:
        with Session(self.engine) as session:
            session.execute(delete(HostPolicy))
            session.commit()

    def settings(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            return {row.key: json.loads(row.value_json) for row in session.exec(select(Setting))}

    def seed_categories(self, categories: list[Category]) -> None:
        """Add the default categories once. A user who deletes them does not get them back."""
        with Session(self.engine) as session:
            seeded = session.get(Setting, "categories_seeded")
            if seeded is not None:
                return
            if session.exec(select(Category)).first() is None:
                session.add_all(categories)
            session.add(Setting(key="categories_seeded", value_json="true"))
            session.commit()

    def put_settings(self, values: dict[str, Any]) -> None:
        with Session(self.engine) as session:
            for key, value in values.items():
                # In one statement: two threads may write the same new key at once.
                row = insert(Setting).values(key=key, value_json=json.dumps(value))
                session.execute(
                    row.on_conflict_do_update(
                        index_elements=["key"], set_={"value_json": row.excluded.value_json}
                    )
                )
            session.commit()

    def all(self, model: type[T]) -> list[T]:
        with Session(self.engine) as session:
            return list(session.exec(select(model)))

    def get(self, model: type[T], key: str) -> T | None:
        with Session(self.engine) as session:
            return session.get(model, key)

    def put(self, row: Category | Schedule | Credential | Phone | PhoneLink) -> None:
        with Session(self.engine) as session:
            session.merge(row)
            session.commit()

    def remove(self, model: type[Category] | type[Schedule] | type[Credential], key: str) -> bool:
        with Session(self.engine) as session:
            row = session.get(model, key)
            if row is not None:
                session.delete(row)
            session.commit()
            return row is not None

    # What was done to finished files

    def journal(self, download_id: str = "", limit: int = 200) -> list[JournalEntry]:
        """Newest first."""
        with Session(self.engine) as session:
            query = select(JournalEntry).order_by(col(JournalEntry.id).desc()).limit(limit)
            if download_id:
                query = query.where(JournalEntry.download_id == download_id)
            return list(session.exec(query))

    def journal_planned(self) -> list[JournalEntry]:
        with Session(self.engine) as session:
            query = select(JournalEntry).where(JournalEntry.state == JournalState.PLANNED.value)
            return list(session.exec(query))

    def journal_later(self, entry: JournalEntry) -> list[JournalEntry]:
        """What was done to the same download after this and still stands, newest first."""
        with Session(self.engine) as session:
            query = (
                select(JournalEntry)
                .where(JournalEntry.download_id == entry.download_id)
                .where(col(JournalEntry.id) > entry.id)
                .where(JournalEntry.state == JournalState.DONE.value)
                .order_by(col(JournalEntry.id).desc())
            )
            return list(session.exec(query))

    def journal_entry(self, key: int) -> JournalEntry | None:
        with Session(self.engine) as session:
            return session.get(JournalEntry, key)

    def journal_update(self, key: int, **fields: Any) -> None:
        with Session(self.engine) as session:
            session.execute(
                update(JournalEntry).where(col(JournalEntry.id) == key).values(**fields)
            )
            session.commit()

    def journal_drop(self, key: int) -> None:
        with Session(self.engine) as session:
            session.execute(delete(JournalEntry).where(col(JournalEntry.id) == key))
            session.commit()

    def journal_trim(self, keep: int) -> None:
        with Session(self.engine) as session:
            newest = select(JournalEntry.id).order_by(col(JournalEntry.id).desc()).limit(keep)
            session.execute(delete(JournalEntry).where(col(JournalEntry.id).not_in(newest)))
            session.commit()

    # Phones

    def phone_link(self, phone_id: str, ref: str) -> PhoneLink | None:
        with Session(self.engine) as session:
            query = select(PhoneLink).where(PhoneLink.phone_id == phone_id, PhoneLink.ref == ref)
            return session.exec(query).first()

    def waiting_links(self) -> list[PhoneLink]:
        with Session(self.engine) as session:
            query = select(PhoneLink).where(PhoneLink.status == PhoneLinkStatus.WAITING)
            return list(session.exec(query.order_by(col(PhoneLink.created_at))))

    def sent_by(self, phone_id: str) -> set[str]:
        """The downloads that came from this phone's links."""
        with Session(self.engine) as session:
            query = select(PhoneLink.download_id).where(
                PhoneLink.phone_id == phone_id, PhoneLink.download_id != ""
            )
            return set(session.exec(query))

    def phone_queue(self, mine: set[str], since: datetime, limit: int) -> list[Download]:
        """What a phone sees: everything unfinished, and what it sent that ended recently."""
        ended = (Status.COMPLETED, Status.CANCELED, Status.FAILED)
        with Session(self.engine) as session:
            open_rows = session.exec(
                select(Download)
                .where(col(Download.status).not_in(ended))
                .order_by(col(Download.priority).desc(), col(Download.created_at))
                .limit(limit)
            )
            rows = list(open_rows)
            recent = session.exec(
                select(Download)
                .where(col(Download.status).in_(ended), col(Download.created_at) >= since)
                .where(col(Download.id).in_(sorted(mine)[:900]))
                .order_by(col(Download.created_at).desc())
                .limit(limit)
            )
            return rows + list(recent)

    def update_phone(self, phone_id: str, **fields: Any) -> None:
        """Changes the row if it is still there. Never brings back a phone just removed."""
        with Session(self.engine) as session:
            session.execute(update(Phone).where(col(Phone.id) == phone_id).values(**fields))
            session.commit()

    def status_counts(self) -> dict[Status, int]:
        with Session(self.engine) as session:
            query = select(Download.status, func.count()).group_by(col(Download.status))
            return {Status(status): count for status, count in session.exec(query)}

    def token_used(self, token_id: str, when: datetime) -> None:
        with Session(self.engine) as session:
            query = update(ApiToken).where(col(ApiToken.id) == token_id).values(last_used=when)
            session.execute(query)
            session.commit()

    def forget_phone(self, phone_id: str) -> bool:
        with Session(self.engine) as session:
            session.execute(delete(PhoneLink).where(col(PhoneLink.phone_id) == phone_id))
            row = session.get(Phone, phone_id)
            if row is not None:
                session.delete(row)
            session.commit()
            return row is not None
