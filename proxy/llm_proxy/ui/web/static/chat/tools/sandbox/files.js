// @ts-check
/*
  Les FICHIERS des bacs, côté page.

  En entrée (`files` d'un outil) : des chemins du dossier ouvert, ou des
  noms de pièces jointes du fil — lus ici, passés au bac en octets. Leurs
  données ne partent pas au modèle. La VM Linux, qui garde ses fichiers,
  reçoit les pièces jointes d'office (attachments ; linuxvm.js).

  En sortie : ce que le code a produit, rendu sous la réponse.
    texte (csv, json, svg, md…)   un fichier à télécharger (save_file)
    autre (zip, pdf, docx…)       un fichier binaire à télécharger, gardé
                                  par le proxy (saveBytes)
    image (png, jpeg, webp, gif)  montrée sous la réponse, et jointe au
                                  résultat pour le modèle s'il lit les
                                  images (la première seulement)
    graphique (chart() du bac)    une carte INTERACTIVE dans le corps de la
                                  réponse (Chart.js, ChartCard.vue), son
                                  PNG joint au résultat comme une image
*/
import { saveFile, saveBytes } from "../page/save.js";
import { dataBytes, dataUrl } from "../../../lib/files.js";
import { dataUrl as keptUrl, ownImage as own } from "../../history.js";

const MAX_FILE = 100e6;              // octets d'un fichier lu
const MAX_FILES = 20;
const MAX_IMAGE = 5e6;               // octets d'une image produite
const MAX_OUTPUTS = 10;

const IMAGE = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", gif: "image/gif" };
const TEXT = /^(txt|csv|tsv|json|jsonl|ndjson|md|markdown|html?|xml|svg|ya?ml|toml|ini|log|sql|js|mjs|css|php|py|sh|ics|tex)$/;
// Des formats binaires même quand leurs octets se lisent en texte (un PDF
// non compressé) : toujours en téléchargement.
const BINARY = /^(pdf|zip|gz|tgz|tar|bz2|xz|7z|rar|docx?|xlsx?|pptx?|od[tsp]|epub|bin|exe|wasm|sqlite|db)$/;

