/**
 * The rules core as WebAssembly, from rules-core's release package (ADR 0022). Only imported
 * when a replay is first opened, so sitting down costs nothing.
 */
import init, { apply_json, new_game_json } from "crapless-core";
import wasm from "crapless-core/crapless_core_bg.wasm?url";
import type { Core } from "./steps";

let ready: Promise<unknown> | null = null;

export async function load(): Promise<Core> {
  ready ??= init({ module_or_path: wasm }).catch((error: unknown) => {
    ready = null; // Fetching it failed, say. Asking again may work.
    throw error;
  });
  await ready;
  return { newGame: new_game_json, apply: apply_json };
}
