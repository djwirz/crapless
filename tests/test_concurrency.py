"""A slow store holds up only its own table (ADR 0015).

The stores here sleep inside `append`, as a network write would. Everything runs on one event
loop, so a write that blocked it would show as a gap in a heartbeat or as writes taking turns.
"""

import asyncio
import os
import secrets
import time
from itertools import pairwise
from pathlib import Path

import pytest

from crapless import engine
from crapless.server import messages
from crapless.server.store import Entry, MemoryStore, OffloadedStore, SqliteStore, digest
from crapless.server.store_postgres import PostgresStore
from crapless.server.tables import Busy, Player, Table, Tables, secure_dice

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


DELAY = 0.2
PASS = messages.Spot(kind=engine.BetKind.PASS, number=None)


class SlowStore(MemoryStore):
    """A memory store whose writes take a while, and that remembers how many ran at once."""

    def __init__(self, delay: float = DELAY) -> None:
        super().__init__()
        self.delay = delay
        self.running = 0
        self.most_at_once = 0

    def create_room(self, room: str, code_hash: str, entries: list[Entry]) -> None:
        time.sleep(self.delay)
        super().create_room(room, code_hash, entries)

    def append(self, room: str, expected_seq: int, entries: list[Entry]) -> None:
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            time.sleep(self.delay)
            super().append(room, expected_seq, entries)
        finally:
            self.running -= 1


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def bet(id_: str, amount: int = 10) -> messages.PlaceBet:
    return messages.PlaceBet(type="bet", id=id_, spot=PASS, amount=amount, roll=0)


async def seated(tables: Tables, code: str, *names: str) -> tuple[Table, list[Player]]:
    players = []
    table = None
    for name in names:
        table, player, _ = await tables.sit(code, None, name)
        table.connect(player, object())
        players.append(player)
    assert table is not None
    return table, players


async def replayed_equals_kept(table: Table) -> None:
    """What the log says happened is what the table holds."""
    assert table.store is not None
    log = await table.store.read(table.id, 0)
    actions = []
    last = None
    for e in log[1:]:
        if e.cause["id"] != last:
            last = e.cause["id"]
            body = e.cause["body"]
            assert isinstance(body, dict)
            actions.append(engine.action_from_json(body))
    assert engine.replay(table.state.settings, actions).state == table.state
    assert [e.seq for e in log] == list(range(1, len(log) + 1))
    assert table.seq == len(log)


async def test_the_loop_keeps_running_during_a_slow_write() -> None:
    tables = Tables(clock=Clock(), store=SlowStore())
    table, [ana] = await seated(tables, "A" * 16, "Ana")
    beats: list[float] = []

    async def heartbeat() -> None:
        while True:
            beats.append(time.perf_counter())
            await asyncio.sleep(0.005)

    pulse = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.02)
    started = time.perf_counter()
    assert await table.handle(ana, bet("b1"), secure_dice) is None
    took = time.perf_counter() - started
    pulse.cancel()
    during = [t for t in beats if started <= t <= started + took]
    gaps = [b - a for a, b in pairwise(during)]
    assert took >= DELAY * 0.9
    assert len(during) > 10, "the loop was blocked while the write ran"
    assert max(gaps) < DELAY / 2
    tables.close()


async def test_two_tables_write_at_the_same_time() -> None:
    store = SlowStore()
    tables = Tables(clock=Clock(), store=store)
    one, [a] = await seated(tables, "A" * 16, "Ana")
    two, [b] = await seated(tables, "B" * 16, "Bo")
    started = time.perf_counter()
    results = await asyncio.gather(
        one.handle(a, bet("x"), secure_dice), two.handle(b, bet("y"), secure_dice)
    )
    took = time.perf_counter() - started
    assert list(results) == [None, None]
    assert store.most_at_once == 2
    assert took < DELAY * 1.7, f"took {took:.2f}s: the writes took turns"
    tables.close()


