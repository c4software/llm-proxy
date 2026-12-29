// Le fragment de Mistral Vibe (config/vibe.js, Configuration → Clients) : un
// TOML valide, dont les tables sont celles que Vibe lit (providers, models,
// mcp_servers), et qui ne nomme que la variable de la clé.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as toml from "smol-toml";

const { vibeConfig } = await import("../../llm_proxy/ui/web/static/config/vibe.js");

// Des objets ordinaires : ceux de smol-toml n'ont pas de prototype.
const parse = (text) => JSON.parse(JSON.stringify(toml.parse(text)));

const base = { origin: "https://proxy.exemple.fr", model: "local/org/grand", env: "MA_CLE",
               auth: true, mcp: true, models: [{ id: "local/org/grand" }] };

test("le fournisseur, les modèles et le serveur MCP du proxy, avec la variable de la clé", () => {
  const got = parse(vibeConfig({ ...base, models: [
    { id: "local/org/grand", context: 131072, vision: true, efforts: ["none", "low", "high"] },
    { id: "local/petit", vision: false }] }));
  assert.deepEqual(got, {
    active_model: "local/org/grand",
    providers: [{ name: "llm-proxy", api_base: "https://proxy.exemple.fr/v1", api_key_env_var: "MA_CLE" }],
    models: [
      { name: "local/org/grand", provider: "llm-proxy", max_context_length: 131072,
        supports_images: true, thinking_levels: ["off", "low", "high"] },
      // Rien d'annoncé : rien d'écrit, Vibe n'envoie alors aucun niveau.
      { name: "local/petit", provider: "llm-proxy" }],
    mcp_servers: [{ name: "llmproxy", transport: "streamable-http", url: "https://proxy.exemple.fr/mcp",
                    tool_timeout_sec: 600, auth: { type: "static", api_key_env: "MA_CLE" } }],
  });
});

test("proxy ouvert : aucune variable de clé, que Vibe exigerait ; sans les outils, pas de serveur MCP", () => {
  const open = parse(vibeConfig({ ...base, auth: false }));
  assert.ok(!("api_key_env_var" in open.providers[0]));
  assert.ok(!("auth" in open.mcp_servers[0]));
  assert.ok(!("mcp_servers" in parse(vibeConfig({ ...base, mcp: false }))));
});
