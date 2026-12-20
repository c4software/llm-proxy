// Le contexte et le résumé d'une conversation (web/static/chat/compact.js) :
// les règles viennent du proxy (/ui/session, chat.compact).
import "./setup.mjs";
import { beforeEach, test, vi } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";

// Chaque test, un module neuf : ses règles ne passent pas de l'un à l'autre.
beforeEach(() => vi.resetModules());
const fresh = () => import("../../llm_proxy/ui/web/static/chat/compact.js");
const RULES = { auto_at: 0.8, chars_per_token: 3.5, image_tokens: 1000, too_long: "context.{0,40}length|too long" };

const conv = (...messages) => ({ system: "", messages });
const image = { kind: "image", data: "data:image/png;base64,AA" };

test("avant les règles du proxy : la mesure seule, rien d'automatique, aucune erreur reconnue", async () => {
  const Compact = await fresh();
  const c = conv({ role: "user", content: "x".repeat(700), attachments: [image] },
                 { role: "assistant", content: "r", usage: { prompt_tokens: 100, completion_tokens: 20 } },
                 { role: "user", content: "y".repeat(350), attachments: [image] });
  const o = Compact.occupancy(c, 1000);
  assert.equal(o.tokens, 120);
  assert.ok(Number.isFinite(o.ratio));
  assert.equal(Compact.autoAt(), null);
  assert.equal(Compact.charsPerToken(), null);
  assert.equal(Compact.estimate("x".repeat(350)), 0);
  assert.deepEqual(Compact.breakdown(c, 120), [{ key: "other", label: "Non attribué", tokens: 120 }]);
  assert.equal(Compact.tooLong("maximum context length exceeded"), false);
});

test("une réponse du proxy encore vide dit la taille du contexte que le modèle relit", async () => {
  const Compact = await fresh();
  const pending = { role: "assistant", content: "", reasoning: "", tools: [], serverTurn: true };
  const c = conv({ role: "user", content: "q" },
                 { role: "assistant", content: "r", usage: { prompt_tokens: 135000, completion_tokens: 552 } },
                 { role: "user", content: "Continue." }, pending);
  assert.equal(Compact.reading(pending, c), "136 k");
  for (const [field, value] of [["content", "Je"], ["reasoning", "Hmm"], ["tools", [{ name: "clock" }]]]) {
    assert.equal(Compact.reading({ ...pending, [field]: value }, c), "", field);
  }
  assert.equal(Compact.reading(pending, conv({ role: "user", content: "q" }, pending)), "",
               "faute de mesure (règles du proxy pas reçues), rien");
});

test("avec les règles du proxy : son seuil, son estimation, son motif « trop long »", async () => {
  const Compact = await fresh();
  // Une jauge déjà affichée se recalcule quand les règles arrivent.
  const gauge = Vue.computed(() => Compact.estimate("x".repeat(350)));
  assert.equal(gauge.value, 0);
  Compact.install(RULES);
  assert.equal(gauge.value, 100);
  assert.equal(Compact.autoAt(), 0.8);
  assert.equal(Compact.charsPerToken(), 3.5);
  assert.equal(Compact.estimate("x".repeat(350)), 100);
  const c = conv({ role: "user", content: "x".repeat(350), attachments: [image] });
  assert.equal(Compact.occupancy(c, 2000).tokens, 1100);
  assert.ok(Compact.tooLong("This model's maximum CONTEXT LENGTH is 8192"));
  assert.ok(Compact.tooLong("prompt is too long"));
  assert.equal(Compact.tooLong("rate limit"), false);
  for (const p of Compact.breakdown(c, 0)) assert.ok(Number.isFinite(p.tokens), p.key);
});
