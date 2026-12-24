<script>
// @ts-check
/*
  Le graphe d'une solution gardée (solutiongraph.js) : un nœud par étape
  du raisonnement, du problème au résultat. Un nœud montre le début de son
  texte ; choisi, son texte entier est sous le graphe, gardé à l'écran.
*/
import * as Vue from "vue";
import { layout, NODE } from "./solutiongraph.js";

const { computed, ref, watch } = Vue;

// La nature d'une étape (storage/solutions.KINDS), et les deux extrémités.
const LABELS = { problem: "Problème", hypothesis: "Hypothèse", check: "Vérification", finding: "Constat",
                 dead_end: "Piste écartée", cause: "Cause", action: "Action", result: "Résultat" };

const SolutionGraph = {
  props: { solution: { type: Object, required: true } },
  setup(props) {
    const graph = computed(() => layout(/** @type {any} */ (props.solution)));
    const chosen = ref(0);
    watch(() => props.solution.id, () => { chosen.value = 0; });
    const node = computed(() => graph.value.nodes[chosen.value]);
    /** @param {{id: number, kind: string}} n */
    const label = (n) => (n.kind === "problem" || n.kind === "result" ? "" : `${n.id}. `)
      + (LABELS[n.kind] || n.kind);
    // Un lien vers une piste écartée est en pointillés, comme son nœud.
    const dead = (e) => graph.value.nodes[e.to].kind === "dead_end";
    const near = (e) => e.from === chosen.value || e.to === chosen.value;
    return { graph, chosen, node, label, dead, near, NODE };
  },
};
export default SolutionGraph;
</script>
<template>
  <div class="solution-graph">
    <div class="graph-scroll">
      <div class="graph" :style="{ width: graph.width + 'px', height: graph.height + 'px' }">
        <svg :width="graph.width" :height="graph.height" aria-hidden="true">
          <path v-for="e in graph.edges" :key="e.from + '-' + e.to" :d="e.d"
                :class="{ dead: dead(e), near: near(e) }"/>
        </svg>
        <button type="button" v-for="n in graph.nodes" :key="n.id" class="node" :data-kind="n.kind"
                :aria-pressed="String(n.id === chosen)" @click="chosen = n.id"
                :style="{ left: n.x + 'px', top: n.y + 'px', width: NODE.width + 'px', height: NODE.height + 'px' }">
          <span class="kind">{{ label(n) }}</span>
          <span class="excerpt">{{ n.text }}</span>
        </button>
      </div>
    </div>
    <div class="field chosen" aria-live="polite"><span>{{ label(node) }}</span>
      <p class="memory-text">{{ node.text }}</p></div>
  </div>
</template>
