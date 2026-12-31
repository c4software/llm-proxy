// @ts-check
/*
  Les webhooks du compte (/ui/webhooks), que partagent les entrants et les
  sortants : les deux listes, la dernière erreur, et le bouton qui attend
  son deuxième clic (« Supprimer ? », « Régénérer ? »).
*/
import { reactive } from "vue";
import { call } from "../../lib/http.js";

export function useWebhooks() {
  const hooks = reactive({
    incoming: /** @type {any[]} */ ([]),
    outgoing: /** @type {any[]} */ ([]),
    path: "/hooks/",                                  // devant le jeton d'un entrant
    error: "",
    armed: /** @type {string | null} */ (null),       // « <action>:<id> »
    load, arm, remove,
  });

  async function load() {
    try {
      const d = await call("GET", "/ui/webhooks");
      hooks.incoming = d.incoming || [];
      hooks.outgoing = d.outgoing || [];
      hooks.path = d.path || "/hooks/";
      hooks.error = "";
    } catch (e) { hooks.error = e.message; }
  }
  /** @param {string} k */
  function arm(k) {
    hooks.armed = k;
    setTimeout(() => { if (hooks.armed === k) hooks.armed = null; }, 3000);
  }
  /** Au deuxième clic. @param {"in" | "out"} kind @param {any} h */
  async function remove(kind, h) {
    if (hooks.armed !== kind + ":" + h.id) { arm(kind + ":" + h.id); return; }
    hooks.armed = null;
    try {
      await call("DELETE", `/ui/webhooks/${kind}/` + encodeURIComponent(h.id));
      await load();
    } catch (e) { hooks.error = e.message; }
  }

  return hooks;
}
