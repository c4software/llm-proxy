// @ts-check
/*
  `save_file` : le modèle propose un fichier (CSV, script, Markdown…), en
  puce sous la réponse, à télécharger. Le fichier est gardé dans le
  message (`files`). saveFile sert aussi aux autres outils qui produisent
  un fichier texte (l'agenda, les bacs de code).

  saveBytes : un fichier BINAIRE produit par un bac de code (une archive,
  un PDF…). Ses octets ne vont pas dans le document de la conversation
  (renvoyé en entier à chaque enregistrement) : ils partent au proxy
  (/ui/assets, `produced`), qui le sert en téléchargement, et le message
  n'en garde que l'adresse (`url`). En incognito, rien ne part : ils
  restent dans l'onglet (`held`), perdus à son rechargement.
  fileBytes rend les octets d'un tel fichier.
*/
import { TOOL, FAMILY, PageTool, defineFamily, failure } from "../contract.js";
import { call } from "../../../lib/http.js";
import { dataUrl } from "../../../lib/files.js";

const MAX_FILE = 2e6;          // caractères d'un fichier produit

const MIME = { csv: "text/csv", json: "application/json", md: "text/markdown", html: "text/html",
  svg: "image/svg+xml", xml: "application/xml", js: "text/javascript", py: "text/x-python",
  txt: "text/plain", yaml: "text/yaml", yml: "text/yaml", toml: "text/plain", sh: "text/x-shellscript",
  ics: "text/calendar" };
/** @param {string} name */
const ext = (name) => (String(name).split(".").pop() || "").toLowerCase();

/** Un fichier texte sous la réponse (`live.files`) → le texte du résultat.
 * @param {any} live @param {{name?: string, content?: string, mime?: string}} args */
export function saveFile(live, args) {
  const name = String(args.name || "").split(/[\\/]/).pop().trim();
  if (!name) return failure("`name` est requis.");
  const content = String(args.content ?? "");
  if (content.length > MAX_FILE) return failure(`fichier trop long (${content.length} caractères, ${MAX_FILE} au plus).`);
  const type = args.mime || MIME[ext(name)] || "text/plain";
  (live.files || (live.files = [])).push({ name, type, content, size: new Blob([content]).size });
  return `Fichier « ${name} » proposé au téléchargement sous la réponse.`;
}

// Les octets des fichiers d'une conversation incognito, hors du message
// (et de la réactivité de la page) : id → Uint8Array.
const HELD = new Map();
let heldSeq = 0;

/** Un fichier binaire sous la réponse → le texte du résultat. La borne de
 * taille est celle du proxy ([ui].asset_max_bytes), qui refuse au-delà.
 * @param {any} live @param {any} conv @param {{name: string, bytes: Uint8Array}} f */
export async function saveBytes(live, conv, f) {
  const name = String(f.name || "").split(/[\\/]/).pop().trim();
  if (!name) return failure("`name` est requis.");
  const entry = { name, type: "application/octet-stream", size: f.bytes.length };
  if (conv && conv.incognito) {
    entry.held = "h" + ++heldSeq;
    HELD.set(entry.held, f.bytes);
  } else {
    try {
      const r = await call("POST", "/ui/assets", { conversation: conv && conv.id, name,
                                                    data: await dataUrl(f.bytes, entry.type), produced: true });
      entry.url = r.url;
    } catch (e) {
      return failure(`« ${name} » non gardé : ${e.message}`);
    }
  }
  (live.files || (live.files = [])).push(entry);
  return `Fichier « ${name} » (${size(f.bytes.length)}) proposé au téléchargement sous la réponse.`;
}

const size = (n) => n < 1024 ? `${n} o` : n < 1048576 ? `${(n / 1024).toFixed(1)} Ko` : `${(n / 1048576).toFixed(1)} Mo`;

/** Les octets d'un fichier de saveBytes ; null s'ils ne sont plus là
 * (onglet rechargé, fichier effacé). @param {{url?: string, held?: string}} f */
export async function fileBytes(f) {
  if (f.held) return HELD.get(f.held) || null;
  const r = await fetch(String(f.url));
  return r.ok ? new Uint8Array(await r.arrayBuffer()) : null;
}

class SaveFile extends PageTool {
  constructor() {
    super({ name: TOOL.SAVE_FILE });
  }

  /** @override @param {any} args @param {import("../contract.js").Ctx} ctx */
  run(args, ctx) { return saveFile(ctx.live, args); }

  /** @override @param {any} a */
  summary(a) { return a.name || ""; }
}

export const FAMILIES = [defineFamily({ key: FAMILY.SAVE, tools: [new SaveFile()] })];
