// @ts-check
/*
  Les PARTIES de la vue Connaissances (KnowledgeView.vue) : ce que les
  modèles gardent d'une conversation à l'autre, un outil par partie. `id`
  est aussi la clé de /ui/session qui dit l'outil actif. Le menu montre la
  vue dès qu'une partie l'est.

  Une partie de plus : sa ligne ici, sa clé dans /ui/session, son
  composant dans KnowledgeView.vue.
*/
const PARTS = [{ id: "memory", label: "Mémoire" }, { id: "solutions", label: "Solutions" }];

/** Les parties actives. @param {Record<string, any>} session */
export const knowledgeParts = (session) => PARTS.filter((p) => session[p.id]);
