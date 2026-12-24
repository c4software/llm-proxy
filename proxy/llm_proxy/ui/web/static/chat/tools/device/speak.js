// @ts-check
// Lecture à voix haute : la page lit un texte (chat/voice/ : le moteur, la
// voix et le débit choisis dans les réglages du chat — navigateur, ou
// modèle de synthèse du proxy) — un pas-à-pas mains libres, un résumé à
// écouter.
// L'appel lit tout de suite (l'utilisateur vient d'écrire : la page a eu
// son geste) et laisse une CARTE DURABLE, pour relire ou arrêter.
import { TOOL, FAMILY, PageTool, defineFamily, failure } from "../contract.js";
import * as voice from "../../voice/index.js";
import { uuid } from "../../../lib/uuid.js";

/** @typedef {import("../contract.js").Kept} Kept */


/** @param {string} ref @param {string} text @param {string} lang */
function say(ref, text, lang) {
  // Un échec se lit sur la carte (voice.state.error).
  voice.speak("tool:" + ref, text, { lang }).catch(() => {});
}

class Speak extends PageTool {
  constructor() {
    super({ name: TOOL.SPEAK });
  }

  /** @override @param {any} a */
  summary(a) { return (a.text || "").slice(0, 80); }

  /** @override @param {any} args */
  run(args) {
    const text = String(args.text || "").replace(/[*_#`>]/g, "").trim().slice(0, this.settings.max_text);
    if (!text) return failure("`text` attendu.");
    const lang = String(args.lang || navigator.language || "fr-FR");
    const ref = uuid();
    say(ref, text, lang);
    return { result: `Lu à voix haute (${text.length} caractères) ; une carte sous la réponse permet de le relire.`,
             keep: { ref, text, lang } };
  }

  /** @override @param {Kept} k */
  keptView(k) {
    const playing = voice.state.id === "tool:" + k.ref;
    const failed = voice.state.errorId === "tool:" + k.ref && voice.state.error;
    return { title: playing ? (voice.state.loading ? "Synthèse…" : "Lecture en cours…")
               : failed ? "Lecture impossible : " + failed : "Lu à voix haute", quote: k.text,
             actions: playing ? [{ id: "stop", label: "Arrêter" }]
               : [{ id: "say", label: "Relire", primary: true }] };
  }

  /** @override @param {Kept} k @param {string} action */
  keptAct(k, action) {
    if (action === "stop") voice.stop();
    else say(k.ref, k.text, k.lang);
    return null;
  }
}

export const FAMILIES = [defineFamily({
  key: FAMILY.SPEAK,
  available: () => voice.supported.value,
  tools: [new Speak()],
})];
