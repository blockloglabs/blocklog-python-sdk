from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from time import time
from typing import Any

from blocklog.exceptions import EventQueueError, TransportError


@dataclass(frozen=True)
class QueueHealth:
    pending_events: int
    dead_letter_events: int
    stored_bytes: int
    max_events: int
    max_bytes: int
    durable: bool
    encrypted: bool


class EventBuffer:
    """Bounded FIFO with an optional local SQLite spool."""

    def __init__(
        self,
        *,
        batch_size: int,
        max_events: int,
        max_bytes: int,
        path: str | None,
        encryption_key: str | None = None,
        database_max_bytes: int | None = None,
        retention_seconds: int | None = None,
    ) -> None:
        self.batch_size = batch_size
        self.max_events = max_events
        self.max_bytes = max_bytes
        self.path = os.path.abspath(path) if path else None
        self._pid = os.getpid()
        self._database_max_bytes = database_max_bytes
        if retention_seconds is not None and self.path is None:
            raise EventQueueError("Event queue retention requires a SQLite path")
        self._retention_seconds = retention_seconds
        self._cipher = None
        if encryption_key is not None:
            if self.path is None:
                raise EventQueueError("Event queue encryption requires a SQLite path")
            from cryptography.fernet import Fernet

            try:
                self._cipher = Fernet(encryption_key.encode("ascii"))
            except (TypeError, ValueError):
                raise EventQueueError("Invalid event spool encryption key") from None
        self._items: deque[tuple[int, str]] = deque()
        # In-memory dead letters: (sequence, body, reason). They count toward capacity.
        self._dead: list[tuple[int, str, str]] = []
        self._size = 0
        self._scope = None
        self._sequence = 0
        if self.path:
            self._provision_spool()
            with self._database() as db:
                db.execute("CREATE TABLE IF NOT EXISTS scope (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "body TEXT NOT NULL, size INTEGER NOT NULL)"
                )
                field_names = {field[1] for field in db.execute("PRAGMA table_info(events)")}
                if "queued_at" not in field_names:
                    db.execute("ALTER TABLE events ADD COLUMN queued_at REAL")
                if "dead_letter_reason" not in field_names:
                    db.execute("ALTER TABLE events ADD COLUMN dead_letter_reason TEXT")
                self._check_protection(db)

    def _provision_spool(self) -> None:
        assert self.path is not None
        try:
            directory = os.path.dirname(self.path)
            try:
                os.mkdir(directory, mode=0o700)
            except FileExistsError:
                pass
            self._check_directory()
            fd = os.open(
                self.path,
                os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK,
                0o600,
            )
            os.close(fd)
            self._check_file()
        except OSError:
            raise EventQueueError("Unable to open the event spool") from None

    def _check_directory(self) -> None:
        assert self.path is not None
        info = os.stat(os.path.dirname(self.path), follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
        ):
            raise EventQueueError("Event spool requires a private, worker-owned directory")

    def _check_file(self) -> None:
        assert self.path is not None
        info = os.stat(self.path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
            os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)
        ):
            raise EventQueueError("Event spool requires a private, worker-owned regular file")

    def _check_protection(self, db: sqlite3.Connection) -> None:
        db.execute("CREATE TABLE IF NOT EXISTS protection (id INTEGER PRIMARY KEY, check_value TEXT)")
        row = db.execute("SELECT check_value FROM protection WHERE id = 1").fetchone()
        if row is None:
            if self._cipher and db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
                raise EventQueueError("Use a new spool to enable encryption for queued events")
            marker = self._seal("blocklog.event-spool.v1", "") if self._cipher else None
            db.execute("INSERT INTO protection VALUES (1, ?)", (marker,))
        elif (row[0] is None) != (self._cipher is None):
            raise EventQueueError("Event spool encryption configuration does not match")
        elif self._cipher and self._open(row[0], "") != "blocklog.event-spool.v1":
            raise EventQueueError("Event spool protection record is invalid")

    def _seal(self, body: str, scope: str) -> str:
        if self._cipher is None:
            return body
        return self._cipher.encrypt(f"{scope}:{body}".encode()).decode("ascii")

    def _open(self, body: str, scope: str) -> str:
        if not isinstance(body, str):
            raise EventQueueError("Event spool record has an invalid storage format")
        if self._cipher is None:
            return body
        from cryptography.fernet import InvalidToken

        try:
            prefix, separator, data = self._cipher.decrypt(body.encode("ascii")).decode("utf-8").partition(":")
        except (InvalidToken, UnicodeError):
            raise EventQueueError("Event spool record could not be authenticated") from None
        if not separator or prefix != scope:
            raise EventQueueError("Event spool record belongs to another scope")
        return data

    def check_process(self) -> None:
        if os.getpid() != self._pid:
            raise EventQueueError("Create a new Blocklog client after fork")

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        if self.path is None:
            raise EventQueueError("This operation requires a SQLite spool")
        try:
            self._check_directory()
            self._check_file()
            db = sqlite3.connect(Path(self.path).as_uri() + "?mode=rw", uri=True, timeout=0.25)
            try:
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise EventQueueError("Event spool requires SQLite rollback journal mode")
                db.execute("PRAGMA synchronous=FULL")
                if self._database_max_bytes is not None:
                    page_size = db.execute("PRAGMA page_size").fetchone()[0]
                    maximum_pages = self._database_max_bytes // page_size
                    if maximum_pages < 1:
                        raise EventQueueError("Event spool database limit is below one SQLite page")
                    actual_limit = db.execute(f"PRAGMA max_page_count={maximum_pages}").fetchone()[0]
                    if actual_limit > maximum_pages:
                        raise EventQueueError("Existing event spool exceeds the database limit")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    yield db
            finally:
                db.close()
        except (OSError, sqlite3.Error):
            raise EventQueueError("Event spool transaction failed") from None

    def _check_scope(self, scope: str, db: sqlite3.Connection | None = None) -> None:
        if db is None:
            current = self._scope
        else:
            row = db.execute("SELECT value FROM scope WHERE id = 1").fetchone()
            current = row[0] if row else None
        if current is not None and current != scope:
            raise EventQueueError("Event spool belongs to a different endpoint or credential")

    def _check_capacity(self, size: int, count: int, used: int) -> None:
        if count >= self.max_events or used + size > self.max_bytes:
            raise EventQueueError("Event queue is full")

    def add(self, body: dict[str, Any], *, scope: str) -> bool:
        try:
            serialized = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            size = len(serialized.encode("utf-8"))
        except (ValueError, TypeError, RecursionError):
            raise EventQueueError("Queued event must contain valid JSON") from None
        if self.path:
            serialized = self._seal(serialized, scope)
            size = len(serialized.encode("utf-8"))
            with self._database() as db:
                self._check_scope(scope, db)
                self._expire(db)
                count, used = db.execute("SELECT COUNT(*), COALESCE(SUM(size), 0) FROM events").fetchone()
                self._check_capacity(size, count, used)
                db.execute("INSERT OR IGNORE INTO scope VALUES (1, ?)", (scope,))
                db.execute(
                    "INSERT INTO events (body, size, queued_at) VALUES (?, ?, ?)",
                    (serialized, size, time()),
                )
                count = db.execute(
                    "SELECT COUNT(*) FROM events WHERE dead_letter_reason IS NULL"
                ).fetchone()[0] - 1
        else:
            self._check_scope(scope)
            count = len(self._items)
            self._check_capacity(size, count + len(self._dead), self._size)
            self._scope = scope
            self._sequence += 1
            self._items.append((self._sequence, serialized))
            self._size += size
        return count + 1 >= min(self.batch_size, self.max_events)

    def peek(self, *, scope: str) -> list[tuple[int, str]]:
        if self.path:
            with self._database() as db:
                self._check_scope(scope, db)
                self._expire(db)
                records = db.execute(
                    "SELECT id, body FROM events WHERE dead_letter_reason IS NULL ORDER BY id LIMIT ?",
                    (self.batch_size,),
                ).fetchall()
            return [(row, self._open(body, scope)) for row, body in records]
        self._check_scope(scope)
        return list(islice(self._items, self.batch_size))

    def bind(self, *, scope: str) -> None:
        with self._database() as db:
            self._check_scope(scope, db)
            db.execute("INSERT OR IGNORE INTO scope VALUES (1, ?)", (scope,))

    def _expire(self, db: sqlite3.Connection) -> None:
        if self._retention_seconds is None:
            return
        db.execute(
            "UPDATE events SET dead_letter_reason = 'retention_expired' "
            "WHERE dead_letter_reason IS NULL AND queued_at <= ?",
            (time() - self._retention_seconds,),
        )

    def health(self, *, scope: str) -> QueueHealth:
        if self.path:
            with self._database() as db:
                self._check_scope(scope, db)
                self._expire(db)
                total, dead, size = db.execute(
                    "SELECT COUNT(*), COUNT(dead_letter_reason), COALESCE(SUM(size), 0) FROM events"
                ).fetchone()
        else:
            self._check_scope(scope)
            total, dead, size = len(self._items) + len(self._dead), len(self._dead), self._size
        return QueueHealth(
            total - dead, dead, size, self.max_events, self.max_bytes,
            bool(self.path), self._cipher is not None,
        )

    def dead_letter_ids(self, *, scope: str) -> list[int]:
        return list(self.dead_letters(scope=scope))

    def dead_letters(self, *, scope: str) -> dict[int, str]:
        """Dead-letter record ids and why each left normal delivery."""
        if not self.path:
            self._check_scope(scope)
            return {sequence: reason for sequence, _, reason in self._dead}
        with self._database() as db:
            self._check_scope(scope, db)
            self._expire(db)
            return dict(db.execute(
                "SELECT id, dead_letter_reason FROM events WHERE dead_letter_reason IS NOT NULL ORDER BY id"
            ).fetchall())

    def reject(self, record: tuple[int, str], reason: str) -> None:
        """Move one event the backend refused out of normal delivery, keeping it and the reason."""
        reason = f"rejected: {reason}"[:500]
        if self.path:
            with self._database() as db:
                db.execute(
                    "UPDATE events SET dead_letter_reason = ? WHERE id = ? AND dead_letter_reason IS NULL",
                    (reason, record[0]),
                )
            return
        for index, (sequence, body) in enumerate(self._items):
            if sequence == record[0]:
                del self._items[index]
                self._dead.append((sequence, body, reason))
                return

    def requeue_dead_letter(self, record_id: int, *, scope: str) -> bool:
        if not self.path:
            self._check_scope(scope)
            for index, (sequence, body, _) in enumerate(self._dead):
                if sequence == record_id:
                    del self._dead[index]
                    self._items.append((sequence, body))
                    return True
            return False
        with self._database() as db:
            self._check_scope(scope, db)
            cursor = db.execute(
                "UPDATE events SET dead_letter_reason = NULL, queued_at = ? "
                "WHERE id = ? AND dead_letter_reason IS NOT NULL",
                (time(), record_id),
            )
            return cursor.rowcount == 1

    def discard_dead_letter(self, record_id: int, *, scope: str) -> bool:
        if not self.path:
            self._check_scope(scope)
            for index, (sequence, body, _) in enumerate(self._dead):
                if sequence == record_id:
                    del self._dead[index]
                    self._size -= len(body.encode("utf-8"))
                    return True
            return False
        with self._database() as db:
            self._check_scope(scope, db)
            cursor = db.execute(
                "DELETE FROM events WHERE id = ? AND dead_letter_reason IS NOT NULL",
                (record_id,),
            )
            return cursor.rowcount == 1

    def acknowledge(self, batch: list[tuple[int, str]]) -> None:
        if self.path:
            with self._database() as db:
                db.executemany(
                    "DELETE FROM events WHERE id = ? AND dead_letter_reason IS NULL",
                    ((row[0],) for row in batch),
                )
        else:
            # Remove by sequence: a rejected event may have left the middle of the queue.
            done = {row[0] for row in batch}
            kept: deque[tuple[int, str]] = deque()
            for sequence, body in self._items:
                if sequence in done:
                    self._size -= len(body.encode("utf-8"))
                else:
                    kept.append((sequence, body))
            self._items = kept
            if not self._items and not self._dead:
                self._scope = None


def validate_batch_acknowledgement(result: Any, events: list[dict[str, Any]]) -> None:
    size = len(events)
    attested = [index for index, event in enumerate(events) if "client_attestation" in event]
    if isinstance(result, dict):
        count = result.get("ingested")
        ids = result.get("log_ids")
        if (
            type(count) is int
            and count == size
            and isinstance(ids, list)
            and len(ids) == size
            and all(isinstance(log_id, str) and log_id for log_id in ids)
        ):
            statuses = result.get("client_attestation_statuses")
            if attested and (
                not isinstance(statuses, list) or len(statuses) != size
                or any(statuses[index] != "verified" for index in attested)
            ):
                raise TransportError("Blocklog did not acknowledge the expected client attestations")
            return
    raise TransportError("Blocklog did not acknowledge the entire event batch")
