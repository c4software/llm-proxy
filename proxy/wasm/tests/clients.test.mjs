// Configuration → Clients (config/ClientsPart.vue) : les fichiers que la page
// produit pour Claude Code, Codex et Mistral Vibe, d'après le catalogue du proxy.
import "./setup.mjs";
import { test, vi } from "vitest";
import assert from "node:assert/strict";
import { parse } from "smol-toml";
import { mount, reply, settle } from "./mount.mjs";

const chat = (...ids) => ({ data: [...ids.map((id) => ({ id, chat: true })), { id: "a/ocr", chat: false }] });

// La page ouverte à cette adresse, lue au chargement de ses modules.
async function open(client, models, { origin = "https://proxy.exemple.fr", auth_required = true } = {}) {
  window.location = { origin };
  vi.resetModules();
  const { default: ClientsPart } = await import("../../llm_proxy/ui/web/static/config/ClientsPart.vue");
  const { refreshCatalog } = await import("../../llm_proxy/ui/web/static/lib/catalog.js");
  const { panel } = mount(ClientsPart, { session: { auth_required }, health: {} });
  const read = refreshCatalog();
  await reply("GET", "/ui/models?all=1", models);
  await read;
  Object.assign(panel.form, { client, model: "a/depart" });
  await settle();
  const config = () => parse(panel.clientOut.value.files.find((f) => f.lang === "toml").content);
  return { panel, config };
}

test("Codex lit ses modèles sur le proxy : un seul fichier de configuration, sans catalogue à poser", async () => {
  const { panel, config } = await open("codex", chat("a/depart", "a/autre"));
  const got = config();
  assert.equal(got.model_providers["llm-proxy"].model_catalog_url, "https://proxy.exemple.fr/v1/codex/models");
  assert.equal(got.model_catalog_json, undefined);
  assert.equal(panel.clientOut.value.files.filter((f) => ["toml", "json"].includes(f.lang)).length, 1);
});

test("Codex : la page prévient quand il ne lira pas les modèles (proxy ouvert, en HTTP, hors boucle locale)", async () => {
  const cases = [["http://proxy.exemple.fr", false, true], ["http://proxy.exemple.fr", true, false],
                 ["https://proxy.exemple.fr", false, false], ["http://localhost:8000", false, false],
                 ["http://127.0.0.1:8000", false, false], ["http://localhost.exemple.fr", false, true]];
  for (const [origin, auth_required, expected] of cases) {
    const { panel } = await open("codex", chat("a/depart"), { origin, auth_required });
    assert.equal(panel.clientOut.value.warn.some((w) => w.includes("model_catalog_url")), expected, `${origin} ${auth_required}`);
  }
});

test("Claude Code reçoit le contexte du modèle, quand le catalogue le donne", async () => {
  const models = chat("a/depart", "a/autre");
  models.data[0].context = 262144;
  const { panel } = await open("claude", models);
  const env = () => JSON.parse(panel.clientOut.value.files.find((f) => f.lang === "json").content).env;
  assert.equal(env().CLAUDE_CODE_MAX_CONTEXT_TOKENS, "262144");
  panel.form.model = "a/autre";
  await settle();
  assert.equal(env().CLAUDE_CODE_MAX_CONTEXT_TOKENS, undefined);
});

test("Vibe, sur un proxy ouvert : la variable de la clé est posée à « unused », sans quoi il ne lit pas les modèles", async () => {
  const { panel, config } = await open("vibe", chat("a/depart"), { auth_required: false });
  assert.equal(config().active_model, "a/depart");
  const set = panel.clientOut.value.files.filter((f) => /unused/.test(f.content)).map((f) => f.lang);
  assert.deepEqual(set, ["sh", "powershell"]);
  assert.ok(!panel.clientOut.value.files.some((f) => f.content.includes("Read-Host")));
});
