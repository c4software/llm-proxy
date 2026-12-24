// L'enregistrement des conversations (web/static/chat/store.js), avec le
// vrai Vue et un proxy simulé (fetch) : ce qui est mémorisé comme
// enregistré est ce qui est parti, et une révision dépassée suspend
// l'enregistrement au lieu d'écraser l'autre onglet.
import { test, vi } from "vitest";
import assert from "node:assert/strict";
import { listeners } from "./setup.mjs";

// Le proxy simulé : la dernière version gardée et sa révision, par id.
const server = new Map();
const puts = [];
const stopped = [];                  // les courses arrêtées
let page = [];                       // la première page du menu
let gate = null;                     // une promesse qui retient le PUT
const busy = new Set();              // les conversations où une tâche longue court
let reading = () => {};              // ce qui arrive ici pendant une lecture
const refused = new Set();           // celles que le proxy refuse de garder
globalThis.fetch = async (url, opts = {}) => {
  const json = (status, body, headers = {}) => ({ ok: status < 400, status, headers, json: async () => body });
  const m = String(url).match(/^\/ui\/conversations\/([^?]+)$/);
  if (opts.method === "PUT" && m) {
    puts.push({ id: m[1], body: opts.body, ifMatch: opts.headers["if-match"], keepalive: opts.keepalive });
    if (gate) await gate;
    if (refused.has(m[1])) return json(507, { error: { message: "plus de place" } });
    if (busy.has(m[1])) return json(409, { error: { message: "tâche en cours", type: "task_running" } });
    const cur = server.get(m[1]);
    const rev = cur ? cur.rev : 0;
    if (opts.headers["if-match"] !== undefined && Number(opts.headers["if-match"]) !== rev) {
      return json(409, { error: { message: "conversation modifiée ailleurs" } });
    }
    server.set(m[1], { doc: JSON.parse(opts.body), rev: rev + 1 });
    return json(200, { id: m[1], saved: true, rev: rev + 1 });
  }
  if (opts.method === "DELETE" && m) { server.delete(m[1]); return json(200, {}); }
  if (opts.method === "PATCH" && m) {          // le titre seul, même pendant une tâche
    const cur = server.get(m[1]);
    if (!cur) return json(404, { error: { message: "inconnue" } });
    server.set(m[1], { doc: { ...cur.doc, title: JSON.parse(opts.body).title }, rev: cur.rev + 1 });
    return json(200, { id: m[1], rev: cur.rev + 1 });
  }
  if ((!opts.method || opts.method === "GET") && m) {
    const cur = server.get(m[1]);
    reading(m[1]);
    return cur ? json(200, structuredClone({ ...cur.doc, rev: cur.rev })) : json(404, { error: { message: "inconnue" } });
  }
  const run = String(url).match(/^\/ui\/chat\/runs\/([^/]+)\/stop$/);
  if (run) { stopped.push(run[1]); return json(200, {}); }
  if (String(url).startsWith("/ui/conversations?")) {
    return json(200, { data: page, next: null, usage: { conversations: 0 } });
  }
  return json(404, {});
};

const { ChatStore: S } = await import("../../llm_proxy/ui/web/static/chat/store.js");
const replies = await import("../../llm_proxy/ui/web/static/chat/replies.js");
const tick = () => new Promise((r) => setTimeout(r, 0));

await S.open("k");
S.newConv();
const conv = S.state.convs.find((c) => c.id === S.state.currentId);
conv.messages.push({ role: "user", content: "un" });

// Une conversation neuve, un message dedans.
function fresh(title) {
  S.newConv();
  const c = S.current.value;
  Object.assign(c, { title, messages: [{ role: "user", content: title }] });
  return c;
}
// La page cachée, ses envois partis ; puis montrée.
async function hide() {
  await tick();                      // le watcher pose le délai
  document.visibilityState = "hidden";
  listeners.visibilitychange();
  document.visibilityState = "visible";
  await tick();
}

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
  assert.deepEqual(S.conflict.value, { id: conv.id, title: conv.title });
  const n = puts.length;
  conv.messages.push({ role: "user", content: "quatre" });
  await S.persist();
  assert.equal(puts.length, n, "rien ne part pendant le conflit");
  await assert.rejects(S.saveNow(conv), { type: "conflict" }, "qui l'attend sait pourquoi");
  await S.resolveConflict("reload");
  assert.equal(S.conflict.value, null);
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
  assert.ok(S.conflict.value);
  await S.resolveConflict("overwrite");
  assert.equal(S.conflict.value, null);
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
    assert.equal(S.conflict.value, null, "pas un conflit entre onglets");
    assert.match(replies.said(conv.id), /tâche longue/, "dit dans la conversation");
    const now = S.state.convs.find((x) => x.id === conv.id);
    assert.deepEqual(now.messages, before.doc.messages);
    // L'enregistrement d'une autre ne l'efface pas.
    const other = fresh("autre");
    await S.persist();
    assert.match(replies.said(conv.id), /tâche longue/);
    S.state.currentId = conv.id;
    S.remove(other.id);
    S.remove(other.id);
  } finally { busy.delete(conv.id); }
});