async def test_one_table_does_one_thing_at_a_time() -> None:
    store = SlowStore(0.05)
    tables = Tables(clock=Clock(), store=store)
    table, [ana, bo, cy] = await seated(tables, "A" * 16, "Ana", "Bo", "Cy")
    store.most_at_once = 0
    results = await asyncio.gather(
        *(
            table.handle(p, bet(f"m{i}", 5 * (i + 1)), secure_dice)
            for i, p in enumerate([ana, bo, cy])
        ),
        table.handle(ana, messages.Refill(type="refill", id="r"), secure_dice),
    )
    assert results == [None, None, None, None]
    assert store.most_at_once == 1, "two writes to one room were in flight together"
    assert {owner: amount for (owner, _), amount in table.state.bets.items()} == {
        "p1": 5,
        "p2": 10,
        "p3": 15,
    }
    await replayed_equals_kept(table)
    tables.close()


async def test_a_caller_that_goes_away_mid_write_leaves_table_and_log_agreeing() -> None:
    tables = Tables(clock=Clock(), store=SlowStore())
    table, [ana] = await seated(tables, "A" * 16, "Ana")
    call = asyncio.create_task(table.handle(ana, bet("gone"), secure_dice))
    await asyncio.sleep(DELAY / 4)  # The write is in flight.
    assert table.lock.locked()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert table.lock.locked(), "the lock was freed while the write was still going"
    # The next request waits its turn, and sees the cancelled one's bet.
    refused = await table.handle(ana, bet("next", 20), secure_dice)
    assert refused is None
    assert table.state.bets[("p1", engine.PASS)] == 20
    assert not table.lock.locked()
    await replayed_equals_kept(table)
    # The cancelled message was kept, so sending it again changes nothing.
    log = await table.store.read(table.id, 0) if table.store else []
    assert [e.cause["request_id"] for e in log if e.type == "crapless.bet_set"] == ["gone", "next"]
    tables.close()


async def test_hellos_for_one_new_code_make_one_table() -> None:
    store = SlowStore(0.05)
    tables = Tables(clock=Clock(), store=store)
    code = "C" * 16
    got = await asyncio.gather(*(tables.sit(code, None, f"P{i}") for i in range(5)))
    assert len(tables) == 1
    assert len({id(t) for t, _, _ in got}) == 1
    assert sorted(p.seat for _, p, _ in got) == ["p1", "p2", "p3", "p4", "p5"]
    assert tables.counts["tables_created"] == 1
    await replayed_equals_kept(got[0][0])
    tables.close()


async def test_hellos_for_one_stored_code_restore_it_once() -> None:
    store = SlowStore(0.02)
    first = Tables(clock=Clock(), store=store)
    _, [ana] = await seated(first, "D" * 16, "Ana")
    first.close()
    second = Tables(clock=Clock(), store=store)
    got = await asyncio.gather(
        second.sit("D" * 16, ana.token, "Ana"), second.sit("D" * 16, None, "New")
    )
    assert len({id(t) for t, _, _ in got}) == 1
    assert second.counts["restored"] == 1
    assert sorted(p.seat for _, p, _ in got) == ["p1", "p2"]
    second.close()


async def test_a_seat_is_not_taken_at_a_table_that_was_dropped() -> None:
    tables = Tables(clock=Clock(), store=SlowStore(0.0))
    table, _ = await seated(tables, "E" * 16, "Ana")
    tables._drop(table)
    assert await table.exclusive(lambda: tables._seat(table, None, "Late", None)) is None
    # And a hello for the code finds it again in the store, with Ana's seat still in it.
    again, player, _ = await tables.sit("E" * 16, None, "Late")
    assert again is not table and player.seat == "p2" and tables.counts["restored"] == 1
    tables.close()


