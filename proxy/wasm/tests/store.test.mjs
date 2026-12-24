// L'enregistrement des conversations (web/static/chat/store.js), avec le
// vrai Vue et un proxy simulé (fetch) : ce qui est mémorisé comme
// enregistré est ce qui est parti, et une révision dépassée suspend
// l'enregistrement au lieu d'écraser l'autre onglet.
import { test } from "vitest";
import assert from "node:assert/strict";
import { listeners } from "./setup.mjs";

// Le proxy simulé : la dernière version gardée et sa révision, par id.
const server = new Map();
const puts = [];
let gate = null;                     // une promesse qui retient le PUT
const busy = new Set();              // les conversations où une tâche longue court
globalThis.fetch = async (url, opts = {}) => {
  const json = (status, body, headers = {}) => ({ ok: status < 400, status, headers, json: async () => body });
  const m = String(url).match(/^\/ui\/conversations\/([^?]+)$/);
  if (opts.method === "PUT" && m) {
    puts.push({ id: m[1], body: opts.body, ifMatch: opts.headers["if-match"], keepalive: opts.keepalive });
    if (gate) await gate;
    if (busy.has(m[1])) return json(409, { error: { message: "tâche en cours", type: "task_running" } });
    const cur = server.get(m[1]);
    const rev = cur ? cur.rev : 0;
    if (opts.headers["if-match"] !== undefined && Number(opts.headers["if-match"]) !== rev) {
      return json(409, { error: { message: "conversation modifiée ailleurs" } });
    }
    server.set(m[1], { doc: JSON.parse(opts.body), rev: rev + 1 });
    return json(200, { id: m[1], saved: true, rev: rev + 1 });
  }
  if (opts.method === "PATCH" && m) {          // le titre seul, même pendant une tâche
    const cur = server.get(m[1]);
    if (!cur) return json(404, { error: { message: "inconnue" } });
    server.set(m[1], { doc: { ...cur.doc, title: JSON.parse(opts.body).title }, rev: cur.rev + 1 });
    return json(200, { id: m[1], rev: cur.rev + 1 });
  }
  if ((!opts.method || opts.method === "GET") && m) {
    const cur = server.get(m[1]);
    return cur ? json(200, { ...cur.doc, rev: cur.rev }) : json(404, { error: { message: "inconnue" } });
  }
  if (String(url).startsWith("/ui/conversations?")) {
    return json(200, { data: [], next: null, usage: { conversations: 0 } });
  }
  return json(404, {});
};

const { ChatStore: S } = await import("../../llm_proxy/ui/web/static/chat/store.js");
const tick = () => new Promise((r) => setTimeout(r, 0));

await S.open("k");
S.newConv();
const conv = S.state.convs.find((c) => c.id === S.state.currentId);
conv.messages.push({ role: "user", content: "un" });

test("un changement pendant l'envoi n'est pas marqué enregistré", async () => {
  let open;
  gate = new Promise((r) => { open = r; });
  const first = S.persist();
  await tick();
  conv.messages.push({ role: "assistant", content: "deux" });   // pendant le PUT
  open();
  gate = null;
  await first;
  await S.persist();
  const last = JSON.parse(puts.at(-1).body);
  assert.equal(last.messages.length, 2, "le second état est reparti");
  assert.equal(server.get(conv.id).doc.messages.length, 2);
  assert.equal(server.get(conv.id).rev, 2);
  assert.equal(puts.at(-1).ifMatch, "1");                       // appuyé sur la révision rendue
  assert.equal("rev" in last, false);
});