test("pendant une tâche longue, le titre changé est gardé, sans le reste", async () => {
  const c = S.state.convs.find((x) => x.id === conv.id);
  const messages = server.get(conv.id).doc.messages;
  busy.add(conv.id);
  replies.say(conv.id, "");
  try {
    c.title = "Renommée pendant la tâche";
    await S.persist();
    assert.equal(server.get(conv.id).doc.title, "Renommée pendant la tâche");
    assert.deepEqual([S.state.storageWarning, replies.said(conv.id)], ["", ""], "rien d'autre n'était changé");
    const now = S.state.convs.find((x) => x.id === conv.id);
    now.title = "Encore";
    now.messages.push({ role: "user", content: "pendant la tâche" });
    await S.persist();
    assert.equal(server.get(conv.id).doc.title, "Encore");
    assert.deepEqual(server.get(conv.id).doc.messages, messages, "le message, lui, n'est pas gardé");
    assert.match(replies.said(conv.id), /tâche longue/);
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
    await assert.rejects(S.saveNow(fresh), /tâche longue/);
  } finally { busy.delete(fresh.id); }
  replies.say(fresh.id, "");
});

test("une réponse continue quand une autre conversation est affichée ; supprimée ou incognito quittée, elle s'arrête", async () => {
  const flush = () => S.persist().then(tick);
  const open = (id) => { S.select(id); return S.state.convs.find((c) => c.id === id); };
  const a = open(conv.id);
  const ctrl = replies.begin(a.id, "en cours");
  replies.follow(a.id, "course1");
  S.newConv();
  const b = S.current.value;
  await tick();
  assert.notEqual(b.id, a.id);
  assert.deepEqual([replies.busy(a.id), replies.busy(b.id), ctrl.signal.aborted, replies.said(b.id)], [true, false, false, ""]);
  replies.flag(a.id, "done");
  open(a.id);
  await tick();
  assert.equal(replies.news(a.id), "", "ouverte : vue");

  // Une version plus récente du proxy n'est pas adoptée par-dessus la réponse en cours.
  await flush();
  const newer = server.get(a.id);
  server.set(a.id, { doc: { ...newer.doc, title: "Ailleurs" }, rev: newer.rev + 1 });
  page = [{ id: a.id, title: a.title, created: 1, updated: 2, count: 1, rev: newer.rev + 1 }];
  await S.sync();
  assert.notEqual(S.state.convs.find((c) => c.id === a.id).title, "Ailleurs");
  replies.end(a.id);
  await S.sync();
  assert.equal(S.state.convs.find((c) => c.id === a.id).title, "Ailleurs", "finie : adoptée");

  const again = replies.begin(a.id);
  replies.follow(a.id, "course2");
  S.remove(a.id);
  S.remove(a.id);
  assert.deepEqual([again.signal.aborted, replies.busy(a.id)], [true, false]);
  S.newConv(true);
  const secret = S.current.value, hidden = replies.begin(secret.id);
  await tick();
  open(b.id);
  await tick();
  assert.equal(hidden.signal.aborted, true);
  assert.ok(!S.state.convs.some((c) => c.id === secret.id));
  assert.deepEqual(stopped, ["course2"], "la course du proxy aussi");
});

test("une réponse qui commence est enregistrée aussitôt, sa course avec ; page cachée, toutes les conversations partent", async () => {
  await S.persist();      // rien d'avant n'attend
  vi.useFakeTimers();
  try {
    S.newConv();
    const a = S.current.value;
    a.messages.push({ role: "user", content: "question" });
    S.newConv();
    const b = S.current.value;
    b.messages.push({ role: "user", content: "autre" });
    for (const c of [a, b]) replies.begin(c.id);
    a.messages.push({ role: "assistant", content: "", run: "course3" });
    await vi.advanceTimersByTimeAsync(1000);
    assert.equal(server.get(a.id)?.doc.messages[1].run, "course3", "un rechargement la retrouve");

    for (const c of [a, b]) c.messages.at(-1).content = "la suite";
    await vi.advanceTimersByTimeAsync(1000);
    const before = puts.length;
    document.visibilityState = "hidden";
    let open;
    gate = new Promise((r) => { open = r; });     // la page se ferme : rien n'attend une réponse
    listeners.visibilitychange();
    await vi.advanceTimersByTimeAsync(0);
    const sent = puts.slice(before);
    open();
    gate = null;
    await vi.advanceTimersByTimeAsync(0);
    assert.deepEqual([sent.map((p) => p.id).sort(), sent.every((p) => p.keepalive)], [[a.id, b.id].sort(), true]);
    for (const c of [a, b]) replies.end(c.id);
  } finally { document.visibilityState = "visible"; vi.useRealTimers(); }
});

