// Une partition écrite par un modèle de conversation (modules/music/writer.js) : la
// demande, la réponse lue, et ce que le contrôle du proxy refuse renvoyé au
// modèle, un nombre de fois borné.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { messages, scoreOf, write } from "../../llm_proxy/ui/web/static/modules/music/writer.js";

const BRIEF = { style: "reggae", lyrics: "[Verse]\nla pluie", sung: true, wish: "", score: "" };
const bad = { score: null, problems: [{ line: 7, text: "durée 6 au lieu de 8", fixable: false },
                                      { line: null, text: "mise en page", fixable: true }] };

// fetch remplacé : le modèle rend `answers` tour à tour, le contrôle `checks`.
async function served(answers, checks, run) {
  const asked = [], checked = [];
  const real = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const body = JSON.parse(init.body);
    if (url === "/ui/music/score") { checked.push(body); return Response.json(checks.shift()); }
    assert.equal(url, "/ui/chat/completions");
    asked.push({ ...body, headers: init.headers });
    const doc = answers.shift();
    if (doc instanceof Response) return doc;
    if (doc && doc.error) return new Response(`data: ${JSON.stringify(doc)}\n\n`, { headers: { "content-type": "text/event-stream" } });
    const choice = typeof doc === "string" ? { delta: { content: doc }, finish_reason: "stop" } : doc;
    return new Response(`data: ${JSON.stringify({ choices: [choice] })}\n\ndata: [DONE]\n\n`,
                        { headers: { "content-type": "text/event-stream" } });
  };
  try { return { got: await run(), asked, checked }; } finally { globalThis.fetch = real; }
}

test("scoreOf : le dernier bloc qui porte une partition, ou le texte depuis X:", () => {
  const abc = "X:1\nK:C\nV: Vocal\nc8|";
  for (const text of [`Voici :\n\`\`\`abc\n${abc}\n\`\`\`\nBonne écoute`, `\`\`\`\nX:1\nK:G\nd8|\n\`\`\`\npuis\n\`\`\`abc\n${abc}\n\`\`\``,
                      `Voici\n${abc}`, `\`\`\`abc\n${abc}`, `\`\`\`abc\n${abc}\n\`\`\`\n\`\`\`\nun mot\n\`\`\``])
    assert.equal(scoreOf(text), abc, text);
  assert.equal(scoreOf("je ne sais pas"), "");
});

test("messages : la voix, les paroles et la partition à retoucher", () => {
  const user = (b) => messages({ ...BRIEF, ...b })[1].content;
  assert.ok(user({}).includes("la pluie") && !user({}).includes("Current score"));
  assert.ok(!user({ sung: false }).includes("la pluie"), "un instrumental n'a pas de paroles");
  assert.ok(user({ score: "X:9", wish: "plus vite" }).includes("X:9") && user({ wish: "plus vite" }).includes("plus vite"));
  assert.notEqual(messages(BRIEF)[0].content, messages({ ...BRIEF, sung: false })[0].content);
});

test("write : les problèmes sont renvoyés au modèle, la partition revient au format", async () => {
  const { got, asked, checked } = await served(["X:1\nK:C\nfaux|", "X:1\nK:C\njuste|"],
    [bad, { score: "au format", problems: [] }], () => write(BRIEF, { model: "m" }));
  assert.equal(got, "au format");
  assert.deepEqual(checked, [{ score: "X:1\nK:C\nfaux|", sung: true }, { score: "X:1\nK:C\njuste|", sung: true }]);
  assert.deepEqual(asked.map((a) => [a.model, a.messages.length, a.headers["x-incognito"]]), [["m", 2, "1"], ["m", 4, "1"]]);
  const again = asked[1].messages[3].content;
  assert.ok(again.includes("ligne 7 : durée 6 au lieu de 8") && !again.includes("mise en page"), again);
});

test("write : trois essais au plus, la dernière partition rendue telle quelle", async () => {
  const { got, asked } = await served(["X:1\na|", "X:1\nb|", "X:1\nc|", "X:1\nd|"], [bad, bad, bad, bad],
                                      () => write(BRIEF, { model: "m" }));
  assert.equal(got, "X:1\nc|");
  assert.equal(asked.length, 3);
});

test("write : une réponse coupée, vide ou en erreur se dit", async () => {
  for (const [answer, want] of [[{ delta: { content: "X:1\nK:C\nc" }, finish_reason: "length" }, /coupée/],
                                ["désolé", /pas rendu/], [{ error: { message: "backend en panne" } }, /backend en panne/]])
    await assert.rejects(served([answer], [], () => write(BRIEF, { model: "m" })), want);
  const refused = Response.json({ error: { message: "session expirée" } }, { status: 401 });
  await assert.rejects(served([refused], [], () => write(BRIEF, { model: "m" })),
                       (e) => e.status === 401 && /session expirée/.test(e.message));
});

test("write : l'annulation arrête aussi le contrôle en cours", async () => {
  const ctrl = new AbortController();
  const real = globalThis.fetch;
  let checking = false;
  globalThis.fetch = async (url, init) => {
    if (url === "/ui/music/score") {
      checking = true;
      return new Promise((_, reject) => init.signal.addEventListener("abort", () => reject(init.signal.reason)));
    }
    return new Response(`data: ${JSON.stringify({ choices: [{ delta: { content: "X:1\nK:C\nc|" }, finish_reason: "stop" }] })}\n\n`,
                        { headers: { "content-type": "text/event-stream" } });
  };
  try {
    const done = write(BRIEF, { model: "m", signal: ctrl.signal });
    while (!checking) await new Promise((r) => setTimeout(r));
    ctrl.abort();
    await assert.rejects(done, { name: "AbortError" });
  } finally { globalThis.fetch = real; }
});
