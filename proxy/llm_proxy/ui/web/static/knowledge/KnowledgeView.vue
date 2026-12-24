<script>
// @ts-check
/*
  La vue « Connaissances » (#knowledge) : ce que les modèles gardent d'une
  conversation à l'autre, que le compte relit. Un sélecteur de parties
  (parts.js), chacune un composant :

    ../memory/MemoryPanel.vue  les fichiers de l'outil `memory`, à lire et
                               corriger (aussi le panneau latéral du chat)
    SolutionsPart.vue          les solutions de l'outil `solution`, en
                               lecture ; SolutionGraph.vue, leur graphe

  La vue reste montée quand on la quitte, et une partie quand on passe à
  l'autre (<keep-alive>) : une modification en cours les attend. Au retour,
  `stamp` fait relire sa liste à la partie affichée. La partie choisie est
  gardée dans le navigateur.
*/
import * as Vue from "vue";
import * as VueUse from "@vueuse/core";
import { knowledgeParts } from "./parts.js";
import SolutionsPart from "./SolutionsPart.vue";

const { computed, ref, watch } = Vue;

const KnowledgeView = {
  components: { SolutionsPart },
  props: { session: { type: Object, required: true }, active: { type: Boolean, default: false } },
  emits: ["unauthorized"],
  setup(props) {
    const parts = computed(() => knowledgeParts(props.session));
    const stored = VueUse.useLocalStorage("llm-proxy-knowledge-part", "");
    const part = computed(() => (parts.value.find((p) => p.id === stored.value) || parts.value[0])?.id);
    const stamp = ref(0);
    watch([() => props.active, part], ([on]) => { if (on) stamp.value++; });
    return { parts, part, stored, stamp };
  },
};
export default KnowledgeView;
</script>
<template>
  <div>
    <div class="toolbar" v-if="parts.length > 1">
      <div class="range" role="group" aria-label="Partie">
        <button type="button" v-for="p in parts" :key="p.id" :aria-pressed="String(part === p.id)"
                @click="stored = p.id">{{ p.label }}</button>
      </div>
    </div>
    <div class="config-keys" v-if="part">
      <keep-alive>
        <memory-panel v-if="part === 'memory'" expanded :stamp="stamp"
                      @unauthorized="$emit('unauthorized')"></memory-panel>
        <solutions-part v-else-if="part === 'solutions'" :stamp="stamp"
                        @unauthorized="$emit('unauthorized')"></solutions-part>
      </keep-alive>
    </div>
    <div class="panel login" v-else>
      <p>Aucun outil qui garde des connaissances n'est actif sur ce proxy
        (<code>[tools.memory]</code>, <code>[tools.solution]</code>).</p></div>
  </div>
</template>
