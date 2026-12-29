// Le fragment de Mistral Vibe (config/vibe.js, Configuration → Clients) : un
// TOML valide, dont les tables sont celles que Vibe lit (providers,
// mcp_servers), et qui ne nomme que la variable de la clé.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as toml from "smol-toml";

const { vibeConfig } = await import("../../llm_proxy/ui/web/static/config/vibe.js");

// Des objets ordinaires : ceux de smol-toml n'ont pas de prototype.
const parse = (text) => JSON.parse(JSON.stringify(toml.parse(text)));

const base = { origin: "https://proxy.exemple.fr", model: "local/org/grand", env: "MA_CLE", auth: true, mcp: true };

test("le proxy à la place de « mistral », la lecture de son catalogue et son serveur MCP, avec la variable de la clé", () => {
  const provider = { api_base: "https://proxy.exemple.fr/v1", api_key_env_var: "MA_CLE" };
  assert.deepEqual(parse(vibeConfig(base)), {
    active_model: "local/org/grand",
    // Sinon Vibe envoie la clé du proxy à console.mistral.ai et chat.mistral.ai.
    console_base_url: "https://proxy.exemple.fr",
    vibe_base_url: "https://proxy.exemple.fr",
    enable_telemetry: false,
    // Les modèles du catalogue vont à « mistral » : en « generic », sans quoi
    // Vibe perd leur réflexion ; il ne lit le catalogue que d'un « mistral ».
    providers: [{ name: "mistral", ...provider, backend: "generic" },
                { name: "llm-proxy-catalog", ...provider, backend: "mistral" }],
    mcp_servers: [{ name: "llmproxy", transport: "streamable-http", url: "https://proxy.exemple.fr/mcp",
                    tool_timeout_sec: 600, auth: { type: "static", api_key_env: "MA_CLE" } }],
  });
});

test("proxy ouvert : la variable reste, sans elle Vibe ne lit pas le catalogue ; sans les outils, pas de serveur MCP", () => {
  const open = parse(vibeConfig({ ...base, auth: false }));
  assert.deepEqual(open.providers.map((p) => p.api_key_env_var), ["MA_CLE", "MA_CLE"]);
  assert.ok(!("auth" in open.mcp_servers[0]));
  assert.ok(!("mcp_servers" in parse(vibeConfig({ ...base, mcp: false }))));
});
