"""Write the golden traces: what the Python engine does with a fixed list of actions.

A later Rust core must reproduce them exactly (ADR 0011, docs/golden-traces.md). Two commands:

    uv run python scripts/golden_export.py scenarios   # the inputs: rare, deliberate
    uv run python scripts/golden_export.py traces      # the outputs, from the inputs on disk

Scenarios are checked in and are the real inputs: a random walk is saved as the list of actions
it chose, so nothing needs Python's random numbers to run it again. Nothing here is time- or
id-dependent, so running either command twice gives the same files.
"""

import json
import random
import sys
from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
from pathlib import Path

from crapless.engine import (
    COME,
    DEFAULT_PLACE_PAYS,
    PASS,
    PASS_ODDS,
    POINT_NUMBERS,
    Action,
    Bet,
    Join,
    Json,
    Leave,
    PassDice,
    Refill,
    Rejected,
    Rejection,
    Roll,
    SetBet,
    SetPedantic,
    Settings,
    SetWorking,
    TableState,
    action_from_json,
    action_to_json,
    apply,
    canonical_json,
    come,
    come_odds,
    derive_events,
    new_table,
    place,
    settings_from_json,
    settings_to_json,
    state_to_json,
    table_opened,
)

VERSION = 1
GOLDEN = Path(__file__).parent.parent / "tests" / "golden"
SCENARIOS = GOLDEN / "scenarios"
TRACES = GOLDEN / "traces"


# Files: a few header fields, then one list with one item to a line, so a diff reads well.


def render(header: Mapping[str, Json], key: str, items: Iterable[Json]) -> str:
    """Valid JSON. Header fields come first, sorted, and the list `key` comes last."""
    head = "".join(f"{canonical_json(k)}:{canonical_json(v)}," for k, v in sorted(header.items()))
    body = ",\n".join(canonical_json(item) for item in items)
    return "{" + head + f"{canonical_json(key)}:[\n{body}\n]" + "}\n"


# Writing scenarios


class Script:
    """Records the actions of one scenario, applying each so that later ones can see the table."""

    def __init__(self, name: str, description: str, settings: Settings | None = None) -> None:
        self.name = name
        self.description = description
        self.settings = settings or Settings()
        self.state = new_table(self.settings)
        self.actions: list[Action] = []

    def attempt(self, action: Action) -> Rejection | None:
        """Record the action. Returns why it was refused, or None if it was accepted."""
        self.actions.append(action)
        try:
            self.state = apply(self.state, action).state
        except Rejected as rejected:
            return rejected.code
        return None

    def do(self, action: Action) -> None:
        code = self.attempt(action)
        assert code is None, f"{self.name}: {action} was refused ({code})"

    def refuse(self, action: Action, code: Rejection) -> None:
        got = self.attempt(action)
        assert got is code, f"{self.name}: {action} gave {got}, wanted {code}"

    def join(self, *players: str) -> None:
        for player in players:
            self.do(Join(player))

    def bet(self, player: str, spot: Bet, amount: int) -> None:
        self.do(SetBet(player, spot, amount, self.state.roll_number))

    def roll(self, player: str, die1: int, die2: int) -> None:
        self.do(Roll(player, die1, die2, self.state.roll_number))

    def working(self, player: str, number: int, on: bool) -> None:
        self.do(SetWorking(player, number, on, self.state.roll_number))

    def pass_dice(self, player: str) -> None:
        self.do(PassDice(player, self.state.roll_number))

    def text(self) -> str:
        header: dict[str, Json] = {
            "version": VERSION,
            "name": self.name,
            "description": self.description,
            "settings": settings_to_json(self.settings),
        }
        return render(header, "actions", [action_to_json(a) for a in self.actions])


def shooter_turn() -> Script:
    s = Script("shooter-turn", "A pass bet, a Place bet and odds through a point made.")
    s.join("ana", "bo")
    s.bet("ana", PASS, 30)
    s.bet("bo", place(6), 30)
    s.roll("ana", 4, 4)  # point 8; the Place bet is off on the come-out anyway
    s.bet("ana", PASS_ODDS, 30)
    s.roll("ana", 3, 3)  # 6: the Place bet wins and stays up
    s.roll("ana", 2, 3)  # 5: nothing
    s.roll("ana", 4, 4)  # 8: Pass and odds win
    s.bet("ana", PASS, 30)
    s.roll("ana", 3, 4)  # a come-out seven
    return s


