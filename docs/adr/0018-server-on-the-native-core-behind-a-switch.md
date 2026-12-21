# 18. The server can run on the native core, behind a switch; the wheel is pinned in `uv.lock`

Date: 2026-12-21
Status: Accepted. Slice 6 of rules-core (its spec §11 and §12, ADR 0003 there). Supersedes the install and pin parts of ADR 0017. Does not change the default: the live site stays on the Python engine until Dan decides otherwise.

## Context
Crapless tests against the native core from a release wheel (ADR 0017) but the server calls only the Python engine. Slice 6 is the server calling the core, with the Python engine kept, so that the core can be tried on the live site and taken away by changing a variable. The wheel also has to reach Render's build, which runs `uv sync --locked --no-dev` with no Rust (rules-core ADR 0003 chose a prebuilt wheel pinned in `uv.lock`; its Render step was unproven).

## Options considered
1. **Pin the wheels in `uv.lock`:** an optional extra `core`, one `[tool.uv.sources]` URL per platform with a marker, and `[tool.uv] environments` limited to those platforms. uv records each URL and SHA-256 and checks the hash on install. Tried in a scratch project with uv 0.13.9: the three hashes it wrote equal the ones ADR 0017 kept by hand.
2. **Keep `tests/core.lock` and run `scripts/install_core.py` on Render after `uv sync`.** Two pins, a second network step, and a package installed behind uv's back that `uv sync` would remove again.
3. **Docker, or building from source on Render** (rules-core ADR 0003's fallbacks). A different deploy, or Rust on the free native runtime, which I could not confirm.

For the switch: (a) `python | core`; (b) `python | core | shadow`, where shadow lets Python decide and the core only answer and be compared.

## Decision
Option 1, and (b).
- `pyproject.toml` has the extra `core`, the three wheel URLs (Linux x86-64, macOS Apple silicon, macOS Intel) and `environments`. `render.yaml` builds with `uv sync --locked --no-dev --extra core`. CI installs it the same way. `tests/core.lock` and `scripts/install_core.py` are removed.
- **To bump the core:** change the tag in the three URLs, run `uv lock`, check the three new hashes in the diff against the release's `SHA256SUMS`, and let the `core` job pass.
- `CRAPLESS_ENGINE` is `python` (the default, also when unset), `core` or `shadow`. `src/crapless/server/rules.py` holds one `Rules` object (apply, new_table, spot_options, smallest_bet, replay) that the server's `Tables` and `Table` call; there is no patching of the engine in production. The adapter that wraps the core's JSON in the engine's types moved to `src/crapless/core_boundary.py`, and `tests/core_adapter.py` keeps only the test-side patching.
- **It fails loudly.** An unknown value, a core that cannot be imported, one missing a function, or one that crashes or answers a start-up check (a new table and one join) differently from Python raises `EngineSwitchError` while the app is built, so the process exits and a Render deploy fails its health check, leaving the previous deploy serving. There is no fallback to Python.
- **Shadow** answers every question with Python and also asks the core. A difference is logged as `core_differs` (table ref, which call, the action's type, and how: a state or settlement value, a refusal code or reason, or one side crashing) and counted; a core that crashes where Python did not is `core_error` (the exception's type only) and `core_errors`. No log line carries a name, a token, a code or a core message. Both counts are on `/stats` and in the five-minute summary, with the mode. `store_errors` was already there.
- The core runs only `apply`, `new_table`, `spot_options`, `smallest_bet` and the replay loop. Events are still derived by the Python `derive_events`.
- On Render the variable is declared `sync: false`, so a Blueprint sync does not overwrite what is set in the dashboard.

## Why
One pin, with hashes checked by uv, and no second install path. The wheel is the only compiled part and the build keeps its shape. Shadow is the cheapest honest way to answer "does the core ever decide differently" on real play without letting it decide anything, which is what the spec's "no rejected-differently report" asks. A switch that quietly chose Python when the core broke would make a trial look healthy when it was not.

## Consequences
- **Rollback** is setting `CRAPLESS_ENGINE` to `python` or removing it; Render restarts the service (tables return only if `DATABASE_URL` is set). The deploy itself no longer rolls back: the build now needs the release asset on GitHub. If the asset or GitHub is unreachable every deploy fails until it is back, or the extra is dropped from the build command. The previous deploy keeps serving meanwhile.
- The lock now covers three platforms only, not Windows or Linux on ARM. Nothing in the repo uses them; a contributor on one would need to change `environments`.
- **Cost, measured on this laptop only:** a four-seat broadcast, which asks for every spot's options and each seat's smallest bet, took about a third of a millisecond on the Python engine and a few milliseconds through the core (each call writes and reads the whole table state as JSON), and a little more in shadow. A table's actions are seconds apart, so it should not be felt, but it runs on the event loop of a free instance whose speed I have not measured. If it matters, encode the state once per broadcast; nothing is optimised ahead of measuring on Render.
- Not tried: a real Render build, a real phone, a live table on the core.
- Slice 7 (deleting the Python engine, and with it shadow and this switch) is its own PR and Dan's separate decision, after the core has run live for a while.
