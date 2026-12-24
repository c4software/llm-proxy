// @ts-check
// Composable contexte et compactage du chat : jauge d'occupation, répartition
// par poste, résumé `/compact` (manuel ou automatique), annulation et
// autocomplétion des commandes « / ».
import { ref, computed, nextTick } from "vue";
import { useLocalStorage } from "@vueuse/core";
import { ask } from "./ask.js";
import { num } from "../lib/format.js";
import * as Compact from "./compact.js";
import * as replies from "./replies.js";
import { ChatStore } from "./store.js";
import { history } from "./api.js";
import { call } from "../lib/http.js";

const COMMANDS = [{
  name: "/compact", args: "[consigne]",
  hint: "résumer la conversation pour libérer du contexte (les messages restent affichés)",
}];

export function useChatCompact({
  current, genMode, modelEntry, requested, streaming, status, draft,
  input, uid, respond, onUnauthorized, commands = [],
}) {
  const autoCompact = useLocalStorage("llm-proxy-auto-compact", true);
  const ctxOpen = ref(false);
  const contextMax = (conv) => { const e = conv && modelEntry(conv.model); return (e && e.context) || 0; };

  const context = computed(() => {
    const c = current.value;
    if (!c || !c.messages.length || genMode.value) return null;
    return Compact.occupancy(c, contextMax(c));
  });

  const ctxParts = computed(() => {
    const c = current.value, o = context.value, r = requested.value;
    if (!c || !o || !ctxOpen.value) return null;
    const parts = Compact.breakdown(c, o.metered ? o.tokens : 0, {
      guidance: r ? r.guidance : "",
      tools: r ? JSON.stringify(r.specs.map((d) => d.spec)) : "",
    });
    const used = parts.reduce((n, p) => n + p.tokens, 0);
    const scale = Math.max(o.max || 0, used) || 1;
    const free = o.max ? Math.max(0, o.max - used) : 0;
    return { parts: parts.map((p) => ({ ...p, pct: (p.tokens / scale) * 100 })), free };
  });

  const sentFrom = computed(() => (current.value ? Compact.start(current.value, current.value.messages.length) : 0));
  const contextNear = (conv) => {
    const o = Compact.occupancy(conv, contextMax(conv));
    const at = Compact.autoAt();      // null : règles du proxy pas encore reçues
    return !!o.max && at !== null && o.ratio >= at
      && conv.messages.slice(Compact.start(conv, conv.messages.length)).some((m) => m.role === "assistant");
  };

  const contextTitle = computed(() => {
    const o = context.value;
    if (!o) return "";
    const what = (o.measured ? "" : "≈ ") + num(o.tokens) + " tokens"
      + (o.max ? ` sur ${num(o.max)} (${Math.round(o.ratio * 100)} %)` : " (fenêtre du modèle inconnue)");
    return `Contexte : ${what} — /compact pour résumer la conversation`;
  });

  const tooLong = (m) => Compact.tooLong(m.error);

  async function compact(conv, focus = "", auto = false, upto = conv.messages.length) {
    if (replies.busy(conv.id)) return false;
    // Une carte agit : sa réponse doit pouvoir reprendre la conversation.
    const last = conv.messages[conv.messages.length - 1];
    if (last && last.waiting && last.waiting.busy) {
      replies.say(conv.id, "Une carte est en cours : résumer après.");
      return false;
    }
    const from = Compact.start(conv, upto);
    const covered = conv.messages.slice(from, upto).filter((m) => m.role !== "summary").length;
    if (!conv.messages.slice(from, upto).some((m) => m.role === "assistant")) {
      replies.say(conv.id, "Rien à résumer depuis le dernier résumé.");
      return false;
    }
    const before = Compact.occupancy({ ...conv, messages: conv.messages.slice(0, upto) }, contextMax(conv)).tokens;
    conv.messages.splice(upto, 0, {
      id: uid(), role: "summary", content: "", reasoning: "", tools: [],
      sources: [], model: conv.model, usage: null, error: "", started: Date.now(), duration: 0,
      running: true, auto, focus, covered, before,
    });
    const s = conv.messages[upto];
    const ctrl = replies.begin(conv.id, auto ? "Contexte presque plein : résumé de la conversation…" : "Résumé de la conversation…");
    try {
      // La demande de résumé, fabriquée par le proxy (ui/compaction.py) ;
      // `light` : l'échange allégé, quand le contexte déborde déjà.
      const built = async (light) => {
        try {
          return (await call("POST", "/ui/chat/compact",
            { history: history(conv, upto), focus, light }, { signal: ctrl.signal })).messages;
        } catch (e) {
          if (e.status !== 401) throw e;
          onUnauthorized();
          throw new Error("session expirée");
        }
      };
      const once = async (list) => {
        const body = { model: conv.model, messages: list, chat_template_kwargs: { enable_thinking: false } };
        try {
          await ask(body, s, { signal: ctrl.signal, incognito: conv.incognito });
        } catch (e) {
          if (e.status !== 401) throw e;
          onUnauthorized();
          throw new Error("session expirée");
        }
      };
      try {
        await once(await built(false));
      } catch (e) {
        if (e.name === "AbortError" || !Compact.tooLong(e.message)) throw e;
        s.light = true;
        replies.say(conv.id, "Contexte trop long pour le résumer tel quel : résumé d'une version allégée…");
        await once(await built(true));
      }
      s.content = (s.content || "").trim();
      if (!s.error && !s.content) s.error = "le modèle n'a rien rendu";
    } catch (e) {
      s.error = e.name === "AbortError" ? "arrêté" : e.message;
    } finally {
      s.running = false;
      s.reasoning = "";
      s.duration = (Date.now() - s.started) / 1000;
      replies.end(conv.id);
      conv.updated = Date.now();
    }
    if (!ChatStore.holds(conv)) return false;       // supprimée ou quittée entre-temps
    if (s.error) {
      conv.messages.splice(conv.messages.indexOf(s), 1);
      replies.say(conv.id, "Résumé impossible : " + s.error + (auto ? " — l'historique part en entier." : "."));
      return false;
    }
    replies.say(conv.id, "");
    return true;
  }

  function compactNow() {
    ctxOpen.value = false;
    const c = current.value;
    if (c && !streaming.value) compact(c);
  }

  function uncompact(i) {
    const c = current.value;
    if (!c || streaming.value || !c.messages[i] || c.messages[i].role !== "summary") return;
    c.messages.splice(i, 1);
  }

  async function retryCompacted() {
    const c = current.value;
    if (!c || streaming.value) return;
    const last = c.messages[c.messages.length - 1];
    if (last && last.role === "assistant") c.messages.pop();
    const q = c.messages.length - 1;
    if (q < 0 || c.messages[q].role !== "user") return;
    if (await compact(c, "", true, q)) respond(c);
  }

  const commandHints = computed(() => {
    const d = draft.value;
    if (!d.startsWith("/") || /\s/.test(d) || genMode.value) return [];
    return [...COMMANDS, ...commands].filter((c) => c.name.startsWith(d.toLowerCase()));
  });

  function useCommand(c) {
    draft.value = c.name + " ";
    nextTick(() => { if (input.value) input.value.focus(); });
  }

  return {
    autoCompact, ctxOpen, contextMax, context, ctxParts, sentFrom, contextNear,
    contextTitle, tooLong, compact, compactNow, uncompact, retryCompacted,
    commandHints, useCommand,
  };
}
