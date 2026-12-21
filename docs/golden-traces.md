# Golden traces

Fixed lists of actions and what the Python engine did with each, checked in so that a later Rust core can be held to exactly the same behaviour (ADR 0011). The engine is the oracle. Nothing here is a rule: if a trace and the spec disagree, the spec wins and the engine and traces get fixed.

## Files
- `tests/golden/scenarios/<name>.json`: the **inputs**. `version`, `name`, `description`, `settings` and `actions`, all in the canonical forms of [events.md](events.md) (`canonical.py`). The dice are inside each `roll` action, so running a scenario needs no random numbers. A random walk is saved as the list of actions it chose.
- `tests/golden/traces/<name>.json`: the **expected outputs**. A header (`version`, `scenario`, `settings`, `opened`, the `table_opened` event) and `steps`, one per line, one per action, in order:

| Field | Meaning |
|---|---|
| `action` | The action as in the scenario. |
| `result` | `accepted` or `rejected`. Refused actions are kept on purpose. |
| `code` | The `Rejection` value if rejected, else `null`. |
| `events` | The core-layer events (`type`, `v`, `data`) of an accepted action, in the order of events.md. Empty for a rejection or an accepted no-op. |
| `state` | The table after the step, as `state_to_json` writes it **without** `settings` (they are in the header). A rejected step repeats the state before. |

No ids, sequence numbers or times appear: those belong to the room runtime, not the core.

## What a Rust runner does
For each scenario: build the table from `settings`; for each action, apply it; compare `result`, `code`, `events` and `state` with the trace **exactly** (integers, strings, lists in the stated order). Any difference is a bug in the port or a decision to take.

## The malformed list
`tests/golden/malformed.json` is a second kind of file, and the one hand-written file here: input a core must refuse as `malformed` or `bad_settings` (ADR 0016), and a few it must leave to the rules. Each case is a base text (`settings`, `empty_table` or `one_seat`) plus text edits, each of which must match exactly once, so every core builds the same bytes from its own output. `tests/test_core_malformed.py` runs it through the reference core. The Rust core runs its copy.

## Regenerating
```bash
uv run python scripts/golden_export.py traces      # outputs, from the scenarios on disk
uv run python scripts/golden_export.py scenarios   # inputs: rarely, on purpose
```
`tests/test_golden.py` fails if a trace no longer matches what the engine does, naming the command. A changed trace is a changed behaviour: review the diff as one. Never edit these files by hand.

## What the set covers
Ten written scenarios (a shooter turn, a seven-out, Come bets, come odds off and on at the come-out, Place bets and the working switch, pedantic mode, seats and chores, one of each refusal, other table settings) and three seeded random walks of 100 steps, refusals included. A test fails if the set stops covering every `Rejection` code, every event type, every settlement outcome, or each bet kind winning. It does not prove the rules: the exact house-edge and property tests do that (see [durable-rooms-and-rust-core.md](durable-rooms-and-rust-core.md)).

## Afterwards
When the Python engine is deleted, the scenarios and traces stay, as the Rust core's regression set. Regenerate once from the final Python engine before it goes. The exporter goes with it.