async def test_a_busy_table_is_not_dropped_to_make_room() -> None:
    clock = Clock()
    tables = Tables(limit=1, idle_seconds=1, clock=clock, store=SlowStore(0.2))
    table, [ana] = await seated(tables, "F" * 16, "Ana")
    table.disconnect(ana, ana.connection or object())
    clock.now += 100
    writing = asyncio.create_task(table.handle(ana, bet("w"), secure_dice))
    await asyncio.sleep(0.05)
    with pytest.raises(Busy):
        await tables.sit("G" * 16, None, "Bo")  # Full, and the only table is mid-write: Busy.
    assert len(tables) == 1 and tables._by_code["F" * 16] is table
    await writing
    await replayed_equals_kept(table)
    tables.close()


async def test_ticks_for_slow_tables_run_together() -> None:
    clock = Clock()
    store = SlowStore()
    tables = Tables(clock=clock, store=store)
    for code in ("H" * 16, "I" * 16, "J" * 16):
        table, [p] = await seated(tables, code, "Ana")
        table.disconnect(p, p.connection or object())
    clock.now += 10_000
    started = time.perf_counter()
    changed = await tables.tick()
    took = time.perf_counter() - started
    assert len(changed) == 3 and len(tables) == 0
    assert took < DELAY * 2.2, f"{took:.2f}s: seat releases did not overlap"
    tables.close()


# A real store whose writes are as slow as a network's

POSTGRES = os.environ.get("CRAPLESS_TEST_DATABASE_URL")


@pytest.mark.skipif(not POSTGRES, reason="CRAPLESS_TEST_DATABASE_URL is not set")
async def test_neon_writes_to_different_rooms_go_in_parallel() -> None:
    assert POSTGRES
    inner = PostgresStore(POSTGRES, schema=f"test_{secrets.token_hex(6)}")
    store = OffloadedStore(inner)

    def entry() -> Entry:
        return Entry(secrets.token_hex(6), "crapless.bet_set", 1, {"id": "c"}, {"x": 1})

    try:
        rooms = [secrets.token_hex(4) for _ in range(8)]
        await asyncio.gather(*(store.create_room(r, digest(r), [entry()]) for r in rooms))
        started = time.perf_counter()
        await store.append(rooms[0], 1, [entry()])
        single = time.perf_counter() - started
        started = time.perf_counter()
        await asyncio.gather(
            *(store.append(r, 2 if r == rooms[0] else 1, [entry()]) for r in rooms)
        )
        eight = time.perf_counter() - started
        print(f"one write {single * 1000:.0f} ms; eight at once {eight * 1000:.0f} ms")
        assert eight < single * 5, f"one {single:.3f}s, eight {eight:.3f}s: not in parallel"
    finally:
        store.close()
        inner.drop_schema()
        inner.close()


def test_sqlite_is_safe_to_call_from_the_pool(tmp_path: Path) -> None:
    async def go() -> None:
        def entry() -> Entry:
            return Entry(secrets.token_hex(6), "crapless.bet_set", 1, {"id": "c"}, {"x": 1})

        inner = SqliteStore(str(tmp_path / "pool.db"), synchronous="OFF")
        store = OffloadedStore(inner)
        rooms = [secrets.token_hex(4) for _ in range(12)]
        await asyncio.gather(*(store.create_room(r, digest(r), [entry()]) for r in rooms))
        await asyncio.gather(*(store.append(r, 1, [entry(), entry()]) for r in rooms))
        reads = await asyncio.gather(*(store.read(r, 0) for r in rooms))
        assert [len(r) for r in reads] == [3] * 12
        store.close()
        inner.close()

    asyncio.run(go())


async def test_new_tables_for_different_codes_open_together() -> None:
    store = SlowStore()
    tables = Tables(clock=Clock(), store=store)
    started = time.perf_counter()
    got = await asyncio.gather(*(tables.sit(f"{c}" * 16, None, "Ana") for c in "KLM"))
    took = time.perf_counter() - started
    assert len(tables) == 3 and len(got) == 3
    assert took < DELAY * 2 * 1.8, f"{took:.2f}s: tables opened one after another"
    assert tables._opening == {}, "a lock for a code was left behind"
    tables.close()
