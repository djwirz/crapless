"""Where a room's log is kept (ADR 0011, ADR 0012).

A store holds, for each room, a gapless sequence of events numbered from 1, and the seat records
that are not events: display names, colours and hashed seat tokens. It never sees an invite code
or a seat token, only their hashes.

The contract (`tests/test_store.py` runs it against every store):
- `append` writes all the entries of one action or none, and refuses if the room has moved on.
- `(room, seq)` is unique. A room's first entries are written by `create_room`.
- At most one open room has a given code hash. A frozen room has none.
"""

import asyncio
import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from crapless.engine import Json


def digest(secret: str) -> str:
    """What is stored in place of an invite code or a seat token. Both are random and long."""
    return hashlib.sha256(secret.encode()).hexdigest()


class StoreError(Exception):
    """The store could not do it. Nothing was written."""


class Conflict(StoreError):
    """The room has moved on: someone else appended, or the sequence does not follow."""


@dataclass(frozen=True)
class Entry:
    """One event to append. The store gives it `seq` and `recorded_at`."""

    id: str
    type: str
    v: int
    cause: dict[str, Json]
    data: dict[str, Json]


@dataclass(frozen=True)
class Stored:
    """An event as read back: the envelope of docs/events.md."""

    room: str
    seq: int
    id: str
    recorded_at: str
    type: str
    v: int
    cause: dict[str, Json]
    data: dict[str, Json]


@dataclass(frozen=True)
class Room:
    room: str
    created_at: str
    frozen: str | None
    """Why the room is read-only, or None."""


@dataclass(frozen=True)
class SeatRecord:
    seat: str
    name: str
    color: int
    token_hash: str