test("deux conflits à la fois : chacun attend son choix, celui de la conversation affichée d'abord", async () => {
  const [a, b] = ["ca", "cb"].map((id) => {
    S.newConv();
    const c = S.current.value;
    c.messages.push({ role: "user", content: id });
    return c;
  });
  await S.persist();
  for (const c of [a, b]) {
    server.set(c.id, { doc: { ...server.get(c.id).doc, title: "ailleurs" }, rev: 9 });
    c.messages.push({ role: "user", content: "ici" });
  }
  await S.persist();
  const n = puts.length;
  await S.persist();
  assert.equal(puts.length, n, "aucune des deux ne repart avant le choix");
  S.select(a.id);
  assert.equal(S.conflict.value.id, a.id);
  await S.resolveConflict("overwrite");
  assert.equal(server.get(a.id).doc.messages.at(-1).content, "ici");
  assert.equal(S.conflict.value.id, b.id, "l'autre attend toujours");
  await S.resolveConflict("reload");
  assert.deepEqual([S.conflict.value, S.state.convs.find((c) => c.id === b.id).title], [null, "ailleurs"]);
});

test("une conversation supprimée pendant un envoi qu'une tâche longue fait refuser ne revient pas", async () => {
  await S.persist();
  const c = fresh("prise");
  await S.persist();
  c.messages.push({ role: "user", content: "encore" });
  let open;
  gate = new Promise((r) => { open = r; });
  busy.add(c.id);
  const first = S.persist();
  await tick();
  S.remove(c.id);
  S.remove(c.id);
  open();
  gate = null;
  await first;
  busy.delete(c.id);
  await tick();
  assert.deepEqual([S.state.convs.some((x) => x.id === c.id), server.has(c.id), replies.said(c.id)], [false, false, ""]);
});

test("une conversation supprimée emporte son avertissement, et ne revient pas d'une relecture en cours", async () => {
  await S.persist();
  const c = fresh("refusée");
  refused.add(c.id);
  await S.persist();
  assert.match(S.state.storageWarning, /« refusée »/);
  refused.clear();
  await S.persist();
  refused.add(c.id);
  c.messages.push({ role: "user", content: "encore" });
  await S.persist();
  const read = S.reload(c.id);       // la relecture part, la suppression la devance
  S.remove(c.id);
  S.remove(c.id);
  assert.equal(S.state.storageWarning, "");
  assert.equal(await read, "");
  refused.clear();
  assert.equal(S.state.convs.some((x) => x.id === c.id), false);
});

test("une conversation supprimée ou relue pendant son envoi : la réponse de l'envoi ne la concerne plus", async () => {
  await S.persist();
  const c = fresh("prise puis supprimée");
  await S.persist();
  c.messages.push({ role: "user", content: "perdu" });
  busy.add(c.id);
  reading = (id) => { if (id === c.id) { S.remove(id); S.remove(id); } };
  await S.persist();
  reading = () => {};
  busy.delete(c.id);
  assert.deepEqual([S.state.convs.some((x) => x.id === c.id), S.state.storageWarning], [false, ""]);

  // Relue : l'envoi réussi n'est pas ce que montre l'onglet ; refusé, le conflit est déjà tranché.
  for (const elsewhere of [false, true]) {
    const d = fresh("relue");
    await S.persist();
    d.messages.push({ role: "user", content: "envoyé" });
    let open;
    gate = new Promise((r) => { open = r; });
    const first = S.persist();
    await tick();
    if (elsewhere) server.set(d.id, { doc: { ...structuredClone(server.get(d.id).doc), title: "ailleurs" }, rev: 2 });
    await S.reload(d.id);
    open();
    gate = null;
    await first;
    assert.equal(S.conflict.value, null, `ailleurs : ${elsewhere}`);
    await S.persist();
    assert.equal(server.get(d.id).doc.messages.length, elsewhere ? 1 : 2, "elle n'écrase pas en silence ce qui est parti");
  }
});

