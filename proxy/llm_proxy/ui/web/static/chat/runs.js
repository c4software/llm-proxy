// @ts-check
/*
  Les COURSES du chat (ui/run_routes.py) : chaque requête de la page à
  /ui/chat/completions porte un identifiant (`X-Run`, tiré ici) ; le proxy
  mène la réponse jusqu'au bout sans dépendre de la connexion, et numérote
  ses événements. Quand le réseau du poste coupe la lecture (Chrome annule
  ses requêtes à chaque changement d'interface), `read` se rebranche après
  le dernier numéro lu, avec des délais croissants, tant que le proxy
  garde la course ([ui].stream_detach_timeout, donné par /ui/session).

  newRun()                   un identifiant de course
  read(run, first, …)        lit la course jusqu'à sa fin → {done, finish,
                             lost, seen} ; `first` : la réponse du POST, ou
                             null (le POST n'a pas abouti : la lecture
                             commence par un rebranchement) ; `lost` : le
                             proxy ne la garde plus (404, 410) ; `seen` :
                             au moins un événement lu. Seuls le réseau et
                             un proxy indisponible (5xx) se retentent ; un
                             autre statut lève une erreur qui le porte
  join(run, signal)          la course en entier, si aucun autre onglet ne la
                             suit : la page rouverte s'y rebranche → la
                             réponse, ou le statut (404, 409, 410)
  stop(run)                  l'arrêt : fermer la connexion n'arrête rien
*/
import { readStream } from "./stream.js";
import { uuid } from "../lib/uuid.js";

const BASE = "/ui/chat/runs/";
const MAX_DELAY = 15_000;

export const newRun = () => uuid().replace(/-/g, "");

/** Un fetch dont l'échec réseau est marqué `network` (l'arrêt ne l'est pas).
 * @param {string} url @param {RequestInit} [init] */
export function send(url, init) {
  return fetch(url, init).catch((e) => {
    if (e && e.name !== "AbortError") e.network = true;
    throw e;
  });
}

/** @param {string} run @param {number} after @param {AbortSignal | undefined} signal @param {boolean} [alone] */
function follow(run, after, signal, alone = false) {
  return send(`${BASE}${encodeURIComponent(run)}?after=${after}${alone ? "&alone=1" : ""}`,
              { headers: { accept: "text/event-stream" }, signal });
}

/** @param {string} run @param {AbortSignal} [signal] */
export async function join(run, signal) {
  const r = await follow(run, -1, signal, true);
  return r.ok ? r : r.status;
}

/** @param {string} run */
export function stop(run) {
  return fetch(`${BASE}${encodeURIComponent(run)}/stop`, {
    method: "POST", headers: { "content-type": "application/json" }, body: "{}", keepalive: true,
  }).catch(() => {});
}

// Une erreur du réseau (send qui échoue, lecture interrompue : marquées),
// pas de la page ni un arrêt.
export const network = (e) => !!(e && e.network);

// Une attente que l'arrêt interrompt.
const sleep = (ms, signal) => new Promise((resolve, reject) => {
  if (signal && signal.aborted) { reject(signal.reason); return; }
  const t = setTimeout(() => { signal?.removeEventListener("abort", stop); resolve(undefined); }, ms);
  const stop = () => { clearTimeout(t); reject(signal?.reason); };
  signal?.addEventListener("abort", stop, { once: true });
});

/**
 * @param {string} run @param {Response | null} first @param {any} live @param {any} hooks
 * @param {{signal?: AbortSignal, window: number, onRetry?: (n: number) => void,
 *          wait?: (ms: number, signal?: AbortSignal) => Promise<void>, now?: () => number}} opts
 *   `window` : en ms, le temps pendant lequel le proxy garde une course sans
 *   lecteur (Infinity : toujours). `onRetry(n)` : n-ième essai de
 *   rebranchement ; `onRetry(0)` : rebranché.
 */
export async function read(run, first, live, hooks, { signal, window, onRetry = () => {}, wait = sleep, now = Date.now }) {
  let at = -1;                          // le dernier numéro lu
  const onId = (n) => { at = n; };
  let finish = "";
  let r = first;
  let lostAt = 0;                       // la connexion perdue depuis (0 : non)
  let attempt = 0;
  for (;;) {
    try {
      if (!r) {
        r = await follow(run, at, signal);
        if (r.status === 404 || r.status === 410) return { done: false, finish, lost: true, seen: at >= 0 };
        if (!r.ok || !r.body) {
          throw Object.assign(new Error(`HTTP ${r.status}`), { status: r.status, network: r.status >= 500 });
        }
        if (attempt) onRetry(0);
        lostAt = 0;
        attempt = 0;
      }
      const seen = at;
      const got = await readStream(/** @type {ReadableStream} */ (r.body), live, { ...hooks, onId });
      finish = got.finish || finish;
      // Clos sans [DONE] et sans rien de neuf : la course s'est arrêtée là.
      if (got.done || at === seen) return { done: got.done, finish, lost: false, seen: at >= 0 };
      r = null;
    } catch (e) {
      if (!network(e)) throw e;
      r = null;
      if (!lostAt) lostAt = now();
      if (now() - lostAt > window) throw e;
      onRetry(++attempt);
      await wait(Math.min(1000 * 2 ** (attempt - 1), MAX_DELAY), signal);
    }
  }
}