// Le texte des octets d'un fichier : son extension le dit texte, ou ce sont
// des octets UTF-8 valides sans octet nul (hors format binaire) ; null sinon.
function asText(bytes, e) {
  if (TEXT.test(e)) return new TextDecoder().decode(bytes);
  if (BINARY.test(e) || bytes.includes(0)) return null;
  try { return new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { return null; }
}

const clean = (p) => String(p || "").trim().replace(/^\.?\/+/, "").replace(/\/+$/, "");
const ext = (name) => ((String(name).match(/\.([^./]+)$/) || [])[1] || "").toLowerCase();

// Les chemins de `args.files`, nettoyés.
export function paths(args) {
  const v = Array.isArray(args.files) ? args.files : args.files ? [args.files] : [];
  return v.map(clean).filter(Boolean);
}

// Le nom d'une pièce jointe tel que le modèle le lit (chat_history.py : « " »
// y devient « ' »), accents composés.
const named = (name) => String(name).replaceAll('"', "'").normalize("NFC");

// Une pièce jointe que la page peut lire : dans la page, ou gardée par le
// proxy ; jamais une adresse d'un autre site.
const readable = (a) => a.kind === "text" || own(a.data);
const contentOf = async (a) => (a.kind === "text" ? new TextEncoder().encode(a.data) : dataBytes(await keptUrl(a.data)));

/** Ce que l'utilisateur a joint à la conversation, le plus récent de chaque
 * nom : [{name, from, bytes}] — `from`, le message qui l'apporte.
 * @param {any} conv @returns {{name: string, from: string, bytes: () => Promise<Uint8Array>}[]} */
export function attachments(conv) {
  const last = new Map();
  for (const m of conv.messages || []) {
    for (const a of (m.role === "user" && m.attachments) || []) {
      const name = named(a.name).split("/").pop();
      if (readable(a) && name && name !== "." && name !== "..") last.set(name, { name, from: String(m.id), bytes: () => contentOf(a) });
    }
  }
  return [...last.values()];
}

// Les octets d'un fichier nommé par le modèle : le dossier ouvert d'abord,
// puis la pièce jointe la plus récente de ce nom.
async function bytesOf(ctx, path) {
  const ws = ctx.ws;
  if (ws && ws.files.has(path)) {
    const file = ws.files.get(path);
    if (file.size > MAX_FILE) throw new Error(`plus de ${MAX_FILE / 1e6} Mo`);
    return new Uint8Array(await file.arrayBuffer());
  }
  const wanted = [path, path.split("/").pop()].map(named);
  const msgs = (ctx.conv && ctx.conv.messages) || [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    const a = (msgs[i].attachments || []).find((x) => readable(x) && wanted.includes(named(x.name)));
    if (a) return contentOf(a);
  }
  throw new Error(ws ? `introuvable dans le dossier « ${ws.name} » ni dans les pièces jointes`
    : "introuvable dans les pièces jointes (et aucun dossier n'est ouvert)");
}

// Les fichiers d'entrée → [{name, bytes}] ; lève une Error dont le message
// se lit tel quel (« fichier « x » : … »).
export async function inputs(ctx, list) {
  if (list.length > MAX_FILES) throw new Error(`${MAX_FILES} fichiers au plus par appel`);
  const out = [];
  for (const p of list) {
    try {
      out.push({ name: p, bytes: await bytesOf(ctx, p) });
    } catch (e) {
      throw new Error(`fichier « ${p} » : ${e.message}`);
    }
  }
  return out;
}

// Les fichiers produits ({name, bytes | text, chart?}) → dans la réponse.
// Rend {lines, image, keep} : ce que le résultat en dit, l'image pour le
// modèle, et les cartes durables (les graphiques interactifs).
export async function deliver(ctx, produced) {
  const lines = [];
  const keep = [];
  let image = "";
  const live = ctx.live || {};
  const charts = (produced || []).filter((f) => f.chart).length;
  for (const [i, f] of (produced || []).entries()) {
    const name = String(f.name || "").split("/").pop().trim();
    if (i >= MAX_OUTPUTS) { lines.push(`Error: « ${name} » non rendu (${MAX_OUTPUTS} fichiers au plus).`); continue; }
    if (!name) { lines.push("Error: un fichier produit sans nom."); continue; }
    const e = ext(name);
    if (IMAGE[e] && f.bytes) {
      if (f.bytes.length > MAX_IMAGE) { lines.push(`Error: image « ${name} » de plus de ${MAX_IMAGE / 1e6} Mo.`); continue; }
      const data = await dataUrl(f.bytes, IMAGE[e]);
      let line;
      if (f.chart) {
        // Un graphique : sa carte interactive, rejouée depuis sa configuration.
        const slot = name.replace(/\.[^.]+$/, "");
        keep.push({ slot, title: f.title || slot, chart: f.chart, width: f.width, height: f.height, file: name });
        line = `Graphique interactif « ${slot} » affiché à l'utilisateur dans le corps de la réponse`
          + (charts > 1 ? ` (${charts} graphiques en tout, tous visibles)` : "")
          + ` ; pour le placer dans ton texte, écrire sur une ligne seule : ![${f.title || slot}](chart:${slot})`;
      } else {
        (live.attachments || (live.attachments = [])).push({ kind: "image", name, data });
        line = `Image « ${name} » montrée à l'utilisateur sous la réponse`;
      }
      if (!ctx.vision) line += " (non jointe : le modèle de la conversation ne lit pas les images).";
      else if (image) line += " (non jointe : seule la première image l'est).";
      else { image = data; line += " ; jointe à ce résultat, à la suite."; }
      lines.push(line);
      continue;
    }
    const text = typeof f.text === "string" ? f.text : f.bytes ? asText(f.bytes, e) : null;
    if (text !== null) { lines.push(saveFile(live, { name, content: text })); continue; }
    if (f.bytes) { lines.push(await saveBytes(live, ctx.conv, { name, bytes: f.bytes })); continue; }
    lines.push(`Error: « ${name} » : un fichier sans contenu.`);
  }
  return { lines, image, keep };
}
