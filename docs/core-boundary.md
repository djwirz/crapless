# The core boundary and running the tests against another core

What a rules core must offer so the tests written for the Python engine can drive it unchanged (ADR 0011). The Rust core's Python binding would be the first real one. Today the only core is a **reference core**, the Python engine behind the same boundary, which shows the contract is complete and what crossing it costs.

## The boundary
Pure functions. Text in, text out (JSON), so a native binding crosses once per call. A **state** is the canonical JSON of [events.md](events.md), settings included; an **action** is as in events.md.

| Function | Gives |
|---|---|
| `new_game_json(settings)` | a state |
| `apply_json(state, action)` | `{"ok": true, "state", "events"}`, or `{"ok": false, "code", "reason"}` |
| `spot_options_json(state, player, bet)` | `{"ok": true, "options": {amount, step, low, high, removable}}`, or a refusal |
| `smallest_bet_json(state, player)` | an integer |

- `code` is a `Rejection` value. `reason` is the sentence shown to a player (ADR 0008). Golden traces compare `code` only; whether the core returns the sentence or the server maps codes to text is open, and the contract assumes the core does.
- An amount or die that is not an integer is **not a crash**: the core answers `bad_amount` or `bad_dice`. (The engine's own test sends `5.0`.)
- Input that is not a rule's business gets one of two more codes, which exist **only here** and not in `Rejection` ([ADR 0016](adr/0016-boundary-malformed-and-bad-settings.md)): `malformed` (not valid JSON, the wrong shape, an unknown, missing or repeated field, a number outside ±(2^53 − 1), chips above 10^9, a state that does not hang together) and, from `new_game_json` only, `bad_settings` (settings that break a limit `Settings` checks). `tests/core_reference.py` reads strictly to give them, and `tests/golden/malformed.json` is the list of cases both cores are held to. Only the code is compared.
- The engine's `Result.settlements` are not on the boundary. The adapter rebuilds them from the `bet_settled` events, which proves those events carry everything a settlement has.

## Running the suite against a core
```bash
CRAPLESS_CORE=core_reference uv run pytest --deselect tests/test_properties.py   # about as quick as CI
CRAPLESS_CORE=core_reference uv run pytest                                       # everything
```
`CRAPLESS_CORE` names an importable module with the four functions. `tests/conftest.py` installs it through `tests/core_adapter.py`, which replaces `crapless.engine.apply`, `new_table`, `spot_options` and `smallest_bet`. The tests and the server call those names, so they run unchanged: the exact house-edge file, the Hypothesis machine, the server tests and the golden traces. A native core would be a module with the same four functions, for example `CRAPLESS_CORE=crapless_core`.

`tests/test_core_adapter.py` runs in the normal suite: every step of every golden scenario, through the reference core and straight, must agree on state, settlements and refusals, and on `spot_options` and `smallest_bet` for every seat and spot.

## What it cost (this laptop, noisy, in words)
Through the reference core the non-property suite took about four times as long as straight. The property file took roughly nine times as long, several minutes against well under one: it asks the engine about a million questions, and each one now writes and reads a whole state as JSON. That is Python on both sides; a native core will differ, and so will its cost per call. CI runs the switched suite without the property file. The property file through a core is run by hand.

## Open points
- Reason texts, as above.
- `view` (what a seat is shown) and the can-I-roll answers live in the server, not on this boundary.
- The adapter replaces package attributes from `conftest.py`. That is simple and test-only; revisit when a real binding exists.

## Running against the native core
The wheel is pinned by URL and hash in `uv.lock` (ADR 0018), so installing it is one flag. On a laptop or in CI:

```bash
uv sync --extra core                                   # uv checks the hash
CRAPLESS_CORE=crapless_core uv run pytest              # the whole suite through the core, properties included
CRAPLESS_ENGINE=core uv run pytest tests/test_server.py tests/test_durable.py   # the server on the core
uv run python scripts/differential.py                  # reference core against native core, text for text
uv run python scripts/differential.py --seeds 200 --steps 300   # longer, by hand
```

`CRAPLESS_CORE` patches the engine for the tests; `CRAPLESS_ENGINE` is what the server reads (`python`, `core` or `shadow`, ADR 0018). The differential run requires identical text for every `apply_json`, `spot_options_json` and `smallest_bet_json` answer, including the refusal sentences of the rules. For `malformed` and `bad_settings` only the code must match (ADR 0016).
