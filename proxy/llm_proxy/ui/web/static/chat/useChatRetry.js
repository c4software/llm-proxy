// @ts-check
// « Réessayer avec… » (RetryDialog.vue) : la fenêtre vaut pour UNE réponse,
// la dernière. Une réponse qui s'écrit, un message de plus, une autre
// conversation ou une autre vue la ferment, sans qu'elle se rouvre après.
import { computed, ref, watch } from "vue";

/** @typedef {{model: string, reasoning: string}} Choice */

/**
 * @param {{current: import("vue").Ref<any>, blocked: () => boolean,
 *          regenerate: (change: Choice) => void}} deps
 */
export function useChatRetry({ current, blocked, regenerate }) {
  const on = ref("");                 // l'id de la réponse à remplacer
  const allowed = (/** @type {string} */ id) => !!id && !blocked() && !!current.value
    && (current.value.messages.at(-1) || {}).id === id;
  const retryOpen = computed(() => allowed(on.value));
  const closeRetry = () => { on.value = ""; };
  watch(retryOpen, (open) => { if (!open) closeRetry(); }, { flush: "sync" });
  return {
    retryOpen, closeRetry,
    openRetry: (/** @type {any} */ m) => { if (allowed(m.id)) on.value = m.id; },
    retryWith: (/** @type {Choice} */ change) => { closeRetry(); regenerate(change); },
  };
}
