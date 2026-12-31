// Les modules de la page (modules/index.js) : chacun s'inscrit avec ses
// styles, et ses onglets suivent la session (modules/useTabs.js).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import * as Vue from "vue";
import { mount, pending, reply, settle } from "./mount.mjs";
import { MODULES } from "../../llm_proxy/ui/web/static/modules/index.js";
import { useTabs } from "../../llm_proxy/ui/web/static/modules/useTabs.js";

const { default: ConfigPanel } = await import("../../llm_proxy/ui/web/static/config/ConfigPanel.vue");
const { default: IncomingWebhooks } = await import("../../llm_proxy/ui/web/static/modules/webhooks/IncomingWebhooks.vue");
const { default: WebhooksPart } = await import("../../llm_proxy/ui/web/static/modules/webhooks/WebhooksPart.vue");
const { default: RemindersPart } = await import("../../llm_proxy/ui/web/static/modules/reminders/RemindersPart.vue");
const DIR = join(import.meta.dirname, "../../llm_proxy/ui/web/static/modules");

test("un dossier par module, inscrit une fois, et chacune de ses feuilles de style", () => {
  const entries = readdirSync(DIR, { withFileTypes: true, recursive: true });
  const folders = readdirSync(DIR, { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name);
  assert.deepEqual(MODULES.map((m) => m.id).sort(), folders.sort());
  for (const m of MODULES) assert.ok(m.label && (m.tab || m.part || m.panel || m.config), m.id);
  const sheets = entries.filter((e) => e.name.endsWith(".css") && e.parentPath !== DIR)
    .map((e) => `./${e.parentPath.slice(DIR.length + 1)}/${e.name}`);
  const imported = [...readFileSync(join(DIR, "index.css"), "utf8").matchAll(/@import "([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(imported.sort(), sheets.sort());
});

test("les onglets suivent la session : lus à part, gardés sur un échec, oubliés avec le compte", async () => {
  const session = Vue.ref(null);
  const { panel: tabs } = mount({ setup: () => useTabs(session) });
  assert.deepEqual({ ...tabs }, {});
  session.value = { client: "a", music: { served: false }, chat: { enabled: true } };
  await Vue.nextTick();
  // La musique est dans la session ; les modèles de décision arrivent après.
  assert.deepEqual({ ...tabs }, { music: { served: false, chat: true } });
  await reply("GET", "/ui/decision", { models: ["b/juge"] });
  assert.deepEqual({ ...tabs.decision }, { models: ["b/juge"] });
  // Le même compte, relu : la musique n'est plus offerte ; l'échec ne ferme rien.
  session.value = { client: "a", music: null };
  await Vue.nextTick();
  await reply("GET", "/ui/decision", { error: { message: "panne" } }, 502);
  assert.equal(tabs.music, null);
  assert.deepEqual({ ...tabs.decision }, { models: ["b/juge"] });
  // Un autre compte : rien du premier, même si sa réponse tarde.
  session.value = { client: "a", music: null };
  await Vue.nextTick();
  session.value = { client: "b", music: null };
  await Vue.nextTick();
  assert.equal(tabs.decision, undefined);
  await reply("GET", "/ui/decision", { models: ["b/juge"] });
  assert.equal(tabs.decision, undefined, "la réponse du compte quitté");
  await reply("GET", "/ui/decision", { models: [] });
  assert.equal(tabs.decision, null);
  session.value = null;
  await settle();
  assert.deepEqual([{ ...tabs }, pending.length], [{}, 0]);
});

test("Configuration montre les parties des modules ouvertes au compte", () => {
  const session = { webhooks: true, reminders: false, repos: true, chat: { tools: [{ type: "memory", tools: ["memory"] }] } };
  const { panel } = mount(ConfigPanel, { session });
  assert.deepEqual(panel.parts.value.map((p) => p.id).slice(0, 3), ["clients", "webhooks", "repos"]);
  assert.equal(panel.modulePart.value, undefined);
  panel.setPart("webhooks");
  const { component, props } = panel.modulePart.value.config;
  assert.ok(component);
  assert.deepEqual(props(session), { tools: session.chat.tools });
  panel.setPart("reminders");
  assert.equal(panel.part.value, "clients", "une partie qui n'est pas ouverte à ce compte");
});

test("Webhooks : les entrants et les sortants partagent listes, erreur et deuxième clic", async () => {
  const { panel: { hooks } } = mount(WebhooksPart);
  await reply("GET", "/ui/webhooks", { incoming: [{ id: "i", reply: "o" }], outgoing: [{ id: "o", name: "Ops" }], path: "/hooks/" });
  const entrants = mount(IncomingWebhooks, { hooks }).panel;
  await reply("GET", "/ui/conversations?summary=1&limit=200", { data: [] });
  assert.equal(entrants.outName("o"), "Ops");
  await hooks.remove("out", { id: "o" });
  assert.equal(hooks.armed, "out:o");
  assert.ok(!pending.some((r) => r.method === "DELETE"), "rien ne part au premier clic");
  hooks.remove("out", { id: "o" });
  await reply("DELETE", "/ui/webhooks/out/o", {});
  await reply("GET", "/ui/webhooks", { incoming: [{ id: "i", reply: "" }], outgoing: [] });
  assert.equal(entrants.outName("o"), "");
  entrants.saveIn();
  await reply("POST", "/ui/webhooks/in", { error: { message: "nom déjà pris" } }, 409);
  assert.match(hooks.error, /nom déjà pris/);
});

test("Rappels : « Actualiser » relit la liste", async () => {
  const { panel } = mount(RemindersPart);
  await reply("GET", "/ui/reminders", { reminders: [] });
  panel.load();
  await reply("GET", "/ui/reminders", { reminders: [{ id: "r" }] });
  assert.deepEqual(panel.list.value, [{ id: "r" }]);
});
