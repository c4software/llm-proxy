// @ts-check
// Composable des cartes d'outils (en attente, feuille du bas, cartes durables)
// et des fichiers produits (aperçu, téléchargement).
import { ref, reactive, computed, watch } from "vue";
import * as tools from "./tools/index.js";
import { download, useCopy } from "../lib/files.js";
import { Markdown } from "../lib/markdown.js";
import * as replies from "./replies.js";
import * as workspace from "./workspace.js";
import { ChatStore } from "./store.js";
import { pushStep } from "./turn.js";

const PREVIEW_MAX = 500_000;
const TEXT_MAX = 5_000_000;          // octets : au-delà, un texte se télécharge sans aperçu

const GONE = (/** @type {any} */ f) => `${f.name} : introuvable dans ce navigateur (supprimé, ou créé sur un autre).`;

export function useChatCards({
  current, folders, folderTick, modelEntry, streaming, status, onPin, respond,
}) {
  function toolCtx(conv, live, signal = undefined) {
    return {
      conv, live, ws: folders.get(conv.id) || null,
      vision: !!(modelEntry(conv.model) || {}).vision, download, signal,
      running: () => replies.busy(conv.id),
      latest: () => (current.value && current.value.id === conv.id ? current.value : conv),
    };
  }

  // La carte de `c` répondue ; une autre conversation peut être affichée.
  function settle(c, m, result) {
    if (!ChatStore.holds(c) || replies.busy(c.id) || !m.waiting) return;
    m.waiting.result = result;
    if (current.value === c) onPin();
    respond(c, m);
  }

  async function cardAct(m, action, payload) {
    const w = m.waiting;
    if (!w || w.busy || streaming.value) return;
    const c = current.value;
    const ctx = toolCtx(c, m);
    const rev = ctx.ws && ctx.ws.rev;
    let out = null;
    w.busy = true;
    try {
      out = await tools.act(w, action, ctx, payload);
      if (ctx.ws && ctx.ws.rev !== rev) folderTick.value++;   // écrit dans le dossier ouvert
    } catch (e) {
      replies.say(c.id, e.message);
    } finally {
      w.busy = false;
    }
    if (!out || m.waiting !== w) return;
    tools.release(w);
    if (out.image) {
      (m.attachments || (m.attachments = [])).push({
        kind: "image", name: out.name || "image.jpg", data: out.image,
      });
      w.image = out.image;
    }
    settle(c, m, out.result);
  }

  const cardView = (w) => tools.view(w);
  const keptView = (k) => tools.keptView(k);
  const keptNotes = reactive({});

  async function keptAct(m, k, action) {
    if (keptNotes[k.id] === "…") return;
    keptNotes[k.id] = "…";
    try {
      keptNotes[k.id] = (await tools.keptAct(k, action, toolCtx(current.value, m))) || "";
    } catch (e) {
      keptNotes[k.id] = e.message;
    }
  }

  const cardComponent = (w) => tools.component(w);
  const cardPlacement = (w) => tools.placement(w);
  const cardPending = (w) => tools.pending(w);
  const folderCtx = () => (folderTick.value, current.value ? toolCtx(current.value, null) : {});

  const sheet = computed(() => {
    const ms = (current.value && current.value.messages) || [];
    const m = ms[ms.length - 1];
    return m && m.waiting && tools.placement(m.waiting) === "sheet" ? m : null;
  });
  const sheetOpen = ref(true);
  watch(() => sheet.value && sheet.value.waiting.id, (id) => { if (id) sheetOpen.value = true; });

  const extOf = (name) => ((String(name).match(/\.([a-z0-9]{1,6})$/i) || [])[1] || "txt").toUpperCase();
  const filePreview = ref(null);
  const { copied: previewCopied, copy: copyPreview } = useCopy();

  async function contentOut(f) {
    const content = await tools.fileContent(f);
    if (content === null || content === undefined) {
      status.value = GONE(f);
    }
    return content;
  }

  async function downloadOut(f) {
    const content = await contentOut(f);
    if (content !== null && content !== undefined) download({ name: f.name, content }, f.type);
  }

  // Dans le dossier ouvert, quand le navigateur permet d'y écrire
  // (ToFolder.vue) : `read` rend les fichiers à y mettre, `known` les
  // chemins que l'utilisateur accepte de remplacer.
  // `writableFolder` : le numéro de ce dossier, 0 sans.
  const writableFolder = computed(() => {
    const ws = (folderTick.value, current.value && folders.get(current.value.id));
    return ws && ws.root ? ws.id : 0;
  });
  async function intoFolder(read, known) {
    const c = current.value, ws = folders.get(c.id), rev = ws.rev;
    try {
      return await workspace.put(ws, read, known, () => folders.get(c.id) === ws);
    } catch (e) {
      replies.say(c.id, "Dossier : " + e.message);
      return null;
    } finally {
      if (ws.rev !== rev) folderTick.value++;
    }
  }
  const outIntoFolder = (f, known) => intoFolder(async () => {
    const content = await tools.fileContent(f);
    if (content === null || content === undefined) throw new Error(GONE(f));
    return [{ path: f.name, content }];
  }, known);

  async function openOut(f) {
    const content = await contentOut(f);
    if (content === null || content === undefined) return;
    const binary = !!(f.url || f.held) || (typeof content !== "string"
      && (content.length > TEXT_MAX || content.subarray(0, 8192).includes(0)));
    if (binary) { download({ name: f.name, content }, f.type); return; }
    const text = typeof content === "string" ? content : new TextDecoder().decode(content);
    const shown = text.length > PREVIEW_MAX ? text.slice(0, PREVIEW_MAX) : text;
    const md = /\.(md|markdown)$/i.test(f.name);
    filePreview.value = {
      f, name: f.name, text, shown, cut: text.length - shown.length,
      html: md ? Markdown.render(shown) : "",
    };
  }

  function abandonWaiting(c) {
    const m = c.messages[c.messages.length - 1];
    if (!m || !m.waiting || !m.step) return;
    const waited = tools.abandon(m.waiting);
    for (const q of m.step.queue) {
      const result = q.id === m.waiting.id ? waited : "Non exécuté : l'utilisateur est passé à autre chose.";
      m.step.calls.push({ ...q, result });
      const chip = m.tools.find((t) => t.id === q.id);
      if (chip) Object.assign(chip, { status: "error", preview: result, chars: result.length });
    }
    pushStep(m, m.step);
    m.waiting = null;
  }

  return {
    toolCtx, cardAct, cardView, keptView, keptNotes, keptAct, cardComponent,
    cardPlacement, cardPending, folderCtx, sheet, sheetOpen, extOf, filePreview,
    previewCopied, copyPreview, downloadOut, openOut, writableFolder, intoFolder, outIntoFolder, abandonWaiting,
  };
}
