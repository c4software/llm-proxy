// @ts-check
/*
  Les RÉPONSES EN COURS de cet onglet (un flux, un résumé, une image, une
  voix…) : une par conversation au plus. Elles continuent quand une autre
  conversation est affichée ; le menu latéral dit où elles en sont.

    begin(id, text)   une réponse commence → le signal que `stop` arrête
    end(id)           elle est finie, ou attend l'utilisateur
    busy(id)          la conversation en a-t-elle une ?
    any()             l'onglet en a-t-il une ?
    follow(id, run)   la course que la page lit (runs.js) ; null : plus aucune
    stop(id)          l'arrêt : la requête de la page, et la course que le
                      proxy mène sans elle ; stopAll : toutes
    say(id, text)     la ligne d'état de la conversation ; said(id) la relit
    flag(id, news)    ce qui s'y est passé sans être vu : « done » ou
                      « error » ; seen(id) : vu ; news(id) le relit
    forget(id)        la conversation n'est plus là
*/
import { reactive } from "vue";
import * as runs from "./runs.js";

/** @type {Map<string, {ctrl: AbortController, run: string | null}>} */
const live = new Map();
/** Ce que la page affiche, par conversation.
 * @type {{busy: Record<string, true>, status: Record<string, string>, news: Record<string, string>}} */
const state = reactive({ busy: {}, status: {}, news: {} });

export const busy = (/** @type {string} */ id) => !!state.busy[id];
export const any = () => Object.keys(state.busy).length > 0;

/** @param {string} id @param {string} [text] @returns {AbortController} */
export function begin(id, text = "") {
  const ctrl = new AbortController();
  live.set(id, { ctrl, run: null });
  state.busy[id] = true;
  seen(id);
  say(id, text);
  return ctrl;
}
/** @param {string} id */
export function end(id) {
  live.delete(id);
  delete state.busy[id];
}

/** @param {string} id @param {string | null} run */
export function follow(id, run) {
  const reply = live.get(id);
  if (reply) reply.run = run;
}
/** @param {string} id */
export function stop(id) {
  const reply = live.get(id);
  if (!reply) return;
  reply.ctrl.abort();
  if (reply.run) runs.stop(reply.run);
}
export function stopAll() { for (const id of [...live.keys()]) stop(id); }

/** @param {string} id @param {string} text */
export function say(id, text) { if (text) state.status[id] = text; else delete state.status[id]; }
export const said = (/** @type {string} */ id) => state.status[id] || "";

/** @param {string} id @param {"done" | "error"} what */
export function flag(id, what) { state.news[id] = what; }
/** @param {string} id */
export function seen(id) { delete state.news[id]; }
export const news = (/** @type {string} */ id) => state.news[id] || "";

/** @param {string} id */
export function forget(id) {
  stop(id);
  end(id);
  seen(id);
  say(id, "");
}
