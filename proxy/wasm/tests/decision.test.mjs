// L'onglet Décision : le formulaire en requête /v1/systemone (modules/decision/form.js),
// la réponse en barres, et la vue (DecisionView.vue).
import { test } from "vitest";
import assert from "node:assert/strict";
import { mount, pending, reply, settle } from "./mount.mjs";
import { toRequest, toResults } from "../../llm_proxy/ui/web/static/modules/decision/form.js";
import DecisionView from "../../llm_proxy/ui/web/static/modules/decision/DecisionView.vue";

const QUESTIONS = [
  { type: "noul", text: " Une panne ? ", options: "ignoré" },
  { type: "choice", text: "Qui répond ?", options: "2 : Paiements, factures\n\n1\nà 10:30" },
  { type: "score", text: "Quel délai ?", options: "peut attendre\ncette semaine : lundi\naujourd'hui" },
];

test("le formulaire devient une requête /v1/systemone", () => {
  assert.deepEqual(toRequest("b/juge", " du texte ", QUESTIONS, []), {
    model: "b/juge", state: "du texte", questions: {
      q1: { type: "noul", instructions: "Une panne ?" },
      q2: { type: "choice", instructions: "Qui répond ?", criteria: { 2: "Paiements, factures", 1: "1", "à 10:30": "à 10:30" } },
      q3: { type: "score", instructions: "Quel délai ?", criteria: ["peut attendre", "cette semaine : lundi", "aujourd'hui"] },
    } });
});

test("un état JSON part en JSON, le reste en texte", () => {
  const state = (text) => toRequest("m", text, [QUESTIONS[0]], []).state;
  assert.deepEqual(state(' {"a": [1]} '), { a: [1] });
  assert.deepEqual(state("[1, 2]"), [1, 2]);
  for (const text of ["{pas du json", "[INFO] démarré", "42", "true"]) assert.equal(state(text), text);
  const image = toRequest("m", "", [QUESTIONS[0]], ["data:image/png;base64,AA=="]);
  assert.deepEqual([image.state, image.images], ["", ["data:image/png;base64,AA=="]]);
});

test("un formulaire incomplet est refusé, en nommant la question", () => {
  const ask = (q, state = "x") => () => toRequest("m", state, q, []);
  assert.throws(ask([QUESTIONS[0]], "  "), /état/);
  assert.throws(ask([]), /question/);
  assert.throws(ask([QUESTIONS[0], { type: "noul", text: " ", options: "" }]), /Question 2/);
  for (const type of ["choice", "score"]) {
    assert.throws(ask([{ type, text: "?", options: "seule" }]), /au moins deux/, type);
    assert.throws(ask([{ type, text: "?", options: "a\na" }]), /même nom/, type);
  }
});

test("les réponses gardent l'ordre du formulaire et disent la plus probable", () => {
  const got = toResults(QUESTIONS, {
    q1: { type: "noul", noul: 0.25 },
    q2: { type: "choice", choice: "1", probabilities: { 1: 0.7, 2: 0.2, "à 10:30": 0.1 } },
    q3: { type: "score", score: 1.8, probabilities: { 0: 0.05, 1: 0.1, 2: 0.85 } },
  });
  assert.deepEqual(got.map((r) => r.answer), ["Non", "1", "aujourd'hui"]);
  assert.deepEqual(got[0].bars, [{ label: "Oui", p: 0.25 }, { label: "Non", p: 0.75 }]);
  assert.deepEqual(got[1].bars.map((b) => [b.label, b.p]), [["2", 0.2], ["1", 0.7], ["à 10:30", 0.1]]);
  assert.deepEqual([got[2].mean, got[2].max], [1.8, 2]);
  // Sans réponse, ou sans sa valeur : la question seule.
  for (const answers of [{}, { q1: { type: "noul" } }]) {
    assert.deepEqual(toResults([QUESTIONS[0]], answers), [{ text: QUESTIONS[0].text, answer: "", bars: [] }]);
  }
  assert.equal(toResults([QUESTIONS[2]], { q1: { probabilities: { 0: 1 } } })[0].answer, "");
});

test("la vue montre la réponse aux questions POSÉES, pas à celles changées depuis", async () => {
  const { panel, props, events } = mount(DecisionView, { models: ["b/juge"] });
  panel.state.value = "tout est arrêté";
  // L'erreur vient à l'écran, répétée aussi.
  let shown = 0;
  panel.problem.value = { scrollIntoView: () => shown++ };
  for (const times of [1, 2]) {
    panel.decide();
    await settle();
    assert.match(panel.error.value, /Question 1/);
    assert.equal(shown, times);
  }
  assert.equal(pending.length, 0);
  panel.questions.value[0].text = "Une panne ?";
  panel.decide();
  panel.questions.value[0].text = "Autre chose";
  panel.decide();                                      // déjà en cours
  assert.equal(pending.length, 1);
  await reply("POST", "/ui/decision", { answers: { q1: { type: "noul", noul: 0.9 } }, usage: { input_tokens: 40 } });
  assert.deepEqual([panel.done.value.results[0].text, panel.done.value.results[0].answer, panel.done.value.tokens],
                   ["Une panne ?", "Oui", 40]);
  // Une erreur garde la réponse d'avant et se montre ; un 401 rend la main.
  panel.decide();
  await reply("POST", "/ui/decision", { error: { message: "trop long" } }, 400);
  assert.equal(panel.error.value, "trop long");
  assert.equal(panel.done.value.results[0].answer, "Oui");
  assert.equal(panel.running.value, null);
  panel.decide();
  await reply("POST", "/ui/decision", {}, 401);
  await settle();
  assert.deepEqual(events, ["unauthorized"]);
  // Annulée : ni réponse, ni erreur.
  panel.decide();
  panel.running.value.abort();
  assert.ok(pending[0].signal.aborted);
  pending.shift().resolve(Promise.reject(new DOMException("aborted", "AbortError")));
  await settle();
  assert.deepEqual([panel.error.value, panel.running.value, panel.done.value.results[0].answer], ["", null, "Oui"]);
  // Le modèle choisi n'est plus servi : le premier qui l'est.
  props.models = ["b/autre"];
  await settle();
  assert.equal(panel.model.value, "b/autre");
});
