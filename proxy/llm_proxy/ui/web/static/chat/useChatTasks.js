// @ts-check
/*
  Les TÂCHES LONGUES (/ui/tasks, ui/task_turn.py) : une consigne que le
  proxy mène seul dans la conversation, tour après tour, jusqu'à ce que le
  modèle la dise finie ou jusqu'à son échéance.

    /task <durée> <consigne>     la lance dans la conversation affichée
                                 (durée : 90, 3h ou 2h30 — minutesOf)
    running                      la tâche en cours dans celle-ci, ou null
    left                         son temps restant, écrit (« 3 h 12 », timeLeft)
    stop()                       l'arrête
    workspace                    l'archive du dossier de travail de la
                                 dernière tâche de celle-ci ({size, url}), ou null
    live, showLive(), hideLive() la VUE EN DIRECT du dossier de travail du
                                 bac de celle-ci : un artifact projet
                                 (ArtifactPanel, id LIVE_ID), relu à
                                 l'intervalle que donne le proxy tant
                                 qu'elle est montrée

  Les tâches du compte sont relues à l'ouverture, au changement de
  conversation, à chaque synchronisation de l'historique, et toutes les
  3 s (load, appelé par ChatPanel) tant que le proxy écrit dans la
  conversation affichée ; à sa fin, son issue
  s'affiche. Pendant elle, la page n'écrit pas dans la conversation : le
  proxy refuserait (409).
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import * as replies from "./replies.js";
import { minutesText, timeLeft, titleOf } from "../lib/format.js";

const { ref, computed, watch } = Vue;

export const COMMAND = {
  name: "/task", args: "<durée> <consigne>",
  hint: "confier une tâche longue au proxy : il la mène seul, tour après tour, jusqu'à l'échéance",
};

/** Une durée écrite → des minutes : « 90 », « 3h », « 2h30 » ; NaN sinon.
 * @param {string} text */
export function minutesOf(text) {
  const m = /^(?:(\d+)|(\d+)h(\d{1,2})?)$/i.exec(text.trim());
  if (!m) return NaN;
  if (m[1] !== undefined) return Number(m[1]);
  const extra = Number(m[3] || 0);
  return extra < 60 ? Number(m[2]) * 60 + extra : NaN;
}

/** L'id de la vue en direct dans le panneau des artifacts : hors de
 * l'alphabet des ids d'artifacts (tools/page/artifacts.js, slug). */
export const LIVE_ID = "_workspace-live";

const ENDED = { done: "finie", incomplete: "incomplète", stopped: "arrêtée", failed: "en échec" };

/** @param {{current: any, enabled: boolean, save: (c: any) => Promise<any>,
 *   onUnauthorized: () => void}} o */