def seven_out() -> Script:
    s = Script("seven-out", "A seven-out takes every flat and Place bet and passes the dice.")
    s.join("ana", "bo")
    s.bet("ana", PASS, 30)
    s.bet("bo", place(5), 5)
    s.roll("ana", 2, 2)
    s.bet("bo", place(9), 10)
    s.roll("ana", 3, 4)
    s.refuse(Roll("bo", 3, 4, s.state.roll_number), Rejection.SHOOTER_NEEDS_PASS_BET)
    s.bet("bo", PASS, 30)
    s.roll("bo", 3, 4)
    return s


def come_bets() -> Script:
    s = Script("come-bets", "Come bets move to their number, take odds, win and lose.")
    s.join("ana", "bo")
    s.bet("ana", PASS, 30)
    s.roll("ana", 3, 3)  # point 6
    s.bet("bo", COME, 30)
    s.roll("ana", 4, 5)  # the Come bet moves to 9
    s.bet("bo", come_odds(9), 30)
    s.roll("ana", 4, 5)  # Come and its odds win
    s.bet("bo", COME, 30)
    s.roll("ana", 1, 1)  # moves to 2
    s.roll("ana", 3, 4)  # seven-out
    return s


def _come_odds_on_the_come_out(on: bool) -> Script:
    word = "on" if on else "off"
    s = Script(
        f"come-odds-{word}-the-come-out",
        f"Come odds are {word} for a come-out roll: they {'win' if on else 'come back'}.",
        Settings(come_odds_on_come_out=on),
    )
    s.join("ana", "bo")
    s.bet("ana", PASS, 30)
    s.roll("ana", 4, 4)  # point 8
    s.bet("bo", COME, 30)
    s.roll("ana", 3, 3)  # the Come bet moves to 6
    s.bet("bo", come_odds(6), 30)
    s.roll("ana", 4, 4)  # the point is made; the Come bet and its odds stay up
    s.bet("ana", PASS, 30)
    s.roll("ana", 3, 3)  # a come-out 6
    return s


def place_bets() -> Script:
    s = Script(
        "place-bets", "Place bets on and off the come-out, the working switch, taking one down."
    )
    s.join("ana", "bo")
    s.bet("ana", PASS, 30)
    s.bet("bo", place(6), 30)
    s.bet("bo", place(8), 30)
    s.working("bo", 6, True)
    s.roll("ana", 3, 3)  # a come-out 6: point, and the working Place 6 wins
    s.roll("ana", 4, 4)  # 8 with a point up: Place 8 wins
    s.working("bo", 8, True)
    s.bet("bo", place(8), 0)  # taking it down also stops it working
    s.refuse(SetWorking("bo", 8, False, s.state.roll_number), Rejection.NO_FLAT_BET)
    s.roll("ana", 3, 3)  # the point: Pass and Place 6 win
    s.working("bo", 6, False)
    s.bet("ana", PASS, 30)
    s.roll("ana", 1, 2)  # a come-out 3, and the switched-off Place 6 is left alone
    return s


def pedantic_bets() -> Script:
    s = Script("pedantic-bets", "Pedantic mode lets a Place 3 start at 4; switching off leaves it.")
    s.join("ana", "bo")
    s.refuse(SetBet("bo", place(3), 4, 0), Rejection.BELOW_MINIMUM)
    s.do(SetPedantic("bo", True))
    s.bet("bo", place(3), 4)
    s.do(SetPedantic("bo", True))  # a repeat changes nothing
    s.bet("ana", PASS, 30)
    s.do(SetPedantic("bo", False))
    s.refuse(SetBet("bo", place(3), 5, 0), Rejection.UNEVEN_AMOUNT)
    s.bet("bo", place(3), 8)
    s.bet("bo", place(3), 0)
    s.roll("ana", 3, 4)
    return s


def chores() -> Script:
    s = Script("seats-and-chores", "Joining, refilling, passing the dice and leaving.")
    s.join("ana")
    s.refuse(Join("ana"), Rejection.ALREADY_SEATED)
    s.refuse(Leave("zed"), Rejection.NOT_SEATED)
    s.refuse(PassDice("ana", 0), Rejection.NO_ONE_TO_PASS_TO)
    s.join("bo")
    s.do(Refill("bo"))  # already full: accepted, changes nothing
    s.bet("ana", PASS, 30)
    s.bet("bo", place(6), 30)
    s.roll("ana", 4, 4)  # point 8
    s.refuse(Leave("ana"), Rejection.LOCKED)
    s.do(Refill("bo"))
    s.pass_dice("ana")
    s.refuse(Roll("ana", 3, 3, s.state.roll_number), Rejection.NOT_SHOOTER)
    s.roll("bo", 4, 4)  # the point is made
    s.do(Leave("bo"))  # the shooter leaves and the dice go on
    s.do(Leave("ana"))
    return s


