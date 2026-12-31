// @ts-check
/*
  Le module DÉCISION : l'onglet d'un compte qui voit un modèle de décision.
  Ses modèles sont lus à part de la session (/ui/decision) : le catalogue
  d'un backend lent ne retient pas la page.
*/
import { call } from "../../lib/http.js";
import { lazy } from "../../lib/lazy.js";

export default {
  id: "decision",
  label: "Décision",
  tab: {
    icon: "M3 6.5l2 2 4-4M3 17l2 2 4-4M13 7h8M13 17.5h8",
    component: lazy(() => import("./DecisionView.vue")),
    missing: "Aucun modèle de décision n'est servi pour l'instant.",
    props: async () => {
      const { models } = await call("GET", "/ui/decision");
      return models.length ? { models } : null;
    },
  },
};
