"""A scripted player that sits at a table over the WebSocket and plays it.

For trying a server with a second (or third) hand when nobody is free to join, such as the live
site on a new engine (ADR 0018). It knows no rules: it only does what the `state` it is sent says
is allowed (`spots[].low`, `can_refill`, `roll_blocked`), so a disagreement with the engine shows
up as a `rejected`, which it counts and prints.

    CRAPLESS_TABLE=<code from the invite link> \\
        uv run --no-sync python scripts/bot_player.py \\
        --site https://crapless.onrender.com --rolls 30

The invite code is a secret: pass it by environment, not on the command line. It is never printed.
The bot takes a seat, plays, and gives the seat up on the way out. Play money only.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

from websockets.asyncio.client import ClientConnection, connect

VERSION = 3


class Bot:
    def __init__(self, name: str, table: str | None, rolls: int) -> None:
        self.name = name
        self.table = table
        self.rolls_wanted = rolls
        self.token: str | None = None
        self.counter = 0
        self.rolls_seen = 0
        self.last_roll = -1
        self.rejected = 0
        self.summary: list[str] = []

    def next_id(self) -> str:
        self.counter += 1
        return f"bot-{self.counter}"

    @staticmethod
    def spot(state: dict[str, Any], kind: str, number: int | None = None) -> dict[str, Any] | None:
        for item in state["spots"]:
            if item["spot"]["kind"] == kind and item["spot"]["number"] == number:
                return item  # type: ignore[no-any-return]
        return None

    def choose(self, state: dict[str, Any]) -> dict[str, Any] | None:
        """The one thing to ask for next, or None to wait."""
        roll = state["roll"]
        me = next(p for p in state["players"] if p["seat"] == state["you"])
        if state["low_on_chips"] and state["can_refill"]:
            return {"type": "refill", "id": self.next_id()}
        pass_line = self.spot(state, "pass")
        if state["point"] is None and pass_line and pass_line["amount"] == 0 and pass_line["low"]:
            return self.bet("pass", None, pass_line["low"], roll)
        odds = self.spot(state, "pass_odds")
        if state["point"] is not None and odds and odds["amount"] == 0 and odds["low"]:
            return self.bet("pass_odds", None, odds["low"], roll)
        if state["point"] is not None:
            come = self.spot(state, "come")
            if come and come["amount"] == 0 and come["low"] and self.rolls_seen % 3 == 0:
                return self.bet("come", None, come["low"], roll)
        if me["shooter"] and state["roll_blocked"] is None:
            return {"type": "roll", "id": self.next_id(), "roll": roll}
        return None

    def bet(self, kind: str, number: int | None, amount: int, roll: int) -> dict[str, Any]:
        spot = {"kind": kind, "number": number}
        return {"type": "bet", "id": self.next_id(), "spot": spot, "amount": amount, "roll": roll}

    def note(self, state: dict[str, Any]) -> None:
        if state["roll"] == self.last_roll:
            return
        self.last_roll = state["roll"]
        last = state["last_roll"]
        if last is None:
            return
        self.rolls_seen += 1
        point = state["point"] if state["point"] is not None else "come-out"
        total = last["die1"] + last["die2"]
        outcomes = (
            ", ".join(sorted({s["outcome"] for s in last["settlements"]})) or "nothing settled"
        )
        print(
            f"roll {state['roll']}: {last['die1']}+{last['die2']}={total}  point {point}  "
            f"bankroll {state['bankroll']}  {outcomes}"
        )

    async def run(self, socket: ClientConnection) -> None:
        hello = {
            "type": "hello",
            "v": VERSION,
            "name": self.name,
            "table": self.table,
            "token": None,
        }
        await socket.send(json.dumps(hello))
        waiting: str | None = None
        async for raw in socket:
            message = json.loads(raw)
            if message["type"] == "rejected":
                self.rejected += 1
                self.summary.append(message["code"])
                print(f"rejected: {message['code']}")
                waiting = None
                continue
            if message["type"] != "state":
                continue
            self.token = message["token"]
            self.note(message)
            if message["ack"] == waiting:
                waiting = None
            if waiting is not None or self.rolls_seen >= self.rolls_wanted:
                if self.rolls_seen >= self.rolls_wanted:
                    await socket.send(json.dumps({"type": "leave", "id": self.next_id()}))
                    return
                continue
            if message["wait_ms"]:
                await asyncio.sleep(message["wait_ms"] / 1000 + 0.1)
            request = self.choose(message)
            if request:
                waiting = request["id"]
                await socket.send(json.dumps(request))


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--site", default="http://127.0.0.1:8000", help="the server's address")
    parser.add_argument("--name", default="bot", help="display name, 1 to 12 characters")
    parser.add_argument("--rolls", type=int, default=20, help="rolls to see before leaving")
    args = parser.parse_args()
    bot = Bot(args.name, os.environ.get("CRAPLESS_TABLE"), args.rolls)
    url = args.site.replace("https://", "wss://").replace("http://", "ws://").rstrip("/") + "/ws"
    # A sleeping free instance can take about a minute to wake.
    async with connect(url, open_timeout=120) as socket:
        await bot.run(socket)
    print(
        f"done: {bot.rolls_seen} rolls seen, {bot.rejected} rejected "
        f"{sorted(set(bot.summary)) or ''}"
    )
    return 1 if bot.rejected else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