def refusals() -> Script:
    s = Script(
        "refusals", "One of each way an action can be refused.", Settings(starting_bankroll=100)
    )
    s.join("ana", "bo")
    n = s.state.roll_number
    s.refuse(SetBet("bo", PASS, -1, n), Rejection.BAD_AMOUNT)
    s.refuse(SetBet("bo", PASS, 4, n), Rejection.BELOW_MINIMUM)
    s.refuse(SetBet("bo", PASS, 501, n), Rejection.ABOVE_MAXIMUM)
    s.refuse(SetBet("bo", PASS, 150, n), Rejection.NOT_ENOUGH_CHIPS)
    s.refuse(SetBet("bo", place(6), 31, n), Rejection.UNEVEN_AMOUNT)
    s.refuse(SetBet("bo", COME, 10, n), Rejection.NOT_NOW)
    s.refuse(SetBet("bo", PASS_ODDS, 10, n), Rejection.NOT_NOW)
    s.refuse(SetBet("bo", come_odds(6), 10, n), Rejection.NO_FLAT_BET)
    s.bet("ana", PASS, 30)
    s.roll("ana", 3, 3)  # point 6
    s.refuse(SetBet("bo", PASS, 5, s.state.roll_number), Rejection.NOT_NOW)
    s.refuse(SetBet("ana", PASS, 40, s.state.roll_number), Rejection.LOCKED)
    s.refuse(SetBet("bo", place(8), 12, s.state.roll_number - 1), Rejection.STALE_ROLL)
    s.refuse(Roll("bo", 3, 4, s.state.roll_number), Rejection.NOT_SHOOTER)
    s.refuse(Roll("zed", 3, 4, s.state.roll_number), Rejection.NOT_SEATED)
    s.refuse(Roll("ana", 7, 1, s.state.roll_number), Rejection.BAD_DICE)
    return s


def other_pays() -> Script:
    pays = {**DEFAULT_PLACE_PAYS, 2: Fraction(6, 1), 12: Fraction(6, 1), 6: Fraction(6, 5)}
    s = Script(
        "other-table-settings",
        "A table with other Place pays, a lower limit and smaller odds.",
        Settings(max_bet=200, odds_multiple=2, starting_bankroll=500, place_pays=pays),
    )
    s.join("ana", "bo")
    s.bet("ana", PASS, 25)
    s.bet("bo", place(2), 5)
    s.bet("bo", place(6), 5)
    s.working("bo", 2, True)
    s.roll("ana", 1, 1)  # a come-out 2: the point, and Place 2 pays 6 to 1
    s.bet("ana", PASS_ODDS, 50)
    s.roll("ana", 1, 1)  # the point is made
    return s


# Random walks: a seeded choice of actions, plausible and not, with the choices saved.

SEATS = ("ana", "bo", "cy", "dee")
AMOUNTS = (-1, 0, 1, 4, 5, 6, 8, 10, 12, 20, 30, 60, 498, 500, 600)
KINDS: dict[str, int] = {
    "join": 3,
    "leave": 2,
    "refill": 2,
    "pedantic": 2,
    "any_bet": 25,
    "place_bet": 10,
    "come_bet": 4,
    "working": 5,
    "pass": 4,
    "shooter_rolls": 24,
    "anyone_rolls": 3,
}


def _spots() -> list[Bet]:
    spots = [PASS, PASS_ODDS, COME]
    for n in POINT_NUMBERS:
        spots += [place(n), come(n), come_odds(n)]
    return spots


