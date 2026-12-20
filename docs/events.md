# Events

What an accepted action did, as the engine derives it (`src/crapless/engine/events.py`). The decisions are in [ADR 0011](adr/0011-events-for-crapless.md); this is the contract a second implementation (the Rust core) must match. The server stores them when `CRAPLESS_DB` is set (ADR 0012); the live site does not yet.

An event here is the **core layer**: `type`, `v` and `data`. The room runtime wraps it with `envelope`, `id`, `room`, `seq`, `recorded_at` and `cause` (the action), which are not derived by the engine and not in this file.

## Rules
- `type` is `crapless.<name>`. `v` is 1 for every type; a change to a type's fields is a new `v`.
- Plain JSON only: integers, strings, booleans, `null`, lists, objects. No floats. A ratio is `[numerator, denominator]`.
- `seat` is the engine's opaque player id. A `bet` is `{"kind": ..., "number": ...}`, `kind` being `pass`, `pass_odds`, `come`, `come_odds` or `place`, and `number` an integer or `null`.
- A rejected action has no events. An accepted action that changes nothing (a repeated bet total, refill, pedantic switch or working switch) has none either. Every change has at least one event.
- **Order of events for one action:** the action's own events, then `point_changed`, then `shooter_changed`, each only if it changed.
- **Order of `bet_settled` within a roll:** by the seat's position at the table, then by spot: `pass`, `pass_odds`, `come`, `come_odds`, `place`, a spot with no number before one with a number, numbers ascending. The engine's own order is the insertion order of a dictionary and is not part of the contract.
- A Place bet taken down also stops working. That is not a separate event.
- Canonical text of any of these is `json.dumps(value, sort_keys=True, separators=(",", ":"))`.

## Events
| Type | Caused by | `data` |
|---|---|---|
| `table_opened` | opening the table (no action) | `settings`, `rules_version` (1) |
| `seat_joined` | `Join` | `seat`, `bankroll` (the starting bankroll) |
| `seat_left` | `Leave` | `seat`, `bankroll` (taken with them), `bets`: `[{bet, amount}]` taken down, in spot order |
| `bankroll_refilled` | `Refill`, if the bankroll rose | `seat`, `from`, `to` |
| `pedantic_set` | `SetPedantic`, if it changed | `seat`, `on` |
| `bet_set` | `SetBet`, if the total changed | `seat`, `bet`, `from`, `to` (0 is no bet) |
| `working_set` | `SetWorking`, if it changed | `seat`, `number`, `working` |
| `dice_rolled` | `Roll` | `seat`, `die1`, `die2`, `total`, `roll_number` (the number this roll had) |
| `bet_settled` | `Roll`, one per settlement | `seat`, `bet`, `outcome` (`win`, `lose`, `returned`, `moved`), `amount`, `paid`, `returned` |
| `point_changed` | any action that moved it | `from`, `to` (`null` is a come-out) |
| `shooter_changed` | `Join` of the first seat, `Leave` or `PassDice` by the shooter, a seven-out | `from`, `to` (`null` is no one) |

`settings` is `min_bet`, `pedantic_place_min`, `max_bet`, `odds_multiple`, `come_odds_on_come_out`, `starting_bankroll` and `place_pays`, an object from number (as text) to `[n, d]`.

A seven-out or a point made is read from `point_changed` and `shooter_changed` with the roll; there is no event for it. A Come bet moving to its number is a `bet_settled` with outcome `moved`, and the new bet is not an event of its own.

## Actions (`cause.type` and `cause.body`)
`canonical.py` writes each action as an object with a `type` and its fields: `join`, `leave`, `refill` (`player`); `set_pedantic` (`player`, `on`); `set_bet` (`player`, `bet`, `amount`, `roll_number`); `set_working` (`player`, `number`, `working`, `roll_number`); `pass_dice` (`player`, `roll_number`); `roll` (`player`, `die1`, `die2`, `roll_number`). The state is written by `state_to_json` with bets and the working set sorted as above.

## Replay
`replay(settings, actions)` applies the logged actions in order from `new_table(settings)` and returns the state and the events, starting with `table_opened`. An action the rules now refuse raises `Diverged`. The stateful test in `tests/test_properties.py` checks, at the end of each random run, that replaying the accepted actions gives the same state and the same events.

## Stored form (ADR 0012)
`src/crapless/server/store.py` keeps each event with `seq`, `id`, `recorded_at`, `cause` and the event's `type`, `v` and `data`. `cause` is `{id, origin, seat, type, body, request_id}`: `id` is shared by the events of one action, `origin` is `seat` or `server`, `body` is the action in the form above (null for `open_table`, the cause of `table_opened`). The invite code and seat tokens appear nowhere; the store holds their hashes in the room and seat records.
