// @ts-check
/*
  Le fragment de configuration de Mistral Vibe (Configuration → Clients),
  sans Vue : ~/.vibe/config.d/llm-proxy.toml, que Vibe (3.2.4 et suivants)
  lit sous ~/.vibe/config.toml, sans jamais y écrire. La clé n'y figure
  pas, seulement le nom de sa variable.
*/
import { q, list } from "./shared.js";

const PROVIDER = "llm-proxy";

/** Les niveaux d'un modèle dans les mots de Vibe : « off » pour « none ». */
const levels = (efforts) => efforts.map((e) => (e === "none" ? "off" : e));

/**
 * @param {{origin: string, model: string, env: string, auth: boolean, mcp: boolean,
 *          models: {id: string, context?: number, vision?: boolean, efforts?: string[]}[]}} opts
 *   `model` : celui de départ ; `models` : les entrées du catalogue à déclarer.
 */
export function vibeConfig({ origin, model, models, env, auth, mcp }) {
  const out = [
    `active_model = ${q(model)}`,
    ["[[providers]]", `name = ${q(PROVIDER)}`, `api_base = ${q(origin + "/v1")}`,
     ...(auth ? [`api_key_env_var = ${q(env)}`] : [])].join("\n"),
    ...models.map((m) => ["[[models]]", `name = ${q(m.id)}`, `provider = ${q(PROVIDER)}`,
      ...(m.context ? [`max_context_length = ${m.context}`] : []),
      ...(m.vision ? ["supports_images = true"] : []),
      // Seulement ceux que le backend annonce ou déclare : une liste écrite
      // fait partir Vibe sur « high » ; sans elle, il n'envoie aucun niveau
      // (ni avec off, low, medium, high, max : ses cinq par défaut, que Vibe
      // tient pour non déclarés).
      ...(m.efforts && m.efforts.length ? [`thinking_levels = ${list(levels(m.efforts))}`] : []),
    ].join("\n")),
  ];
  if (mcp) {
    out.push(["[[mcp_servers]]", `name = "llmproxy"`, `transport = "streamable-http"`,
      `url = ${q(origin + "/mcp")}`,
      "# Transcription, images : jusqu'à 7 min côté proxy.", "tool_timeout_sec = 600",
      ...(auth ? ["", "[mcp_servers.auth]", `type = "static"`, `api_key_env = ${q(env)}`] : []),
    ].join("\n"));
  }
  return out.join("\n\n") + "\n";
}
