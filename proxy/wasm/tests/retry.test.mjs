// « Réessayer avec… », sous la dernière réponse du fil : quand sa fenêtre
// s'ouvre et se ferme (chat/useChatRetry.js), ce qu'elle propose
// (chat/RetryDialog.vue).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { ref } from "vue";
import RetryDialog from "../../llm_proxy/ui/web/static/chat/RetryDialog.vue";
import { useChatRetry } from "../../llm_proxy/ui/web/static/chat/useChatRetry.js";
import { mount, settle } from "./mount.mjs";

const conv = (id, ...messages) => ({ id, model: "essai/m:q4", reasoning: "low", messages: messages.map((m) => ({ id: m })) });

test("la fenêtre ne vaut que pour la dernière réponse, et ne se rouvre pas d'elle-même", () => {
  const current = ref(conv("a", "q", "r")), busy = ref(false), sent = [];
  const { retryOpen, openRetry, retryWith } = useChatRetry({ current, blocked: () => busy.value, regenerate: (c) => sent.push(c) });
  const first = current.value;
  const cases = {
    "une réponse s'écrit sur le même message": [() => { busy.value = true; }, () => { busy.value = false; }],
    "un message de plus": [() => first.messages.push({ id: "s" }), () => first.messages.pop()],
    "une autre conversation": [() => { current.value = conv("b", "x"); }, () => { current.value = first; }],
  };
  for (const [name, [change, back]] of Object.entries(cases)) {
    openRetry({ id: "r" });
    assert.equal(retryOpen.value, true, name);
    change();
    assert.equal(retryOpen.value, false, name);
    back();
    assert.equal(retryOpen.value, false, `${name}, puis retour`);
  }
  busy.value = true;
  openRetry({ id: "r" });                            // refusée, pas différée
  busy.value = false;
  assert.equal(retryOpen.value, false, "demandée pendant une réponse");
  openRetry({ id: "r" });
  assert.deepEqual(sent, [], "rien ne part à l'ouverture");
  retryWith({ model: "essai/m:q8", reasoning: "high" });
  assert.deepEqual([sent, retryOpen.value], [[{ model: "essai/m:q8", reasoning: "high" }], false]);
});

test("la fenêtre part des choix de la conversation sans les changer, même un modèle absent du catalogue", async () => {
  const c = conv("a", "r");
  const { panel, props } = mount(RetryDialog, { conv: c, modelGroups: [] });
  assert.deepEqual({ ...panel.form }, { model: "essai/m:q4", reasoning: "low" });
  assert.equal(panel.missing.value, true, "proposé quand même : la réflexion seule peut changer");
  props.modelGroups = [{ label: "essai", models: [{ id: "essai/m:q4", text: "m:q4" }] }];
  await settle();
  assert.equal(panel.missing.value, false);
  panel.form.model = "essai/m:q8";                   // ↓ au clavier : la liste change, rien ne part
  panel.form.reasoning = "high";
  await settle();
  assert.deepEqual([c.model, c.reasoning], ["essai/m:q4", "low"]);
});