test("page cachée pendant un envoi : rien n'est oublié, et aucun échec n'est effacé", async () => {
  await S.persist();
  const a = fresh("en vol"), b = fresh("demandée");
  await S.persist();
  let open;
  gate = new Promise((r) => { open = r; });
  busy.add(a.id);
  a.messages.push({ role: "user", content: "perdu" });
  const first = S.persist();
  await tick();
  b.messages.push({ role: "user", content: "deux" });
  await tick();
  S.persist();                       // attend son tour : plus de délai en cours
  const before = puts.length;
  await hide();
  assert.deepEqual(puts.slice(before).map((p) => p.id), [b.id], "elle part sans attendre son tour");
  b.messages.push({ role: "user", content: "trois" });     // pendant son envoi
  const kept = S.saveNow(b);
  open();
  gate = null;
  await Promise.all([first, kept]);
  busy.delete(a.id);
  assert.equal(server.get(b.id).doc.messages.length, 3, "ce qui a changé pendant l'envoi repart");
  assert.match(replies.said(a.id), /tâche longue/);
});

test("page cachée : celle qui attend son tour dans la tournée part aussi", async () => {
  await S.persist();
  const a = fresh("première"), b = fresh("seconde");
  await tick();                      // le délai posé, que la tournée remplace
  let open;
  gate = new Promise((r) => { open = r; });
  const before = puts.length;
  const all = S.persist();
  await tick();
  assert.equal(puts.length, before + 1, "une à la fois");
  await hide();
  assert.deepEqual(puts.slice(before).map((p) => p.id).sort(), [a.id, b.id].sort());
  open();
  gate = null;
  await all;
  assert.equal(puts.length, before + 2, "ni oubliée, ni envoyée deux fois");
});

test("ce qui change dans une conversation pendant son envoi repart après lui, jamais en même temps", async () => {
  await S.persist();
  const c = fresh("deux fois");
  const hold = () => { let open; gate = new Promise((r) => { open = r; }); return () => { open(); gate = null; }; };
  let release = hold();
  const first = S.persist();
  await tick();
  c.messages.push({ role: "user", content: "deux" });
  const before = puts.length;
  await hide();
  assert.equal(puts.length, before, "envoi en vol, page cachée");
  release();
  await first;
  assert.equal(server.get(c.id).doc.messages.length, 2);

  c.messages.push({ role: "user", content: "trois" });
  release = hold();
  await hide();                      // cette fois, l'envoi est celui de la page cachée
  c.messages.push({ role: "user", content: "quatre" });
  await hide();                      // cachée de nouveau avant la réponse
  assert.equal(puts.length, before + 2);
  release();
  for (let i = 0; i < 5; i++) await tick();
  assert.equal(puts.length, before + 3, "sans qu'il faille un autre changement");
  assert.deepEqual([server.get(c.id).doc.messages.length, S.conflict.value], [4, null]);
});

test("pendant un envoi : la page cachée envoie les autres conversations ; une conversation supprimée ne revient pas", async () => {
  await S.persist();
  S.newConv();
  const a = S.current.value;
  a.messages.push({ role: "user", content: "en vol" });
  let open;
  gate = new Promise((r) => { open = r; });
  const first = S.persist();
  await tick();
  S.newConv();
  const b = S.current.value;
  b.messages.push({ role: "user", content: "en attente" });
  await tick();                      // le watcher pose le délai
  const before = puts.length;
  document.visibilityState = "hidden";
  listeners.visibilitychange();
  document.visibilityState = "visible";
  await tick();
  assert.deepEqual(puts.slice(before).map((p) => [p.id, p.keepalive]), [[b.id, true]], "celle en vol n'est pas envoyée deux fois");
  S.remove(a.id);
  S.remove(a.id);
  open();
  gate = null;
  await first;
  await S.persist().then(tick);
  assert.deepEqual([server.has(a.id), server.has(b.id)], [false, true]);
});

test("un enregistrement réussi n'efface pas l'échec d'un autre", async () => {
  await S.persist();
  const made = ["x", "y"].map((title) => {
    S.newConv();
    const c = S.current.value;
    Object.assign(c, { title, messages: [{ role: "user", content: title }] });
    return c;
  });
  refused.add(made[0].id).add(made[1].id);
  await S.persist();
  assert.ok(/« x »/.test(S.state.storageWarning) && /« y »/.test(S.state.storageWarning), S.state.storageWarning);
  refused.delete(made[1].id);
  await S.persist();
  assert.ok(/« x »/.test(S.state.storageWarning) && !/« y »/.test(S.state.storageWarning), S.state.storageWarning);
  refused.clear();
  await S.persist();
  assert.equal(S.state.storageWarning, "");
});

test("une tâche longue prend la conversation pendant sa réponse : la réponse d'ici s'arrête", async () => {
  await S.persist();
  S.newConv();
  const c = S.current.value;
  c.messages.push({ role: "user", content: "question" });
  await S.persist();
  const reply = replies.begin(c.id);
  busy.add(c.id);
  try {
    c.messages.push({ role: "assistant", content: "à mi-chemin" });
    await S.persist();
    assert.deepEqual([reply.signal.aborted, S.holds(c)], [true, false], "la version du proxy la remplace");
  } finally { busy.delete(c.id); replies.end(c.id); }
});
