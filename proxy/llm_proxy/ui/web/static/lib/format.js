// @ts-check
/*
  Les formats d'affichage de la page, à la française.
*/

// Entier, espace comme séparateur de milliers.
/** Le fuseau IANA du navigateur (les jours de /v1/usage/agent). */
export const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
export const num = (v) => String(Math.round(v) || 0).replace(/\B(?=(\d{3})+(?!\d))/g, " ");

// Taille d'un fichier : Ko (au moins 1), ou Mo avec une décimale.
export const size = (n) => n >= 1e6 ? (n / 1e6).toFixed(1).replace(".", ",") + " Mo"
  : Math.max(1, Math.round(n / 1e3)) + " Ko";

// Une vitesse de génération, en tokens par seconde ; « » si elle est inconnue.
/** @param {number | null | undefined} n */
export const speed = (n) => (!n ? "" : (n >= 9.95 ? String(Math.round(n)) : n.toFixed(1).replace(".", ",")) + " tok/s");

// Le titre d'une conversation tiré de son premier message : 60 caractères.
/** @param {string} text */
export function titleOf(text) {
  const one = text.trim().replace(/\s+/g, " ");
  return one.slice(0, 60) + (one.length > 60 ? "…" : "");
}

// Durée en secondes : millisecondes sous la seconde.
export const ms = (s) => (s >= 1 ? s.toFixed(1) + " s" : Math.round(s * 1000) + " ms");

// Une durée de morceau, « m:ss » : les secondes arrondies d'abord (59,6 s
// donne 1:00, pas 0:60).
/** @param {number} s */
export function clock(s) {
  const t = Math.max(0, Math.round(s));
  return Math.floor(t / 60) + ":" + String(t % 60).padStart(2, "0");
}

// Une durée longue, arrondie à l'unité utile (« 3 h 05 », « 12 j »).
export function dur(s) {
  s = Math.max(0, Math.round(s));
  if (s < 60) return s + " s";
  if (s < 3600) return Math.floor(s / 60) + " min";
  if (s < 86400) return Math.floor(s / 3600) + " h " + String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  return Math.floor(s / 86400) + " j";
}

/** Des minutes écrites comme le proxy les écrit (tools/finish_task.py,
 * left) : « 45 min », « 3 h 12 », arrondies à la minute supérieure.
 * @param {number} minutes */
export function minutesText(minutes) {
  const m = Math.max(0, Math.ceil(minutes));
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
}

/** Le temps restant avant une échéance, comme le proxy l'écrit : compté en
 * secondes entières, puis arrondi à la minute supérieure (« 0 min »
 * seulement à l'échéance). @param {number} seconds */
export const timeLeft = (seconds) => minutesText(Math.floor(seconds) / 60);

// « il y a 3 min » : `ts` et `now` en secondes.
export function ago(ts, now) {
  const s = Math.max(0, Math.round(now - ts));
  if (s < 5) return "à l'instant";
  if (s < 60) return "il y a " + s + " s";
  if (s < 3600) return "il y a " + Math.floor(s / 60) + " min";
  if (s < 86400) return "il y a " + Math.floor(s / 3600) + " h";
  return "il y a " + Math.floor(s / 86400) + " j";
}

// Date et heure courtes (« 17/10/2026 13:01 ») d'un instant en secondes ;
// « — » sans instant.
export const stamp = (ts) => ts ? new Date(ts * 1000).toLocaleString("fr-FR",
  { dateStyle: "short", timeStyle: "short" }) : "—";

// Jour et heure (« 17 oct., 13:01 ») d'un instant en secondes.
export const moment = (ts) => new Date(ts * 1000).toLocaleString("fr-FR",
  { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

// L'heure si c'est aujourd'hui, sinon le jour (« 13:01 », « 12 oct. ») —
// d'un instant en MILLISECONDES (les conversations du chat).
export function when(t) {
  const d = new Date(t), today = new Date();
  return d.toDateString() === today.toDateString()
    ? d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}

// Le jour entier (« 24 décembre 2026 ») d'un instant en MILLISECONDES.
/** @param {number} t */
export const fullDay = (t) => new Date(t).toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric" });

// D'où vient une requête (stats.SOURCES du proxy) ; «» : une ligne d'avant
// l'enregistrement de la source.
const SOURCES = { page: "Page", api: "API", webhook: "Webhook", reminder: "Rappel", task: "Tâche longue" };
export const sourceLabel = (s) => SOURCES[s] || "inconnue";
