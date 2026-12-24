// @ts-check
/*
  Les PIÈCES JOINTES du chat : une image PNG, JPEG, GIF ou WebP (data URL,
  au modèle de la lire), un fichier texte (joint au message entre balises
  <file name="…">), un audio (data URL, pour un modèle de transcription ;
  voice/transcribe.js), ou un FICHIER (data URL ; tableur, PDF, archive,
  autre image, texte trop long pour le message) : le modèle n'en reçoit que le nom et la taille, et le donne à
  ses outils (`files` ; tools/sandbox/files.js).
  readAttachment(fichier, borne) → la pièce jointe,
  ou lève une Error dont le message se montre à côté de son nom. `borne` :
  la taille d'un fichier gardé avec la conversation ([ui].asset_max_bytes,
  donnée par /ui/session) ; une image est en plus bornée à MAX_IMAGE.
  Sans borne lisible, le proxy reste seul juge (il refuse au-delà).
*/
import { dataUrl } from "../lib/files.js";
import { size } from "../lib/format.js";

const MAX_TEXT_FILE = 256 * 1024;    // au-delà, un texte se joint comme fichier
const MAX_IMAGE = 8_000_000;
// Celles que le proxy garde comme images (storage/files.py, sniff).
const IMAGE = /^image\/(png|jpe?g|gif|webp)$/;
// MIDI : des notes, pas un son.
const AUDIO = /^audio\/(?!.*midi?\b)/;
const AUDIO_EXT = /\.(wav|mp3|m4a|aac|ogg|oga|opus|flac|webm)$/i;
const TEXT_EXT = /\.(txt|md|markdown|csv|tsv|json|jsonl|ya?ml|toml|ini|cfg|conf|log|xml|html?|css|js|mjs|ts|tsx|jsx|py|rb|go|rs|java|kt|c|h|cc|cpp|hpp|cs|php|sh|bash|zsh|sql|r|lua|swift|vue|svelte|tex|env|dockerfile|makefile)$/i;

/** La borne d'un fichier gardé, ou Infinity si elle manque.
 * @param {unknown} assetMax */
const cap = (assetMax) => typeof assetMax === "number" && Number.isFinite(assetMax)
  && assetMax >= 0 ? assetMax : Infinity;

/** Le refus d'un fichier de ce genre et de cette taille, ou "".
 * @param {"image"|"audio"|"fichier"} kind @param {number} bytes @param {unknown} assetMax */
export function tooBig(kind, bytes, assetMax) {
  const max = kind === "image" ? Math.min(MAX_IMAGE, cap(assetMax)) : cap(assetMax);
  return bytes > max ? `${kind} de plus de ${size(max)}` : "";
}

// Un fichier qui se lit comme du texte : par son type, ou son extension.
const isText = (file) => file.type.startsWith("text/") || TEXT_EXT.test(file.name)
  || /json|xml|yaml|javascript|toml|csv/.test(file.type);

/** @param {File} file @param {unknown} assetMax */
export async function readAttachment(file, assetMax) {
  const kept = (/** @type {string} */ kind, type = file.type) => dataUrl(file, type)
    .then((data) => ({ kind, name: file.name, type, size: file.size, data }));
  if (!file.size) throw new Error("fichier vide");
  if (IMAGE.test(file.type)) {
    const refused = tooBig("image", file.size, assetMax);
    if (refused) throw new Error(refused);
    return kept("image");
  }
  if (AUDIO.test(file.type) || AUDIO_EXT.test(file.name)) {
    const refused = tooBig("audio", file.size, assetMax);
    if (refused) throw new Error(refused);
    return kept("audio", file.type || "audio/*");
  }
  if (isText(file) && file.size <= MAX_TEXT_FILE) {
    const data = await file.text();
    // Un octet nul : binaire, quoi qu'en dise son type (« openxml » d'un .xlsx).
    if (!data.includes("\0")) return { kind: "text", name: file.name, type: file.type || "text/plain", size: file.size, data };
  }
  const refused = tooBig("fichier", file.size, assetMax);
  if (refused) throw new Error(refused);
  return kept("file", file.type || "application/octet-stream");
}
