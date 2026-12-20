"""The canonical JSON form of settings, state, actions and events (ADR 0011, docs/events.md).

Plain values only: integers, strings, booleans, None, lists and objects. No floats, so a second
implementation can match byte for byte. Anything unordered in the engine is written sorted.
"""

import json
from collections.abc import Mapping
from fractions import Fraction
from typing import assert_never

from crapless.engine.actions import (
    Action,
    Join,
    Leave,
    PassDice,
    Refill,
    Roll,
    SetBet,
    SetPedantic,
    SetWorking,
)
from crapless.engine.model import Bet, BetKind, TableState
from crapless.engine.settings import Settings

type Json = bool | int | str | list[Json] | dict[str, Json] | None

SPOT_ORDER = {kind: index for index, kind in enumerate(BetKind)}
"""Pass, pass odds, come, come odds, place."""


def spot_key(bet: Bet) -> tuple[int, int]:
    """Where a spot sorts: by kind as above, then no number first, then the number."""
    return SPOT_ORDER[bet.kind], -1 if bet.number is None else bet.number


def canonical_json(value: Json) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def bet_to_json(bet: Bet) -> Json:
    return {"kind": str(bet.kind), "number": bet.number}


def bet_from_json(obj: Mapping[str, Json]) -> Bet:
    number = obj["number"]
    assert number is None or type(number) is int
    kind = obj["kind"]
    assert isinstance(kind, str)
    return Bet(BetKind(kind), number)


def settings_to_json(settings: Settings) -> Json:
    return {
        "min_bet": settings.min_bet,
        "pedantic_place_min": settings.pedantic_place_min,
        "max_bet": settings.max_bet,
        "odds_multiple": settings.odds_multiple,
        "place_pays": {
            str(number): list(pays.as_integer_ratio())
            for number, pays in sorted(settings.place_pays.items())
        },
        "come_odds_on_come_out": settings.come_odds_on_come_out,
        "starting_bankroll": settings.starting_bankroll,
    }


def settings_from_json(obj: Mapping[str, Json]) -> Settings:
    pays = obj["place_pays"]
    assert isinstance(pays, dict)
    ratios: dict[int, Fraction] = {}
    for number, ratio in pays.items():
        assert isinstance(ratio, list)
        top, bottom = ratio
        assert type(top) is int and type(bottom) is int
        ratios[int(number)] = Fraction(top, bottom)
    return Settings(
        min_bet=_int(obj["min_bet"]),
        pedantic_place_min=_int(obj["pedantic_place_min"]),
        max_bet=_int(obj["max_bet"]),
        odds_multiple=_int(obj["odds_multiple"]),
        place_pays=ratios,
        come_odds_on_come_out=obj["come_odds_on_come_out"] is True,
        starting_bankroll=_int(obj["starting_bankroll"]),
    )


def _int(value: Json) -> int:
    assert type(value) is int
    return value


def state_to_json(state: TableState) -> Json:
    order = {seat.player: index for index, seat in enumerate(state.seats)}
    bets = sorted(state.bets.items(), key=lambda item: (order[item[0][0]], spot_key(item[0][1])))
    working = sorted(state.working, key=lambda item: (order[item[0]], item[1]))
    return {
        "settings": settings_to_json(state.settings),
        "seats": [
            {"player": s.player, "bankroll": s.bankroll, "pedantic": s.pedantic}
            for s in state.seats
        ],
        "shooter": state.shooter,
        "point": state.point,
        "roll_number": state.roll_number,
        "bets": [
            {"seat": player, "bet": bet_to_json(bet), "amount": amount}
            for (player, bet), amount in bets
        ],
        "working": [[player, number] for player, number in working],
    }


def action_to_json(action: Action) -> Json:
    match action:
        case Join(player):
            return {"type": "join", "player": player}
        case Leave(player):
            return {"type": "leave", "player": player}
        case Refill(player):
            return {"type": "refill", "player": player}
        case SetPedantic(player, on):
            return {"type": "set_pedantic", "player": player, "on": on}
        case SetBet(player, bet, amount, roll_number):
            return {
                "type": "set_bet",
                "player": player,
                "bet": bet_to_json(bet),
                "amount": amount,
                "roll_number": roll_number,
            }
        case SetWorking(player, number, working, roll_number):
            return {
                "type": "set_working",
                "player": player,
                "number": number,
                "working": working,
                "roll_number": roll_number,
            }
        case PassDice(player, roll_number):
            return {"type": "pass_dice", "player": player, "roll_number": roll_number}
        case Roll(player, die1, die2, roll_number):
            return {
                "type": "roll",
                "player": player,
                "die1": die1,
                "die2": die2,
                "roll_number": roll_number,
            }
        case _:
            assert_never(action)


def action_from_json(obj: Mapping[str, Json]) -> Action:
    player = obj["player"]
    assert isinstance(player, str)
    match obj["type"]:
        case "join":
            return Join(player)
        case "leave":
            return Leave(player)
        case "refill":
            return Refill(player)
        case "set_pedantic":
            return SetPedantic(player, obj["on"] is True)
        case "set_bet":
            bet = obj["bet"]
            assert isinstance(bet, dict)
            return SetBet(player, bet_from_json(bet), _int(obj["amount"]), _int(obj["roll_number"]))
        case "set_working":
            return SetWorking(
                player, _int(obj["number"]), obj["working"] is True, _int(obj["roll_number"])
            )
        case "pass_dice":
            return PassDice(player, _int(obj["roll_number"]))
        case "roll":
            return Roll(player, _int(obj["die1"]), _int(obj["die2"]), _int(obj["roll_number"]))
        case other:
            raise ValueError(f"unknown action type {other!r}")
