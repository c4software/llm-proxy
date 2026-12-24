// Les cartes des outils (chat/useChatCards.js) : la réponse de l'utilisateur
// reprend la conversation de la carte.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";

const { ChatStore: S } = await import("../../llm_proxy/ui/web/static/chat/store.js");
const { useChatCompact } = await import("../../llm_proxy/ui/web/static/chat/useChatCompact.js");
const { useChatCards } = await import("../../llm_proxy/ui/web/static/chat/useChatCards.js");
const tools = await import("../../llm_proxy/ui/web/static/chat/tools/index.js");
const replies = await import("../../llm_proxy/ui/web/static/chat/replies.js");

test("une carte dont l'action dure répond dans SA conversation, même si une autre est affichée entre-temps", async () => {
  let finish;
  class Slow extends tools.EXT.PageTool {
    constructor() { super({ name: "essai_lent" }); }
    act() { return new Promise((resolve, reject) => { finish = { resolve, reject }; }); }
  }
  tools.install({ families: [{ key: "essai", label: "Essai", tools: ["essai_lent"] }],
                  tools: [{ name: "essai_lent", spec: {} }] },
                [tools.EXT.defineFamily({ key: "essai", tools: [new Slow()] })]);
  const conv = (id) => ({ id, title: id, messages: [{ id: id + "q", role: "user", content: "?" },
    { id: id + "r", role: "assistant", content: "", tools: [], waiting: { id: "w" + id, name: "essai_lent" } }] });
  S.state.convs = [conv("A"), conv("B"), conv("C")];
  const current = Vue.computed(() => S.state.convs.find((c) => c.id === S.state.currentId));
  const answered = [], pinned = [];
  const cards = useChatCards({ current, folders: new Map(), folderTick: Vue.ref(0), modelEntry: () => null,
    streaming: Vue.computed(() => replies.busy(S.state.currentId)), status: Vue.ref(""),
    onPin: () => pinned.push(S.state.currentId), respond: (c, m) => answered.push([c.id, m.id, m.waiting.result]) });
  const start = (id) => {
    S.state.currentId = id;
    const m = current.value.messages[1];
    const acting = cards.cardAct(m, "ok");
    S.state.currentId = "B";
    return acting;
  };

  let acting = start("A");
  replies.begin("B");                  // elle répond : ce n'est pas celle de la carte
  finish.resolve({ result: "fait" });
  await acting;
  assert.deepEqual([answered, pinned], [[["A", "Ar", "fait"]], []], "sans toucher au défilement de l'autre");
  replies.end("B");

  acting = start("C");
  finish.reject(new Error("refusé"));
  await acting;
  assert.deepEqual([replies.said("C"), replies.said("B")], ["refusé", ""], "l'échec aussi");

  // Un résumé prendrait la conversation : la carte ne pourrait plus la reprendre.
  const { compact } = useChatCompact({ current, modelEntry: () => null, streaming: Vue.ref(false) });
  acting = start("C");
  const c = S.state.convs.find((x) => x.id === "C");
  assert.equal(await compact(c), false);
  assert.match(replies.said("C"), /carte/);
  finish.resolve({ result: "à temps" });
  await acting;
  assert.deepEqual([c.messages.length, answered.pop()], [2, ["C", "Cr", "à temps"]]);
  delete c.messages[1].waiting.result;

  acting = start("C");
  S.state.convs = S.state.convs.filter((c) => c.id !== "C");
  finish.resolve({ result: "trop tard" });
  await acting;
  assert.equal(answered.length, 1, "supprimée : plus rien à relancer");
});