class EventStore(Protocol):
    def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        """Make a room with its first entries (`table_opened`), atomically."""

    def find_room(self, code_hash: str) -> Room | None:
        """The open room for an invite code, if any."""

    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        """Add entries as `expected_seq + 1` onwards. Raises `Conflict` if it is not the end."""

    def read(self, room: str, after_seq: int) -> list[Stored]: ...

    def freeze(self, room: str, reason: str) -> None:
        """Make the room read-only for good and let its code be used again."""

    def put_seat(self, room: str, record: SeatRecord) -> None: ...

    def drop_seat(self, room: str, seat: str) -> None: ...

    def seats(self, room: str) -> list[SeatRecord]: ...


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _text(value: Json) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _object(text: str) -> dict[str, Json]:
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def _locked[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        self = args[0]
        with self._lock:  # type: ignore[attr-defined]
            return method(*args, **kwargs)

    return wrapper


class MemoryStore:
    """For tests, and a reference for the contract."""

    def __init__(self) -> None:
        self._lock = threading.RLock()  # Calls come from the store's thread pool.
        self._rooms: dict[str, Room] = {}
        self._codes: dict[str, str] = {}
        self._log: dict[str, list[Stored]] = {}
        self._seats: dict[str, dict[str, SeatRecord]] = {}

    @_locked
    def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        if room in self._rooms or code_hash in self._codes:
            raise Conflict("room or code already used")
        self._rooms[room] = Room(room, _now(), None)
        self._codes[code_hash] = room
        self._log[room] = []
        self._seats[room] = {}
        self._add(room, 0, entries)

    @_locked
    def find_room(self, code_hash: str) -> Room | None:
        room = self._codes.get(code_hash)
        return self._rooms[room] if room else None

    @_locked
    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        self._add(room, expected_seq, entries)

    def _add(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        log = self._log.get(room)
        if log is None:
            raise StoreError("no such room")
        if len(log) != expected_seq:
            raise Conflict(f"room is at {len(log)}, not {expected_seq}")
        at = _now()
        log.extend(
            Stored(room, expected_seq + i + 1, e.id, at, e.type, e.v, e.cause, e.data)
            for i, e in enumerate(entries)
        )

    @_locked
    def read(self, room: str, after_seq: int) -> list[Stored]:
        return [e for e in self._log.get(room, []) if e.seq > after_seq]

    @_locked
    def freeze(self, room: str, reason: str) -> None:
        found = self._rooms.get(room)
        if found is None:
            raise StoreError("no such room")
        self._rooms[room] = Room(room, found.created_at, reason)
        self._codes = {h: r for h, r in self._codes.items() if r != room}

    @_locked
    def put_seat(self, room: str, record: SeatRecord) -> None:
        if room not in self._rooms:
            raise StoreError("no such room")
        self._seats[room][record.seat] = record

    @_locked
    def drop_seat(self, room: str, seat: str) -> None:
        self._seats.get(room, {}).pop(seat, None)

    @_locked
    def seats(self, room: str) -> list[SeatRecord]:
        return list(self._seats.get(room, {}).values())


SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    room TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    frozen TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_room_per_code ON rooms (code_hash) WHERE frozen IS NULL;
CREATE TABLE IF NOT EXISTS events (
    room TEXT NOT NULL REFERENCES rooms (room),
    seq INTEGER NOT NULL,
    id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    type TEXT NOT NULL,
    v INTEGER NOT NULL,
    cause TEXT NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (room, seq)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS seats (
    room TEXT NOT NULL REFERENCES rooms (room),
    seat TEXT NOT NULL,
    name TEXT NOT NULL,
    color INTEGER NOT NULL,
    token_hash TEXT NOT NULL,
    PRIMARY KEY (room, seat)
) WITHOUT ROWID;
"""


class SqliteStore:
    """One file. Synchronous: a write is one short transaction (ADR 0012)."""

    def __init__(self, path: str, *, synchronous: str = "FULL") -> None:
        """`synchronous` is SQLite's pragma. Tests that restart thousands of times pass "OFF"."""
        if synchronous not in ("FULL", "NORMAL", "OFF"):
            raise ValueError(synchronous)
        try:
            # The server is single threaded, but the lock keeps a stray thread honest.
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute(f"PRAGMA synchronous = {synchronous}")
            self._db.executescript(SCHEMA)
        except sqlite3.Error as error:
            raise StoreError(str(error)) from error
        self._lock = threading.Lock()

    def close(self) -> None:
        self._db.close()

    def _write(self, work: list[tuple[str, tuple[object, ...]]]) -> None:
        """All the statements in one transaction, or none."""
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    for sql, args in work:
                        self._db.execute(sql, args)
                except BaseException:
                    self._db.execute("ROLLBACK")
                    raise
                self._db.execute("COMMIT")
            except sqlite3.IntegrityError as error:
                raise Conflict(str(error)) from error
            except sqlite3.Error as error:
                raise StoreError(str(error)) from error

    def _rows(
        self, entries: list[Entry], room: str, first: int
    ) -> list[tuple[str, tuple[object, ...]]]:
        at = _now()
        return [
            (
                "INSERT INTO events (room, seq, id, recorded_at, type, v, cause, data)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (room, first + i, e.id, at, e.type, e.v, _text(e.cause), _text(e.data)),
            )
            for i, e in enumerate(entries)
        ]

    def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        self._write(
            [
                (
                    "INSERT INTO rooms (room, code_hash, created_at, frozen)"
                    " VALUES (?, ?, ?, NULL)",
                    (room, code_hash, _now()),
                ),
                *self._rows(entries, room, 1),
            ]
        )

    def find_room(self, code_hash: str) -> Room | None:
        with self._lock:
            try:
                row = self._db.execute(
                    "SELECT room, created_at, frozen FROM rooms"
                    " WHERE code_hash = ? AND frozen IS NULL",
                    (code_hash,),
                ).fetchone()
            except sqlite3.Error as error:
                raise StoreError(str(error)) from error
        return Room(*row) if row else None

    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        # The primary key refuses a repeat. A gap is refused here, inside the transaction.
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    (last,) = self._db.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM events WHERE room = ?", (room,)
                    ).fetchone()
                    if last != expected_seq:
                        raise Conflict(f"room is at {last}, not {expected_seq}")
                    for sql, args in self._rows(entries, room, expected_seq + 1):
                        self._db.execute(sql, args)
                except BaseException:
                    self._db.execute("ROLLBACK")
                    raise
                self._db.execute("COMMIT")
            except sqlite3.IntegrityError as error:
                raise Conflict(str(error)) from error
            except sqlite3.Error as error:
                raise StoreError(str(error)) from error

    def read(self, room: str, after_seq: int) -> list[Stored]:
        with self._lock:
            try:
                rows = self._db.execute(
                    "SELECT seq, id, recorded_at, type, v, cause, data FROM events"
                    " WHERE room = ? AND seq > ? ORDER BY seq",
                    (room, after_seq),
                ).fetchall()
            except sqlite3.Error as error:
                raise StoreError(str(error)) from error
        return [
            Stored(room, seq, id_, at, type_, v, _object(cause), _object(data))
            for seq, id_, at, type_, v, cause, data in rows
        ]

    def freeze(self, room: str, reason: str) -> None:
        self._write([("UPDATE rooms SET frozen = ? WHERE room = ?", (reason, room))])

    def put_seat(self, room: str, record: SeatRecord) -> None:
        self._write(
            [
                (
                    "INSERT OR REPLACE INTO seats (room, seat, name, color, token_hash)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (room, record.seat, record.name, record.color, record.token_hash),
                )
            ]
        )

    def drop_seat(self, room: str, seat: str) -> None:
        self._write([("DELETE FROM seats WHERE room = ? AND seat = ?", (room, seat))])

    def seats(self, room: str) -> list[SeatRecord]:
        with self._lock:
            try:
                rows = self._db.execute(
                    "SELECT seat, name, color, token_hash FROM seats WHERE room = ? ORDER BY seat",
                    (room,),
                ).fetchall()
            except sqlite3.Error as error:
                raise StoreError(str(error)) from error
        return [SeatRecord(*row) for row in rows]


class OffloadedStore:
    """A store whose calls run on a few threads, so a slow one does not hold up the server.

    The wrapped store must be safe to call from several threads. Writes to one room are in order
    because the table holds its lock across each call (ADR 0015); different rooms go in parallel.
    """

    def __init__(self, store: EventStore, workers: int = 4) -> None:
        self.store = store
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="store")

    def close(self) -> None:
        self._pool.shutdown(wait=True)

    async def _call[T](self, work: Callable[[], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._pool, work)

    async def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        await self._call(lambda: self.store.create_room(room, code_hash, entries))

    async def find_room(self, code_hash: str) -> Room | None:
        return await self._call(lambda: self.store.find_room(code_hash))

    async def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        await self._call(lambda: self.store.append(room, expected_seq, entries))

    async def read(self, room: str, after_seq: int) -> list[Stored]:
        return await self._call(lambda: self.store.read(room, after_seq))

    async def freeze(self, room: str, reason: str) -> None:
        await self._call(lambda: self.store.freeze(room, reason))

    async def put_seat(self, room: str, record: SeatRecord) -> None:
        await self._call(lambda: self.store.put_seat(room, record))

    async def drop_seat(self, room: str, seat: str) -> None:
        await self._call(lambda: self.store.drop_seat(room, seat))

    async def seats(self, room: str) -> list[SeatRecord]:
        return await self._call(lambda: self.store.seats(room))
