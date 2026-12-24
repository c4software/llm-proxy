// Les courses du chat (chat/runs.js) : la lecture d'une réponse que le
// réseau coupe reprend après le dernier événement lu, sans doublon ; un
// arrêt ou une erreur de la page ne se relancent pas ; une course que le
// proxy ne garde plus est perdue, pas relue.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";

const runs = await import("../../llm_proxy/ui/web/static/chat/runs.js");

const enc = new TextEncoder();
const event = (n, content) => `data: ${JSON.stringify({ choices: [{ index: 0, delta: { content } }] })}\nid: ${n}\n\n`;
const done = (n) => `data: [DONE]\nid: ${n}\n\n`;

// Une réponse SSE qui rend `parts`, puis se coupe (erreur réseau) si `cut`.
function sse(parts, cut = false) {
  const left = [...parts];
  return new Response(new ReadableStream({
    pull(c) {
      if (left.length) c.enqueue(enc.encode(left.shift()));
      else if (cut) c.error(new TypeError("network error"));
      else c.close();
    },
  }), { status: 200, headers: { "content-type": "text/event-stream" } });
}

// fetch remplacé : les URL demandées, et la réponse de chaque appel.
function stubFetch(replies) {
  const asked = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url) => {
    asked.push(url);
    const next = replies.shift();
    if (next instanceof Error) throw next;
    return next;
  };
  return { asked, restore: () => { globalThis.fetch = real; } };
}

const live = () => ({ content: "", reasoning: "", tools: [], sources: [] });
const opts = (extra = {}) => ({ window: 60_000, wait: async () => {}, ...extra });

test("une lecture coupée reprend après le dernier événement lu, sans doublon", async () => {
  const f = stubFetch([
    new TypeError("Failed to fetch"),                      // premier rebranchement : réseau encore coupé
    sse([event(2, "trois "), event(3, "quatre."), done(4)]),
  ]);
  try {
    const m = live();
    const retries = [];
    const got = await runs.read("r1", sse([event(0, "un "), event(1, "deux ")], true), m, {},
                                opts({ onRetry: (n) => retries.push(n) }));
    assert.deepEqual(got, { done: true, finish: "", lost: false, seen: true });
    assert.equal(m.content, "un deux trois quatre.");
    assert.deepEqual(f.asked, ["/ui/chat/runs/r1?after=1", "/ui/chat/runs/r1?after=1"]);
    assert.deepEqual(retries, [1, 2, 0], "0 : rebranché");
  } finally { f.restore(); }
});

test("une course que le proxy ne garde plus est perdue ; le contenu lu reste", async () => {
  for (const status of [404, 410]) {
    const f = stubFetch([new Response("{}", { status })]);
    try {
      const m = live();
      const got = await runs.read("r1", sse([event(0, "début")], true), m, {}, opts());
      assert.deepEqual(got, { done: false, finish: "", lost: true, seen: true }, String(status));
      assert.equal(m.content, "début", String(status));
    } finally { f.restore(); }
  }
  // Un POST qui n'a pas abouti, et une course inconnue : rien n'a été lu.
  const f = stubFetch([new Response("{}", { status: 404 })]);
  try {
    assert.deepEqual(await runs.read("r1", null, live(), {}, opts()),
                     { done: false, finish: "", lost: true, seen: false });
  } finally { f.restore(); }
});

test("un refus du proxy (401) ne se retente pas ; un proxy indisponible (503), si", async () => {
  const f = stubFetch([new Response("{}", { status: 503 }), new Response("{}", { status: 401 })]);
  try {
    await assert.rejects(runs.read("r1", null, live(), {}, opts()), { status: 401 });
    assert.equal(f.asked.length, 2);
  } finally { f.restore(); }
});

test("l'arrêt pendant l'attente d'un rebranchement le termine aussitôt", async () => {
  const f = stubFetch([]);
  const stop = new AbortController();
  try {
    const reading = runs.read("r1", sse([event(0, "x")], true), live(), {},
                              { window: 60_000, signal: stop.signal,
                                onRetry: () => queueMicrotask(() => stop.abort()) });
    await assert.rejects(reading, { name: "AbortError" });
    assert.deepEqual(f.asked, []);
  } finally { f.restore(); }
});

test("ni l'arrêt, ni une erreur de la page, ni une coupure au-delà de la garde ne se relancent", async () => {
  const f = stubFetch([]);
  try {
    // Une erreur de la page dans un crochet : levée telle quelle.
    const bug = sse([`data: ${JSON.stringify({ choices: [{ index: 0, delta: { tool_calls: [{ index: 0, function: { name: "x" } }] } }] })}\nid: 0\n\n`]);
    await assert.rejects(runs.read("r1", bug, live(), { calls: [], onCall: () => { throw new TypeError("bug de la page"); } }, opts()),
                         /bug de la page/);
    // L'arrêt (AbortError) : levé, sans rebranchement.
    const stopped = new ReadableStream({ start(c) { c.error(new DOMException("stop", "AbortError")); } });
    await assert.rejects(runs.read("r1", new Response(stopped), live(), {}, opts()), { name: "AbortError" });
    // Au-delà de la garde du proxy : l'erreur réseau remonte.
    let t = 0;
    await assert.rejects(runs.read("r1", sse([event(0, "x")], true), live(), {},
                                   opts({ window: 1000, now: () => (t += 2000) })), /network error/);
    assert.deepEqual(f.asked, [], "aucun rebranchement");
  } finally { f.restore(); }
});

test("un identifiant se tire aussi hors HTTPS, où crypto.randomUUID n'existe pas", () => {
  const native = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(crypto), "randomUUID");
  delete Object.getPrototypeOf(crypto).randomUUID;
  try {
    assert.equal(crypto.randomUUID, undefined);
    const ids = Array.from({ length: 50 }, () => runs.newRun());
    for (const id of ids) assert.match(id, /^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$/);
    assert.equal(new Set(ids).size, ids.length);
  } finally { Object.defineProperty(Object.getPrototypeOf(crypto), "randomUUID", native); }
});
