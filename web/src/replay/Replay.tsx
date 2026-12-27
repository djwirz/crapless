/** The table's own hands, one roll at a time. A snapshot: nothing here can change the table. */
import { useEffect, useRef, useState } from "react";
import { spotName } from "../labels";
import type { History, Refused, State } from "../protocol.gen";
import { Dice } from "../table/Dice";
import { COLORS, initial } from "../table/Dots";
import { news } from "../table/outcome";
import { useEvent } from "../table/parts";
import { type Bet, CantReplay, replay, type Step } from "./steps";

interface Props {
  table: State;
  announcement: { text: string; n: number } | null;
  history: () => Promise<History | Refused | null>;
  close: () => void;
}

type Stage =
  | { steps: Step[] }
  /** `again` offers to try once more, where that could help. */
  | { says: string; again?: boolean };

/** Set when a call into the core threw. It is not used again until a reload (ADR 0010). */
let broken = false;
const BROKEN = "Can’t replay until the page is reloaded.";

async function prepare(ask: Props["history"], stopped: () => boolean): Promise<Stage | null> {
  if (broken) return { says: BROKEN };
  const answer = await ask();
  if (stopped()) return null;
  if (!answer) return { says: "Couldn’t get the table’s history.", again: true };
  if (answer.type === "rejected") return { says: answer.reason };
  let core;
  const asked = performance.now();
  try {
    core = await (await import("./core")).load();
  } catch (error) {
    console.error(error);
    return { says: "Couldn’t load the replay. Try again, or reload the page.", again: true };
  }
  const loaded = performance.now();
  try {
    const steps = await replay(core, answer, stopped);
    if (!steps) return null;
    // For reading off a phone, through its browser's inspector (rules-core docs/performance.md).
    console.info(
      `replay: ${answer.actions.length} actions, core ready in ` +
        `${Math.round(loaded - asked)} ms, replayed in ${Math.round(performance.now() - loaded)} ms`,
    );
    return { steps };
  } catch (error) {
    console.error(error);
    if (error instanceof CantReplay) return { says: "Can’t replay this table." };
    broken = true;
    return { says: BROKEN };
  }
}

export function Replay({ table, announcement, history, close }: Props) {
  const [stage, setStage] = useState<Stage | null>(null);
  const [at, setAt] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const sheet = useRef<HTMLElement>(null);
  useEvent(sheet, "pb-close", () => close());

  // Asked once per opening, and again only on "Try again".
  const ask = useRef(history);
  useEffect(() => {
    let stopped = false;
    setStage(null);
    void prepare(ask.current, () => stopped).then((next) => {
      if (next && !stopped) setStage(next);
    });
    return () => {
      stopped = true;
    };
  }, [attempt]);

  const steps = stage && "steps" in stage ? stage.steps : null;
  const step = steps?.[at];
  const last = (steps?.length ?? 1) - 1;
  const go = (to: number) => () => setAt(Math.max(0, Math.min(last, to)));

  return (
    <pb-sheet ref={sheet} open label="Replay">
      <div className="replay">
        {announcement && (
          <p key={announcement.n} role="status" className="notice announce">
            {announcement.text}
          </p>
        )}
        {!stage && <p role="status">Replaying…</p>}
        {stage && "says" in stage && (
          <p role="status">
            {stage.says}{" "}
            {stage.again && <button onClick={() => setAttempt(attempt + 1)}>Try again</button>}
          </p>
        )}
        {steps && step && <Shown table={table} steps={steps} step={step} at={at} />}
      </div>
      <div slot="footer" className="replay-foot">
        {steps && (
          <div className="replay-nav" role="group" aria-label="Rolls">
            <button aria-label="First" disabled={at === 0} onClick={go(0)}>
              ⇤
            </button>
            <button aria-label="Back" disabled={at === 0} onClick={go(at - 1)}>
              ←
            </button>
            <button aria-label="Next" disabled={at === last} onClick={go(at + 1)}>
              →
            </button>
            <button aria-label="Last" disabled={at === last} onClick={go(last)}>
              ⇥
            </button>
          </div>
        )}
        <button className="close" onClick={close}>
          Back to the table
        </button>
      </div>
    </pb-sheet>
  );
}

interface ShownProps {
  table: State;
  steps: Step[];
  step: Step;
  at: number;
}

function Shown({ table, steps, step, at }: ShownProps) {
  const rolls = steps.filter((s) => s.dice).length;
  const { dice, pointBefore, point } = step;
  const total = dice ? dice[0] + dice[1] : 0;
  const said = dice ? news(pointBefore, point, total) : "";
  const where = point === null ? "Come-out" : `Point ${point}`;

  return (
    <>
      <h2 data-testid="replay-title">
        {dice ? `Roll ${at + 1} of ${rolls}` : rolls ? "Since the last roll" : "No rolls yet"}
      </h2>
      {/* Keeps its place without dice, so that the list below does not jump. */}
      <svg className={dice ? "replay-dice" : "replay-dice none"} viewBox="126 258 108 52">
        <Dice faces={dice ?? [1, 1]} throwing={false} />
      </svg>
      <p className="replay-line" data-testid="replay-line">
        {dice ? `${dice[0]} + ${dice[1]} = ${total} · ` : ""}
        {where}
      </p>
      <p className="replay-news">{said || " "}</p>
      <ul>
        {step.seats.map((seat) => {
          const player = table.players.find((p) => p.seat === seat.seat);
          // Someone who has left: the log holds seat ids and no names.
          const name = player?.name ?? `Seat ${seat.seat.replace(/^p/, "")}`;
          return (
            <li key={seat.seat} data-testid={`replay-${seat.seat}`}>
              <span className="swatch" style={{ background: player && COLORS[player.color] }}>
                {initial(name)}
              </span>
              <span className="name">
                {name}
                {seat.seat === table.you && " (you)"}
              </span>
              <span className="net">
                {seat.net > 0 ? `+${seat.net}` : seat.net < 0 ? `−${-seat.net}` : ""}
              </span>
              <span className="bankroll">{seat.bankroll}</span>
              <ul className="bets">
                {seat.bets.length === 0 && <li>No bets</li>}
                {seat.bets.map((bet) => (
                  <li key={`${bet.spot.kind}-${bet.spot.number}`}>{words(bet, total)}</li>
                ))}
              </ul>
            </li>
          );
        })}
      </ul>
    </>
  );
}

/** Signs and words carry the meaning, so color is never needed. */
function words({ spot, amount, off, result }: Bet, total: number): string {
  const bet = `${spotName(spot)}: ${amount}${off ? " (off)" : ""}`;
  switch (result?.outcome) {
    case "win":
      return `${bet}, won ${result.paid}`;
    case "lose":
      return `${bet}, lost`;
    case "returned":
      return `${bet}, returned`;
    case "moved":
      return `${bet}, moved to ${total}`;
    default:
      return bet;
  }
}
