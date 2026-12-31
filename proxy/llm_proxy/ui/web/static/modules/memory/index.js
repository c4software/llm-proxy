// @ts-check
/*
  Le module MÉMOIRE : les fichiers de l'outil `memory`, une partie de la vue
  Connaissances et un panneau latéral du chat, le même composant.
*/
import MemoryPanel from "./MemoryPanel.vue";

export default {
  id: "memory",
  label: "Mémoire",
  part: { tool: "memory", component: MemoryPanel },
  panel: {
    icon: "M6 3h9l3 3v15H6zM9 9h6M9 13h6M9 17h4",
    title: "Mémoire : ce que les modèles ont retenu",
    tool: "memory",
    component: MemoryPanel,
  },
};
