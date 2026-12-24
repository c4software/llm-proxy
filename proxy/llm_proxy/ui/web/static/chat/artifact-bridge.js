// @ts-check
/*
  Le PONT vers l'artifact affiché : ce qui permet au modèle de tester la
  page qu'il a écrite, telle qu'elle tourne dans le panneau (celle que
  l'utilisateur voit), pour la déboguer — inspect_artifact,
  run_in_artifact (tools/page/artifacts.js).

  Le cadre de l'artifact est isolé (sandbox sans allow-same-origin) : la
  page n'y lit rien. Son document porte un petit script (BRIDGE de
  artifacts.js) qui, dès le chargement, garde la console et les erreurs,
  et répond aux demandes de la page par postMessage. Seule la page qui l'a
  rendu lui parle (source vérifiée des deux côtés).

    register(id, version, frame)  le panneau affiche cette version (au chargement du cadre)
    unregister(frame)             le cadre disparaît
    call(conv, id, op, payload)   une demande (inspect, run, shot) → la réponse ;
                                  ouvre le panneau sur l'artifact s'il n'y est pas,
                                  et attend que sa dernière version soit chargée ;
                                  refusée si la conversation n'est pas affichée
    setOpener(open, shows)        comment ouvrir le panneau, et quelle conversation
                                  est affichée (ChatPanel)
    busy                          l'artifact en cours d'inspection (le bandeau du panneau)
*/
import * as Vue from "vue";
import { vendorFetch } from "./tools/sandbox/vendor.js";
import { uuid } from "../lib/uuid.js";
const WAIT_LOAD = 8_000;        // ms pour que le panneau charge l'artifact
const WAIT_REPLY = 20_000;      // ms d'une demande (une capture, un script)

/** @type {{id: string, version: number, frame: HTMLIFrameElement} | null} */
let shown = null;
/** @type {Array<() => void>} */
let waiting = [];
/** @type {(id: string) => void} */
let opener = () => {};
/** @type {(conv: any) => boolean} */
let onScreen = () => true;

export const busy = Vue.ref("");
// La DEMANDE du pont en attente d'un cadre ({id, n}, un jeton neuf à
// chaque demande, même pour le même artifact) : le panneau affiche alors
// ce qu'il faut inscrire (pour un projet, l'aperçu de son entrée), et la
// vide une fois traitée — ouvert avant ou après elle.
export const wanted = Vue.ref(null);
let asked = 0;

// La bibliothèque de capture (vendor/html-to-image.js), lue une fois et
// passée au cadre : il n'a pas le droit de la charger lui-même.
/** @type {Promise<string> | null} */
let captureLib = null;
function loadCaptureLib() {
  if (!captureLib) {
    captureLib = vendorFetch("html-to-image.js", "text").catch((e) => {
      throw new Error(`html-to-image absent de ce serveur (${e.message}) : proxy/wasm, npm run build`);
    });
    captureLib.catch(() => { captureLib = null; });
  }
  return captureLib;
}

/** @param {(id: string) => void} open @param {(conv: any) => boolean} [shows] */
export function setOpener(open, shows = () => true) { opener = open; onScreen = shows; }

/** @param {string} id @param {number} version @param {HTMLIFrameElement} frame */
export function register(id, version, frame) {
  shown = { id, version, frame };
  const w = waiting;
  waiting = [];
  w.forEach((f) => f());
}

/** @param {HTMLIFrameElement} frame */
export function unregister(frame) {
  if (shown && shown.frame === frame) shown = null;
}

// Le cadre de l'artifact `id` de `conv`, à sa version `least` (au moins),
// s'il est à l'écran. Le panneau est celui de la conversation affichée, où
// un autre artifact peut porter le même id.
/** @param {any} conv @param {string} id @param {number} least */
function displayed(conv, id, least) {
  if (!onScreen(conv)) throw new Error("l'utilisateur regarde une autre conversation : l'artifact n'est pas à l'écran");
  return shown && shown.id === id && shown.version >= least && shown.frame.contentWindow
    ? { frame: shown.frame, version: shown.version } : null;
}

// Ce cadre — le panneau est ouvert dessus s'il le faut.
/** @param {any} conv @param {string} id @param {number} version @returns {Promise<{frame: HTMLIFrameElement, version: number}>} */
async function ready(conv, id, version) {
  const now = displayed(conv, id, version);
  if (now) return now;
  wanted.value = { id, n: ++asked };
  opener(id);
  return new Promise((resolve, reject) => {
    const settle = (/** @type {number} */ least) => {
      try {
        const got = displayed(conv, id, least);
        if (got) resolve(got);
        return !!got;
      } catch (e) { reject(e); return true; }
    };
    const timer = setTimeout(() => {
      waiting = waiting.filter((f) => f !== check);
      // Une autre version affichée (l'utilisateur en a choisi une) : celle-là.
      if (!settle(0)) reject(new Error("l'artifact ne s'est pas affiché dans le panneau (écran trop étroit, ou panneau de la mémoire ouvert)"));
    }, WAIT_LOAD);
    function check() {
      if (settle(version)) clearTimeout(timer); else waiting.push(check);
    }
    waiting.push(check);
  });
}

/** Une demande au pont de l'artifact `id` de `conv` (dernière version `version`).
 * @param {any} conv @param {string} id @param {number} version @param {string} op @param {object} [payload]
 * @returns {Promise<any>} la réponse, et `version` : celle qui a répondu */
export async function call(conv, id, version, op, payload = {}) {
  if (op === "shot") payload = { ...payload, lib: await loadCaptureLib() };
  const { frame, version: got } = await ready(conv, id, version);
  const ask = uuid();
  busy.value = id;
  try {
    return await new Promise((resolve, reject) => {
      const timer = setTimeout(() => { removeEventListener("message", onReply); reject(new Error("l'artifact ne répond pas")); }, WAIT_REPLY);
      function onReply(e) {
        if (e.source !== frame.contentWindow || !e.data || e.data.llmBridge !== ask) return;
        clearTimeout(timer);
        removeEventListener("message", onReply);
        resolve({ ...e.data, version: got });
      }
      addEventListener("message", onReply);
      frame.contentWindow.postMessage({ llmBridge: ask, op, ...payload }, "*");
    });
  } finally {
    busy.value = "";
  }
}
