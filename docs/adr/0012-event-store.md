# 12. A room's log is kept in a store behind a small interface, SQLite first, off by default

Date: 2026-12-20
Status: Accepted. Amends ADR 0009: tables are still memory-only **as deployed**, because the store is off unless `CRAPLESS_DB` names a file. ADR 0009 will be superseded by the ADR that turns a hosted store on. Builds on ADR 0011.

## Context
ADR 0011 decided what a room's log holds and how it is replayed, and left the store, the host and the details of a restart open. Dan chose, as deliberate portfolio work (CLAUDE.md, ADR 0011), to build the store now and to decide three things: what happens to rooms written under older rules, what a room's id looks like, and where the store lives. The free tier limits below were read on 2026-12-20; none has been tried by us.

## Options considered
**Host.**
1. **Render's free Postgres.** Its docs say a free database expires 30 days after it is made, is deleted 14 days later, has one gigabyte and no backups. A table's history would be wiped on a calendar, so no.
2. **Render's free web service with a disk.** Free web services cannot have a persistent disk, and local files are lost on a restart or a sleep. No.
3. **Supabase Free Postgres.** 500 MB, and free projects are paused after a week of inactivity (its pricing page). A friends' game that is played every few weeks would find the database asleep. No.
4. **Neon Free Postgres.** $0, 1 GB per project, scale to zero after five minutes of inactivity, and the plans page (updated 2026-12-19) describes no deletion of an inactive project. It does not say whether a card is needed, and we have not made a project. Chosen for the hosted store, in a later change.
5. **SQLite in a file.** Standard library, no account. Durable wherever the disk is, which is not Render's free tier. Chosen to build and prove the store now.

**Rooms written under older rules.** Freeze them (chosen); replay them under the old engine (every past version would have to be kept, and the Rust core would have to carry them too); or migrate the log (possible only when a rule change is a rewrite of events).

**Room id.** A random 128-bit string (chosen); UUIDv7 (leaks when the room was made, needs a generator); or the existing 8-character reference (too short to be a key).

## Decision
**A store interface** (`src/crapless/server/store.py`): `create_room`, `find_room`, `append(room, expected_seq, entries)`, `read(room, after_seq)`, `freeze`, and `put_seat`, `drop_seat`, `seats`. `append` writes all of an action's entries or none, refuses with `Conflict` unless the room is at `expected_seq`, and `(room, seq)` is unique. At most one open room has a given code hash. A shared set of tests (`tests/test_durable.py`) is the contract a second store, the Neon one, must pass. There are two stores: `MemoryStore` for tests and `SqliteStore`.

**Off unless asked.** With `CRAPLESS_DB` unset, which is how Render runs it, nothing is stored, and what players see is unchanged, including the page's "Tables start over when the server sleeps". Turning a hosted store on is a later change with its own ADR, the page wording, How to play, the look files and the GIFs.

**The write path.** `Table._apply` is the only place a table changes. It decides with `apply`, derives the events, appends them with `expected_seq`, and only then replaces the in-memory state. If the append fails nothing has changed, and the request is refused with the server code `not_saved`. The request id is forgotten so that sending it again is not ignored. Dice are drawn before the append, so a failed roll's dice are thrown away and drawn again on a retry; this is only for a store failure. A join writes the seat record before its event and a leave drops it after, so a seat in the state always has a record.

**What is stored.** The envelope of ADR 0011: `seq`, `id`, `recorded_at` (set by the store), `type`, `v`, `cause` (`id`, `origin`, `seat`, `type`, `body`, `request_id`) and `data`. `cause.body` is the action in the canonical form of `docs/events.md`. The first entry's cause is `open_table` with no seat. Actions the server takes itself (dice passed after an absence, a seat given up after ten minutes) have `origin: "server"`. The invite code is stored only as a SHA-256 hash and a seat token only as a hash; both are random and long, so a plain hash is enough. Display names and colours are in the seat record, outside the log.

**Restoring.** A table is rebuilt the first time its link is opened after a restart: its actions are re-applied from the log with `replay`, and the events that come out must equal the stored ones, in order and without a gap. Players come back as absent, so the usual 30 seconds for the shooter and ten minutes for a seat apply from the moment of the restore. The last 200 request ids of each seat are read back from the log, so a message that was accepted before the restart and is sent again changes nothing. The table's last roll panel is empty until the next roll.

**Old rules, frozen.** A room whose first event has a `rules_version` other than the current one, or that does not replay to its own events, is frozen: its log stays, nothing is written to it again, and its code is free. The link opens a new room under the same code with a notice, "That table was played under older rules, so this is a new one." A store that cannot be reached is not a reason to freeze; the player is told the server is busy.

**Room id.** `secrets.token_urlsafe(16)`, 22 characters. It is the "Table ref" players read out and the key in the store and the logs. It is not the invite code. Order comes from `seq` and the room's creation time, not from the id.

## Why
SQLite proves the contract, the replay and the restart behaviour with no account and no money, and a real restart can be tested in CI. Neon is the host to try because it is free, is Postgres (the shape ADR 0011 assumed), and its idle behaviour, scale to zero, is at least not a deletion. Freezing old rooms needs no old engines, which matters because the Python engine is to be deleted after the Rust port. Writing before replacing keeps invariant 1: the server decides, and what the players see is always what was kept.

## Consequences
- **Synchronous calls.** The store is called from the code that handles a request, which does not await. For SQLite on a local disk that is a short write. A network Postgres would block the event loop for a round trip, and Neon's first call after five idle minutes would wait for a compute to wake. The Neon change must decide between a blocking driver in a thread and an async interface, and must measure it. Not measured here.
- **Growth.** A log only grows. There are no snapshots and no deletion of old rooms yet; replay time against the length of a room is unmeasured. Neon's free gigabyte is the limit to watch.
- **A second writer.** A deploy that briefly ran two servers on one room would make the second writer's appends fail with `not_saved` rather than fork the log. Whether Render does that on a deploy is unconfirmed (its docs say only that a free service cannot scale beyond one instance).
- **A frozen room is a limit.** A rule fix that changes old outcomes ends every open table.
- **Personal data at rest.** The seat record holds display names. With a hosted store that is a name on a third party's disk; the privacy note ADR 0003 asks for before sharing widely should say so.
- **Not tried:** a real restart on Render, a real phone, any Postgres.
