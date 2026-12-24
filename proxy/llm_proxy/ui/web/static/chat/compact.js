// @ts-check
/*
  Le CONTEXTE d'une conversation : ce qu'il occupe chez le modèle, et son
  RÉSUMÉ (/compact, ou automatique près de la limite).

  Un résumé est un message de la conversation, `role: "summary"` : ce qui
  le précède reste affiché, mais ne part plus au modèle ; le résumé part à
  sa place, à la suite du prompt système (ui/chat_history.py). Le
  retirer (« Annuler le résumé ») rend tout l'historique. La DEMANDE de
  résumé est fabriquée par le proxy (POST /ui/chat/compact,
  ui/compaction.py), comme ses règles (seuil, estimation, erreur « trop
  long »), que la page reçoit avec /ui/session (`chat.compact`) : install.

    install(settings)      les règles du proxy (réactives : la jauge suit)
    autoAt()               le seuil du résumé automatique (part du
                           contexte), null avant install
    charsPerToken()        l'estimation, null avant install
    tooLong(message)       une erreur du backend dit-elle « contexte trop long » ?
    start(conv, upto)      l'indice du premier message envoyé : après le
                           dernier résumé réussi (0 sans résumé)
    preamble(summary)      le résumé, tel qu'il part au prompt système
    occupancy(conv, max)   {tokens, max, ratio, measured, metered} : la
                           dernière mesure du modèle (usage), plus une
                           estimation de ce qui a suivi
    reading(m, conv)       la taille écrite (« 135 k ») du contexte qu'une
                           réponse encore vide relit, ou ""
    breakdown(conv, total, extra)  la répartition estimée du contexte, par
                           part (prompt système, outils, messages…)
*/
import * as Vue from "vue";
import { prompt } from "../lib/prompts.js";

// Les règles du proxy (ui/compaction.py). Avant install, rien d'estimé (la
// dernière mesure seule), rien d'automatique, aucune erreur reconnue.
const rules = Vue.reactive({
  /** @type {number | null} */ autoAt: null,
  /** @type {number | null} */ charsPerToken: null,
  imageTokens: 0,
  /** @type {RegExp | null} */ tooLong: null,
});

/** @param {{auto_at: number, chars_per_token: number, image_tokens: number, too_long: string} | undefined} given */
export function install(given) {
  if (!given) return;
  rules.autoAt = given.auto_at;
  rules.charsPerToken = given.chars_per_token;
  rules.imageTokens = given.image_tokens;
  rules.tooLong = new RegExp(given.too_long, "i");
}

export const autoAt = () => rules.autoAt;
export const charsPerToken = () => rules.charsPerToken;

/** @param {string} message */
export const tooLong = (message) => !!rules.tooLong && rules.tooLong.test(message || "");

// Des caractères en jetons, et les caractères d'une image ; 0 avant install.
/** @param {number} chars */
const tokensOf = (chars) => (rules.charsPerToken ? chars / rules.charsPerToken : 0);
const imageChars = () => (rules.charsPerToken ? rules.imageTokens * rules.charsPerToken : 0);

/** @param {any} m */
const isSummary = (m) => m && m.role === "summary";
/** @param {any} m */
const done = (m) => isSummary(m) && !m.running && !m.error && !!(m.content || "").trim();

/** @param {any} conv @param {number} upto */
export function start(conv, upto) {
  for (let i = Math.min(upto, conv.messages.length) - 1; i >= 0; i--) {
    if (done(conv.messages[i])) return i + 1;
  }
  return 0;
}

/** @param {any} conv @param {number} upto @returns {any | null} */
export function lastSummary(conv, upto) {
  const k = start(conv, upto);
  return k ? conv.messages[k - 1] : null;
}

/** @param {any} s */
export const preamble = (s) => prompt("compact.preamble", { summary: s.content.trim() });

// Les caractères d'un message tel qu'il part (à peu près).
/** @param {any} m */
function chars(m) {
  let n = (m.content || "").length;
  for (const a of m.attachments || []) n += a.kind === "text" ? (a.data || "").length : a.kind === "image" ? imageChars() : 0;
  for (const st of m.steps || []) {
    n += (st.content || "").length;
    for (const c of st.calls || []) n += (c.arguments || "").length + (c.result || "").length;
  }
  return n;
}

/** Le contexte occupé : la dernière mesure du modèle (prompt + réponse de
 * son dernier tour), plus l'estimation de ce qui a suivi ; sans mesure
 * depuis le dernier résumé, tout est estimé. `measured` : rien d'estimé ;
 * `metered` : une mesure en fait partie (elle compte les outils déclarés).
 * @param {any} conv @param {number | null | undefined} max
 * @returns {{tokens: number, max: number, ratio: number, measured: boolean, metered: boolean}} */
