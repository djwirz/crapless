# 11. A table is a log of accepted actions and the events they cause

Date: 2026-12-20
Status: Accepted. Amends ADR 0007: its option 3 ("an event log that state is rebuilt from") was rejected because v1 had no use for a history. That reason no longer holds. ADR 0007's decision, that `apply` is a pure function over immutable state, stands.

## Context
Dan has chosen, as deliberate portfolio work (not something the game needs), two changes of direction: rooms that survive a restart, kept as an append-only log, and one rules core written in Rust (WebAssembly in the browser, a Python binding on the server, native apps later) with one backend only. The Python engine becomes the oracle for the port and is then deleted. Crapless is ported first, Chicago euchre second, and the two games share one event envelope.

Today the engine keeps current state only (ADR 0007), tables live in memory (ADR 0009), and the server remembers recent request ids per seat in memory (ADR 0008). This ADR decides what an event is here, how a log is stored and replayed, and what the Rust port must reproduce. It does not choose a host or database, write any code, or decide euchre's events. The reasoning, the golden-trace plan and the open points are in [durable-rooms-and-rust-core.md](../durable-rooms-and-rust-core.md).

## Options considered
1. **Store accepted actions, derive events from them, replay by re-applying the actions through `apply`.** One state function. The stored events are a readable record that replay checks.
2. **Store events and rebuild state by folding them with a second function (`evolve`).** Replay needs no rules, but there are two state functions to keep equal, and the Rust core would need both.
3. **Store state snapshots only:** what the engine does in memory now. No history, nothing to replay or prove against.
4. **Leave it, as ADR 0007 did:** no durable rooms, no shared envelope.

## Decision
Option 1.

**What is stored.** A room's log is a gapless sequence of events, numbered from 1 within the room. Each accepted action contributes the events derived from it, appended together or not at all. An action the engine rejects, and an accepted action that changes nothing (a repeated `SetBet` or `Refill`), append nothing. The first entry is `table_opened`, carrying the table settings, a `rules_version` and the schema versions in use.

**Where events come from.** From `(state before, action, Result)`, by one pure function `derive_events`, added beside `apply` when this is built. `apply` and `Result` do not change in this ADR. In the Rust core `apply` returns the events itself. Randomness stays outside: a `Roll` already carries both dice, so the log holds the dice and replay needs no random source.

**Events, version 1.** `crapless.table_opened`, `seat_joined`, `seat_left`, `bankroll_refilled`, `pedantic_set`, `bet_set`, `working_set`, `dice_rolled`, `bet_settled` (one per `Settlement`, with the same fields), `point_changed` and `shooter_changed`. A seven-out or a point made is read from `point_changed` and `shooter_changed` with the cause, and is not stored. Money is whole numbers (ADR 0006) and ratios are `[numerator, denominator]` pairs, so nothing in an event is a float.

**Order and form.** The engine's settlements come out in the insertion order of a dictionary, which nothing specifies, and a second implementation could not be expected to match it. Events fix an order instead: `bet_settled` is ordered by seat order, then by spot (pass, pass odds, come, come odds, place, with the number ascending and none first). Parts of state without an order, the bets and the working set, are written sorted.

**Names and versions.** An event type is `crapless.<name>` with an integer `v`. Changing the fields of a type makes a new `v`. A reader can read every `v` that was ever written, by upcasting. A stored log is never rewritten. Unknown fields are refused, as in the protocol (ADR 0008).

**The envelope.** Two layers. The core's output is deterministic: `type`, `v`, `data`. The room runtime wraps each event with `envelope` (the wrapper's version), `id`, `room`, `seq`, `recorded_at` and `cause`, where `cause` is the action: `id` (shared by the events of one action), `origin` (`seat` or `server`, for dice passed after an absence), `seat`, `type`, `body` and `request_id`. `room` is the table's log id, never its invite code. The envelope holds no seat token, display name or other secret. The draft that both games adopt is kept with the build plan and is not the Crapless-only part of this ADR; euchre's events and who may see them are euchre's to decide.

**Storing and replaying.** A store offers two operations: `append(room, expected_seq, entries)`, atomic for one action and refused if the room has moved on, with `(room, seq)` unique, and `read(room, after_seq)`. The server applies the action, appends, and only then replaces its in-memory state and broadcasts. If the append fails the result is dropped, which costs nothing because `apply` is pure. A restart loads a room by re-applying its logged actions from `table_opened`, and compares the events it derives with those stored. A difference freezes the room as read-only and logs it; the server does not guess. Display names, colours and hashed seat tokens are not events: they live in a separate, changeable seat record. Whether the store is Postgres, and on which host, is a later ADR.

**Request ids.** The client's request id is kept in `cause.request_id`, so the protection against repeated messages (ADR 0008) can survive a restart.

**Rules versions.** A change to the rules that alters what a past action sequence does raises `rules_version`. A room written under an older version opens read-only. That is the default for friends' tables and a policy Dan may change.

**The Rust port.** Crapless is ported first, which Dan decided on 2026-12-20, because its rules are settled, the game is finished, its state is the smaller one and nothing will change under the port. The Python engine is the oracle. It is deleted once the Rust core passes the same tests and golden traces, so that there is one backend. Crapless has no hidden information, so a per-seat `view` in the core is proved only with euchre (the page does hide other players' amounts, but that is a display filter, not a secret).

## Why
Option 1 keeps one function that decides state, which is also what the Rust core and its bindings need. The events still make a history anyone can read, and replay checks them against the rules for free. Keeping the cause on every event answers "what was asked, by whom, and what happened" from one row. Fixing order and form now costs a paragraph and saves finding the dictionary-order problem during the port.

## Consequences
- Saved history was a v1 non-goal (spec §2). Spec §2 now says so. Spec §5 and §6 still describe tables in memory and one instance, because that stays true until storage is built. ADR 0009 is untouched and will be superseded by the ADR that picks the store.
- The engine, server and protocol do not change in this PR. `derive_events`, the golden-trace exporter, the store and the Rust core are separate, later pull requests.
- Every durable action costs a write. How much, and how long a replay takes, are unmeasured; the doc says where they will be measured. Nothing is optimised ahead of that.
- A rules fix that changes old outcomes freezes old rooms. That is simple and honest, and it is a limit.
- The repository's "fun first, no tool to show a skill" rule does not govern this work (CLAUDE.md says so); the invariants and play-money limits still do.
- Not confirmed: the free-tier limits of any Postgres host, whether a deploy briefly runs two instances, and the details of PyO3, WebAssembly and the Rust property-test tooling, which are named from memory.
