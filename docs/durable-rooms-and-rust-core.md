# Durable rooms and a Rust core: plan and open points

> Written before the Rust core existed. The Python engine, the exporter and `tests/golden/` it describes are gone (ADR 0020).

Companion to [ADR 0011](adr/0011-events-for-crapless.md), which holds the decisions. This is design only: nothing here is built. Dan chose this direction on 2026-12-20 as deliberate, over-engineered portfolio work. The game does not need it, and the case study will say so. Numbers are kept in words; none has been measured.

## Golden traces (design)
A golden trace is a recording of the Python engine that a Rust core must reproduce exactly.

- **Scenarios in.** Files under `tests/golden/scenarios/`: the settings and a list of actions, with the dice already inside each roll. Nothing random is needed to replay one.
- **Traces out.** An exporter, `scripts/golden_export.py`, writes `tests/golden/traces/<scenario>.json`. For each step: the action, `accepted` or the rejection code, the core events (`type`, `v`, `data`, in ADR 0011's order), and the state after, in canonical form.
- **Deterministic.** No clocks, generated ids or random numbers. Canonical JSON: sorted keys, integers only, ratios as `[n, d]`, bets and the working set sorted. Envelope fields the runtime adds (`id`, `seq`, `recorded_at`) are not in traces.
- **Cannot drift.** A test regenerates every trace and fails on any difference. Changing one is an explicit command and shows up in review.
- **Scenario sources.** Hand-written ones: each bet kind on and off the come-out, each total, and each `Rejection` code at least once (from `tests/test_rules.py` and `tests/test_bets.py`). And seeded random walks that use the stateful machine's own strategies in `tests/test_properties.py`, saved as action sequences so Rust never needs Python's random numbers.
- **Size.** Unmeasured. The committed set stays small enough to review; a larger one can be generated in CI.
- **Afterwards.** Scenarios and traces stay for good. Only the exporter goes with the Python engine, so the final traces are regenerated and committed before the deletion.

## The tests as the conformance suite
- **Main route.** `tests/test_properties.py` (Hypothesis random action sequences keeping chips-add-up, settled-once, one-shooter, repeat-is-a-no-op and offered-equals-accepted) and `tests/test_house_edge.py` (each bet's exact edge, solved with fractions by driving `apply` over all 36 dice) already talk to the engine only through `apply` and its data types. Once the Python binding of the Rust core exists, an engine-under-test switch runs the same two files against it. The suite is then the contract, and both engines run in CI until the Rust one passes everything.
- **Second route.** Native Rust and WebAssembly builds run the golden traces, and the same invariants are written again with a Rust property-test crate (to be checked, named from memory).
- **Not checked.** The data types are Python dataclasses, so the binding needs an adapter or a JSON boundary, and the house-edge test calls `apply` very many times. Whether the boundary makes it too slow is unknown.
- **Afterwards.** The Python tests stay as the server's tests of the binding. Only the Python engine module goes.

## Order for Crapless
1. ADR 0011 (this PR), then the envelope is adopted by euchre's ADR.
2. **Done:** `derive_events` and the canonical form in Python, with the property test that replaying a log reproduces the state and the events. The contract is in [events.md](events.md).
3. **Done:** the golden-trace exporter, scenarios and traces. See [golden-traces.md](golden-traces.md).
3b. **Done:** the core boundary, an adapter and the engine-under-test switch, with a reference core that passes the whole suite. See [core-boundary.md](core-boundary.md).
4a. **Done:** the store interface, a SQLite store, the write path and replay on restart, off unless `CRAPLESS_DB` is set. See [ADR 0012](adr/0012-event-store.md) and the runbook.
4b. **Done:** a Neon Postgres store behind the same interface, (ADR 0013), tried on a Neon dev branch. Writes took about 120 ms from a laptop, which at first blocked every table meanwhile (fixed in 4b').
4b'. **Done:** store calls on a thread pool and a lock for each table, so a slow write stalls only its own table (ADR 0015).
4c. **Done in the repo (ADR 0014):** `DATABASE_URL` declared in `render.yaml`, the page's line changed to "Tables can start over.", the look files and GIFs re-recorded, ADR 0009 superseded. **Still Dan's:** set the pooled Neon URL on Render, and measure a write from Render; if too slow there, a smaller write per action.
5. The Rust core, then the Python binding, run against the suite above. The binding replaces the engine in the server, the Python engine is deleted.
6. WebAssembly in the page (legal moves, bot seats, a replay viewer).

Each step is a fair place to stop.

## Open points
- **`view` is barely tested here.** Crapless has no hidden information. The page hides others' amounts (spec §6), which is a display filter, so the per-seat `view` in the core is proved only with euchre.
- **The binding surface.** The research note proposes `new_game`, `apply`, `legal` and `view`. Here `legal` is close to `spot_options` in the engine, but `view` and the table's "can I roll, pass or refill" answers are in the server today (`server/tables.py`), so moving them into the core is a real change.
- **Rules versions.** Decided (ADR 0012): a room written under an older version, or one that does not replay to its own events, is frozen, and its link opens a new room.
- **Number bounds.** The core would use fixed-width integers; the Python engine has none. Odd settings (huge limits) need a stated bound.
- **Hosting.** Read on 2026-12-20 and written in ADR 0012: Render's free Postgres expires and is deleted, Supabase pauses after a week, Neon Free is the candidate. Whether a card is needed for Neon, and whether a Render deploy runs two instances for a while (so the unique `(room, seq)` matters), are not confirmed.
- **Seat record.** Decided in ADR 0012: name, colour and hashed token, in the store beside the log, not in it.
- **Privacy in the log.** The log holds seat ids and dice only. If it ever needs display names, that is a new decision.

## Performance: where measurements go
Dan wants the real limits and failures found and written up, not avoided. Nothing is optimised ahead of a measurement.

0. **Baseline first**: the in-memory server as it is, before any storage, so there is something to compare.
1. Time to append one action to the store.
2. Time to replay a room on restart, against its length.
3. Cost of one `apply` in Python, through the binding, and in WebAssembly.
4. Rooms and actions per second on the free host, and where it stops.
5. Failure injection: stop the process during activity and compare replayed rooms with what players saw; two writers on one room.

The load tool is `~/projects/bid-storm` (Go). It is built for Holdfast today (HTTP bids, idempotency keys). Driving Crapless would mean WebSocket clients and a new target there. Whether its recording format fits is not checked, and this repo does not change that one. Results, limits and failures included, go in the case study.
