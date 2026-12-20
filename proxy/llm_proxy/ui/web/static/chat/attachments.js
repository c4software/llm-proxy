// @ts-check
/*
  Les PIÈCES JOINTES du chat : une image (data URL, au modèle de la lire),
  un fichier texte (joint au message entre balises <file name="…">), ou
  un audio (data URL, pour un modèle de transcription ; voice/transcribe.js).
  Le reste est refusé. readAttachment(fichier, borne) → la pièce jointe,
  ou lève une Error dont le message se montre à côté de son nom. `borne` :
  la taille d'un fichier gardé avec la conversation ([ui].asset_max_bytes,
  donnée par /ui/session) ; une image est en plus bornée à MAX_IMAGE.
  Sans borne lisible, le proxy reste seul juge (il refuse au-delà).
*/
import { size } from "../lib/format.js";

const MAX_TEXT_FILE = 256 * 1024;
const MAX_IMAGE = 8_000_000;
const AUDIO_EXT = /\.(wav|mp3|m4a|aac|ogg|oga|opus|flac|webm)$/i;
const TEXT_EXT = /\.(txt|md|markdown|csv|tsv|json|jsonl|ya?ml|toml|ini|cfg|conf|log|xml|html?|css|js|mjs|ts|tsx|jsx|py|rb|go|rs|java|kt|c|h|cc|cpp|hpp|cs|php|sh|bash|zsh|sql|r|lua|swift|vue|svelte|tex|env|dockerfile|makefile)$/i;

/** La borne d'un fichier gardé, ou Infinity si elle manque.
 * @param {unknown} assetMax */
const cap = (assetMax) => typeof assetMax === "number" && Number.isFinite(assetMax)
  && assetMax >= 0 ? assetMax : Infinity;

/** Le refus d'un fichier de ce genre et de cette taille, ou "".
 * @param {"image"|"audio"} kind @param {number} bytes @param {unknown} assetMax */
export function tooBig(kind, bytes, assetMax) {
  const max = kind === "image" ? Math.min(MAX_IMAGE, cap(assetMax)) : cap(assetMax);
  return bytes > max ? `${kind} de plus de ${size(max)}` : "";
}

const readAs = (file, how) => new Promise((resolve, reject) => {
  const r = new FileReader();
  r.onload = () => resolve(r.result);
  r.onerror = () => reject(r.error);
  r[how](file);
});

// Un fichier qui se lit comme du texte : par son type, ou son extension.
const isText = (file) => file.type.startsWith("text/") || TEXT_EXT.test(file.name)
  || /json|xml|yaml|javascript|toml|csv/.test(file.type);

/** @param {File} file @param {unknown} assetMax */
export async function readAttachment(file, assetMax) {
  if (file.type.startsWith("image/")) {
    const refused = tooBig("image", file.size, assetMax);
    if (refused) throw new Error(refused);
    return { kind: "image", name: file.name, type: file.type,
             size: file.size, data: await readAs(file, "readAsDataURL") };
  }
  if (file.type.startsWith("audio/") || AUDIO_EXT.test(file.name)) {
    const refused = tooBig("audio", file.size, assetMax);
    if (refused) throw new Error(refused);
    return { kind: "audio", name: file.name, type: file.type || "audio/*",
             size: file.size, data: await readAs(file, "readAsDataURL") };
  }
  if (isText(file)) {
    if (file.size > MAX_TEXT_FILE) throw new Error("fichier texte de plus de 256 Ko");
    return { kind: "text", name: file.name, type: file.type || "text/plain",
             size: file.size, data: await readAs(file, "readAsText") };
  }
  throw new Error("seuls les images, les audios et les fichiers texte sont acceptés");
}