test("une révision dépassée suspend l'enregistrement ; reprendre l'autre version", async () => {
  // Un autre onglet enregistre par-dessus.
  server.set(conv.id, { doc: { ...server.get(conv.id).doc, title: "ailleurs" }, rev: 7 });
  conv.messages.push({ role: "user", content: "trois" });
  await S.persist();
  assert.deepEqual(S.state.conflict, { id: conv.id, title: conv.title });
  const n = puts.length;
  conv.messages.push({ role: "user", content: "quatre" });
  await S.persist();
  assert.equal(puts.length, n, "rien ne part pendant le conflit");
  await assert.rejects(S.saveNow(conv), { type: "conflict" }, "qui l'attend sait pourquoi");
  await S.resolveConflict("reload");
  assert.equal(S.state.conflict, null);
  const now = S.state.convs.find((c) => c.id === conv.id);
  assert.equal(now.title, "ailleurs");
  assert.equal(now.stub, undefined);
  now.messages.push({ role: "user", content: "cinq" });
  await S.persist();
  assert.equal(puts.at(-1).ifMatch, "7");
  assert.equal(server.get(conv.id).rev, 8);
});

test("garder celle-ci : enregistrée sans contrôle", async () => {
  const c = S.state.convs.find((x) => x.id === conv.id);
  server.set(conv.id, { doc: server.get(conv.id).doc, rev: 20 });
  c.messages.push({ role: "user", content: "six" });
  await S.persist();
  assert.ok(S.state.conflict);
  await S.resolveConflict("overwrite");
  assert.equal(S.state.conflict, null);
  assert.equal(puts.at(-1).ifMatch, undefined);
  assert.equal(server.get(conv.id).rev, 21);
  assert.equal(server.get(conv.id).doc.messages.at(-1).content, "six");
});

test("page cachée : l'enregistrement part en keepalive", async () => {
  const c = S.state.convs.find((x) => x.id === conv.id);
  c.messages.push({ role: "user", content: "sept" });
  await tick();                      // le watcher pose le délai
  document.visibilityState = "hidden";
  listeners.visibilitychange();
  document.visibilityState = "visible";
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(puts.at(-1).keepalive, true);
});

test("pendant une tâche longue, un changement d'ici n'est pas gardé : la version du proxy revient", async () => {
  const c = S.state.convs.find((x) => x.id === conv.id);
  const before = server.get(conv.id);
  busy.add(conv.id);
  try {
    c.messages.push({ role: "user", content: "pendant la tâche" });
    await S.persist();
    assert.equal(S.state.conflict, null, "pas un conflit entre onglets");
    assert.match(S.state.storageWarning, /tâche longue/);
    const now = S.state.convs.find((x) => x.id === conv.id);
    assert.deepEqual(now.messages, before.doc.messages);
  } finally { busy.delete(conv.id); }
});

test("pendant une tâche longue, le titre changé est gardé, sans le reste", async () => {
  const c = S.state.convs.find((x) => x.id === conv.id);
  const messages = server.get(conv.id).doc.messages;
  busy.add(conv.id);
  try {
    c.title = "Renommée pendant la tâche";
    await S.persist();
    assert.equal(server.get(conv.id).doc.title, "Renommée pendant la tâche");
    assert.equal(S.state.storageWarning, "", "rien d'autre n'était changé");
    const now = S.state.convs.find((x) => x.id === conv.id);
    now.title = "Encore";
    now.messages.push({ role: "user", content: "pendant la tâche" });
    await S.persist();
    assert.equal(server.get(conv.id).doc.title, "Encore");
    assert.deepEqual(server.get(conv.id).doc.messages, messages, "le message, lui, n'est pas gardé");
    assert.match(S.state.storageWarning, /tâche longue/);
  } finally { busy.delete(conv.id); }
});

test("saveNow enregistre une conversation encore vide, et dit son échec", async () => {
  const c = S.newConv();
  const fresh = S.state.convs.find((x) => x.id === (c ? c.id : S.state.currentId));
  await S.saveNow(fresh);
  assert.deepEqual(server.get(fresh.id).doc.messages, []);
  busy.add(fresh.id);
  try {
    fresh.messages.push({ role: "user", content: "pendant la tâche" });
    await assert.rejects(S.saveNow(fresh));
  } finally { busy.delete(fresh.id); }
});
