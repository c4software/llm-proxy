// @ts-check
/*
  Les PARTIES de la vue Connaissances (KnowledgeView.vue) : ce que les
  modèles gardent d'une conversation à l'autre. Les parties Mémoire et
  Solutions suivent leur outil ; le Graphe existe dès que l'un des deux est
  actif. `id` est aussi la clé de /ui/session pour les deux outils. Le menu
  montre la vue dès qu'une partie l'est.

  Une partie liée à un outil : sa ligne ici et sa clé dans /ui/session. Son
  composant reçoit `stamp`, qui change quand elle revient à l'écran (sa
  liste se relit), et émet `unauthorized` quand la session a expiré. Le
  Graphe émet aussi `open` pour demander l'ouverture d'une note ou solution.
*/
import { lazy } from "../lib/lazy.js";
import MemoryPanel from "../memory/MemoryPanel.vue";

export const PARTS = [
  { id: "memory", label: "Mémoire", tool: "memory", component: MemoryPanel },
  { id: "solutions", label: "Solutions", tool: "solution", component: lazy(() => import("./SolutionsPart.vue")) },
  { id: "graph", label: "Graphe", tool: null, component: lazy(() => import("./KnowledgeGraph.vue")) },
];

/** Les parties actives ; le graphe existe dès qu'un des deux outils l'est. */
export const knowledgeParts = (session) => PARTS.filter((p) => p.id === "graph"
  ? session.memory || session.solutions : session[p.id]);
