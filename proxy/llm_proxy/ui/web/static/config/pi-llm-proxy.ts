import type { ExtensionAPI, ProviderModelConfig } from "@earendil-works/pi-coding-agent";

// Adresse et clé du proxy lues dans l'environnement (LLM_PROXY_URL,
// LLM_PROXY_API_KEY ; LLM_PROXY_KEY accepté aussi, comme dans gufo-media.ts et
// le mcp.json voisin ; une variable vide compte comme absente) : rien en dur
// dans le dépôt. Défauts : le proxy du réseau local, ouvert.
const ENDPOINT = (process.env.LLM_PROXY_URL || "http://llmproxy").replace(/\/+$/, "");
const API_KEY = process.env.LLM_PROXY_API_KEY || process.env.LLM_PROXY_KEY || "unused";

// pi envoie toujours un max_tokens : la sortie maximale du modèle quand le
// catalogue la donne (max_output_tokens), sinon 32768 sauf
// LLM_PROXY_MAX_TOKENS (un entier positif). Le raisonnement d'une seule
// requête en thinking xhigh peut dépasser 16k.
const DEFAULT_MAX_TOKENS = (() => {
  const raw = (process.env.LLM_PROXY_MAX_TOKENS ?? "").trim();
  const n = /^\d+$/.test(raw) ? Number(raw) : 0;
  return Number.isSafeInteger(n) && n > 0 ? n : 32768;
})();
const DEFAULT_CONTEXT = 128000;

interface ProxyModel {
  id: string;
  type?: string;
  // Forme d'OpenRouter et de llama.cpp, que le proxy donne à chaque modèle.
  architecture?: { input_modalities?: string[]; output_modalities?: string[] };
  aliases?: string[];
  max_context_length?: number | null;
  max_output_tokens?: number;
  owned_by?: string;
  costs?: { prompt_tokens?: number; completion_tokens?: number };
  // Les niveaux de réflexion du modèle, quand le proxy les connaît.
  reasoning_efforts?: string[];
}

interface ModelInfo {
  input: ("text" | "image")[];
  id: string;
  contextWindow: number;
  maxTokens: number;
  costs: { input: number; output: number };
  efforts?: string[];
}

/** Number(undefined) donne NaN, pas undefined : ?? ne rattrape rien. */
function num(value: unknown, fallback: number): number {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? n : fallback;
}

// Les niveaux de pi offerts par défaut ; un modèle dont le proxy donne les
// niveaux (reasoning_efforts) n'offre que ceux-là : pi ramène un niveau
// demandé qu'il n'a pas au plus proche qu'il a, au lieu de l'envoyer tel quel.
const DEFAULT_LEVELS = { off: "off", minimal: null, low: "low", medium: "medium", high: "high", xhigh: "xhigh", max: null };
const PI_LEVELS = ["minimal", "low", "medium", "high", "xhigh", "max"] as const;

function levelMap(efforts?: string[]): Record<string, string | null> {
  if (!efforts || !efforts.length) return DEFAULT_LEVELS;
  return { off: "off", ...Object.fromEntries(PI_LEVELS.map((l) => [l, efforts.includes(l) ? l : null])) };
}

const THINKING: Partial<ProviderModelConfig> = {
  reasoning: true,
  compat: {
    thinkingFormat: "chat-template",
    chatTemplateKwargs: {
      enable_thinking: { $var: "thinking.enabled" },
      reasoning_effort: { $var: "thinking.effort", omitWhenOff: true },
    },
  },
};

export default async function (pi: ExtensionAPI) {
  let models: ModelInfo[] = [];

  try {
    const res = await fetch(`${ENDPOINT}/v1/models`, {
      headers: { Authorization: `Bearer ${API_KEY}` },
      signal: AbortSignal.timeout(10000),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const payload = (await res.json()) as { data: ProxyModel[] };

    models = payload.data
      // seuls les text-generation acceptent /v1/chat/completions
      //.filter((m) => m.type === "text-generation")
      .map((m) => {
        const contextWindow = num(m.max_context_length, DEFAULT_CONTEXT);
        return {
          id: m.id,
          // Les modalités d'entrée du proxy, telles quelles : pi n'en
          // connaît que deux (texte, image).
          input: (m.architecture?.input_modalities ?? ["text"])
            .filter((x): x is "text" | "image" => x === "text" || x === "image"),
          contextWindow,
          maxTokens: Math.min(num(m.max_output_tokens, DEFAULT_MAX_TOKENS), contextWindow),
          costs: {
            input: num(m.costs?.prompt_tokens, 0),
            output: num(m.costs?.completion_tokens, 0),
          },
          efforts: Array.isArray(m.reasoning_efforts)
            ? m.reasoning_efforts.filter((x): x is string => typeof x === "string") : undefined,
        };
      })
      .sort((a, b) => a.id.localeCompare(b.id));
  } catch (err) {
    // Proxy injoignable ou clé expirée : on n'enregistre rien plutôt que
    // de bloquer le démarrage
    console.error(`[llmproxy] découverte impossible : ${err}`);
    return;
  }

  if (models.length === 0) {
    console.error("[llmproxy] aucun modèle exposé");
    return;
  }

  pi.registerProvider("llmproxy", {
    name: "llm-proxy",
    baseUrl: `${ENDPOINT}/v1`,
    apiKey: API_KEY,
    api: "openai-completions",
    models: models.map((m) => ({
      id: m.id,
      name: m.id,
      input: m.input.length ? m.input : ["text"],
      // Coûts du catalogue (par million de tokens), quand le backend en donne.
      cost: {
        input: m.costs.input,
        output: m.costs.output,
        cacheRead: 0,
        cacheWrite: 0,
      },
      contextWindow: m.contextWindow,
      maxTokens: m.maxTokens,
      ...THINKING,
      thinkingLevelMap: levelMap(m.efforts),
    })),
  });
}
