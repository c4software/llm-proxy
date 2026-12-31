// @ts-check
/*
  Le FLUX d'une réponse du chat (SSE de /ui/chat/completions) :
  readStream lit les événements `data:` un à un ; take les applique au
  message en cours — texte, raisonnement, appels d'outils hébergés
  (`x_hosted_tool`, propre au chat de la page), ce que le proxy a
  réinséré sans que la page l'ait (`x_hidden`), sources citées, usage —
  et les appels que la PAGE doit exécuter (`tool_calls` : chat/tools/),
  rassemblés morceau par morceau dans `hooks.calls` (index → {id, name,
  arguments}) ; `hooks.onCall(slot)` à chaque morceau — un artifact peut
  mettre des minutes à s'écrire. `hooks.onHosted(nom)` à la fin de chaque
  appel d'un outil hébergé.

  readStream rend { done, finish } : `done`, le flux s'est clos par
  `[DONE]` (sinon il a été coupé en route) ; `finish`, le dernier
  finish_reason (« length » : la limite de tokens atteinte). Le numéro
  d'un événement d'une course (`id: n`, ui/run_routes.py) va à
  `hooks.onId(n)`, une fois l'événement lu. Une lecture que le réseau
  interrompt lève une erreur marquée `network` (runs.js s'y rebranche) ;
  une erreur de la page elle-même ne l'est pas.
*/
import { hostedCut } from "./turn.js";

export async function readStream(stream, live, hooks = {}) {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  const end = { done: false, finish: "" };
  for (;;) {
    let got;
    try {
      got = await reader.read();
    } catch (e) {
      if (e && e.name !== "AbortError") e.network = true;
      throw e;
    }
    const { done, value } = got;
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let nl;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl).replace(/\r$/, "");
      buf = buf.slice(nl + 1);
      if (line.startsWith("id:")) {             // après les données de l'événement
        const raw = line.slice(3).trim();
        const n = Number(raw);
        if (hooks.onId && raw && Number.isInteger(n) && n >= 0) hooks.onId(n);
        continue;
      }
      if (!line.startsWith("data:")) continue;   // «: ping» et le reste
      const data = line.slice(5).trim();
      if (data === "[DONE]") { end.done = true; continue; }
      if (!data) continue;
      let doc;
      try { doc = JSON.parse(data); } catch { continue; }
      take(doc, live, hooks);
      for (const choice of doc.choices || []) if (choice.finish_reason) end.finish = choice.finish_reason;
    }
  }
  return end;
}

export function take(doc, live, hooks = {}) {
  if (doc.error) {
    live.error = typeof doc.error === "string" ? doc.error
      : doc.error.message || "erreur du proxy";
    return;
  }
  if (doc.usage) live.usage = doc.usage;
  for (const choice of doc.choices || []) {
    const d = choice.delta || {};
    if (d.content) live.content += d.content;
    const thought = d.reasoning_content || d.reasoning;
    if (typeof thought === "string") live.reasoning += thought;
    // Un appel pour la page : ses morceaux arrivent au fil du flux.
    if (Array.isArray(d.tool_calls) && hooks.calls) {
      for (const tc of d.tool_calls) {
        const slot = hooks.calls[tc.index || 0] || (hooks.calls[tc.index || 0] =
          { id: "", name: "", arguments: "" });
        if (tc.id && !slot.id) slot.id = tc.id;
        if (tc.function && tc.function.name) slot.name += tc.function.name;
        if (tc.function && tc.function.arguments) slot.arguments += tc.function.arguments;
        if (hooks.onCall) hooks.onCall(slot);
      }
    }
    // Ce que le prompt du dernier tour portait sans que la page l'ait
    // (échanges d'outils hébergés réinsérés par le proxy), en caractères.
    if (d.x_hidden) live.hidden = d.x_hidden.chars || 0;
    // Les sites connus de la conversation, pour les appels que la page va
    // exécuter (un programme du Code Mode les porte : provenance des URL).
    if (Array.isArray(d.x_known_sites)) live.known = d.x_known_sites;
    if (d.x_hosted_tool) {
      const ev = d.x_hosted_tool;
      const known = live.tools.find((t) => t.id === ev.id);
      if (known) Object.assign(known, ev);
      else {
        live.tools.push({ ...ev });
        hostedCut(live);
      }
      if (ev.status !== "running" && hooks.onHosted) hooks.onHosted(ev.name);
    }
    for (const a of d.annotations || []) {
      const c = a.url_citation;
      if (c && !live.sources.some((s) => s.url === c.url)) {
        live.sources.push({ url: c.url, title: c.title || c.url });
      }
    }
  }
}
