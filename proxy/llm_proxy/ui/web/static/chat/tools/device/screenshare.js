// @ts-check
/*
  Le PARTAGE D'ÉCRAN du guidage (guide.js) : un flux gardé ouvert pour
  UNE conversation, où le modèle prend une image quand il veut, et la
  FENÊTRE FLOTTANTE (Document Picture-in-Picture) qui montre l'étape en
  cours au-dessus des autres applications, et entre deux étapes ce que
  fait le modèle (activity).

  Le flux ne survit pas à un rechargement ; il s'arrête, et la fenêtre
  se ferme, quand
  l'utilisateur l'arrête (le bouton du navigateur, ou Arrêter), quand un
  partage commence dans une autre conversation, ou quand sa conversation
  est supprimée.
*/
import * as Vue from "vue";
import * as VueUse from "@vueuse/core";
import { TOOL } from "../contract.js";
import { frame, jpeg } from "./media.js";

/**
 * L'étape affichée : la carte en attente de screen_guide, posée par sa
 * carte du fil (GuideCard) tant qu'elle est montée.
 * @typedef {{w: any, busy: boolean, act: (action: string, payload?: any) => void}} Step
 */

export const session = Vue.shallowReactive({
  conv: "",                    // la conversation du partage, "" sans partage
  /** @type {any} */ media: null,
  /** @type {Vue.EffectScope | null} */ scope: null,
  /** @type {Window | null} */ pip: null,
  /** @type {Step | null} */ step: null,
  shot: "",                    // la dernière image envoyée au modèle (data URL)
  width: 0, height: 0,         // ses dimensions
  // Entre deux étapes, ce que la fenêtre suit : la conversation et sa
  // réponse en cours (follow), et la réponse où l'utilisateur vient de
  // répondre à une étape : son id, l'étape, où en étaient son texte et sa
  // réflexion à ce moment.
  /** @type {{conv: () => any, running: () => boolean} | null} */ chat: null,
  /** @type {Mark} */ mark: { id: "", step: "", stuck: false, content: 0, reasoning: 0 },
});

/** @typedef {{id: string, step: string, stuck: boolean, content: number, reasoning: number}} Mark */
const NO_MARK = () => ({ id: "", step: "", stuck: false, content: 0, reasoning: 0 });

const TAIL = 600;              // caractères du texte en cours montrés dans la fenêtre

/** La fenêtre suit la réponse de cette conversation, à partir d'où elle
 * en est ; `step`, l'étape que l'utilisateur vient de répondre (sa
 * consigne), et s'il y bloque.
 * @param {import("../contract.js").Ctx} ctx @param {string} [step] @param {boolean} [stuck] */
export function follow(ctx, step = "", stuck = false) {
  const m = ctx.live || {};
  session.chat = { conv: ctx.latest || (() => ctx.conv), running: ctx.running || (() => false) };
  session.mark = { id: m.id || "", step, stuck,
                   content: (m.content || "").length, reasoning: (m.reasoning || "").length };
}

/** Le dernier message de la conversation suivie, ou undefined. */
export function message() {
  const conv = session.chat && session.chat.conv();
  const ms = (conv && conv.messages) || [];
  return ms[ms.length - 1];
}

/**
 * Ce que montre la fenêtre entre deux étapes : ce que fait le modèle, et
 * la fin du texte qu'il écrit depuis la dernière étape — sa réflexion ou
 * sa réponse, selon `kind`, celle qui a bougé en dernier — ou, fini, sa
 * réponse, une carte qui l'attend dans le chat, ou l'erreur. Les marques
 * de l'étape ne valent que pour la réponse où elle a été répondue : une
 * nouvelle réponse se suit depuis son début, sans étape faite.
 * @param {"content" | "reasoning"} kind
 * @returns {{label: string, text: string, busy: boolean, last: string, stuck: boolean}}
 */
export function activity(kind) {
  const m = message();
  const running = !!session.chat && session.chat.running();
  const mark = m && m.id && m.id === session.mark.id ? session.mark : NO_MARK();
  const shown = { last: mark.step, stuck: mark.stuck };
  if (!m || m.role !== "assistant") {
    return running ? { label: "En attente du modèle…", text: "", busy: true, ...shown }
      : { label: "Partage d'écran actif.", text: "", busy: false, ...shown };
  }
  const tail = (/** @type {string} */ s) => (s.length > TAIL ? "…" + s.slice(-TAIL) : s).trim();
  if (!running) {
    if (m.waiting) return { label: "Le modèle attend votre réponse dans le chat.", text: "", busy: false, ...shown };
    if (m.error || m.cut === "stream") {
      return { label: "La réponse s'est interrompue.", text: tail(String(m.error || "")), busy: false, ...shown };
    }
    // Sa réponse : celle du dernier tour (`final`, même vide), sinon ce qu'il a écrit depuis l'étape.
    const said = typeof m.final === "string" ? m.final : String(m.content || "").slice(mark.content);
    return { label: "Le modèle a terminé.", text: tail(said), busy: false, ...shown };
  }
  const chip = [...(m.tools || [])].reverse().find((t) => t.status === "running" || t.status === "writing");
  const label = !chip ? "Le modèle réfléchit…"
    : chip.name === TOOL.SCREEN_LOOK ? "Le modèle regarde l'écran…"
    : `Le modèle utilise un outil (${chip.name})…`;
  return { label, text: tail(String(m[kind] || "").slice(mark[kind])), busy: true, ...shown };
}

