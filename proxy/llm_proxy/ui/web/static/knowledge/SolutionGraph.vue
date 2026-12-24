<script>
// @ts-check
/*
  Le graphe d'une solution gardée (solutiongraph.js) : un nœud par étape
  du raisonnement, du problème au résultat. Un nœud montre le début de son
  texte ; choisi, son texte entier est sous le graphe, gardé à l'écran, avec
  les étapes dont il découle et celles qu'il amène : les liens du dessin,
  pour qui ne le voit pas ou le parcourt au clavier.
*/
import * as Vue from "vue";
import { layout, NODE } from "./solutiongraph.js";

const { computed, nextTick, onMounted, ref, watch } = Vue;

// La nature d'une étape (storage/solutions.KINDS), et les deux extrémités.
const LABELS = { problem: "Problème", hypothesis: "Hypothèse", check: "Vérification", finding: "Constat",
                 dead_end: "Piste écartée", cause: "Cause", action: "Action", result: "Résultat" };

const SolutionGraph = {
  props: { solution: { type: Object, required: true } },
  setup(props) {
    const graph = computed(() => layout(/** @type {any} */ (props.solution)));
    const chosen = ref(0);
    const node = computed(() => graph.value.nodes[chosen.value]);
    const before = computed(() => graph.value.edges.filter((e) => e.to === chosen.value)
      .map((e) => graph.value.nodes[e.from]));
    const after = computed(() => graph.value.edges.filter((e) => e.from === chosen.value)
      .map((e) => graph.value.nodes[e.to]));

    const box = ref(/** @type {HTMLElement | null} */ (null));      // ce qui défile
    const detail = ref(/** @type {HTMLElement | null} */ (null));   // l'étape choisie, entière
    const title = ref(/** @type {HTMLElement | null} */ (null));    // son nom
    // Un graphe plus large que l'écran s'ouvre sur le problème.
    const center = () => {
      if (box.value) box.value.scrollLeft = node.value.x + (NODE.width - box.value.clientWidth) / 2;
    };
    onMounted(center);
    watch(() => props.solution.id, () => { chosen.value = 0; nextTick(center); });
    // Un texte long a pu défiler : la suivante se lit du début.
    watch([chosen, () => props.solution.id], () => { if (detail.value) detail.value.scrollTop = 0; }, { flush: "post" });
    /** Une étape voisine, choisie depuis le détail : le graphe la montre, et
     * le clavier reste dans le détail. @param {number} id */
    async function follow(id) {
      chosen.value = id;
      await nextTick();
      box.value?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "nearest", inline: "center" });
      title.value?.focus({ preventScroll: true });
    }
    /** @param {{id: number, kind: string}} n */
    const label = (n) => (n.kind === "problem" || n.kind === "result" ? "" : `${n.id}. `)
      + (LABELS[n.kind] || n.kind);
    // Un lien vers une piste écartée est en pointillés, comme son nœud.
    const dead = (e) => graph.value.nodes[e.to].kind === "dead_end";
    const near = (e) => e.from === chosen.value || e.to === chosen.value;
    return { graph, chosen, node, before, after, box, detail, title, follow, label, dead, near, NODE };
  },
};
export default SolutionGraph;
</script>
<template>
  <div class="solution-graph">
    <div class="graph-scroll" ref="box" role="group" aria-label="Graphe du raisonnement">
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
    <div class="field chosen" ref="detail"><span ref="title" tabindex="-1">{{ label(node) }}</span>
      <p class="memory-text" aria-live="polite">{{ node.text }}</p>
      <div class="memory-actions" v-if="before.length"><span class="dim">Découle de</span>
        <button type="button" class="btn ghost" v-for="n in before" :key="n.id" @click="follow(n.id)">{{ label(n) }}</button></div>
      <div class="memory-actions" v-if="after.length"><span class="dim">Mène à</span>
        <button type="button" class="btn ghost" v-for="n in after" :key="n.id" @click="follow(n.id)">{{ label(n) }}</button></div>
    </div>
  </div>
</template>