def random_walk(name: str, seed: int, steps: int, settings: Settings | None = None) -> Script:
    rng = random.Random(seed)
    s = Script(name, f"A seeded random walk of {steps} steps, refusals included.", settings)
    s.do(Join("ana"))
    s.do(Join("bo"))
    spots = _spots()

    def quoted() -> int:
        return s.state.roll_number + rng.choice([0] * 9 + [-1, 1])

    for _ in range(steps):
        kind = rng.choices(list(KINDS), weights=list(KINDS.values()))[0]
        player = rng.choice(SEATS)
        match kind:
            case "join":
                s.attempt(Join(player))
            case "leave":
                s.attempt(Leave(player))
            case "refill":
                s.attempt(Refill(player))
            case "pedantic":
                s.attempt(SetPedantic(player, rng.random() < 0.5))
            case "any_bet":
                s.attempt(SetBet(player, rng.choice(spots), rng.choice(AMOUNTS), quoted()))
            case "place_bet":
                number = rng.choice(POINT_NUMBERS)
                unit = s.settings.place_pays[number].denominator
                s.attempt(SetBet(player, place(number), unit * 3 * rng.randint(1, 3), quoted()))
                s.attempt(SetWorking(player, number, rng.random() < 0.5, s.state.roll_number))
            case "come_bet":
                s.attempt(SetBet(player, COME, 5 * rng.randint(1, 3), s.state.roll_number))
            case "working":
                n = rng.choice(POINT_NUMBERS)
                s.attempt(SetWorking(player, n, rng.random() < 0.5, quoted()))
            case "pass":
                s.attempt(PassDice(player, quoted()))
            case "shooter_rolls":
                shooter = s.state.shooter
                if shooter is None:
                    continue
                if s.state.point is None and not s.state.bet(shooter, PASS):
                    s.attempt(SetBet(shooter, PASS, 5, s.state.roll_number))
                s.attempt(Roll(shooter, rng.randint(1, 6), rng.randint(1, 6), s.state.roll_number))
            case "anyone_rolls":
                s.attempt(Roll(player, rng.randint(1, 6), rng.randint(1, 6), quoted()))
    return s


def all_scenarios() -> list[Script]:
    return [
        shooter_turn(),
        seven_out(),
        come_bets(),
        _come_odds_on_the_come_out(False),
        _come_odds_on_the_come_out(True),
        place_bets(),
        pedantic_bets(),
        chores(),
        refusals(),
        other_pays(),
        random_walk("walk-1", 1, 100),
        random_walk("walk-2", 2, 100),
        random_walk("walk-3", 3, 100, Settings(starting_bankroll=40, come_odds_on_come_out=True)),
    ]


# Writing traces


def _state_without_settings(state: TableState) -> Json:
    obj = state_to_json(state)
    assert isinstance(obj, dict)
    return {k: v for k, v in obj.items() if k != "settings"}


def trace_text(scenario: Mapping[str, Json]) -> str:
    """The trace of one scenario, as the exact text of its file."""
    settings_json = scenario["settings"]
    assert isinstance(settings_json, dict)
    settings = settings_from_json(settings_json)
    opened = table_opened(settings)
    state = new_table(settings)
    actions = scenario["actions"]
    assert isinstance(actions, list)

    steps: list[Json] = []
    for raw in actions:
        assert isinstance(raw, dict)
        action = action_from_json(raw)
        events: list[Json] = []
        code: str | None = None
        try:
            result = apply(state, action)
        except Rejected as rejected:
            result_name, code = "rejected", str(rejected.code)
        else:
            result_name = "accepted"
            events = [
                {"type": e.type, "v": e.v, "data": e.data}
                for e in derive_events(state, action, result)
            ]
            state = result.state
        steps.append(
            {
                "action": raw,
                "result": result_name,
                "code": code,
                "events": events,
                "state": _state_without_settings(state),
            }
        )
    header: dict[str, Json] = {
        "version": VERSION,
        "scenario": scenario["name"],
        "settings": settings_json,
        "opened": {"type": opened.type, "v": opened.v, "data": opened.data},
    }
    return render(header, "steps", steps)


def scenario_files() -> dict[str, str]:
    return {f"{s.name}.json": s.text() for s in all_scenarios()}


def trace_files(directory: Path = SCENARIOS) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(directory.glob("*.json")):
        files[path.name] = trace_text(json.loads(path.read_text()))
    return files


def _write(directory: Path, files: Mapping[str, str]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.glob("*.json"):
        if old.name not in files:
            old.unlink()
    for name, text in files.items():
        (directory / name).write_text(text)
    print(f"wrote {len(files)} files to {directory}")


COMMANDS: dict[str, Callable[[], None]] = {
    "scenarios": lambda: _write(SCENARIOS, scenario_files()),
    "traces": lambda: _write(TRACES, trace_files()),
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit("usage: golden_export.py scenarios|traces")
    COMMANDS[sys.argv[1]]()