/** @param {string | undefined} conv */
export const sharing = (conv) => !!conv && session.conv === conv && !!session.media?.stream.value;
export const floatable = () => "documentPictureInPicture" in window;

/** Le partage s'arrête, et la fenêtre flottante se ferme. */
export function end() {
  if (session.media) session.media.stop();
  if (session.scope) session.scope.stop();
  if (session.pip) session.pip.close();
  Object.assign(session, { conv: "", media: null, scope: null, pip: null, shot: "", width: 0, height: 0,
                           chat: null, mark: NO_MARK() });
}

/** Le sélecteur du navigateur → le flux de `conv`, gardé ouvert. Appelé
 * pendant le clic de l'utilisateur, avant toute attente (le navigateur
 * l'exige) : l'appel au sélecteur part aussitôt. Un partage arrêté ou
 * remplacé pendant que le sélecteur est ouvert est coupé à son retour.
 * @param {string} conv */
export function start(conv) {
  end();
  const scope = Vue.effectScope(true);
  const media = scope.run(() => VueUse.useDisplayMedia({ video: true, audio: false }));
  const started = media.start();
  // Le bouton « Arrêter le partage » du navigateur coupe le flux.
  scope.run(() => Vue.watch(media.stream, (s) => { if (!s && session.media === media) end(); }));
  Object.assign(session, { conv, media, scope });
  const cancelled = () => new DOMException("partage annulé", "AbortError");
  return started.then((s) => {
    if (session.media !== media) { media.stop(); scope.stop(); throw cancelled(); }
    if (!s) { end(); throw cancelled(); }
  }, (e) => {
    if (session.media === media) end();
    else scope.stop();
    throw e;
  });
}

/** Une image du flux, gardée comme la dernière montrée au modèle.
 * @param {number} maxSide @returns {Promise<{image: string, width: number, height: number}>} */
export async function look(maxSide) {
  const media = session.media;
  const s = media && media.stream.value;
  if (!s) throw new Error("le partage d'écran est arrêté.");
  const canvas = await frame(s, maxSide);
  const image = jpeg(canvas);
  if (session.media !== media) throw new Error("le partage d'écran est arrêté.");
  Object.assign(session, { shot: image, width: canvas.width, height: canvas.height });
  return { image, width: canvas.width, height: canvas.height };
}

/** La fenêtre flottante du partage de `conv`, ouverte pendant un clic de
 * l'utilisateur (le navigateur l'exige) ; `panel`, son composant racine.
 * Sans partage, sans prise en charge ou refusée : false, l'étape reste
 * dans le fil et la notification.
 * @param {object} panel @param {string} conv @returns {Promise<boolean>} */
export async function float(panel, conv) {
  if (!sharing(conv) || !floatable()) return false;
  if (session.pip && !session.pip.closed) return true;
  let pip;
  try {
    pip = await /** @type {any} */ (window).documentPictureInPicture.requestWindow({ width: 420, height: 460 });
  } catch {
    return false;
  }
  // Le partage a pu s'arrêter pendant l'ouverture : la fenêtre n'a plus d'objet.
  if (!sharing(conv)) { pip.close(); return false; }
  dress(pip.document);
  const app = Vue.createApp(panel);
  app.mount(pip.document.body);
  pip.addEventListener("pagehide", () => {
    app.unmount();
    if (session.pip === pip) session.pip = null;
  }, { once: true });
  session.pip = pip;
  return true;
}

/** La fenêtre flottante prend les feuilles de style et le thème de la page.
 * @param {Document} doc */
function dress(doc) {
  doc.title = "Guidage";
  for (const a of document.documentElement.attributes) doc.documentElement.setAttribute(a.name, a.value);
  for (const n of document.querySelectorAll('link[rel="stylesheet"], style')) {
    if (n instanceof HTMLLinkElement) {
      const link = doc.createElement("link");
      link.rel = "stylesheet";
      link.href = n.href;
      doc.head.append(link);
    } else {
      doc.head.append(n.cloneNode(true));
    }
  }
}
