# 16. The core boundary has two more codes: `malformed` and `bad_settings`

Date: 2026-12-21
Status: Accepted. Amends `docs/core-boundary.md` (ADR 0011). The same decision is rules-core ADR 0005.

## Context
The Python engine trusts its callers: a state that does not parse, an action with a missing field or settings that break a limit raise (`AssertionError`, `KeyError`, `ValueError`). A Rust core behind a JSON boundary cannot raise across it, and a panic must never reach a caller (rules-core invariant 3). Rust integers are also bounded where Python's are not. So the boundary needs an answer for input that is not a rule's business, and the two cores need to give the same one.

## Options considered
1. **Add the two codes to `Rejection`.** One enum of seventeen codes. But `Rejection` is what the rules refuse; the engine would have to raise codes for input it never reads, and `tests/test_golden.py` requires every code to appear in the traces.
2. **Leave it to each core.** Two cores, two behaviours, nothing to hold them to.
3. **The two codes exist at the boundary only, with a shared list of cases.**

## Decision
Option 3.
- `{"ok": false, "code": "malformed", "reason": <text>}` for input that is not valid JSON, is not an object of the right shape, has an unknown or missing field or a duplicate key, has a wrong type where one is fixed (a flag that is not true or false, a limit that is not a whole number), holds an integer outside ±(2^53 − 1), a `NaN` or `Infinity`, settings chips above 10^9, a place pay with denominator 0, or a state that does not hang together (a bet, working entry or shooter for a player with no seat, two seats for one player, a point that is not a number on the dice, a bet that cannot exist). A state whose embedded settings are bad is `malformed`, not `bad_settings`.
- `{"ok": false, "code": "bad_settings", ...}` from `new_game_json` only, for settings that parse and are within bounds but break a limit `Settings` checks. Bounds are checked first.
- The amount of a bet and the dice are not checked on the way in: a float, string, bool or null is `bad_amount` or `bad_dice`, as before.
- Only the code is compared between cores. The reason is a sentence for a person; the reference core's and the Rust core's differ.
- `Rejection` stays at fifteen. The engine does not change. The reference core (test code) reads strictly and the adapter turns `bad_settings` into the `ValueError` that `Settings` raises and `malformed` into a `ValueError` too.
- `tests/golden/malformed.json` is the shared list (a base text plus text edits, and the code each must give). It is written by hand, on purpose, and copied into rules-core by its sync script.

## Why
The traces cannot hold a core to behaviour the Python engine does not have, and a list of inputs can. Keeping the codes out of `Rejection` leaves the engine, the traces and the golden coverage test alone.

## Consequences
- Not in the contract: `-0` (Python reads the integer 0, the Rust JSON reader reads a float) and integers beyond 2^64 (read as floats in Rust). A producer of canonical JSON writes neither.
- `spot_options_json` and `smallest_bet_json` read strictly too; their own malformed cases come with the Rust port of them.
- When the Python engine is deleted, the reference core and this list go with it; rules-core keeps its copy.
