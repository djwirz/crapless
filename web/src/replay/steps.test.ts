/// <reference types="node" />
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { apply_json, initSync, new_game_json } from "crapless-core";
import { beforeAll, describe, expect, it } from "vitest";
import { CantReplay, type Core, replay } from "./steps";

const core: Core = { newGame: new_game_json, apply: apply_json };

beforeAll(() => {
  const wasm = createRequire(import.meta.url).resolve("crapless-core/crapless_core_bg.wasm");
  initSync({ module: readFileSync(wasm) });
});

const settings = {
  min_bet: 5,
  pedantic_place_min: 4,
  max_bet: 500,
  odds_multiple: 3,
  come_odds_on_come_out: false,
  starting_bankroll: 1000,
  place_pays: {
    "2": [11, 2],
    "3": [11, 4],
    "4": [9, 5],
    "5": [7, 5],
    "6": [7, 6],
    "8": [7, 6],
    "9": [7, 5],
    "10": [9, 5],
    "11": [11, 4],
    "12": [11, 2],
  },
};

type Action = Record<string, unknown>;

/** What the server would send for these actions. */
function history(actions: Action[]) {
  let state = core.newGame(JSON.stringify(settings));
  for (const action of actions) {
    const answer = core.apply(state, JSON.stringify(action));
    expect(JSON.parse(answer), JSON.stringify(action)).toMatchObject({ ok: true });
    state = answer.slice(answer.indexOf(',"state":') + 9, -1);
  }
  return { settings, actions, state };
}

const join = (player: string): Action => ({ type: "join", player });
const bet = (player: string, kind: string, amount: number, roll: number, number: number | null = null) => ({
  type: "set_bet",
  player,
  bet: { kind, number },
  amount,
  roll_number: roll,
});
const roll = (die1: number, die2: number, n: number) => ({
  type: "roll",
  player: "p1",
  die1,
  die2,
  roll_number: n,
});

const hand = [
  join("p1"),
  join("p2"),
  bet("p1", "pass", 10, 0),
  bet("p2", "place", 6, 0, 6),
  roll(3, 3, 0), // the point is 6
  bet("p1", "come", 5, 1),
  roll(5, 4, 1), // the Come bet travels to 9
  roll(3, 4, 2), // seven out
];

describe("replay", () => {
  it("makes a step of each roll, with the bets as they were when the dice left", async () => {
    const [first, second, third, ...more] = (await replay(core, history(hand)))!;
    expect(more).toEqual([]);
    expect(first).toMatchObject({ dice: [3, 3], pointBefore: null, point: 6 });
    // A Place bet on a come-out sits out.
    expect(first!.seats[1]).toMatchObject({ seat: "p2", bankroll: 994, net: 0 });
    expect(first!.seats[1]!.bets).toEqual([
      { spot: { kind: "place", number: 6 }, amount: 6, off: true, result: null },
    ]);
    expect(second!.seats[0]!.bets.map((b) => [b.spot.kind, b.result?.outcome])).toEqual([
      ["pass", undefined],
      ["come", "moved"],
    ]);
    expect(third).toMatchObject({ dice: [3, 4], pointBefore: 6, point: null });
    expect(third!.seats[0]).toMatchObject({ net: -15, bankroll: 985 });
    expect(third!.seats[1]).toMatchObject({ net: -6, bankroll: 994 });
  });

  it("adds what was bet since the last roll, and only if a bet changed", async () => {
    const steps = (await replay(core, history([...hand, bet("p2", "pass", 5, 3)])))!;
    expect(steps).toHaveLength(4);
    expect(steps[3]).toMatchObject({ dice: null, point: null });
    expect(steps[3]!.seats[1]!.bets).toMatchObject([{ amount: 5, result: null }]);
    expect(await replay(core, history([...hand, join("p3")]))).toHaveLength(3);
  });

  it("shows a table nobody has rolled at", async () => {
    const steps = (await replay(core, history([join("p1")])))!;
    expect(steps).toMatchObject([{ dice: null, seats: [{ seat: "p1", bankroll: 1000, bets: [] }] }]);
  });

  it("keeps someone who left in the rolls they played", async () => {
    const left = [...hand, { type: "leave", player: "p2" }, bet("p1", "pass", 5, 3), roll(2, 2, 3)];
    const steps = (await replay(core, history(left)))!;
    expect(steps[0]!.seats.map((s) => s.seat)).toEqual(["p1", "p2"]);
    expect(steps[3]!.seats.map((s) => s.seat)).toEqual(["p1"]);
  });

  it("shows nothing if it does not arrive at the server's state", async () => {
    const sent = history(hand);
    const state = sent.state.replace('"roll_number":3', '"roll_number":4');
    await expect(replay(core, { ...sent, state })).rejects.toThrow(CantReplay);
  });

  it("shows nothing if the rules refuse an action", async () => {
    const sent = history(hand);
    const actions = [...sent.actions, roll(1, 1, 99)];
    await expect(replay(core, { ...sent, actions })).rejects.toThrow(/refused/);
  });

  it("stops when the viewer has been closed", async () => {
    const actions = [join("p1")];
    for (let n = 0; n < 600; n++) actions.push(bet("p1", "pass", n % 2 ? 5 : 10, 0) as never);
    expect(await replay(core, history(actions), () => true)).toBeNull();
  });
});
