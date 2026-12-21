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

  Les tâches du compte sont relues à l'ouverture, au changement de
  conversation, à chaque synchronisation de l'historique, et toutes les
  3 s (load, appelé par ChatPanel) tant que le proxy écrit dans la
  conversation affichée ; à sa fin, son issue
  s'affiche. Pendant elle, la page n'écrit pas dans la conversation : le
  proxy refuserait (409).
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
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

const ENDED = { done: "finie", incomplete: "incomplète", stopped: "arrêtée", failed: "en échec" };

/** @param {{current: any, enabled: boolean, status: any, save: (c: any) => Promise<any>,
 *   onUnauthorized: () => void}} o */
export function useChatTasks({ current, enabled, status, save, onUnauthorized }) {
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

  /** @param {any} e */
  function failed(e) {
    if (e.status === 401) onUnauthorized();
    else status.value = "Tâche longue : " + e.message;
  }

  async function load() {
    if (!enabled) return;
    const before = running.value;
    try {
      const r = await call("GET", "/ui/tasks");
      list.value = r.tasks;
      workspaces.value = r.workspaces || {};
      maxMinutes.value = r.max_minutes;
      loaded.value = true;
    } catch (e) {
      if (e.status === 401) onUnauthorized();
      return;
    }
    now.value = Date.now();
    const after = before && list.value.find((t) => t.id === before.id);
    if (after && after.status !== "running") {
      const why = after.summary || after.error;
      status.value = `Tâche ${ENDED[after.status] || after.status}${why ? " : " + why : ""}`;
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
      status.value = `Usage : /task <durée : 90, 3h ou 2h30 ; de 1 min à ${most}> <consigne>`;
    } else if (c.incognito) {
      status.value = "Pas de tâche longue en incognito.";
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
        status.value = "";
      } catch (e) {
        failed(e);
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
      if (e.status !== 409) failed(e);
    }
    await load();
  }

  watch(() => current.value && current.value.id, load, { immediate: true });

  // Les tâches relues au moins une fois : `running` dit vrai.
  return { running, runningIn, left, workspace, loaded, load, command, stop };
}
