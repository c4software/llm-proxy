// @ts-check
/*
  Copier et télécharger un texte produit par la page ; des octets en data
  URL (dataUrl), et l'inverse (dataBytes).
*/
import * as Vue from "vue";
import { useClipboard } from "@vueuse/core";
const { ref } = Vue;

// `copied` : le nom du dernier fichier copié, le temps d'afficher « Copié ».
// `legacy` : en HTTP sur un réseau local, le navigateur n'offre pas
// navigator.clipboard.
export function useCopy() {
  const clipboard = useClipboard({ legacy: true });
  const copied = ref("");
  async function copy(file) {
    try {
      await clipboard.copy(file.content);
      copied.value = file.name;
      setTimeout(() => { if (copied.value === file.name) copied.value = ""; }, 1400);
    } catch { /* refusé par le navigateur : le texte reste sélectionnable */ }
  }
  return { copied, copy };
}

/** Copier `text` au clic d'un bouton, qui dit « Copié » un instant ;
 * `refused` : le navigateur ne l'a pas permis.
 * @param {() => void} refused @returns {(text: string, button?: HTMLElement | null) => Promise<void>} */
export function useCopyText(refused) {
  const clipboard = useClipboard({ legacy: true });
  const shown = new Map();             // bouton → son libellé, le temps de « Copié »
  return async (text, button) => {
    try { await clipboard.copy(text); } catch { refused(); return; }
    if (!button || shown.has(button)) return;
    shown.set(button, button.textContent);
    button.textContent = "Copié";
    setTimeout(() => { button.textContent = shown.get(button); shown.delete(button); }, 1200);
  };
}

// {name, content, download?} : le navigateur l'enregistre.
export function download(file, type = "text/plain;charset=utf-8") {
  const blob = new Blob([file.content], { type });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = file.download || file.name.split("/").pop();
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/** Des octets (ou un Blob) en data URL `data:<type>;base64,…`.
 * @param {Uint8Array | Blob} data @param {string} type @returns {Promise<string>} */
export async function dataUrl(data, type) {
  const bytes = data instanceof Uint8Array ? data : new Uint8Array(await data.arrayBuffer());
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return `data:${type};base64,${btoa(binary)}`;
}

/** Les octets d'une data URL en base64. @param {string} url @returns {Uint8Array} */
export function dataBytes(url) {
  const binary = atob(url.slice(url.indexOf(",") + 1));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}
