/** Listening for the events @djwirzz/components elements fire. */
import { type RefObject, useEffect, useRef } from "react";

/** Calls `handler` for each `name` event the element fires. The latest handler is always used. */
export function useEvent<E extends Event>(
  ref: RefObject<HTMLElement | null>,
  name: string,
  handler: (event: E) => void,
): void {
  const latest = useRef(handler);
  useEffect(() => {
    latest.current = handler;
  });
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const listen = (event: Event) => latest.current(event as E);
    element.addEventListener(name, listen);
    return () => element.removeEventListener(name, listen);
  }, [ref, name]);
}
