# 21. A `history` request for replaying a table, kept in memory

Date: 2026-12-27
Status: Accepted. The crapless side of slice 8 of [rules-core's replay spec](https://github.com/djwirz/rules-core/blob/main/docs/slice-8-replay.md).

## Context
The page is to replay a table's own hands by running the rules core as WebAssembly. The core has no replay call: the caller starts a new game and applies each action. So the page needs the settings, every accepted action in order, and the state to check its result against. The server has them only in the store, which is optional.

## Options considered
1. **Read the log from the store when asked.** Nothing extra in memory, but there is no replay without a store, and each request costs a database read.
2. **Keep the actions in memory beside the table.**
3. **A separate HTTP endpoint.** It would need a new way to prove who is asking. The socket already has a seat.

## Decision
Option 2, on the seat's socket (protocol version 4).

- A seated player sends `history` and is answered alone, with `rules_version`, `settings`, `actions` and `state`, in the shapes of rules-core's `docs/events.md`.
- The list holds each accepted action that produced events, the server's own included. It is added to only after any write has succeeded, and a restore fills it from the actions it replays.
- **Past 10,000 actions the list is dropped** and the request is refused (`no_replay`). It is never cut short: a log with no beginning cannot be replayed.
- No names, tokens, codes or request ids are in the answer.
- **Everyone's bet amounts are in it.** The live table still shows others' bets without amounts (spec §6); the replay, once built, shows them.

## Why
It works with or without a store, costs no database read, and adds no new way in.

## Consequences
- Each table holds up to 10,000 small objects more.
- A room at the cap, with four players betting and rolling, made an answer of a little under a megabyte, about a sixteenth of that when compressed with zlib, and building it took a few tens of milliseconds on an Intel laptop. Render's free CPU is smaller. Whether the live connection compresses it was not checked.
- Building it blocks the event loop for that long. The only limit is the per-connection one on all messages, so a seated player who asked over and over could slow every table. Accepted for a few friends; a limit of its own is the fix if that changes.
- A page that knows no amounts today could read them from this message before there is a viewer.
- The cap can move: nothing stored depends on it.
