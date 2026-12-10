// @ts-check
/*
  L'assistant « Ajouter un serveur MCP » de Configuration → MCP, sans Vue :
  le nom proposé, l'en-tête choisi, et les corps envoyés à /ui/mcp
  (ui/mcp_routes.py). Une clé ou une valeur d'en-tête laissée vide à la
  modification garde la valeur enregistrée (le proxy la reprend si
  l'adresse garde son origine).
*/

// Un nom de serveur : comme tools/mcp/protocol._NAME (le préfixe de ses
// outils, `<nom>_<outil>`).
export const NAME = /^[A-Za-z0-9_-]{1,32}$/;

// « Envoyer en tant que » : les en-têtes courants, puis un autre.
export const HEADERS = [
  { id: "bearer", header: "Authorization", label: "Authorization: Bearer <clé>" },
  { id: "x-api-key", header: "X-API-Key", label: "X-API-Key: <clé>" },
  { id: "other", header: "", label: "Autre en-tête…" },
];

/** Le nom proposé : celui que le serveur se donne, sinon le premier mot
 *  de son hôte (sans www), réduit aux caractères permis. */
export function suggestName(serverName, url) {
  let base = String(serverName || "");
  if (!base) {
    try {
      const host = new URL(String(url)).hostname.replace(/^www\./, "");
      // Une adresse IP ne dit rien du serveur.
      base = /^[\d.]+$|:/.test(host) ? "" : host.split(".")[0] || host;
    } catch { base = ""; }
  }
  const name = base.trim().replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 32);
  return NAME.test(name) ? name : "mcp";
}

/** Le choix de la liste pour un en-tête enregistré. */
export function headerChoice(header) {
  const h = String(header || "").toLowerCase();
  return (HEADERS.find((c) => c.header && c.header.toLowerCase() === h) || HEADERS[2]).id;
}

/**
 * Un formulaire neuf, ou celui d'un serveur enregistré (`server` : une
 * entrée de GET /ui/mcp ; `shared` : un partagé, avec ses `settings`).
 * @param {any} [server]
 * @param {boolean} [shared]
 */
export function newForm(server = null, shared = false) {
  const s = shared ? (server && server.settings) || {} : server || {};
  const auth = shared ? s.auth || "none" : server && server.header ? "common" : "none";
  const header = (shared ? s.header : server && server.header) || "Authorization";
  return {
    id: shared ? null : (server && server.id) || null,
    editing: !!server, shared: !!shared,
    url: s.url || (server && server.url) || "", name: (server && server.name) || "",
    // Aucune, ou une clé : commune (`common`) ou de chaque compte
    // (`account`, partagé seulement).
    auth, choice: headerChoice(header), header,
    key: "", hasKey: shared ? auth === "common" : !!(server && server.has_key),
    extra: ((shared ? s.extra : server && server.extra) || []).map((n) => ({ name: n, value: "" })),
    help: s.account_help || "", exclude: s.exclude || [], enabled: s.enabled !== false,
  };
}

/** L'en-tête qui porte la clé. */
export function keyHeader(form) {
  const c = HEADERS.find((x) => x.id === form.choice);
  return (c && c.header) || String(form.header || "").trim();
}

function extras(form) {
  return Object.fromEntries(form.extra.filter((e) => String(e.name).trim())
    .map((e) => [String(e.name).trim(), String(e.value)]));
}

/** Le corps d'un essai (POST /ui/mcp/probe). */
export function probeBody(form) {
  const body = { url: String(form.url).trim(), auth: form.auth, extra: extras(form) };
  if (form.auth !== "none") body.header = keyHeader(form);
  if (form.key) body.key = form.key;
  if (String(form.name).trim()) body.name = String(form.name).trim();
  if (form.editing && form.shared) body.shared = form.name;
  else if (form.id) body.id = form.id;
  return body;
}

/** Le corps d'un enregistrement : un serveur du compte, ou (`shared`) un
 *  partagé, avec l'empreinte `base` du fichier lu. */
export function saveBody(form, base = "") {
  const url = String(form.url).trim(), extra = extras(form);
  if (!form.shared) {
    const body = { name: String(form.name).trim(), url, extra };
    if (form.auth !== "none") Object.assign(body, { header: keyHeader(form), key: form.key });
    return body;
  }
  const body = { base, url, auth: form.auth, extra, exclude: form.exclude, enabled: form.enabled };
  if (form.auth !== "none") body.header = keyHeader(form);
  if (form.auth === "common") body.key = form.key;
  if (form.auth === "account") body.account_help = form.help;
  return body;
}

/** Ce qui manque avant d'essayer ou d'enregistrer ; «» : rien. */
export function missing(form, saving) {
  if (!/^https?:\/\/[^/]/.test(String(form.url).trim())) return "Une adresse http(s) est attendue.";
  if (saving && !NAME.test(String(form.name).trim()))
    return "Nom : 1 à 32 caractères parmi lettres, chiffres, « _ » et « - ».";
  if (form.auth !== "none" && !keyHeader(form)) return "Le nom de l'en-tête est attendu.";
  if (saving && form.auth === "common" && !form.key && !form.hasKey) return "La clé est attendue.";
  if (form.extra.some((e) => String(e.name).trim() && !e.value && !form.editing))
    return "Chaque en-tête supplémentaire attend sa valeur.";
  return "";
}
