"""The events an accepted action causes (ADR 0011, docs/events.md), and the canonical forms."""

import json

import pytest
from helpers import OTHER, SHOOTER, bet, dice, table, with_point

from crapless.engine import (
    COME,
    PASS,
    Action,
    Diverged,
    Event,
    Join,
    Leave,
    PassDice,
    Refill,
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
    come_odds,
    derive_events,
    new_table,
    place,
    replay,
    settings_from_json,
    settings_to_json,
    state_to_json,
    table_opened,
)
from crapless.engine.canonical import Json


def step(state: TableState, action: Action) -> tuple[TableState, tuple[Event, ...]]:
    result = apply(state, action)
    return result.state, derive_events(state, action, result)


def names(events: tuple[Event, ...]) -> list[str]:
    return [e.type.removeprefix("crapless.") for e in events]


def rolled(state: TableState, total: int) -> tuple[TableState, tuple[Event, ...]]:
    return step(state, Roll(SHOOTER, *dice(total), state.roll_number))


def test_the_first_seat_takes_the_dice() -> None:
    state, events = step(new_table(), Join("ana"))
    assert names(events) == ["seat_joined", "shooter_changed"]
    assert events[0].data == {"seat": "ana", "bankroll": 1000}
    assert events[1].data == {"from": None, "to": "ana"}
    _, events = step(state, Join("bo"))
    assert names(events) == ["seat_joined"]


def test_leaving_takes_bets_down_and_may_pass_the_dice() -> None:
    state = bet(table(), place(6), 30)
    state = bet(state, place(5), 5)
    state, events = step(state, Leave(OTHER))
    assert names(events) == ["seat_left"]
    assert events[0].data == {
        "seat": "bo",
        "bankroll": 965,
        "bets": [
            {"bet": {"kind": "place", "number": 5}, "amount": 5},
            {"bet": {"kind": "place", "number": 6}, "amount": 30},
        ],
    }
    state, events = step(state, Leave(SHOOTER))
    assert names(events) == ["seat_left", "shooter_changed"]
    assert events[1].data == {"from": "ana", "to": None}


def test_refill_and_pedantic_say_only_what_changed() -> None:
    state = bet(table(), place(6), 30)
    state, events = step(state, Refill(OTHER))
    assert names(events) == ["bankroll_refilled"]
    assert events[0].data == {"seat": "bo", "from": 970, "to": 1000}
    assert step(state, Refill(OTHER))[1] == ()

    state, events = step(state, SetPedantic(OTHER, True))
    assert events[0].data == {"seat": "bo", "on": True}
    assert step(state, SetPedantic(OTHER, True))[1] == ()


def test_setting_a_bet_gives_the_old_and_new_total() -> None:
    state = table()
    state, events = step(state, SetBet(OTHER, place(6), 30, 0))
    assert events[0].type == "crapless.bet_set"
    assert events[0].data == {
        "seat": "bo",
        "bet": {"kind": "place", "number": 6},
        "from": 0,
        "to": 30,
    }
    assert step(state, SetBet(OTHER, place(6), 30, 0))[1] == ()
    state, events = step(state, SetBet(OTHER, place(6), 60, 0))
    assert (events[0].data["from"], events[0].data["to"]) == (30, 60)
    state, events = step(state, SetBet(OTHER, place(6), 0, 0))
    assert (events[0].data["from"], events[0].data["to"]) == (60, 0)


def test_working_and_passing_the_dice() -> None:
    state = bet(table(), place(6), 30)
    state, events = step(state, SetWorking(OTHER, 6, True, 0))
    assert events[0].type == "crapless.working_set"
    assert events[0].data == {"seat": "bo", "number": 6, "working": True}
    assert step(state, SetWorking(OTHER, 6, True, 0))[1] == ()
    state, events = step(state, PassDice(SHOOTER, 0))
    assert names(events) == ["shooter_changed"]
    assert events[0].data == {"from": "ana", "to": "bo"}


def test_a_come_out_seven_wins_the_pass_bet() -> None:
    state = bet(table(), PASS, 30, SHOOTER)
    _, events = rolled(state, 7)
    assert names(events) == ["dice_rolled", "bet_settled"]
    assert events[0].data == {
        "seat": "ana",
        "die1": 3,
        "die2": 4,
        "total": 7,
        "roll_number": 0,
    }
    assert events[1].data == {
        "seat": "ana",
        "bet": {"kind": "pass", "number": None},
        "outcome": "win",
        "amount": 30,
        "paid": 30,
        "returned": 30,
    }


def test_a_point_is_set_and_made() -> None:
    state = bet(table(), PASS, 30, SHOOTER)
    state, events = rolled(state, 8)
    assert names(events) == ["dice_rolled", "point_changed"]
    assert events[1].data == {"from": None, "to": 8}
    state, events = rolled(state, 4)
    assert names(events) == ["dice_rolled"]
    state, events = rolled(state, 8)
    assert names(events) == ["dice_rolled", "bet_settled", "point_changed"]
    assert events[2].data == {"from": 8, "to": None}


