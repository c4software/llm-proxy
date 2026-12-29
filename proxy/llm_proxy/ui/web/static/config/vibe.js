// @ts-check
/*
  Le fragment de configuration de Mistral Vibe (Configuration → Clients),
  sans Vue : ~/.vibe/config.d/llm-proxy.toml, que Vibe (3.2.4 et suivants)
  lit sous ~/.vibe/config.toml, sans jamais y écrire. La clé n'y figure
  pas, seulement le nom de sa variable.
*/
import { q } from "./shared.js";

/**
 * Deux fournisseurs pour la même adresse. Vibe ne lit un catalogue
 * (/v1/model-catalog) que d'un fournisseur en `backend = "mistral"`, et en
 * range les modèles sous celui qui se nomme `mistral`. Ce dernier reste
 * « generic » : en « mistral », Vibe perd la réflexion des autres modèles.
 *
 * @param {{origin: string, model: string, env: string, auth: boolean, mcp: boolean}} opts
 *   `model` : celui de départ.
 */
export function vibeConfig({ origin, model, env, auth, mcp }) {
  const provider = (name, backend) => ["[[providers]]", `name = ${q(name)}`,
    `api_base = ${q(origin + "/v1")}`,
    // Même sur un proxy ouvert : sans clé, Vibe ne lit pas le catalogue.
    `api_key_env_var = ${q(env)}`, `backend = ${q(backend)}`].join("\n");
  const out = [
    `active_model = ${q(model)}`,
    ["# Sans ces adresses, Vibe enverrait la clé du proxy aux serveurs de Mistral",
     "# (compte, configuration d'organisation). Le proxy n'a pas de télémétrie à lire.",
     `console_base_url = ${q(origin)}`, `vibe_base_url = ${q(origin)}`,
     "enable_telemetry = false"].join("\n"),
    "# Le fournisseur intégré « mistral », dirigé vers le proxy.\n" + provider("mistral", "generic"),
    "# Celui-ci ne sert qu'à lire la liste des modèles du proxy.\n" + provider("llm-proxy-catalog", "mistral"),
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
