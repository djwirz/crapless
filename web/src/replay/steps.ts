/**
 * A table's history, replayed with the rules core into one step per roll. The server has already
 * decided everything: this only derives it again, and shows nothing unless it arrives at exactly
 * the state the server sent.
 */
import type { History, SettlementView, Spot } from "../protocol.gen";

/** The two calls a replay makes, as the core names them: JSON text in and out. */
export interface Core {
  newGame(settings: string): string;
  apply(state: string, action: string): string;
}

export interface Bet {
  spot: Spot;
  amount: number;
  /** A Place bet that sits out this come-out. */
  off: boolean;
  /** What the roll did to it, or null if it stayed where it was. */
  result: Omit<SettlementView, "spot"> | null;
}

export interface Seat {
  seat: string;
  /** After the step. */
  bankroll: number;
  /** Winnings less losses on this roll. */
  net: number;
  /** As they were when the dice were thrown. */
  bets: Bet[];
}

export interface Step {
  /** Null for what was bet since the last roll. */
  dice: [number, number] | null;
  /** The point when the dice were thrown, and after. */
  pointBefore: number | null;
  point: number | null;
  seats: Seat[];
}

/** The history does not lead to the server's state, so there is nothing safe to show. */
export class CantReplay extends Error {}

interface Table {
  bets: { seat: string; bet: Spot; amount: number }[];
  point: number | null;
  seats: { player: string; bankroll: number }[];
  working: [string, number][];
}

type Event =
  | { type: "crapless.dice_rolled"; data: { die1: number; die2: number } }
  | {
      type: "crapless.bet_settled";
      data: Omit<SettlementView, "spot"> & { seat: string; bet: Spot };
    }
  | { type: "crapless.bet_set" | "crapless.working_set" | "crapless.seat_joined"; data: unknown };

type Answer = { ok: true; events: Event[]; state: Table } | { ok: false; code: string };

/** Actions between pauses that let the page draw and take taps. */
const CHUNK = 250;
const STATE = ',"state":';

/** Null if `stopped` said so at a pause. */
export async function replay(
  core: Core,
  history: Pick<History, "settings" | "actions" | "state">,
  stopped: () => boolean = () => false,
): Promise<Step[] | null> {
  // The state is carried as the text the core wrote and never parsed and written again:
  // JavaScript moves keys like "10" ahead of "2", and the last one is compared byte for byte.
  let text = core.newGame(JSON.stringify(history.settings));
  let table = JSON.parse(text) as Table;
  if (!table.seats) throw new CantReplay("the core refused the settings");

  const steps: Step[] = [];
  let betsChanged = false;
  for (const [index, action] of history.actions.entries()) {
    if (index % CHUNK === 0 && index > 0) {
      await new Promise((resume) => setTimeout(resume));
      if (stopped()) return null;
    }
    const answer = core.apply(text, JSON.stringify(action));
    const said = JSON.parse(answer) as Answer;
    if (!said.ok) throw new CantReplay(`action ${index} was refused: ${said.code}`);
    // The state is the answer's last member.
    text = answer.slice(answer.indexOf(STATE) + STATE.length, -1);
    const rolled = said.events.find((e) => e.type === "crapless.dice_rolled");
    if (rolled) {
      steps.push(step(table, said.state, said.events, [rolled.data.die1, rolled.data.die2]));
      betsChanged = false;
    } else {
      betsChanged ||= said.events.some(
        (e) => e.type === "crapless.bet_set" || e.type === "crapless.working_set",
      );
    }
    table = said.state;
  }
  if (text !== history.state) throw new CantReplay("the replay did not reach the server's state");
  if (betsChanged || steps.length === 0) steps.push(step(table, table, [], null));
  return steps;
}

function step(before: Table, after: Table, events: Event[], dice: [number, number] | null): Step {
  const settled = events.flatMap((e) => (e.type === "crapless.bet_settled" ? [e.data] : []));
  const seats = after.seats.map(({ player, bankroll }) => {
    const bets = before.bets
      .filter((b) => b.seat === player)
      .map(({ bet, amount }): Bet => {
        const found = settled.find(
          (s) => s.seat === player && s.bet.kind === bet.kind && s.bet.number === bet.number,
        );
        const off =
          before.point === null &&
          bet.kind === "place" &&
          !before.working.some(([who, n]) => who === player && n === bet.number);
        const result = found
          ? {
              outcome: found.outcome,
              amount: found.amount,
              paid: found.paid,
              returned: found.returned,
            }
          : null;
        return { spot: bet, amount, off, result };
      });
    const net = bets.reduce(
      (sum, { result: r }) => sum + (r ? r.paid - (r.outcome === "lose" ? r.amount : 0) : 0),
      0,
    );
    return { seat: player, bankroll, net, bets };
  });
  return { dice, pointBefore: before.point, point: after.point, seats };
}
