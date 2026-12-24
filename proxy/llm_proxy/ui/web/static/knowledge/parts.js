// @ts-check
/*
  Les PARTIES de la vue Connaissances (KnowledgeView.vue) : ce que les
  modèles gardent d'une conversation à l'autre, un outil par partie. `id`
  est aussi la clé de /ui/session qui dit l'outil (`tool`) actif. Le menu
  montre la vue dès qu'une partie l'est.

  Une partie de plus : sa ligne ici, et sa clé dans /ui/session. Son
  composant reçoit `stamp`, qui change quand elle revient à l'écran (sa
  liste se relit), et émet `unauthorized` quand la session a expiré.
*/
import { lazy } from "../lib/lazy.js";
import MemoryPanel from "../memory/MemoryPanel.vue";

export const PARTS = [
  { id: "memory", label: "Mémoire", tool: "memory", component: MemoryPanel },
  { id: "solutions", label: "Solutions", tool: "solution", component: lazy(() => import("./SolutionsPart.vue")) },
];

/** Les parties actives. @param {Record<string, any>} session */
export const knowledgeParts = (session) => PARTS.filter((p) => session[p.id]);
