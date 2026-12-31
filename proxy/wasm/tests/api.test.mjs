// Ce que la page met dans une requête du chat (web/static/chat/api.js) et
// les tours d'outils (chat/turn.js). Les messages eux-mêmes : le proxy
// (tests/test_chat_history.py).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";

const { history, requestTools, takesFiles } = await import("../../llm_proxy/ui/web/static/chat/api.js");
const { chipFor, recordCall, endStep, closeStep, timeline } = await import("../../llm_proxy/ui/web/static/chat/turn.js");
const { take } = await import("../../llm_proxy/ui/web/static/chat/stream.js");

const user = (content, extra = {}) => ({ role: "user", content, ...extra });
const answer = (content, extra = {}) => ({ role: "assistant", content, ...extra });

test("history : la conversation jusqu'à la réponse en cours comprise, réduite à ce que le proxy lit", () => {
  const conv = { system: "S", temperature: 0.3, reasoning: "none", incognito: true, tools: ["memory"], messages: [
    user("q", { id: "m1", state: "", attachments: [{ kind: "image", data: "data:image/png;base64,AA" }] }),
    answer("", { id: "m2", reasoning: "long", sources: [1], usage: {}, steps: [{ content: "", calls: [] }] }),
    user("après")] };
  assert.deepEqual(history(conv, 1, "consignes"), {
    conversation: { system: "S", temperature: 0.3, reasoning: "none", messages: [
      { role: "user", content: "q", state: "", attachments: conv.messages[0].attachments },
      { role: "assistant", content: "", steps: conv.messages[1].steps, reasoning: "long" }] },
    upto: 1, guidance: "consignes" });
  // Sans appel d'outil, la réflexion reste dans la page.
  const plain = { messages: [user("q"), answer("r", { reasoning: "long" })] };
  assert.deepEqual(history(plain, 1).conversation.messages[1], { role: "assistant", content: "r" });
});

test("history : les octets d'un fichier joint restent dans la page, seuls son nom et sa taille partent", () => {
  const attached = { kind: "file", name: "a.xlsx", size: 4, data: "data:application/octet-stream;base64,UEsA/w==" };
  const conv = { incognito: true, messages: [user("q", { attachments: [attached] }), answer("")] };
  assert.deepEqual(history(conv, 1).conversation.messages[0].attachments, [{ kind: "file", name: "a.xlsx", size: 4 }]);
  assert.ok(attached.data, "la conversation garde les siens");
});

test("takesFiles : une famille cochée dont un outil prend des fichiers par leur nom", () => {
  const withFiles = (items) => ({ function: { name: "t", parameters: { properties: { files: { type: "array", items } } } } });
  for (const [page, want, cas] of [
    [[withFiles({ type: "string" })], true, "des noms de fichiers"],
    [[withFiles({ type: "object" })], false, "des fichiers écrits par le modèle"],
    [[{ function: { name: "t", parameters: {} } }], false, "sans fichiers"],
    [[], false, "aucun outil"],
  ]) assert.equal(takesFiles(page), want, cas);
});

test("requestTools : ce que le proxy propose et que la conversation coche ; en incognito, sans ceux que le proxy en exclut", () => {
  const conv = { tools: ["web_search", "memory", "absent"], incognito: true };
  const ctx = {};
  const groups = [{ type: "web_search", tools: ["web_search", "web_fetch"], guidance: "Cherche d'abord.", incognito: true },
                  { type: "memory", tools: ["memory"], guidance: "Note tout.", incognito: false }];
  const got = requestTools(conv, ctx, { available: new Set(["web_search", "memory"]),
                                        families: [], groups });
  assert.deepEqual(got.hosted, ["web_search"]);
  assert.equal(got.guidance, "Cherche d'abord.", "la consigne d'un outil présenté, d'aucun autre");
  assert.deepEqual(ctx.hosted, ["web_search", "web_fetch"], "un programme du Code Mode ne joint que les outils présentés");
  assert.deepEqual(requestTools({ ...conv, incognito: false }, {}, { available: new Set(["memory"]), families: [], groups }).hosted, ["memory"]);
});

