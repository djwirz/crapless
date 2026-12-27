# 18. The server chooses its engine at start: Python, shadow, or the native core

Date: 2026-12-21
Status: Accepted. The crapless side of rules-core slice 6 (rules-core ADR 0007). Builds on ADR 0011, 0012, 0015 and 0017; it does not change them. The Render step is not yet proved (see Consequences). The default is changed by ADR 0019, which also records that the Render step worked.

## Context
The native core passes the whole suite and the differential run (ADR 0017), but the server still calls the Python engine. Slice 6 is for the live site to run on the core, with the Python engine kept until slice 7 and a way back at every step. Nothing in the server compares the two engines, so "no rejected-differently report" needs something that produces the report.

## Options considered
1. **A switch only** (`python` or `core`). Simple, but a trial on the core is a trial on players, with nothing to say whether the core would have answered differently.
2. **A switch with a third, `shadow` mode:** the Python engine answers, the core is run on the same input and its text is compared.
3. **Run both always and fail on a difference.** A player would see an error for a bug nobody can act on at that moment.

## Decision
Option 2. `CRAPLESS_ENGINE`, read once at start, is `python` (default), `shadow` or `core`.
- `python`: nothing changes, and the core is not imported.
- `shadow`: every call (`apply`, `new_table`, `spot_options`, `smallest_bet`) is answered by the Python engine, then the core is asked the same and its **text** compared with what the reference core (`tests/core_reference.py`) would write for the Python answer: state, events, refusal code and reason, options. A difference adds to `core_diffs` and logs `core_diff` with the table ref, the call and which part differed. A core that raises adds to `core_errors`. Neither changes what the player sees. The log never holds a state, an action's contents, a name, a token or a code, nor the words of an error.
- `core`: the adapter the tests use (`engine_core.make`, moved out of `tests/`) answers. Settlements are read from the core's events and the state from its state; the events written to the log are derived again in Python from those, as the tests have always done.
- **The server will not start** without the engine it was told to use. A value that is not one of the three, a core that does not import, or a core that does not answer a join at a new table, raises `EngineUnavailable` naming the platform, before anything is served. On Render that fails the deploy and leaves the old instance running.
- **Restart replay** now goes through the chosen engine (`Tables._replay`; before, `engine.replay` held its own Python `apply`, so even the whole suite under `CRAPLESS_CORE` replayed in Python) and runs in a thread (ADR 0015's open consequence). The ADR 0012 check is unchanged: a room whose replay does not give its logged events is frozen.
- **The wheel is pinned in `uv.lock`** by URL and SHA-256 through `[tool.uv.sources]` with a marker for each platform, and `tool.uv.environments` limits the lock to those three platforms (Render's Linux x86-64 and Dan's two Macs). uv records each wheel's hash and refuses a wheel that differs (checked 2026-12-21 by changing one). `tests/core.lock` stays for the CI hash check, and a test fails if the two name different wheels.
- `/stats.json` holds the totals `/stats` shows. The Smoke check fails if `store_errors`, `core_diffs` or `core_errors` is above 0.

## Why
It is the smallest thing that gives a trial with no risk to players (`shadow`), a way back at every step (an environment variable), and a record of differences that can be searched. Doing it by an environment variable and not a code change means no deploy is needed to go back, only a restart.

## Consequences
- **Measured on Dan's Intel Mac (1.4 GHz laptop), not on Render:** one call through the core costs about 350 microseconds, against about 23 for the Python engine. A restart replay of a room of about 2,000 actions took about 46 ms in Python and about 0.7 s through the core, in a thread. Building one broadcast to six seats (about 20 `spot_options` each) took about 1.8 ms in Python and about 15 ms through the core, and that part runs on the event loop. Render's free instance has a fraction of a CPU, so the real figures will be worse. If this shows as a delay in the shadow trial, the answer is to ask for fewer `spot_options` per view, not to drop the core.
- **In `core` mode the core's events are not what is logged.** The server derives events from the state and settlements. Only `shadow` compares the core's own events with Python's. So `shadow` is the stronger check for the trial, and the property file and the differential run remain what covers the events of the core.
- **A core that lies about state without changing any event** would not freeze a restored room. The ADR 0012 check compares events, not the final state. The shadow trial and the differential run are what catch that.
- **Not yet proved: Render.** The wheel installs from the lock into Debian 12 on Linux x86-64 under uv 0.13.9 (checked in a container). Render's CPU architecture, whether its build can reach github.com, and its free build minutes are not stated in its docs and were not tested. The first build after this merges is that test; it changes nothing at runtime (the default is `python`), and a failed build leaves the old deploy serving. If it fails, the fallbacks are ADR 0003's: Docker, then building from source.
- **The lock now covers three platforms only.** `uv lock` dropped two Windows-only packages. Anyone developing on another platform cannot sync until the wheel is built for it.
- **Counts are since the instance started.** They reset at every restart or sleep, so the Smoke check, which runs just after a deploy, shows the new instance is not failing at once and nothing more. The record over days is Render's logs (seven days on the free workspace) and the five-minute `summary` line.
- After slice 7 this ADR is superseded: there is no Python engine to switch to or compare with.
