<script>
// @ts-check
/*
  Connaissances → Solutions : ce que les modèles ont gardé, par l'outil
  `solution`, de la façon dont ils ont résolu un problème (/ui/solutions,
  solution_routes.py). Lecture seule : rien ne se modifie, ni ici ni par
  l'outil ; on cherche, on lit le graphe du raisonnement
  (SolutionGraph.vue), on supprime. `stamp` change quand la partie revient
  à l'écran : la liste se relit.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { num, stamp as when } from "../lib/format.js";
import SolutionGraph from "./SolutionGraph.vue";

const { ref, onMounted, watch } = Vue;

const SolutionsPart = {
  components: { SolutionGraph },
  props: { stamp: { type: Number, default: 0 } },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const list = ref(/** @type {any[]} */ ([]));
    const max = ref(0);
    const query = ref("");
    const searched = ref("");           // les mots de la liste affichée
    const open = ref(/** @type {any} */ (null));
    const error = ref("");
    const armed = ref(false);           // suppression : deuxième clic attendu
    let asked = "";                     // la dernière solution demandée

    async function load() {
      const q = query.value.trim();
      try {
        const d = await call("GET", "/ui/solutions" + (q ? "?q=" + encodeURIComponent(q) : ""));
        list.value = d.solutions || [];
        max.value = d.max || 0;
        searched.value = q;
        error.value = "";
      } catch (e) {
        if (e.status === 401) emit("unauthorized");
        error.value = e.message;
      }
    }
    /** @param {string} id */
    async function read(id) {
      asked = id;
      try {
        const { solution } = await call("GET", "/ui/solutions/" + encodeURIComponent(id));
        if (asked !== id) return;       // une autre a été choisie entre-temps
        open.value = solution;
        armed.value = false;
        error.value = "";
      } catch (e) {
        await load();
        if (asked === id) error.value = e.message;
      }
    }
    async function remove() {
      if (!armed.value) { armed.value = true; return; }
      armed.value = false;
      const { id } = open.value;
      try {
        await call("DELETE", "/ui/solutions/" + encodeURIComponent(id));
        if (open.value?.id === id) open.value = null;
        await load();
      } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    watch(() => props.stamp, load);
    return { list, max, query, searched, open, error, armed, load, read, remove, num, when };
  },
};
export default SolutionsPart;
</script>
<template>
  <p class="err" v-if="error" role="status">{{ error }}</p>
  <section class="panel memory">
    <div class="panel-head"><h2>Solutions</h2>
      <button type="button" class="btn ghost" @click="load">Actualiser</button></div>
    <p class="note">La façon dont un modèle a résolu un problème, qu'il garde par l'outil <code>solution</code>
      (interrupteur « Solutions » du chat, serveur MCP <code>/mcp</code>, ou <code>/v1/tools/solution</code>)
      et relit dans une autre conversation. Une solution ne se modifie pas ; vous seul pouvez la supprimer.
      {{ num(max) }} au plus.</p>
    <div class="memory-body">
      <aside class="memory-list">
        <form class="memory-actions" role="search" @submit.prevent="load">
          <input type="search" v-model="query" placeholder="Chercher…" aria-label="Chercher une solution">
        </form>
        <ul v-if="list.length">
          <li v-for="s in list" :key="s.id">
            <button type="button" :aria-current="String(!!open && open.id === s.id)" :title="s.problem"
                    @click="read(s.id)">
              <span>{{ s.title }}</span>
              <span class="dim">{{ when(s.created) }}<template v-if="s.model"> · {{ s.model }}</template></span>
            </button>
          </li>
        </ul>
        <p v-else class="note">{{ searched ? "Aucune solution ne contient ces mots." : "Aucune solution gardée." }}</p>
      </aside>
      <article class="memory-editor" v-if="open">
        <h3>{{ open.title }}</h3>
        <solution-graph :solution="open"></solution-graph>
        <div class="memory-actions">
          <button type="button" class="btn danger" @click="remove">{{ armed ? "Confirmer la suppression" : "Supprimer" }}</button>
          <span class="dim">{{ when(open.created) }}<template v-if="open.model"> · {{ open.model }}</template> · <code>{{ open.id }}</code></span>
        </div>
      </article>
      <p class="memory-editor note" v-else>Choisissez une solution pour la lire.</p>
    </div>
  </section>
</template>
