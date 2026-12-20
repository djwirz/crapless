/** Who is at the table, and the things done about the table rather than a bet. */
import { useEffect, useRef, useState } from "react";
import type { Intent } from "../connection";
import { PEDANTIC_MIN } from "../rules";
import type { State } from "../protocol.gen";
import { COLORS, initial } from "./Dots";
import { useEvent } from "./parts";

interface Props {
  table: State;
  busy: boolean;
  /** News for the table, shown here because the sheet covers the page's own copy. */
  announcement: { text: string; n: number } | null;
  send: (intent: Intent) => void;
  close: () => void;
}

export function Panel({ table, busy, announcement, send, close }: Props) {
  const [link, setLink] = useState<{ url: string; copied: boolean } | null>(null);
  const pedantic = table.players.find((p) => p.seat === table.you)?.pedantic ?? false;

  const sheet = useRef<HTMLElement>(null);
  const leave = useRef<HTMLElement>(null);
  const pedanticSwitch = useRef<HTMLElement>(null);

  // Escape on an armed Leave disarms it, and the shared button means that to be all it does. But
  // it only stops the key from travelling on, and the browser's own Escape for a dialog still
  // arrives, so the sheet asks to close as well. Refuse that one close (a fix for the part itself
  // belongs in parts-bin; see the pull request).
  const disarmedByEscape = useRef(Number.NEGATIVE_INFINITY);
  useEvent<CustomEvent<{ reason: string }>>(leave, "pb-disarm", (e) => {
    if (e.detail.reason === "escape") disarmedByEscape.current = performance.now();
  });
  // The sheet never closes itself: it asks, and the page closes it.
  useEvent<CustomEvent<{ reason: string }>>(sheet, "pb-close", (e) => {
    console.debug("DEBUG pb-close", e.detail.reason, performance.now(), disarmedByEscape.current);
    if (e.detail.reason === "escape" && performance.now() - disarmedByEscape.current < 250) {
      e.preventDefault();
      return;
    }
    close();
  });
  useEvent(leave, "pb-confirm", () => send({ type: "leave" }));

  // The server decides, so the switch only shows what it said. A press is asked about and the
  // switch waits (pending) until the answer arrives, then shows whatever the table says.
  const [asked, setAsked] = useState<{ sawBusy: boolean } | null>(null);
  useEvent<CustomEvent<{ checked: boolean }>>(pedanticSwitch, "change", (e) => {
    e.preventDefault();
    setAsked({ sawBusy: false });
    send({ type: "pedantic", on: e.detail.checked });
  });
  useEffect(() => {
    if (!asked) return;
    if (busy && !asked.sawBusy) setAsked({ sawBusy: true });
    else if (!busy && asked.sawBusy) setAsked(null);
  }, [asked, busy]);

  const invite = async () => {
    const url = `${location.origin}/#t=${table.table}`;
    // Sharing and the clipboard only exist on HTTPS; the link is always shown as well.
    let copied = false;
    try {
      if (navigator.share) await navigator.share({ title: "Crapless", url });
      else {
        await navigator.clipboard.writeText(url);
        copied = true;
      }
    } catch {
      // Cancelled, or not allowed. The link below can still be copied by hand.
    }
    setLink({ url, copied });
  };

  return (
    <pb-sheet ref={sheet} open label="Players">
      <div className="panel">
        {announcement && (
          <p key={announcement.n} role="status" className="notice announce">
            {announcement.text}
          </p>
        )}
        <ul>
          {table.players.map((p) => (
            <li key={p.seat} className={p.away ? "away" : undefined}>
              <span className="swatch" style={{ background: COLORS[p.color] }}>
                {initial(p.name)}
              </span>
              <span className="name">
                {p.name}
                {p.seat === table.you && " (you)"}
                <small>
                  {[p.shooter && "has the dice", p.pedantic && "pedantic", p.away && "away"]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
              </span>
              <span className="net">
                {p.net === null ? "" : p.net < 0 ? `−${-p.net}` : `+${p.net}`}
              </span>
              <span className="bankroll">{p.bankroll}</span>
            </li>
          ))}
        </ul>
        {link && (
          <label className="link">
            {link.copied ? "Link copied" : "Invite link"}
            <input readOnly value={link.url} onFocus={(e) => e.target.select()} />
          </label>
        )}
        <div className="actions">
          <button onClick={() => void invite()}>Invite</button>
          <button disabled={busy || !table.can_refill} onClick={() => send({ type: "refill" })}>
            Refill
          </button>
          <button
            disabled={busy || !table.can_pass}
            onClick={() => send({ type: "pass", roll: table.roll })}
          >
            Pass dice
          </button>
          <pb-confirm-button
            ref={leave}
            confirm-label="Tap again to leave"
            variant="secondary"
            disabled={busy || table.leave_blocked !== null}
          >
            Leave
          </pb-confirm-button>
        </div>
        {table.leave_blocked && <p>{table.leave_blocked}</p>}
        <pb-switch
          ref={pedanticSwitch}
          checked={pedantic}
          pending={asked !== null}
          disabled={busy && asked === null}
        >
          Pedantic mode
          <span slot="description">Place 2, 3, 11, 12 from {PEDANTIC_MIN}, with the 1 chip</span>
        </pb-switch>
        {/* To find this table's rolls in the server's logs (docs/runbook.md). */}
        <p className="ref">
          Table ref {table.ref}
          {table.roll > 0 && ` · last roll #${table.roll - 1}`}
        </p>
      </div>
      <button slot="footer" className="close" onClick={close}>
        Back to the table
      </button>
    </pb-sheet>
  );
}
