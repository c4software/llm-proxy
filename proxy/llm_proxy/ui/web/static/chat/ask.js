// @ts-check
/*
  Une question au modèle hors du fil du chat (le résumé d'une conversation,
  une partition) : ask(corps, live, options) envoie le corps à
  /ui/chat/completions et remplit `live` (content, reasoning, usage, error :
  stream.js) au fil de la réponse. Rend le dernier finish_reason. Une
  réponse en erreur lève une Error, qui porte `status`.
*/
import { readStream } from "./stream.js";

/** @param {any} body @param {any} live
 * @param {{signal?: AbortSignal, incognito?: boolean}} [options] */
export async function ask(body, live, { signal, incognito = false } = {}) {
  const r = await fetch("/ui/chat/completions", {
    method: "POST", signal,
    headers: {
      "content-type": "application/json", accept: "text/event-stream",
      ...(incognito ? { "x-incognito": "1" } : {}),
    },
    body: JSON.stringify({ stream: true, stream_options: { include_usage: true }, ...body }),
  });
  if (!r.ok) {
    let j = null;
    try { j = await r.json(); } catch { /* corps illisible */ }
    const err = /** @type {Error & {status?: number}} */ (
      new Error((j && j.error && (j.error.message || j.error)) || `HTTP ${r.status}`));
    err.status = r.status;
    throw err;
  }
  if ((r.headers.get("content-type") || "").includes("event-stream")) return (await readStream(r.body, live)).finish;
  const j = await r.json();
  const choice = (j.choices || [])[0] || {};
  live.content = (choice.message || {}).content || "";
  live.usage = j.usage || null;
  return choice.finish_reason || "";
}
