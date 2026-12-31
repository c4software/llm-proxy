// Les modules de la page (modules/index.js) : chacun s'inscrit avec ses
// styles, et ses onglets suivent la session (modules/useTabs.js).
import { test } from "vitest";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import * as Vue from "vue";
import { mount, pending, reply, settle } from "./mount.mjs";
import { MODULES } from "../../llm_proxy/ui/web/static/modules/index.js";
import { useTabs } from "../../llm_proxy/ui/web/static/modules/useTabs.js";

const DIR = join(import.meta.dirname, "../../llm_proxy/ui/web/static/modules");

test("un dossier par module, inscrit une fois, et chacune de ses feuilles de style", () => {
  const entries = readdirSync(DIR, { withFileTypes: true, recursive: true });
  const folders = readdirSync(DIR, { withFileTypes: true }).filter((e) => e.isDirectory()).map((e) => e.name);
  assert.deepEqual(MODULES.map((m) => m.id).sort(), folders.sort());
  for (const m of MODULES) assert.ok(m.label && (m.tab || m.part || m.panel), m.id);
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
