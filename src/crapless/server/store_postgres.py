"""The event store on Postgres, for Neon (ADR 0013). The same contract as `SqliteStore`.

Calls are synchronous and made from the store's thread pool (ADR 0015), so each thread has its own
connection and different rooms write in parallel. Neon suspends an idle compute and closes its
connections, so a call that finds its connection gone opens another and tries once more. An
append that failed in the middle is checked before it is tried again, so a write that did land is
never written twice.
"""

import threading
from collections.abc import Callable
from typing import Any

import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from crapless.server.store import Conflict, Entry, Room, SeatRecord, Stored, StoreError, _now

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
    seq BIGINT NOT NULL,
    id TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    type TEXT NOT NULL,
    v INTEGER NOT NULL,
    cause JSONB NOT NULL,
    data JSONB NOT NULL,
    PRIMARY KEY (room, seq)
);
CREATE TABLE IF NOT EXISTS seats (
    room TEXT NOT NULL REFERENCES rooms (room),
    seat TEXT NOT NULL,
    name TEXT NOT NULL,
    color INTEGER NOT NULL,
    token_hash TEXT NOT NULL,
    PRIMARY KEY (room, seat)
);
"""


class PostgresStore:
    def __init__(self, url: str, *, schema: str | None = None, timeout: int = 10) -> None:
        """`schema` keeps a test's tables apart from everyone else's; unset is `public`."""
        self._url = url
        self._schema = schema
        self._timeout = timeout
        self._local = threading.local()
        self._guard = threading.Lock()
        self._all: list[psycopg.Connection[Any]] = []
        self._run(self._create_schema)

    def close(self) -> None:
        """Close every thread's connection. For shutdown, not for a failed call."""
        with self._guard:
            for conn in self._all:
                if not conn.closed:
                    conn.close()
            self._all.clear()
        self._local = threading.local()

    def _lose_connection(self) -> None:
        """Forget this thread's connection, and close it, after it failed."""
        conn = getattr(self._local, "conn", None)
        self._local.conn = None
        if conn is not None and not conn.closed:
            conn.close()

    def drop_schema(self) -> None:
        """For tests: remove the schema the store was made with."""
        assert self._schema
        self._run(lambda c: c.execute(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE'))

    # Connection

    def _connect(self) -> psycopg.Connection[Any]:
        conn: psycopg.Connection[Any] | None = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            options = f"-c search_path={self._schema}" if self._schema else None
            # No prepared statements: a pooled Neon URL runs through PgBouncer (transaction mode).
            conn = psycopg.connect(
                self._url,
                connect_timeout=self._timeout,
                prepare_threshold=None,
                row_factory=tuple_row,
                options=options,
            )
            self._local.conn = conn
            with self._guard:
                self._all = [c for c in self._all if not c.closed] + [conn]
        return conn

    def _create_schema(self, conn: psycopg.Connection[Any]) -> None:
        if self._schema:
            conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{self._schema}"')
        conn.execute(SCHEMA)

    def _run[T](self, work: Callable[[psycopg.Connection[Any]], T], *, again: bool = True) -> T:
        """One transaction. Retried once on a connection that has gone."""
        try:
            conn = self._connect()
            with conn.transaction():
                return work(conn)
        except psycopg.errors.UniqueViolation as error:
            raise Conflict(str(error)) from error
        except psycopg.OperationalError as error:
            self._lose_connection()
            if again:
                return self._run(work, again=False)
            raise StoreError(str(error)) from error
        except psycopg.Error as error:
            raise StoreError(str(error)) from error

    # The contract

    def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        def work(conn: psycopg.Connection[Any]) -> None:
            if self._landed(conn, entries):
                return  # A first try got through before the connection dropped.
            conn.execute(
                "INSERT INTO rooms (room, code_hash, created_at, frozen) VALUES (%s, %s, %s, NULL)",
                (room, code_hash, _now()),
            )
            self._insert(conn, room, 1, entries)

        self._run(work)

    def find_room(self, code_hash: str) -> Room | None:
        def work(conn: psycopg.Connection[Any]) -> Room | None:
            row = conn.execute(
                "SELECT room, created_at, frozen FROM rooms"
                " WHERE code_hash = %s AND frozen IS NULL",
                (code_hash,),
            ).fetchone()
            return Room(*row) if row else None

        return self._run(work)

    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        def work(conn: psycopg.Connection[Any]) -> None:
            if self._landed(conn, entries):
                return
            # The room's row is the lock: two writers to one room take turns.
            if not conn.execute(
                "SELECT 1 FROM rooms WHERE room = %s FOR UPDATE", (room,)
            ).fetchone():
                raise StoreError("no such room")
            (last,) = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM events WHERE room = %s", (room,)
            ).fetchone() or (0,)
            if last != expected_seq:
                raise Conflict(f"room is at {last}, not {expected_seq}")
            self._insert(conn, room, expected_seq + 1, entries)

        self._run(work)

    def read(self, room: str, after_seq: int) -> list[Stored]:
        def work(conn: psycopg.Connection[Any]) -> list[Stored]:
            rows = conn.execute(
                "SELECT seq, id, recorded_at, type, v, cause, data FROM events"
                " WHERE room = %s AND seq > %s ORDER BY seq",
                (room, after_seq),
            ).fetchall()
            return [Stored(room, *row) for row in rows]

        return self._run(work)

    def freeze(self, room: str, reason: str) -> None:
        self._run(
            lambda c: c.execute("UPDATE rooms SET frozen = %s WHERE room = %s", (reason, room))
        )

    def put_seat(self, room: str, record: SeatRecord) -> None:
        self._run(
            lambda c: c.execute(
                "INSERT INTO seats (room, seat, name, color, token_hash)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (room, seat) DO UPDATE SET"
                " name = EXCLUDED.name, color = EXCLUDED.color, token_hash = EXCLUDED.token_hash",
                (room, record.seat, record.name, record.color, record.token_hash),
            )
        )

    def drop_seat(self, room: str, seat: str) -> None:
        self._run(
            lambda c: c.execute("DELETE FROM seats WHERE room = %s AND seat = %s", (room, seat))
        )

    def seats(self, room: str) -> list[SeatRecord]:
        def work(conn: psycopg.Connection[Any]) -> list[SeatRecord]:
            rows = conn.execute(
                "SELECT seat, name, color, token_hash FROM seats WHERE room = %s ORDER BY seat",
                (room,),
            ).fetchall()
            return [SeatRecord(*row) for row in rows]

        return self._run(work)

    # Helpers

    @staticmethod
    def _landed(conn: psycopg.Connection[Any], entries: list[Entry]) -> bool:
        """Is the last of these entries already stored? Entry ids are random and unique."""
        return (
            conn.execute("SELECT 1 FROM events WHERE id = %s", (entries[-1].id,)).fetchone()
            is not None
        )

    @staticmethod
    def _insert(conn: psycopg.Connection[Any], room: str, first: int, entries: list[Entry]) -> None:
        at = _now()
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO events (room, seq, id, recorded_at, type, v, cause, data)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (room, first + i, e.id, at, e.type, e.v, Jsonb(e.cause), Jsonb(e.data))
                    for i, e in enumerate(entries)
                ],
            )
