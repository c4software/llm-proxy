<script>
// @ts-check
/*
  La vue « Connaissances » (#knowledge) : ce que les modèles gardent d'une
  conversation à l'autre, que le compte relit. Un sélecteur de parties
  (parts.js), chacune un composant (le Graphe regroupe les deux outils) :

    ../memory/MemoryPanel.vue  les fichiers de l'outil `memory`, à lire et
                               corriger (aussi le panneau latéral du chat)
    SolutionsPart.vue          les solutions de l'outil `solution`, en
                               lecture ; SolutionGraph.vue, leur graphe
    KnowledgeGraph.vue         le graphe des notes, manquants et solutions

  La vue reste montée quand on la quitte, et une partie quand on passe à
  l'autre (<keep-alive>) : une modification en cours les attend. Au retour,
  `stamp` fait relire sa liste à la partie affichée. La partie choisie est
  gardée dans le navigateur.
*/
import * as Vue from "vue";
import * as VueUse from "@vueuse/core";
import { knowledgeParts, PARTS } from "./parts.js";

const { computed, ref, watch } = Vue;

const KnowledgeView = {
  props: { session: { type: Object, required: true }, active: { type: Boolean, default: false } },
  emits: ["unauthorized"],
  setup(props) {
    const parts = computed(() => knowledgeParts(props.session));
    const stored = VueUse.useLocalStorage("llm-proxy-knowledge-part", "");
    const part = computed(() => (parts.value.find((p) => p.id === stored.value) || parts.value[0]));
    const stamp = ref(0);
    const target = ref(/** @type {any} */ (null));
    watch([() => props.active, part], ([on]) => { if (on) stamp.value++; });
    function openFromGraph(requested) {
      target.value = { ...requested };
      stored.value = requested.part;
    }
    return { parts, part, stored, stamp, target, openFromGraph, PARTS };
  },
};
export default KnowledgeView;
</script>
<template>
  <div>
    <div class="toolbar" v-if="parts.length > 1">
      <div class="range" role="group" aria-label="Partie">
        <button type="button" v-for="p in parts" :key="p.id" :aria-pressed="String(part === p)"
                @click="stored = p.id">{{ p.label }}</button>
      </div>
    </div>
    <div class="config-keys" v-if="part">
      <keep-alive>
        <component :is="part.component" :stamp="stamp"
                   :target="part.id === 'graph' ? null : target"
                   @unauthorized="$emit('unauthorized')" @open="openFromGraph"></component>
      </keep-alive>
    </div>
    <div class="panel login" v-else>
      <p>Aucun outil qui garde des connaissances n'est actif sur ce proxy
        (<template v-for="(p, i) in PARTS.filter((p) => p.tool)" :key="p.id">{{ i ? ", " : "" }}<code>[tools.{{ p.tool }}]</code></template>).</p></div>
  </div>
</template>
