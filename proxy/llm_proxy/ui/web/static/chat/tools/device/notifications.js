// @ts-check
// Notifications : tout de suite, ou un rappel dans N minutes (tant que la
// page reste ouverte). Pas encore permises : une carte propose de les
// autoriser — le navigateur n'en demande la permission que sur un clic.
// Chaque notification laisse une CARTE DURABLE : un rappel programmé
// s'annule ; perdu par un rechargement, il se reprogramme ; passé, il se
// renvoie.
// Et le RÉVEIL du modèle (wakeup) : dans N minutes, sa consigne revient
// dans la conversation comme un nouveau tour ; un seul armé par
// conversation, le dernier programmé.
import * as Vue from "vue";
import { TOOL, FAMILY, PageTool, defineFamily, refused, failure } from "../contract.js";
import { show } from "../../notify.js";
import { uuid } from "../../../lib/uuid.js";

/** @typedef {import("../contract.js").Card} Card */
/** @typedef {import("../contract.js").Kept} Kept */

const supported = () => "Notification" in window;
const granted = () => supported() && Notification.permission === "granted";
// Les rappels programmés dans CETTE page : référence → minuteur.
const timers = Vue.reactive(new Map());

/** @param {number} at */
const hour = (at) => new Date(at).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });

/** @param {string} ref @param {string} title @param {string} body @param {number} at */
function schedule(ref, title, body, at) {
  clearTimeout(timers.get(ref));
  timers.set(ref, setTimeout(() => { timers.delete(ref); show(title, body); }, Math.max(0, at - Date.now())));
}

/** @param {any} args @returns {import("../contract.js").RunResult} */
/** @param {any} args @param {number} maxDelay  minutes d'un rappel, au plus (settings) */
function send(args, maxDelay) {
  const title = String(args.title || "").trim().slice(0, 120);
  if (!title) return failure("`title` attendu.");
  if (!supported()) return failure("ce navigateur n'a pas de notifications.");
  if (!granted()) {
    return failure("notifications refusées par le navigateur (l'utilisateur peut les rétablir "
      + "dans les paramètres du site).");
  }
  const body = String(args.body || "").slice(0, 300);
  const delay = Math.max(0, Math.min(maxDelay, Number(args.delay_minutes) || 0));
  const ref = uuid();
  if (!delay) {
    show(title, body);
    return { result: "Notification envoyée.", keep: { ref, title, body, at: 0 } };
  }
  const at = Date.now() + delay * 60_000;
  schedule(ref, title, body, at);
  return { result: `Rappel programmé pour ${hour(at)} (dans ${delay} min), s'il garde la page ouverte.`,
           keep: { ref, title, body, at } };
}

class Notify extends PageTool {
  constructor() {
    super({ name: TOOL.NOTIFY });
  }

  // La permission manque : une carte la demande d'abord ; sinon, aussitôt.
  /** @override */
  waits() { return supported() && Notification.permission === "default"; }
  /** @override @param {any} args */
  run(args) { return send(args, this.settings.max_delay); }
  /** @override @param {any} args */
  prepare(args) { return String(args.title || "").trim() ? {} : { error: failure("`title` attendu.") }; }

  /** @override @param {any} a */
  summary(a) {
    return [a.title, a.delay_minutes ? "dans " + a.delay_minutes + " min" : ""].filter(Boolean).join(" · ");
  }

  /** @override @param {Card} w */
  view(w) {
    return {
      title: "Le modèle veut vous envoyer une notification",
      detail: `« ${String(w.args.title).trim()} »` + (w.args.delay_minutes ? ` — dans ${w.args.delay_minutes} min` : ""),
      actions: [{ id: "allow", label: "Autoriser les notifications", primary: true },
                { id: "refuse", label: "Non merci" }],
    };
  }

  /** @override @param {Card} w @param {string} action */
  async act(w, action) {
    if (action === "refuse") return refused("les notifications");
    if ((await Notification.requestPermission()) !== "granted") return refused("les notifications");
    const got = send(w.args, this.settings.max_delay);
    return typeof got === "string" ? { result: got } : got;
  }

  /** @override @param {Kept} k */
  keptView(k) {
    const quote = k.body ? `${k.title}\n${k.body}` : k.title;
    if (k.at && timers.has(k.ref)) {
      return { title: `Rappel programmé à ${hour(k.at)}`, quote,
               actions: [{ id: "cancel", label: "Annuler le rappel" }] };
    }
    if (k.at && k.at > Date.now()) {
      return { title: `Rappel prévu à ${hour(k.at)}`, quote, note: "perdu au rechargement de la page",
               actions: [{ id: "schedule", label: "Le reprogrammer", primary: true }] };
    }
    return { title: k.at ? `Rappel de ${hour(k.at)}` : "Notification", quote,
             actions: [{ id: "show", label: "Renvoyer maintenant" }] };
  }

  /** @override @param {Kept} k @param {string} action */
  async keptAct(k, action) {
    if (action === "cancel") {
      clearTimeout(timers.get(k.ref));
      timers.delete(k.ref);
      return "Rappel annulé.";
    }
    if (!granted() && (await Notification.requestPermission()) !== "granted") {
      return "Notifications refusées par le navigateur.";
    }
    if (action === "schedule") { schedule(k.ref, k.title, k.body, k.at); return null; }
    show(k.title, k.body);
    return "Envoyée.";
  }
}