export function occupancy(conv, max) {
  const msgs = conv.messages;
  const from = start(conv, msgs.length);
  let k = msgs.length - 1;
  let tokens = 0, measured = false;
  for (; k >= from; k--) {
    const m = msgs[k], u = m.usage;
    if (m.role === "assistant" && u && u.prompt_tokens) {
      tokens = u.prompt_tokens + (u.completion_tokens || 0);
      measured = true;
      break;
    }
  }
  let extra = 0;
  if (!measured) {
    k = from - 1;
    const s = lastSummary(conv, msgs.length);
    extra += (conv.system || "").length + (s ? preamble(s).length : 0);
  }
  for (let i = k + 1; i < msgs.length; i++) if (!isSummary(msgs[i])) extra += chars(msgs[i]);
  tokens += Math.round(tokensOf(extra));
  const cap = Number(max) || 0;
  return { tokens, max: cap, ratio: cap ? tokens / cap : 0, measured: measured && !extra, metered: measured };
}

const PARTS = {
  system: "Prompt système", summary: "Résumé", guidance: "Consignes des outils",
  tools: "Définitions des outils", messages: "Messages", calls: "Appels d'outils et résultats",
  images: "Images", hosted: "Outils hébergés (proxy)", other: "Non attribué",
};

/** La répartition du contexte, par part, estimée en caractères — les
 * outils hébergés comptés par le proxy (m.hidden). `total`
 * (une mesure du modèle), s'il est donné, borne le tout : ce que
 * l'estimation n'explique pas est « non attribué » (le gabarit du modèle,
 * l'écart de l'estimation) ; une estimation qui le dépasse y est ramenée.
 * `extra` : ce qui part hors du fil, les consignes des outils et leurs
 * définitions (du JSON).
 * @param {any} conv @param {number} total @param {{guidance?: string, tools?: string}} [extra]
 * @returns {{key: string, label: string, tokens: number}[]} */
export function breakdown(conv, total, extra = {}) {
  const msgs = conv.messages;
  const from = start(conv, msgs.length);
  const s = lastSummary(conv, msgs.length);
  /** @type {Record<string, number>} */
  const n = { system: (conv.system || "").trim().length, summary: s ? preamble(s).length : 0,
              guidance: (extra.guidance || "").length, tools: (extra.tools || "").length,
              messages: 0, calls: 0, images: 0, hosted: 0 };
  // Les échanges d'outils hébergés que le proxy a réinsérés, absents de la
  // page : comptés par lui (x_hidden) pour la requête mesurée.
  if (total) {
    for (let i = msgs.length - 1; i >= from; i--) {
      const m = msgs[i];
      if (m.role === "assistant" && m.usage && m.usage.prompt_tokens) { n.hosted = m.hidden || 0; break; }
    }
  }
  for (const m of msgs.slice(from)) {
    if (isSummary(m)) continue;
    for (const a of m.attachments || []) {
      if (a.kind === "text") n.messages += (a.data || "").length;
      else if (a.kind === "image") n.images += imageChars();
    }
    if ((m.steps || []).length) {
      // Ce qui part d'une réponse à outils : ses tours, puis son dernier texte.
      for (const st of m.steps) {
        n.messages += (st.content || "").length;
        for (const c of st.calls || []) n.calls += (c.arguments || "").length + (c.result || "").length;
      }
      n.messages += (m.final || "").length;
    } else {
      n.messages += (m.content || "").length;
    }
  }
  const cpt = rules.charsPerToken;
  if (!cpt) return total ? [{ key: "other", label: PARTS.other, tokens: Math.round(total) }] : [];
  const chars = Object.values(n).reduce((a, b) => a + b, 0);
  const guess = chars / cpt;
  const per = total && guess > total ? total / chars : 1 / cpt;
  if (total && guess < total) n.other = (total - guess) * cpt;
  return Object.entries(n).filter(([, c]) => c > 0)
    .map(([key, c]) => ({ key, label: PARTS[/** @type {keyof PARTS} */ (key)], tokens: Math.round(c * per) }));
}

/** Une estimation, en jetons, d'un texte. @param {string} text */
export const estimate = (text) => Math.round(tokensOf((text || "").length));

/** Un nombre de jetons, court : 950, 12,3 k, 131 k. @param {number} n */
export function kTokens(n) {
  if (n < 1000) return String(Math.round(n));
  const k = n / 1000;
  return (k < 100 ? k.toFixed(1).replace(".", ",").replace(/,0$/, "") : String(Math.round(k))) + " k";
}

/** Une réponse sans rien encore (ni texte, ni réflexion, ni outil) : la
 * taille du contexte que le modèle relit avant d'écrire, celle de la
 * jauge (occupancy) ; "" sinon, ou faute de mesure.
 * @param {any} m @param {any} conv */
export function reading(m, conv) {
  if (m.content || m.reasoning || (m.tools || []).length) return "";
  const tokens = occupancy(conv, 0).tokens;
  return tokens ? kTokens(tokens) : "";
}
