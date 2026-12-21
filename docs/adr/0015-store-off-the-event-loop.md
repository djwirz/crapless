# 15. Store calls run on a thread pool, and a table's writes take its lock

Date: 2026-12-20
Status: Accepted. Amends ADR 0002 (a table does one thing at a time: a lock now gives that, where "nothing here awaits" did) and ADR 0013 (the store was called synchronously from the request handler).

## Context
ADR 0013 measured a write to Neon at about 120 ms from a laptop and noted the consequence: the handler did not await, so while one table's write was in flight every table on the server waited, and the server could take about eight actions a second in total. Dan asked for that to be fixed before the store goes live.

## Options considered
1. **Native async drivers** (`psycopg.AsyncConnection`, `aiosqlite`). Two async stores and a new dependency; the contract tests and the Neon adapter written again.
2. **Write behind:** answer, then write. Breaks "kept before shown" (invariant 1's reason for the order in ADR 0012): a crash could lose what a player was told.
3. **Keep the store interface synchronous and thread-safe, run its calls on a small thread pool, and make the table's write path `async`, with a lock for each table.**

## Decision
Option 3.
- `OffloadedStore` (`store.py`) wraps any store and runs each call on a pool of four threads. The stores stay as they were, and are safe to call from several threads: `MemoryStore` has a lock, `SqliteStore` already did, `PostgresStore` keeps one connection for each thread so that different rooms write at the same time.
- A table has an `asyncio.Lock`. `handle`, `tick` and taking a seat run as a task that holds the lock and is shielded. If the client goes away while a write is in flight, the task still finishes: the log and the table's state cannot disagree, and the lock is not freed early. The order inside is as in ADR 0012: decide, write, and only then keep the result.
- `Tables.sit` takes a lock for each code while it finds, restores or makes a table (two hellos for one code get one table; other codes are not held up), then the table's lock to take the seat, and checks that the table is still the registered one. `Tables.tick` ticks tables together. A table that is mid-write is not dropped to make room or because it has emptied.
- Without a store nothing is awaited that takes time, so memory-only tables behave as before.

## Measured (once, from a laptop to Neon in us-east-2, the pooled URL)
- Eight writes to eight rooms at once took about 280 ms; one write took about 125 ms (about 1,000 ms if they had taken turns). With four threads that is two rounds.
- A real server process, eight clients each opening a table and placing a bet at once, with `/healthz` polled meanwhile. **Before** (ADR 0013's server): the whole run took about 3.6 s and `/healthz` waited about 3.4 s. **After:** about 1.1 to 1.3 s in all, `/healthz` a median of 2 to 3 ms and at most about 140 ms.
- Not measured: Render to Neon, a cold Neon compute, more than eight tables, longer rooms.

## Why
The wait is now a table's own: someone betting at a table waits for that table's write, and no one else does. One table still takes one action at a time, so nothing in the rules changes and the log is the same.

## Consequences
- **A pool of four.** More than four writes at once queue for a thread. Neon's pooled endpoint copes with four connections; the limit is a constant, not tuned.
- **Restoring replays on the loop.** Reading a room is off the loop; replaying its events to rebuild it is not. For a long room that is a pause; unmeasured.
- **Tables can overshoot the limit slightly.** Two tables made at the same moment can both pass the check against the limit of tables.
- **A request waits for the table.** Two people betting at one table at once wait for each other's write (about 125 ms each, on Neon).
- **Tests** call the async methods through `asyncio.run`; `tests/test_concurrency.py` holds the new ones.
