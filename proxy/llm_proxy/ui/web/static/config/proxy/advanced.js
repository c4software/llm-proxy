// @ts-check
/*
  La section « Avancé » de Configuration → Proxy, sans Vue : chaque
  réglage que les autres sections ne couvrent pas (formCovers), généré
  depuis la configuration en vigueur — une ligne par réglage, éditable
  selon son type (case, nombre, texte, liste, JSON), avec son rôle (`docs`
  de GET /ui/config : les commentaires de data/config.example.toml). Ce
  qui change part au proxy en `overrides` ({path, value}) avec le
  formulaire.
*/
import { csv } from "../shared.js";
import { TOOL_LIST } from "./form.js";
import { Markdown } from "../../lib/markdown.js";

// ── le rôle d'un réglage, rendu ─────────────────────────────────────────
// Les commentaires de config.example.toml sont du Markdown (`code`, gras) ;
// leurs renvois à la documentation (docs/linux.md, « Le réseau ») ouvrent
// le fichier sur GitHub, à la section nommée, dans la version qui tourne
// (le tag de l'image, sinon master).
const REPO = "https://github.com/c4software/llm-proxy/blob/";
// L'ancre que GitHub donne à un titre : minuscules, ponctuation retirée
// (lettres accentuées gardées), espaces → tirets.
const slug = (title) => title.toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, "")
  .trim().replace(/\s/g, "-");
const DOC_REF = /`?((?:docs|bench)\/[\w.-]+\.md|README\.md)`?(?:,\s*«\s*([^»]+?)\s*»)?/g;
export function docHtml(text, version) {
  const ref = /^v\d/.test(version || "") ? version : "master";
  const md = String(text || "").replace(DOC_REF, (_, file, section) => {
    const url = REPO + ref + "/" + file + (section ? "#" + encodeURIComponent(slug(section)) : "");
    return `[${file}${section ? `, « ${section} »` : ""}](${url})`;
  });
  return Markdown.render(md);
}

const FORM_FLAT = new Set(["proxy.log_level", "proxy.api_keys", "proxy.exempt_paths",
  "fair_share.tokens_per_hour", "anthropic.enabled", "anthropic.model_map.default",
  "responses.enabled", "chat.hosted_tools", "chat.always", "chat.always_except",
  "tools.max_calls", "mcp_server.enabled", "ui.chat", "ui.chat_model",
  "files.public_url", "stats.retention_days"]);
const BACKEND_FORM_KEYS = ["url", "api_key", "api", "quotas", "images", "force_tool_choice",
                           "max_tokens", "fair_share", "chat_template"];
// Les clés d'un serveur MCP partagé que l'onglet MCP règle (comme
// ui/mcp_routes.MANAGED) : en-têtes compris.
const MCP_TAB_KEYS = ["url", "enabled", "headers", "per_account", "account_header",
                      "account_help", "exclude"];
const OIDC_FORM_KEYS = ["issuer", "client_id", "client_secret", "redirect_uri",
                        "new_accounts", "session_days", "max_keys_per_account", "label"];
function formCovers(path) {
  const [top, a, b] = path;
  if (top === "backends") return path.length === 3 && BACKEND_FORM_KEYS.includes(b);
  if (top === "tools" && a === "mcp" && path.length >= 4) return MCP_TAB_KEYS.includes(path[3]);
  if (top === "oidc") return path.length === 2 && OIDC_FORM_KEYS.includes(a);
  if (top === "tools" && path.length === 3 && TOOL_LIST.some((t) => t.id === a)) {
    const tool = TOOL_LIST.find((t) => t.id === a);
    return b === "enabled" || (b === "model" && !!tool.model)
      || (a === "web_search" && b === "searxng_url")
      || (a === "code_execution" && (b === "url" || b === "token"));
  }
  return FORM_FLAT.has(path.join("."));
}
const kindOf = (v) => typeof v === "boolean" ? "bool" : typeof v === "number" ? "number"
  : typeof v === "string" ? "string"
  : Array.isArray(v) && v.every((x) => typeof x === "string") ? "list" : "json";
const asText = (v, kind) => kind === "list" ? v.join(", ")
  : kind === "json" ? JSON.stringify(v) : v;

export function advancedRows(values, defaultPaths, docs = {}) {
  const rows = [];
  const defaults = new Set(defaultPaths);
  const walk = (node, path) => {
    for (const [k, v] of Object.entries(node)) {
      const p = [...path, k];
      if (v && typeof v === "object" && !Array.isArray(v)) { walk(v, p); continue; }
      if (formCovers(p)) continue;
      const kind = kindOf(v);
      rows.push({ path: p, group: path.join(".") || "(racine)", key: k, kind, orig: v,
                  value: asText(v, kind), isDefault: defaults.has(p.join(".")), error: "",
                  doc: docs[p.join(".")] || "" });
    }
  };
  walk(values || {}, []);
  return rows;
}

// La valeur saisie, typée comme l'originale : {value} ou {error}.
export function parseAdv(row) {
  if (row.kind === "bool") return { value: row.value };
  if (row.kind === "number") {
    const n = Number(row.value);
    return row.value === "" || Number.isNaN(n) ? { error: "nombre attendu" } : { value: n };
  }
  if (row.kind === "list") return { value: csv(row.value) };
  if (row.kind === "json") {
    try { return { value: JSON.parse(row.value) }; } catch { return { error: "JSON invalide" }; }
  }
  return { value: row.value };
}