def test_a_seven_out_passes_the_dice() -> None:
    state = with_point(table(), 8)
    _, events = rolled(state, 7)
    assert names(events) == ["dice_rolled", "bet_settled", "point_changed", "shooter_changed"]
    assert events[1].data["outcome"] == "lose"
    assert events[3].data == {"from": "ana", "to": "bo"}


def test_a_come_bet_moves_and_odds_can_come_back() -> None:
    state = bet(with_point(table(), 8), COME, 30)
    state, events = rolled(state, 6)
    moved = [e for e in events if e.type == "crapless.bet_settled"]
    assert [e.data["outcome"] for e in moved] == ["moved"]
    assert moved[0].data["bet"] == {"kind": "come", "number": None}

    # Come odds are off on a come-out by default, so a decided Come bet gives them back.
    state = bet(state, come_odds(6), 30)
    state, _ = rolled(state, 8)
    assert state.point is None
    state = bet(state, PASS, 30, SHOOTER)
    _, events = rolled(state, 6)
    outcomes = {
        json.dumps(e.data["bet"]): e.data["outcome"]
        for e in events
        if e.type == "crapless.bet_settled"
    }
    assert outcomes == {
        '{"kind": "come", "number": 6}': "win",
        '{"kind": "come_odds", "number": 6}': "returned",
    }


def test_settlements_come_in_seat_then_spot_order() -> None:
    state = with_point(table(), 8)
    # Placed in an order the canonical one does not follow.
    state = bet(state, place(6), 30, OTHER)
    state = bet(state, place(5), 5, SHOOTER)
    _, events = rolled(state, 7)
    settled = [e.data for e in events if e.type == "crapless.bet_settled"]
    assert [(d["seat"], d["bet"]) for d in settled] == [
        ("ana", {"kind": "pass", "number": None}),
        ("ana", {"kind": "place", "number": 5}),
        ("bo", {"kind": "place", "number": 6}),
    ]


def test_the_log_opens_with_the_settings() -> None:
    opened = table_opened(Settings())
    assert opened.type == "crapless.table_opened"
    assert opened.data["rules_version"] == 1
    settings = opened.data["settings"]
    assert isinstance(settings, dict)
    pays = settings["place_pays"]
    assert isinstance(pays, dict)
    assert pays["2"] == [11, 2]
    assert settings_from_json(settings) == Settings()


def plain(value: object) -> bool:
    """Only what JSON holds, and no floats."""
    if value is None or isinstance(value, bool | int | str):
        return True
    if isinstance(value, list):
        return all(plain(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and plain(v) for k, v in value.items())
    return False


def test_everything_is_plain_json_and_survives_a_round_trip() -> None:
    actions: list[Action] = [
        Join("ana"),
        Join("bo"),
        SetPedantic("bo", True),
        SetBet("ana", PASS, 30, 0),
        SetBet("bo", place(3), 4, 0),
        SetWorking("bo", 3, True, 0),
        Refill("bo"),
        Roll("ana", 3, 5, 0),
        SetBet("bo", COME, 10, 1),
        PassDice("ana", 1),
        Roll("bo", 1, 2, 1),
    ]
    played = replay(Settings(), actions)
    for event in played.events:
        wire: Json = {"type": event.type, "v": event.v, "data": event.data}
        assert plain(wire)
        assert json.loads(canonical_json(wire)) == wire
    state: Json = state_to_json(played.state)
    assert plain(state)
    assert json.loads(canonical_json(state)) == state
    settings = settings_to_json(Settings())
    assert settings_from_json(json.loads(canonical_json(settings))) == Settings()
    for action in [*actions, Leave("bo")]:
        wire = action_to_json(action)
        assert plain(wire)
        assert action_from_json(json.loads(canonical_json(wire))) == action


def test_replaying_the_actions_gives_the_same_state_and_events() -> None:
    actions: list[Action] = [Join(SHOOTER), Join(OTHER)]
    actions += [
        SetBet(SHOOTER, PASS, 30, 0),
        Roll(SHOOTER, 4, 4, 0),
        SetBet(OTHER, place(6), 30, 1),
    ]
    actions += [Roll(SHOOTER, 3, 4, 1)]
    state = new_table()
    events: list[Event] = [table_opened(Settings())]
    for action in actions:
        state, derived = step(state, action)
        events += derived
    played = replay(Settings(), actions)
    assert played.state == state
    assert played.events == tuple(events)
    assert played.state.roll_number == 2


def test_replay_refuses_an_action_the_rules_refuse() -> None:
    with pytest.raises(Diverged):
        replay(Settings(), [Join(SHOOTER), Roll(SHOOTER, 3, 4, 0)])
