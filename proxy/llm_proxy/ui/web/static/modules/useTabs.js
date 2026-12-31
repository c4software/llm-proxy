// @ts-check
/*
  Les onglets des modules (index.js) ouverts au compte de la session.
  useTabs(session) rend, par id de module : ce que reçoit sa vue, `null`
  sans onglet pour ce compte, rien tant qu'on ne sait pas. Relu à chaque
  lecture de la session ; oublié dès que le compte change. Une lecture qui
  échoue garde ce qu'on savait.
*/
import { reactive, watch } from "vue";
import { TABS } from "./index.js";

/** @param {import("vue").Ref<any>} session */
export function useTabs(session) {
  /** @type {Record<string, any>} */
  const open = reactive({});
  watch(session, (s, old) => {
    if (!s || s.client !== old?.client) for (const id of Object.keys(open)) delete open[id];
    if (!s) return;
    for (const { id, tab } of TABS) {
      const got = tab.props(s);
      if (!(got instanceof Promise)) { open[id] = got || null; continue; }
      got.then((props) => { if (session.value === s) open[id] = props || null; },
               () => { if (session.value === s) open[id] ??= null; });
    }
  });
  return open;
}