test("tours d'outils : appel fait, tour clos, tour laissé en plan rejouable", () => {
  const m = { content: "texte", tools: [{ id: "a", name: "run_js", status: "writing" }], steps: [] };
  m.step = { content: "texte", calls: [], queue: [{ id: "a", name: "run_js", arguments: "{}" },
                                                   { id: "b", name: "run_php", arguments: "{}" }] };
  const chip = chipFor(m, m.step.queue[0]);
  assert.equal(chip.status, "running");
  recordCall(m, chip, m.step.queue[0], "ok");
  assert.equal(chip.status, "done");
  assert.deepEqual(m.step.queue.map((q) => q.id), ["b"]);
  chipFor(m, m.step.queue[0]);
  closeStep(m, "Arrêté par l'utilisateur.");
  assert.equal(m.step, null);
  assert.deepEqual(m.steps[0].calls.map((c) => [c.id, c.result]),
    [["a", "ok"], ["b", "Error: Arrêté par l'utilisateur."]]);
  assert.equal(m.tools.find((t) => t.id === "b").status, "error");
  // Une carte qui attend : rien n'est clos.
  const w = { tools: [], step: { content: "", calls: [], queue: [{ id: "c" }] }, waiting: { id: "c" } };
  closeStep(w, "x");
  assert.ok(w.step);
  // endStep : le tour rejoint les passés, le texte continue à la ligne.
  const e = { content: "fin", tools: [], step: { content: "fin", calls: [], queue: [] } };
  endStep(e);
  assert.equal(e.content, "fin\n\n");
  assert.equal(e.steps.length, 1);
});

// Une réponse en plusieurs tours, simulée comme ChatPanel la mène : le
// modèle réfléchit et écrit, appelle un outil, le tour se clôt.
function turnOf(m, thought, text, id) {
  m.reasoning += thought;
  const start = m.content.length;
  m.content += text;
  if (!id) return;
  m.step = { content: m.content.slice(start), calls: [], queue: [{ id, name: "read_artifact", arguments: "{}" }] };
  const chip = chipFor(m, m.step.queue[0]);
  recordCall(m, chip, m.step.queue[0], "ok " + id);
  endStep(m);
}

test("chronologie : chaque tour a sa réflexion, son texte et ses puces, le tour en cours en dernier", () => {
  const m = { content: "", reasoning: "", tools: [] };
  turnOf(m, "je lis. ", "Je lis le fichier.", "a");
  turnOf(m, "je corrige. ", "", "b");
  turnOf(m, "presque. ", "Corrigé, voici", "");
  const t = timeline(m);
  assert.equal(t.head, "");
  assert.deepEqual(t.segments.map((s) => [s.reasoning, s.content.trim(), s.tools.map((c) => c.id)]), [
    ["je lis. ", "Je lis le fichier.", ["a"]],
    ["je corrige. ", "", ["b"]],
    ["presque. ", "Corrigé, voici", []],
  ]);
  // Un tour en cours (outil qui tourne, ou une carte qui attend) : ses
  // puces vont avec lui, au dernier segment.
  m.step = { content: "Corrigé, voici", calls: [], queue: [{ id: "c", name: "ask_user", arguments: "{}" }] };
  chipFor(m, m.step.queue[0]);
  assert.deepEqual(timeline(m).segments.at(-1).tools.map((c) => c.id), ["c"]);
  // Un tour clos par un arrêt garde aussi sa place.
  closeStep(m, "Arrêté.");
  m.reasoning += "fin. ";
  const after = timeline(m).segments;
  assert.deepEqual(after.map((s) => s.tools.map((c) => c.id)), [["a"], ["b"], ["c"], []]);
  assert.equal(after.at(-1).reasoning, "fin. ");
});

test("chronologie d'une réponse d'avant (tours sans positions) : réflexion en tête, textes et puces par tour", () => {
  const old = { reasoning: "tout le raisonnement", content: "Je lis.\n\nJe corrige.\n\nFini.",
                tools: [{ id: "a" }, { id: "b" }],
                steps: [{ content: "Je lis.", calls: [{ id: "a" }] }, { content: "Je corrige.", calls: [{ id: "b" }] }] };
  const t = timeline(old);
  assert.equal(t.head, "tout le raisonnement");
  assert.deepEqual(t.segments.map((s) => [s.reasoning, s.content.trim(), s.tools.map((c) => c.id)]),
    [["", "Je lis.", ["a"]], ["", "Je corrige.", ["b"]], ["", "Fini.", []]]);
  // Un texte de tour introuvable : le rendu d'un seul tenant, comme avant.
  const odd = { ...old, steps: [{ content: "ailleurs", calls: [{ id: "a" }] }] };
  assert.deepEqual(timeline(odd).segments.map((s) => [s.content, s.tools.map((c) => c.id)]),
    [[old.content, ["a", "b"]]]);
  // Une puce d'outil HÉBERGÉ (le proxy l'exécute : elle n'est dans aucun
  // tour rejoué) reste au tour où elle est arrivée : celui de la puce de
  // page qui la suit.
  const hosted = { ...old, tools: [{ id: "a" }, { id: "h" }, { id: "b" }] };
  assert.deepEqual(timeline(hosted).segments.map((s) => s.tools.map((c) => c.id)), [["a"], ["h", "b"], []]);
  // Sans tour : un seul segment, sa réflexion avec lui.
  assert.deepEqual(timeline({ reasoning: "r", content: "c", tools: [] }),
    { head: "", segments: [{ reasoning: "r", content: "c", tools: [], start: 0 }] });
});