// ── Réveil du modèle ──────────────────────────────────────────────────
// Le chat (ChatPanel) dit comment rendre la consigne à sa conversation :
// waker(kept) → false si la conversation n'existe plus.
/** @type {(k: any) => Promise<boolean>} */
let waker = async () => false;
/** @param {(k: any) => Promise<boolean>} fn */
export function setWaker(fn) { waker = fn; }

// Les réveils programmés dans CETTE page : référence → {timer, conv}.
const wakeups = Vue.reactive(new Map());

/** @param {any} k  l'état gardé : ref, conv, prompt, reason, at, chain */
function arm(k) {
  disarm(k.ref);
  const timer = setTimeout(() => {
    wakeups.delete(k.ref);
    waker(k).catch(() => {});
  }, Math.max(0, k.at - Date.now()));
  wakeups.set(k.ref, { timer, conv: k.conv });
}

/** @param {string} ref */
function disarm(ref) {
  const w = wakeups.get(ref);
  if (w) clearTimeout(w.timer);
  wakeups.delete(ref);
}

// Les réveils encore armés de la conversation, annulés (leur carte le
// dit) → vrai s'il y en avait un.
/** @param {import("../contract.js").Ctx} ctx */
function supersede(ctx) {
  let found = false;
  const kept = [...(ctx.conv.messages || []), ...(ctx.live ? [ctx.live] : [])].flatMap((m) => m.kept || []);
  for (const k of kept) {
    if (k.name === TOOL.WAKEUP && wakeups.has(k.ref)) {
      disarm(k.ref);
      k.cancelled = true;
      found = true;
    }
  }
  for (const [ref, w] of wakeups) if (w.conv === ctx.conv.id) { disarm(ref); found = true; }
  return found;
}

// Les réveils d'affilée qui ont mené à ce tour : ceux du dernier message
// « utilisateur », s'il vient lui-même d'un réveil.
/** @param {any} conv */
function chainOf(conv) {
  const last = [...((conv && conv.messages) || [])].reverse().find((m) => m.role === "user");
  return (last && last.wakeup && Number(last.wakeup.chain)) || 0;
}

class Wakeup extends PageTool {
  constructor() {
    super({ name: TOOL.WAKEUP });
  }

  /** @override @param {any} args @param {import("../contract.js").Ctx} ctx */
  run(args, ctx) {
    const { max_delay: maxDelay, max_chain: maxChain } = this.settings;
    const prompt = String(args.prompt || "").trim().slice(0, 4000);
    if (!prompt) return failure("`prompt` is required.");
    if (!ctx.conv || !ctx.conv.id) return failure("no conversation to wake up.");
    const delay = Number(args.delay_minutes);
    if (!(delay >= 1 && delay <= maxDelay)) return failure(`\`delay_minutes\`: from 1 to ${maxDelay}.`);
    const chain = chainOf(ctx.conv);
    if (chain >= maxChain) {
      return failure(`${maxChain} wake-ups in a row without a message from the user: no more `
        + "until they write. End by summing up where the task stands.");
    }
    // Un seul réveil armé par conversation : celui-ci remplace le précédent.
    const replaced = supersede(ctx);
    const at = Date.now() + Math.round(delay * 60_000);
    const keep = { ref: uuid(), conv: ctx.conv.id, prompt,
                   reason: String(args.reason || "").trim().slice(0, 200), at, chain: chain + 1 };
    arm(keep);
    return { result: `Wake-up scheduled for ${hour(at)} (in ${delay} min), if the page stays open`
               + (replaced ? "; it replaces the one scheduled before" : "") + ". End your turn now.", keep };
  }

  /** @override @param {any} a */
  summary(a) {
    return [a.reason, a.delay_minutes ? "dans " + a.delay_minutes + " min" : ""].filter(Boolean).join(" · ");
  }

  /** @override @param {Kept} k */
  keptView(k) {
    const quote = k.reason ? `${k.reason}\n${k.prompt}` : k.prompt;
    if (wakeups.has(k.ref)) {
      return { title: `Réveil du modèle programmé à ${hour(k.at)}`, quote,
               actions: [{ id: "cancel", label: "Annuler le réveil" }] };
    }
    if (k.fired) return { title: `Réveil du modèle de ${hour(k.at)}`, quote, actions: [] };
    if (k.cancelled) return { title: `Réveil de ${hour(k.at)} annulé`, quote, actions: [] };
    if (k.at > Date.now()) {
      return { title: `Réveil du modèle prévu à ${hour(k.at)}`, quote, note: "perdu au rechargement de la page, ou programmé dans un autre onglet",
               actions: [{ id: "arm", label: "Le reprogrammer", primary: true },
                         { id: "cancel", label: "Annuler" }] };
    }
    return { title: `Réveil de ${hour(k.at)} manqué (page fermée)`, quote,
             actions: [{ id: "now", label: "Réveiller maintenant", primary: true }] };
  }

  /** @override @param {Kept} k @param {string} action */
  async keptAct(k, action) {
    if (action === "cancel") {
      disarm(k.ref);
      k.cancelled = true;
      return "Réveil annulé.";
    }
    if (action === "arm") { arm(k); return null; }
    return (await waker(k)) ? null : "La conversation n'existe plus.";
  }

  /** @override @param {string} convId */
  forget(convId) {
    for (const [ref, w] of wakeups) if (w.conv === convId) disarm(ref);
  }
}

export const FAMILIES = [defineFamily({
  key: FAMILY.NOTIFY,
  available: supported,
  tools: [new Notify()],
}), defineFamily({
  key: FAMILY.WAKEUP,
  tools: [new Wakeup()],
})];
