# 13. The hosted store is Neon Postgres, through a synchronous psycopg connection

Date: 2026-12-20
Status: Accepted. Follows ADR 0012, which chose Neon Free as the host to try. Does **not** supersede ADR 0009: the store is still off on the live site until `DATABASE_URL` is set on Render, which is Dan's step and a later change (with the page wording, How to play, the look files and the GIFs).

## Context
ADR 0012 left two things for this step: which driver, and whether a network store blocks the server. Dan made the Neon project (`spring-recipe-00180521`) and set it up with the Neon CLI. The tests here ran on a short-lived `dev` branch of it, not on `production`.

## Options considered
1. **`psycopg` 3, synchronous, one connection.** Same shape as `SqliteStore`: the code that handles a request calls the store and waits.
2. **`psycopg` async, or a thread per call.** Does not hold the event loop while a write is in flight, but `Table.handle` and `Table._apply` would have to await, which gives up "nothing here awaits, so a table does one thing at a time" (ADR 0002) and needs a lock per table.
3. **Neon's serverless (HTTP or WebSocket) driver.** Aimed at runtimes that cannot hold a connection. Render's free service is one long-running process, so a normal driver fits.
4. **An ORM.** Seven statements and two tables; nothing to map.

## Decision
Option 1, in `src/crapless/server/store_postgres.py`.
- **Pooled URL for the app** (`DATABASE_URL`, the `-pooler` host, PgBouncer in transaction mode), so prepared statements are switched off (`prepare_threshold=None`). The same file runs against the direct URL too.
- **Neon closes idle connections** (scale to zero after five minutes on Free). A call that finds the connection gone opens another and tries once more. Before an append is tried again, the store looks for the last entry's random id; if it is there the first try landed, and nothing is written twice. Other failures are `StoreError`, which the table already turns into `not_saved`.
- **The schema is made by the store** with `CREATE TABLE IF NOT EXISTS` on first start. Two tables beside the log, as in SQLite: rooms, seats. The room's row is locked for the length of an append, and `(room, seq)` is the key, so a second writer gets `Conflict`.
- **Chosen by environment:** `DATABASE_URL` selects Postgres, else `CRAPLESS_DB` selects a SQLite file, else memory. Nothing in this change sets either on Render.
- **Tests:** the store contract tests and a restart test run on Postgres when `CRAPLESS_TEST_DATABASE_URL` (a direct URL) is set, each in its own schema, dropped after. CI does not set it, so CI does not touch Neon; those tests are skipped there and were run by hand.

## Measured (once, from a laptop, the Neon project's region is us-east-2)
A write of two entries took about 120 ms on Neon, pooled or direct, against well under a millisecond for local SQLite. Reading an 81-event room took about 60 ms. A restart of a real server process on Neon, through the pooled URL, brought a table and its seat back. These are single runs, not a benchmark; the first call after Neon's compute has been suspended was not measured and will be slower.

## Why
A synchronous call keeps the one rule that makes the server simple. Whether it is acceptable is now a number, not a guess: while a write is in flight every table on the server waits, so at about 120 ms the server takes on the order of eight actions a second in total. That is enough for a few friends, and not for a crowd. If it is not enough on Render, the next step is option 2, not a rewrite of the store.

## Consequences
- **Blocking.** Every action on every table waits for its write. Render's region against Neon's (us-east-2) is not chosen or measured; it could be better or worse than from a laptop. Measure from Render before turning the store on.
- **A cold start.** The first action after Neon suspends waits for the compute to wake, on top of Render's own wake-up.
- **Free limits.** Read from Neon's plans page (2026-12-19): 1 GB, 100 CU-hours a month, 5 GB egress. Logs only grow and nothing deletes old rooms; a room's replay time against its length is unmeasured.
- **A dependency.** `psycopg[binary]` is now a dependency of the server, so Render's build installs it. The lockfile has a Linux x86-64 wheel for Python 3.14, and it installed on macOS here; a build on Render has not been tried.
- **Personal data at rest.** The seat table holds display names on Neon's disk. The privacy note ADR 0003 asks for before sharing widely should say so.
- **Not tried:** Render talking to Neon, `production`, a real phone, the load tool.
