<script>
// @ts-check
/*
  Connaissances → Solutions : ce que les modèles ont gardé, par l'outil
  `solution`, de la façon dont ils ont résolu un problème (/ui/solutions,
  solution_routes.py). Lecture seule : rien ne se modifie, ni ici ni par
  l'outil ; on cherche, on lit le graphe du raisonnement
  (SolutionGraph.vue), on supprime. Une solution corrigée par une autre
  reste là, dite remplacée ; combien de fois un modèle l'a relue dit si
  elle sert. `stamp` change quand la partie revient
  à l'écran : la liste se relit.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { num, stamp as when } from "../lib/format.js";
import SolutionGraph from "./SolutionGraph.vue";

const { nextTick, onMounted, ref, watch } = Vue;

const SolutionsPart = {
  components: { SolutionGraph },
  props: { stamp: { type: Number, default: 0 }, target: { type: Object, default: null } },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const list = ref(/** @type {any[] | null} */ (null));    // null : pas encore lue
    const max = ref(0);
    const query = ref("");
    const searched = ref("");           // les mots de la liste affichée
    const open = ref(/** @type {any} */ (null));
    const error = ref("");
    const armed = ref(false);           // suppression : deuxième clic attendu
    const busy = ref(false);            // suppression en cours
    const article = ref(/** @type {HTMLElement | null} */ (null));
    let asked = "";                     // la dernière solution demandée
    let wanted = "";                    // les derniers mots demandés
    let turn = 0;                       // la dernière lecture de la liste
    const handledTarget = ref(null);

    /** @param {any} e */
    function fail(e) {
      if (e.status === 401) emit("unauthorized");
      error.value = e.message;
    }
    async function load() {
      const q = wanted = query.value.trim(), mine = ++turn;
      armed.value = false;
      try {
        const d = await call("GET", "/ui/solutions" + (q ? "?q=" + encodeURIComponent(q) : ""));
        if (mine !== turn) return;      // une autre lecture est partie depuis
        list.value = d.solutions || [];
        max.value = d.max || 0;
        searched.value = q;
        error.value = "";
      } catch (e) { if (mine === turn) fail(e); }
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
        await nextTick();
        // Écran étroit : la solution s'ouvre sous la liste, l'amener à l'écran.
        const el = article.value, above = /** @type {HTMLElement | null} */ (el?.previousElementSibling);
        if (el && above && el.offsetTop > above.offsetTop) el.scrollIntoView();
      } catch (e) {
        if (e.status === 404) {
          await load();
          if (error.value) return;      // la liste non plus : son erreur est dite
        }
        if (asked === id) fail(e);
      }
    }
    async function remove() {
      if (busy.value) return;
      if (!armed.value) { armed.value = true; return; }
      armed.value = false;
      busy.value = true;
      const { id } = open.value;
      try {
        await call("DELETE", "/ui/solutions/" + encodeURIComponent(id));
        if (asked === id) asked = "";   // relue entre-temps : elle ne revient pas
        if (open.value?.id === id) open.value = null;
        await load();
      } catch (e) { fail(e); } finally { busy.value = false; }
    }
    /** @param {number} n */
    const reads = (n) => (n ? `relue ${num(n)} fois` : "jamais relue");
    onMounted(load);
    watch(() => props.stamp, load);
    watch(() => props.target, (target) => {
      if (!target || target.part !== "solutions" || target === handledTarget.value) return;
      handledTarget.value = target;
      read(target.id);
    }, { immediate: true });
    // Le champ vidé, à la main ou par sa croix : la liste entière revient.
    watch(query, (q) => { if (!q.trim() && wanted) load(); });
    return { list, max, query, searched, open, error, armed, busy, article, load, read, remove, reads, num, when };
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
      <template v-if="max">{{ num(max) }} au plus.</template></p>
    <div class="memory-body">
      <aside class="memory-list">
        <form class="memory-actions" role="search" @submit.prevent="load">
          <input type="search" v-model="query" placeholder="Chercher…" aria-label="Chercher une solution">
        </form>
        <ul v-if="list?.length">
          <li v-for="s in list" :key="s.id">
            <button type="button" :aria-current="String(!!open && open.id === s.id)" :title="s.problem"
                    @click="read(s.id)">
              <span>{{ s.title }}</span>
              <span class="dim">{{ when(s.created) }}<template v-if="s.model"> · {{ s.model }}</template> · {{
                s.replaced ? "remplacée" : reads(s.reads) }}</span>
            </button>
          </li>
        </ul>
        <p v-else-if="list" class="note">{{ searched ? "Aucune solution ne contient ces mots." : "Aucune solution gardée." }}</p>
      </aside>
      <article class="memory-editor" v-if="open" ref="article">
        <h3>{{ open.title }}</h3>
        <div class="memory-actions" v-if="open.replaced_by"><span class="dim">Remplacée par</span>
          <button type="button" class="btn ghost" @click="read(open.replaced_by.id)">{{ open.replaced_by.title }}</button></div>
        <div class="memory-actions" v-if="open.replaces"><span class="dim">Corrige</span>
          <button type="button" class="btn ghost" @click="read(open.replaces.id)">{{ open.replaces.title }}</button></div>
        <solution-graph :solution="open"></solution-graph>
        <div class="memory-actions">
          <button type="button" class="btn danger" :class="{ armed }" :disabled="busy" @click="remove">{{ armed ? "Confirmer la suppression" : "Supprimer" }}</button>
          <span class="dim">{{ when(open.created) }}<template v-if="open.model"> · {{ open.model }}</template> · {{ reads(open.reads) }}<template
            v-if="open.last_read">, la dernière le {{ when(open.last_read) }}</template> · <code>{{ open.id }}</code></span>
        </div>
      </article>
      <p class="memory-editor note" v-else-if="list?.length">Choisissez une solution pour la lire.</p>
    </div>
  </section>
</template>
