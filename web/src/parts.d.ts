// @djwirzz/components types its elements for the DOM (HTMLElementTagNameMap) but not for JSX.
// Only what Crapless uses. Properties are set as properties by React 19; `confirm-label` is an
// attribute. Events are bound with useEvent (table/parts.ts), not as props.
import "react";

type Part<Props> = import("react").DetailedHTMLProps<
  import("react").HTMLAttributes<HTMLElement>,
  HTMLElement
> &
  Props;

declare module "react" {
  namespace JSX {
    interface IntrinsicElements {
      "pb-sheet": Part<{ open?: boolean; label?: string }>;
      "pb-switch": Part<{ checked?: boolean; pending?: boolean; disabled?: boolean }>;
      "pb-confirm-button": Part<{
        "confirm-label"?: string;
        variant?: "primary" | "secondary" | "quiet";
        disabled?: boolean;
      }>;
    }
  }
}
