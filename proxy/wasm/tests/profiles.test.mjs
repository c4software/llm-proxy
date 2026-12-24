// Les profils du chat (chat/useChatProfiles.js) : enregistrés avec le
// compte, appliqués à la conversation affichée.
import "./setup.mjs";
import { afterEach, test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";
import { useChatProfiles } from "../../llm_proxy/ui/web/static/chat/useChatProfiles.js";
import ChatHeader from "../../llm_proxy/ui/web/static/chat/ChatHeader.vue";
import * as replies from "../../llm_proxy/ui/web/static/chat/replies.js";
import { mount, pending, reply, settle } from "./mount.mjs";

const CODE = { id: "p1", name: "Code", model: "essai/m", system: "Réponds court.", reasoning: "low",
               temperature: 0.2, tools: ["repository", "mcp:partie"], device: ["linux", "partie"] };
afterEach(() => replies.say("c1", ""));

// Le composable, monté dans un composant sans affichage (mount.mjs).
function open(over = {}) {
  const conv = Vue.reactive({ id: "c1", model: "essai/autre", system: "", reasoning: "auto", temperature: null,
                              tools: ["web_search"], ...over });
  const client = Vue.ref("alice"), refused = [];
  const { panel } = mount({ setup: () => useChatProfiles({
    current: Vue.ref(conv), client: () => client.value, models: Vue.ref([{ id: "essai/m" }, { id: "essai/autre" }]),
    available: Vue.ref(new Set(["repository", "web_search"])), families: Vue.ref([{ key: "linux" }, { key: "sql" }]),
    deviceOn: Vue.computed(() => conv.device || ["sql"]), setDevice: (keys) => { conv.device = keys; },
    onUnauthorized: () => refused.push(401) }) });
  return { conv, client, panel, refused };
}

test("un profil s'applique en entier, sans ce qui n'est plus offert", async () => {
  const { conv, panel } = open();
  await reply("GET", "/ui/profiles", { data: [CODE, { ...CODE, id: "p2", name: "Parti", model: "essai/parti" }] });
  panel.useProfile("p1");
  assert.deepEqual({ ...conv }, { id: "c1", model: "essai/m", system: "Réponds court.", reasoning: "low",
                                  temperature: 0.2, tools: ["repository"], device: ["linux"] });
  assert.match(replies.said("c1"), /« Code » appliqué\.$/);
  conv.model = "essai/autre";
  panel.useProfile("p2");
  assert.equal(conv.model, "essai/autre", "le modèle du moment reste");
  assert.match(replies.said("c1"), /essai\/parti n'est pas au catalogue/);
  assert.deepEqual(panel.profiles.value[0].tools, CODE.tools, "le profil, lui, garde tout");
});

test("les réglages de la conversation deviennent un profil ; le même nom le remplace", async () => {
  const { conv, panel } = open({ system: "Sois bref." });
  await reply("GET", "/ui/profiles", { data: [CODE, { ...CODE, id: "p3", name: "Code long" }] });
  assert.equal(panel.named("  code   LONG ").id, "p3", "les espaces en trop ne comptent pas (storage/owned.py)");
  await Promise.all([panel.removeProfile(panel.named("Code long")), reply("DELETE", "/ui/profiles/p3", { deleted: true })]);
  let saving = panel.saveProfile("Bref");
  await settle();
  const url = pending[0].url;
  const sent = await reply("PUT", url, { id: "p9", name: "Bref", tools: [], device: [] });
  assert.equal(await saving, true);
  assert.deepEqual(sent, { name: "Bref", model: "essai/autre", system: "Sois bref.", reasoning: "auto",
                           temperature: null, tools: ["web_search"], device: ["sql"] });
  assert.match(url, /^\/ui\/profiles\/[\w-]{8,}$/);
  assert.deepEqual(panel.profiles.value.map((p) => p.name), ["Bref", "Code"], "par nom");

  conv.temperature = 1;
  saving = panel.saveProfile(" code ");
  await settle();
  assert.equal((await reply("PUT", "/ui/profiles/p1", { ...CODE, name: "code", temperature: 1 })).temperature, 1);
  assert.equal(await saving, true);
  assert.deepEqual(panel.profiles.value.map((p) => p.name), ["Bref", "code"]);

  saving = panel.saveProfile("Trop");
  await settle();
  await reply("PUT", pending[0].url, { error: { message: "50 profils au plus" } }, 413);
  assert.equal(await saving, false);
  assert.match(replies.said("c1"), /50 profils au plus/);
  const removing = panel.removeProfile(panel.profiles.value[0]);
  await settle();
  await reply("DELETE", "/ui/profiles/p9", { id: "p9", deleted: true });
  await removing;
  assert.deepEqual(panel.profiles.value.map((p) => p.name), ["code"]);
});

test("un autre compte connecté ne voit pas les profils du précédent, même arrivés après", async () => {
  const { client, panel, refused } = open();
  await reply("GET", "/ui/profiles", { data: [CODE] });
  client.value = "bob";
  await settle();
  assert.deepEqual(panel.profiles.value, []);
  client.value = "carole";
  await settle();
  const late = pending.shift();                      // la réponse pour bob, en retard
  await reply("GET", "/ui/profiles", { data: [{ ...CODE, name: "de carole" }] });
  late.resolve({ ok: true, status: 200, json: async () => ({ data: [CODE] }) });
  await settle();
  assert.deepEqual(panel.profiles.value.map((p) => p.name), ["de carole"]);
  const saving = panel.saveProfile("à carole");       // le compte change pendant l'envoi
  await settle();
  const sent = pending.shift();
  client.value = "dan";
  await settle();
  await reply("GET", "/ui/profiles", { data: [] });
  sent.resolve({ ok: true, status: 200, json: async () => ({ ...CODE, id: "p7", name: "à carole" }) });
  await saving;
  assert.deepEqual(panel.profiles.value, []);
  // Un refus en retard, pour celui d'avant, ne déconnecte pas celui d'après.
  const removing = panel.removeProfile(CODE);
  await settle();
  const old = [pending.shift()];
  client.value = "eve";
  await settle();
  old.push(pending.shift());
  client.value = "partie";
  await settle();
  for (const r of old) r.resolve({ ok: false, status: 401, json: async () => ({ error: { message: "clé inconnue" } }) });
  assert.equal(await removing, false);
  await settle();
  assert.deepEqual([refused, replies.said("c1")], [[], ""]);
  await reply("GET", "/ui/profiles", { error: { message: "clé inconnue" } }, 401);
  assert.deepEqual(refused, [401]);
});

test("un profil choisi dans la liste des modèles : elle montre toujours le modèle", () => {
  const got = [];
  const { panel } = mount(ChatHeader, { current: { model: "essai/m" }, models: [], modelGroups: [],
    onUseProfile: (id) => got.push(["profil", id]), "onUpdate:model": (id) => got.push(["modèle", id]) });
  const list = { value: "profile:p1" };
  panel.pick({ target: list });
  assert.equal(list.value, "essai/m");
  panel.pick({ target: { value: "essai/autre" } });
  assert.deepEqual(got, [["profil", "p1"], ["modèle", "essai/autre"]]);
});