export function useChatTasks({ current, enabled, save, onUnauthorized }) {
  /** @type {import("vue").Ref<any[]>} */
  const list = ref([]);
  /** @type {import("vue").Ref<Record<string, {size: number}>>} */
  const workspaces = ref({});
  const maxMinutes = ref(0);
  const now = ref(Date.now());
  const loaded = ref(false);

  /** La tâche en cours dans la conversation `cid`, ou null. @param {string} cid */
  const runningIn = (cid) => list.value.find((t) => t.status === "running" && t.conversation === cid) || null;
  const running = computed(() => (current.value && runningIn(current.value.id)) || null);
  const left = computed(() => (running.value
    ? timeLeft(running.value.deadline - now.value / 1000) : ""));
  const workspace = computed(() => {
    const c = current.value;
    const w = c && workspaces.value[c.id];
    return w ? { size: w.size, url: `/ui/conversations/${encodeURIComponent(c.id)}/workspace` } : null;
  });

  /** @param {string} cid @param {any} e */
  function failed(cid, e) {
    if (e.status === 401) onUnauthorized();
    else replies.say(cid, "Tâche longue : " + e.message);
  }

  async function load() {
    if (!enabled) return;
    let before;
    try {
      const r = await call("GET", "/ui/tasks");
      before = list.value.filter((t) => t.status === "running");
      list.value = r.tasks;
      workspaces.value = r.workspaces || {};
      maxMinutes.value = r.max_minutes;
      loaded.value = true;
    } catch (e) {
      if (e.status === 401) onUnauthorized();
      return;
    }
    now.value = Date.now();
    // Celles qui viennent de finir : leur issue, dans leur conversation.
    for (const t of list.value) {
      if (t.status === "running" || !before.some((b) => b.id === t.id)) continue;
      const why = t.summary || t.error;
      replies.say(t.conversation, `Tâche ${ENDED[t.status] || t.status}${why ? " : " + why : ""}`);
    }
  }

  /** /task <durée> <consigne> → vrai si c'était la commande.
   * @param {string} text */
  async function command(text) {
    if (!/^\/task\b/i.test(text.trim())) return false;
    const m = text.trim().match(/^\/task\s+(\S+)\s+(\S[\s\S]*)$/i);
    const minutes = m ? minutesOf(m[1]) : NaN;
    const c = current.value;
    if (!(minutes >= 1)) {
      const most = maxMinutes.value ? minutesText(maxMinutes.value) : "?";
      replies.say(c.id, `Usage : /task <durée : 90, 3h ou 2h30 ; de 1 min à ${most}> <consigne>`);
    } else if (c.incognito) {
      replies.say(c.id, "Pas de tâche longue en incognito.");
    } else {
      try {
        // La conversation enregistrée d'abord, même vide : la tâche y écrit.
        // Neuve, elle prend pour titre le début de la consigne (comme un
        // premier message du chat).
        if (!c.messages.length) c.title = titleOf(m[2]);
        await save(c);
        const t = await call("POST", "/ui/tasks",
          { conversation: c.id, prompt: m[2].trim(), minutes, model: c.model });
        list.value = [t, ...list.value];
        now.value = Date.now();
        replies.say(c.id, "");
      } catch (e) {
        failed(c.id, e);
      }
    }
    return true;
  }

  async function stop() {
    const t = running.value;
    if (!t) return;
    try {
      await call("POST", `/ui/tasks/${t.id}/stop`, {});
    } catch (e) {
      if (e.status !== 409) failed(t.conversation, e);
    }
    await load();
  }

  /** @type {import("vue").Ref<any>} */
  const live = ref(null);
  let liveFor = "";
  let liveTimer = 0;
  let liveEvery = 0;                 // l'intervalle de relecture du proxy (s)
  let liveSeq = 0;                   // une lecture plus récente, ou la vue fermée : la réponse est oubliée

  async function readLive() {
    clearTimeout(liveTimer);
    const cid = liveFor;
    const seq = ++liveSeq;
    if (!cid) return;
    let r;
    try {
      r = await call("GET", `/ui/conversations/${encodeURIComponent(cid)}/workspace/live`);
    } catch (e) {
      if (e.status === 401) { onUnauthorized(); return; }
      if (seq === liveSeq) replies.say(cid, "Dossier de travail : " + e.message);
      r = null;
    }
    if (seq !== liveSeq || liveFor !== cid) return;
    if (r) {
      // Un projet n'est jamais vide (le panneau affiche un fichier) : sans
      // fichier, une note en tient lieu.
      const files = r.files.length ? r.files.map((f) => ({ path: f.path, content: f.content }))
        : [{ path: "(vide)", content: r.open ? "Le dossier de travail est vide."
          : "Pas de bac : le modèle n'a pas encore exécuté de code dans cette conversation, ou son bac a expiré." }];
      const left = r.skipped.length ? ` · ${r.skipped.length} écarté(s)` : "";
      // `live` : ni débogage ni pont (ArtifactPanel) ; le réseau ouvert par
      // l'utilisateur passe d'une lecture à la suivante.
      live.value = { id: LIVE_ID, title: "Dossier de travail (en direct)" + left, live: true,
                     debug: false, network: !!(live.value && live.value.network),
                     versions: [{ type: "project", files, at: Date.now() }] };
    }
    // Après une erreur, l'intervalle de la dernière réponse ; sans réponse
    // encore, pas de relecture.
    if (r) liveEvery = r.refresh;
    if (liveEvery > 0) liveTimer = window.setTimeout(readLive, liveEvery * 1000);
  }
  /** La vue en direct de la conversation affichée, lue tout de suite. */
  function showLive() {
    if (!current.value) return Promise.resolve();
    liveFor = current.value.id;
    return readLive();
  }
  function hideLive() {
    liveFor = "";
    liveSeq++;
    liveEvery = 0;
    clearTimeout(liveTimer);
    live.value = null;
  }

  watch(() => current.value && current.value.id, () => { hideLive(); load(); }, { immediate: true });

  // Les tâches relues au moins une fois : `running` dit vrai.
  return { running, runningIn, left, workspace, loaded, load, command, stop, live, showLive, hideLive };
}
