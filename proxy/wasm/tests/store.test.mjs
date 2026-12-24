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
let next = null;                     // où commence la suivante
const offsets = [];                  // les pages demandées
let patching = null;                 // une promesse qui retient le PATCH
let listing = null;                  // une promesse qui retient une page déjà lue du menu
let gate = null;                     // une promesse qui retient le PUT
const busy = new Set();              // les conversations où une tâche longue court
let reading = () => {};              // ce qui arrive ici pendant une lecture
let copied = async () => null;       // la réponse à une demande de copie : son résumé, ou null (refusée)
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
  const copy = String(url).match(/^\/ui\/conversations\/([^/]+)\/copy$/);
  if (copy) {
    const made = await copied(copy[1], JSON.parse(opts.body).until);
    return made ? json(200, made) : json(507, { error: { message: "plus de place" } });
  }
  if (opts.method === "PATCH" && m) {          // le titre seul, même pendant une tâche ; ou l'épingle
    if (patching) await patching;
    const cur = server.get(m[1]);
    if (!cur) return json(404, { error: { message: "inconnue" } });
    const { pinned } = JSON.parse(opts.body);
    if (pinned !== undefined) { cur.pinned = pinned; return json(200, { id: m[1], rev: cur.rev }); }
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
    offsets.push(Number(new URLSearchParams(String(url).split("?")[1]).get("offset")));
    const read = { data: page, next, usage: { conversations: 0 } };
    if (listing) await listing;
    return json(200, read);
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
    await assert.rejects(S.saveNow(fresh), /n'est pas enregistrée/);
  } finally { busy.delete(fresh.id); }
  replies.say(fresh.id, "File en pause.");
  server.get(fresh.id).rev = 50;
  const back = S.state.convs.find((x) => x.id === fresh.id);      // la version du proxy, relue
  back.messages.push({ role: "user", content: "encore" });
  await assert.rejects(S.saveNow(back), { type: "conflict", message: /n'est pas enregistrée/ }, "pas la ligne d'état du moment");
  await S.resolveConflict("reload");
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
  assert.deepEqual([S.state.convs.some((x) => x.id === c.id), S.state.storageWarning, replies.said(c.id)], [false, "", ""]);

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

  // Refusée, puis plus rien à enregistrer d'elle : l'avertissement s'en va.
  S.newConv();
  const empty = S.current.value;
  refused.add(empty.id);
  await assert.rejects(S.saveNow(empty), /plus de place/);
  assert.match(S.state.storageWarning, /plus de place/);
  refused.clear();
  made[0].messages.push({ role: "user", content: "suite" });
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

test("une conversation épinglée reste en tête du menu, sans devenir celle qui s'ouvre d'elle-même", async () => {
  await S.persist();
  page = [{ id: "vieille", title: "vieille", created: 1, updated: 1, count: 2, rev: 1, pinned: true }];
  await S.sync();
  assert.equal(S.sorted.value[0].id, "vieille", "épinglée ailleurs");
  const a = fresh("neuve");
  a.updated = Date.now() + 1000;
  await S.pin(a);
  assert.equal(server.get(a.id).pinned, true, "enregistrée d'abord : le proxy la connaît");
  assert.deepEqual(S.sorted.value.slice(0, 2).map((c) => c.id), [a.id, "vieille"], "la plus récente des épinglées d'abord");
  const puts0 = puts.length;
  await S.pin(a);
  assert.deepEqual([server.get(a.id).pinned, S.state.pins[a.id], puts.length], [false, false, puts0], "sans nouvelle version");
  server.delete(a.id);
  await S.pin(a);
  assert.deepEqual([S.state.pins[a.id], /« neuve » n'est pas épinglée/.test(S.state.storageWarning)], [false, true]);
  S.remove(a.id);
  S.remove(a.id);
  assert.notEqual(S.state.currentId, "vieille", "supprimée : la plus récente s'affiche");
  S.state.storageWarning = "";
  page = [];
});

test("une conversation dupliquée s'affiche, sauf si une autre l'est entre-temps ; un refus se dit", async () => {
  await S.persist();
  const c = fresh("mère");
  c.messages.push({ id: "r1", role: "assistant", content: "oui" });
  const asked = [];
  const made = (id) => {
    server.set(id, { doc: { id, title: id, created: 1, updated: 2, tools: [], messages: [{ role: "user", content: "?" }] }, rev: 1 });
    return { id, title: id, created: 1, updated: 2, count: 1, rev: 1, pinned: false };
  };
  copied = async (id, until) => {
    asked.push([id, until, server.get(id).doc.messages.length]);
    return made("fille");
  };
  const total = S.state.total;
  await S.duplicate(c, "r1");
  assert.deepEqual(asked, [[c.id, "r1", 2]], "enregistrée avant d'être copiée");
  assert.deepEqual([S.state.currentId, S.state.total], ["fille", total + 1]);

  S.select(c.id);
  let open;
  copied = () => new Promise((r) => { open = () => r(made("autre fille")); });
  const copying = S.duplicate(c, "r1");
  await vi.waitFor(() => assert.ok(open));
  await S.duplicate(c, "r1");                      // un second clic : une seule copie
  S.select("fille");
  open();
  await copying;
  assert.equal(S.state.currentId, "fille", "l'utilisateur est passé ailleurs");
  assert.ok(S.sorted.value.some((x) => x.id === "autre fille"), "au menu");

  copied = async () => null;
  await S.duplicate(c, "r1");
  assert.match(S.state.storageWarning, /« mère » n'est pas copiée : plus de place/);
  assert.equal(S.state.copying, false);
  S.state.storageWarning = "";
});

test("une épingle : une réponse en cours ne l'empêche pas, un autre onglet la retire", async () => {
  await S.persist();
  const a = fresh("a");
  await S.persist();
  await S.pin(a);

  // Jamais enregistrée, et sa réponse s'écrit pendant l'envoi.
  const b = fresh("b");
  let open;
  gate = new Promise((r) => { open = r; });
  const pinning = S.pin(b);
  await vi.waitFor(() => assert.equal(puts.at(-1).id, b.id));
  b.messages.push({ role: "assistant", content: "un mot de plus" });
  open();
  gate = null;
  await pinning;
  assert.deepEqual([S.state.pins[b.id], S.state.storageWarning], [true, ""]);

  const line = (id, pinned) => ({ id, title: id, created: 1, updated: 1, count: 1, rev: 1, pinned });
  await S.persist();
  page = [line("p", true)];
  next = 1;
  await S.sync();
  assert.deepEqual([S.state.pins[a.id], S.state.pins.p], [true, true], "la page n'a que des épinglées : la suite en a peut-être");
  page = [line("p", true), line("q", false)];
  await S.sync();
  assert.deepEqual([S.state.pins[a.id], S.state.pins.p], [false, true]);
  // Une liste lue avant l'épingle, arrivée après : elle ne la retire pas.
  listing = new Promise((r) => { open = r; });
  const syncing = S.sync();
  await S.pin(a);
  open();
  listing = null;
  await syncing;
  assert.equal(S.state.pins[a.id], true);
  page = [];
  next = null;
});

test("une conversation désépinglée ou supprimée ne fait sauter aucune ligne du menu", async () => {
  const a = fresh("a"), b = fresh("b");
  await S.persist();
  await S.pin(a);
  S.state.more = 40;
  await S.pin(a);
  await S.loadMore();
  assert.equal(offsets.at(-1), 39);
  S.state.more = 40;
  S.remove(b.id);
  S.remove(b.id);
  await S.loadMore();
  assert.equal(offsets.at(-1), 39);
});

test("la recherche distingue ce qu'elle trouve de la conversation affichée, gardée au menu", async () => {
  const a = fresh("tarte aux pommes"), b = fresh("autre sujet");
  await S.persist();
  S.state.query = "tarte";
  assert.deepEqual(S.filtered.value.filter((c) => c === a || c === b).length, 2);
  assert.deepEqual([S.matches(a), S.matches(b)], [true, false]);
  S.state.query = "";
  assert.equal(S.matches(b), true);
});

test("un autre compte entre-temps : ni la copie ni l'épingle du précédent n'y entrent", async () => {
  const c = fresh("d'un autre");
  await S.persist();
  let open;
  copied = () => new Promise((r) => { open = () => r({ id: "chez l'autre", title: "x", created: 1, updated: 1, count: 1, rev: 1, pinned: false }); });
  const copying = S.duplicate(c, "r1");
  await vi.waitFor(() => assert.ok(open));
  let pinned;
  patching = new Promise((r) => { pinned = r; });
  const pinning = S.pin(c);
  await S.open("autre compte");
  const total = S.state.total;
  open();
  pinned();
  patching = null;
  await Promise.all([copying, pinning]);
  assert.deepEqual([S.state.total, S.state.pins[c.id], S.state.copying, S.state.storageWarning], [total, undefined, false, ""]);
  assert.ok(!S.state.convs.some((x) => x.id === "chez l'autre"));

  copied = async () => null;
  const refusedCopy = S.duplicate(fresh("e"), "r1");
  await S.open("k");
  await refusedCopy;
  assert.equal(S.state.storageWarning, "", "un refus non plus");
});