// Un morceau du flux de /ui/chat/completions.
const delta = (d) => ({ choices: [{ delta: d }] });

test("chronologie : une puce d'outil hébergé garde sa place, avant le tour de la page qui la suit ; des positions qui ne tiennent plus → repli", () => {
  const m = { content: "", reasoning: "", tools: [], sources: [] };
  m.reasoning += "je cherche. ";
  m.content += "Je cherche.";
  take(delta({ x_hosted_tool: { id: "web", name: "web_search", status: "done" } }), m);
  m.step = { content: "Je cherche.", calls: [], queue: [{ id: "a", name: "read_artifact", arguments: "{}" }] };
  recordCall(m, chipFor(m, m.step.queue[0]), m.step.queue[0], "ok");
  endStep(m);
  turnOf(m, "fin. ", "Voilà.", "");
  assert.deepEqual(timeline(m).segments.map((s) => s.tools.map((c) => c.id)), [["web"], ["a"], []]);
  // Une réflexion plus courte que ses positions : la découpe repart des
  // textes des tours, la réflexion en tête.
  const short = { ...m, reasoning: "r" };
  const t = timeline(short);
  assert.equal(t.head, "r");
  assert.deepEqual(t.segments.map((s) => [s.content.trim(), s.tools.map((c) => c.id)]),
    [["Je cherche.", ["web", "a"]], ["Voilà.", []]]);
  // Une coupure qui ne tient plus (texte remplacé, réflexion raccourcie) :
  // les tours seuls découpent.
  const stale = { ...m, cuts: [{ contentEnd: 99, reasoningEnd: 0, toolsEnd: 1 }] };
  assert.deepEqual(timeline(stale).segments.map((s) => s.tools.map((c) => c.id)), [["web", "a"], []]);
  // Une réponse non diffusée remplace tout le texte : ni les positions ni
  // les textes des tours ne tiennent, le rendu d'un seul tenant.
  const replaced = { ...m, content: "Une réponse entièrement remplacée." };
  assert.deepEqual(timeline(replaced).segments.map((s) => [s.content, s.tools.length]),
    [["Une réponse entièrement remplacée.", 2]]);
});

test("chronologie : les outils hébergés d'un même tour de la page s'affichent entre la réflexion qui les appelle et ce qui suit", () => {
  // Un tour de la page (device_context), puis le proxy enchaîne seul deux
  // recherches et la réponse : tout arrive dans le dernier tour de la page.
  const m = { content: "", reasoning: "", tools: [], sources: [] };
  turnOf(m, "l'heure. ", "", "dev");
  take(delta({ reasoning_content: "je cherche la version. " }), m);
  take(delta({ x_hosted_tool: { id: "w1", name: "web_search", status: "running" } }), m);
  take(delta({ x_hosted_tool: { id: "w2", name: "web_search", status: "running" } }), m);
  take(delta({ x_hosted_tool: { id: "w1", status: "done" } }), m);
  take(delta({ x_hosted_tool: { id: "w2", status: "done" } }), m);
  take(delta({ reasoning_content: "je peux répondre. " }), m);
  take(delta({ content: "Chrome 158 est à jour." }), m);
  assert.deepEqual(timeline(m).segments.map((s) => [s.reasoning, s.content, s.tools.map((c) => c.id)]), [
    ["l'heure. ", "", ["dev"]],
    ["je cherche la version. ", "", ["w1", "w2"]],
    ["je peux répondre. ", "Chrome 158 est à jour.", []],
  ]);
  // Sans tour de la page du tout, la coupure vaut aussi.
  const solo = { content: "", reasoning: "", tools: [], sources: [] };
  take(delta({ content: "Je cherche." }), solo);
  take(delta({ x_hosted_tool: { id: "w", name: "web_search", status: "done" } }), solo);
  take(delta({ content: " Trouvé." }), solo);
  assert.deepEqual(timeline(solo).segments.map((s) => [s.content, s.tools.map((c) => c.id)]),
    [["Je cherche.", ["w"]], [" Trouvé.", []]]);
});

test("un appel d'outil hébergé fini se dit (onHosted) : le panneau de son module se relit", () => {
  const m = { content: "", reasoning: "", tools: [], sources: [] };
  const seen = [];
  for (const status of ["running", "done"]) {
    take(delta({ x_hosted_tool: { id: "m", name: "memory", status } }), m, { onHosted: (name) => seen.push(name) });
  }
  assert.deepEqual(seen, ["memory"]);
});
