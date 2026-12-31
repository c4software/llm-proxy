// @ts-check
/*
  Les PARTIES de la vue Connaissances (KnowledgeView.vue) : ce que les
  modèles gardent d'une conversation à l'autre. Celles des modules
  (modules/index.js, `part`), puis les Solutions et le Graphe. Une partie
  liée à un outil le suit ; le Graphe existe dès que l'un d'eux est actif.
  `id` est aussi la clé de /ui/session de la partie. Le menu montre la vue
  dès qu'une partie l'est.

  Le composant d'une partie reçoit `stamp`, qui change quand elle revient à
  l'écran (sa liste se relit), et émet `unauthorized` quand la session a
  expiré. Le Graphe émet aussi `open` pour demander l'ouverture d'une note
  ou solution.
*/
import { lazy } from "../lib/lazy.js";
import { PARTS as MODULE_PARTS } from "../modules/index.js";

export const PARTS = [
  ...MODULE_PARTS.map(({ id, label, part }) => ({ id, label, ...part })),
  { id: "solutions", label: "Solutions", tool: "solution", component: lazy(() => import("./SolutionsPart.vue")) },
  { id: "graph", label: "Graphe", tool: null, component: lazy(() => import("./KnowledgeGraph.vue")) },
];

/** Les parties actives ; le graphe existe dès qu'un des outils l'est. */
export const knowledgeParts = (session) => PARTS.filter((p) => (p.tool ? session[p.id]
  : PARTS.some((other) => other.tool && session[other.id])));
