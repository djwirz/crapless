"""The boundary of a core (docs/core-boundary.md), checked with the reference core.

Run as part of the normal suite. The whole suite through a core is `CRAPLESS_CORE=core_reference
uv run pytest`. The plain engine is reached by its submodules here, so a core installed by the
environment variable does not replace what this compares against.
"""

import json
from pathlib import Path

import core_reference
import pytest
from core_adapter import make

from crapless.engine import (
    COME,
    PASS,
    PASS_ODDS,
    POINT_NUMBERS,
    Bet,
    Rejected,
    Settings,
    TableState,
    action_from_json,
    canonical_json,
    come,
    come_odds,
    place,
    settings_from_json,
    settings_to_json,
)
from crapless.engine.apply import apply as plain_apply
from crapless.engine.apply import new_table as plain_new_table
from crapless.engine.canonical import Json
from crapless.engine.model import Settlement
from crapless.engine.spots import smallest_bet as plain_smallest_bet
from crapless.engine.spots import spot_options as plain_spot_options

CORE = make(core_reference)
SCENARIOS = sorted((Path(__file__).parent / "golden" / "scenarios").glob("*.json"))
SPOTS: list[Bet] = [PASS, PASS_ODDS, COME]
for _n in POINT_NUMBERS:
    SPOTS += [place(_n), come(_n), come_odds(_n)]


def by_spot(settlements: tuple[Settlement, ...]) -> list[Settlement]:
    """The boundary writes settlements in the canonical order, so compare them by spot."""
    return sorted(settlements, key=lambda s: (s.player, s.bet.kind, s.bet.number or 0))


def test_a_new_table_is_the_same_through_the_core() -> None:
    assert CORE.new_table(None) == plain_new_table()
    odd = Settings(min_bet=10, max_bet=300, odds_multiple=2, come_odds_on_come_out=True)
    assert CORE.new_table(odd) == plain_new_table(odd)


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.stem)
def test_every_golden_step_agrees(path: Path) -> None:
    scenario = json.loads(path.read_text())
    settings = settings_from_json(scenario["settings"])
    state: TableState = plain_new_table(settings)
    for raw in scenario["actions"]:
        action = action_from_json(raw)
        try:
            expected = plain_apply(state, action)
        except Rejected as plain:
            with pytest.raises(Rejected) as through:
                CORE.apply(state, action)
            assert through.value.code is plain.code
            assert through.value.reason == plain.reason
            continue
        got = CORE.apply(state, action)
        assert got.state == expected.state
        assert by_spot(got.settlements) == by_spot(expected.settlements)
        state = expected.state
        for seat in state.seats:
            assert CORE.smallest_bet(state, seat.player) == plain_smallest_bet(state, seat.player)
            for spot in SPOTS:
                assert CORE.spot_options(state, seat.player, spot) == plain_spot_options(
                    state, seat.player, spot
                )


def test_a_refusal_for_an_unseated_player_crosses_the_boundary() -> None:
    state = plain_new_table()
    with pytest.raises(Rejected) as error:
        CORE.spot_options(state, "nobody", PASS)
    assert error.value.code.value == "not_seated"


def test_a_core_answers_with_json_text_and_says_why_it_refuses() -> None:
    state = core_reference.new_game_json(canonical_json(settings_to_json(Settings())))
    action = canonical_json({"type": "roll", "player": "x", "die1": 1, "die2": 2, "roll_number": 0})
    answer: dict[str, Json] = json.loads(core_reference.apply_json(state, action))
    assert answer["ok"] is False
    assert answer["code"] == "not_seated"
    assert answer["reason"]
