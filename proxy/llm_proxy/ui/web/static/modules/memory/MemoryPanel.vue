<script>
// @ts-check
/*
  La section « Mémoire » : ce que l'outil `memory` a gardé pour la clé
  CONNECTÉE (celle du cookie de la page), à lire, corriger, renommer ou
  effacer.

  Routes (même cookie que /ui/usage) :
    GET    /ui/memory               la liste et l'occupation
    GET    /ui/memory/file?path=    un fichier
    PUT    /ui/memory/file          {path, content, expires} : crée ou remplace
    DELETE /ui/memory/file?path=    un fichier
    POST   /ui/memory/rename        {old_path, new_path}
  Mémoire désactivée sur le proxy (404) : la section ne s'affiche pas.

  Durée de vie : un fichier est persistant, ou disparaît à son échéance
  (`expires`, en secondes ; choisie par le modèle, ou ici). La liste la
  montre, l'éditeur la change : « Persistant » ou une date.

  Rien ne se rafraîchit tout seul : une modification en cours ne doit
  jamais être écrasée par la liste. Elle se relit à l'ouverture, après
  chaque action, et par « Actualiser ».

  Deux présentations : la partie « Mémoire » de la vue Connaissances, et
  le panneau latéral du chat (`compact`). `stamp` change quand la partie revient à l'écran, ou quand
  le modèle vient d'appeler l'outil `memory` : la liste se relit, et le
  fichier ouvert aussi s'il n'est pas en cours de modification.
*/
import * as Vue from "vue";
import { call } from "../../lib/http.js";
import { num, stamp as when } from "../../lib/format.js";

const MemoryPanel = {
  props: { compact: { type: Boolean, default: false },
           stamp: { type: Number, default: 0 }, target: { type: Object, default: null } },
  emits: ["close", "unauthorized"],
  setup(props, { emit }) {
    const { ref, computed, onMounted, watch } = Vue;
    const enabled = ref(null);       // null : pas encore su
    const files = ref([]);
    const usage = ref(null);
    const selected = ref(null);      // chemin du fichier ouvert, null = nouveau
    const path = ref("/memories/");
    const content = ref("");
    const original = ref("");        // contenu tel que lu, pour « modifié »
    const until = ref("");           // échéance (datetime-local), "" = persistant
    const originalUntil = ref("");
    const status = ref("");
    const error = ref(false);
    const confirming = ref(false);
    const busy = ref(false);
    const handledTarget = ref(null);
    let opening = 0;
    let targetStamp = -1;
    let targetPending = false;

    const dirty = computed(() => content.value !== original.value
      || until.value !== originalUntil.value
      || (selected.value !== null && path.value !== selected.value));
    // Le choix « Persistant » / « Jusqu'au » : passer à une date propose
    // dans une semaine.
    const lifetime = computed({
      get: () => until.value ? "until" : "persistent",
      set: (v) => { until.value = v === "until" ? local(Date.now() / 1000 + 7 * 86400) : ""; },
    });
    const renaming = computed(() => selected.value !== null
      && path.value.trim() !== selected.value);

    // Secondes ↔ la valeur d'un <input type="datetime-local"> (heure locale).
    function local(ts) {
      if (!ts) return "";
      const d = new Date(ts * 1000);
      return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    }
    const seconds = (v) => v ? new Date(v).getTime() / 1000 : null;

    function say(text, isError = false) {
      status.value = text;
      error.value = isError;
    }

    // L'écran d'entrée démonte la vue : pas devant un texte non enregistré.
    function fail(e, text = e.message) {
      if (e.status === 401 && !dirty.value) emit("unauthorized");
      say(text, true);
    }

    async function load() {
      confirming.value = false;
      try {
        const j = await call("GET", "/ui/memory");
        files.value = j.data || [];
        usage.value = j.usage || null;
        if (enabled.value === null) say("");   // l'échec d'avant
        enabled.value = true;
      } catch (e) {
        if (e.status === 404) enabled.value = false;
        else fail(e, `Lecture impossible : ${e.message}`);
      }
    }

    // `again` : une relecture du fichier déjà ouvert, que l'on n'a pas
    // demandée. Elle s'efface devant ce qui s'est fait en l'attendant.
    async function open(p, again = false) {
      if (busy.value) return false;
      const mine = ++opening;
      // Une ouverture demandée par le graphe ne doit jamais effacer une
      // frappe ou un nouveau fichier non enregistré.
      if (dirty.value && !again) {
        say("Enregistrez ou annulez la modification en cours avant d'ouvrir une autre note.", true);
        return false;
      }
      try {
        const j = await call("GET", "/ui/memory/file?path=" + encodeURIComponent(p));
        if (mine !== opening) return false;
        if (again && (dirty.value || selected.value !== p)) return false;
        if (!again && dirty.value) {
          say("Enregistrez ou annulez la modification en cours avant d'ouvrir une autre note.", true);
          return false;
        }
        selected.value = j.path;
        path.value = j.path;
        content.value = original.value = j.content;
        until.value = originalUntil.value = local(j.expires);
        confirming.value = false;
        say("");
        return true;
      } catch (e) {
        say(`Ouverture impossible : ${e.message}`, true);
        load();
        return false;
      }
    }

    function prepare(p) {
      if (dirty.value) {
        say("Enregistrez ou annulez la modification en cours avant de créer une note.", true);
        return false;
      }
      fresh();
      path.value = p;
      say("Nouvelle note prête à être écrite.");
      return true;
    }

    function fresh() {
      opening++;
      selected.value = null;
      path.value = "/memories/";
      content.value = original.value = "";
      until.value = originalUntil.value = "";
      confirming.value = false;
      say("");
    }

    async function save() {
      busy.value = true;
      try {
        let target = path.value.trim();
        if (renaming.value) {
          const r = await call("POST", "/ui/memory/rename",
                               { old_path: selected.value, new_path: target });
          target = r.path;
        }
        const w = await call("PUT", "/ui/memory/file", { path: target, content: content.value,
                                                          expires: seconds(until.value) });
        selected.value = w.path;
        path.value = w.path;
        original.value = content.value;
        until.value = originalUntil.value = local(w.expires);
        say(w.created ? "Fichier créé." : "Enregistré.");
        await load();
      } catch (e) {
        say(e.message, true);
      } finally {
        busy.value = false;
      }
    }

    async function remove() {
      if (!confirming.value) { confirming.value = true; return; }
      busy.value = true;
      try {
        await call("DELETE", "/ui/memory/file?path=" + encodeURIComponent(selected.value));
        const gone = selected.value;
        fresh();
        say(`${gone} supprimé.`);
        await load();
      } catch (e) {
        fail(e);
      } finally {
        busy.value = false;
        confirming.value = false;
      }
    }

    const short = (p) => p.replace(/^\/memories\//, "");

    onMounted(load);
    watch(() => props.stamp, async (stamp) => {
      await load();
      // Seule une cible arrivée avec ce stamp prioritaire saute la
      // réouverture. Une cible du premier montage ne bloque pas le suivant.
      const skipReopen = targetPending || targetStamp === stamp;
      if (targetStamp === stamp) targetStamp = -1;
      if (!skipReopen && selected.value !== null && !dirty.value) open(selected.value, true);
    });
    watch(() => props.target, async (target) => {
      if (!target || target.part !== "memory" || target === handledTarget.value) return;
      handledTarget.value = target;
      targetStamp = props.stamp;
      targetPending = true;
      try {
        if (target.create) prepare(target.path);
        else await open(target.path);
      } finally {
        targetPending = false;
      }
    }, { immediate: true });
    return { enabled, files, usage, selected, path, content, until, lifetime,
             status, error, confirming, busy, dirty, renaming, open, fresh, prepare,
             save, remove, load, num, when, short };
  },
};

export default MemoryPanel;
</script>

<template>
  <section class="split memory" :class="compact ? 'memory-side' : 'panel'" v-if="enabled">
    <header class="chat-head" v-if="compact">
      <h2>Mémoire</h2>
      <span class="dim" v-if="usage">{{ num(usage.files) }} fichier{{ usage.files > 1 ? "s" : "" }}</span>
      <button type="button" class="icon" title="Fermer" @click="$emit('close')">×</button>
    </header>
    <template v-else>
      <div class="panel-head"><h2>Mémoire</h2>
        <button type="button" class="btn ghost" @click="load">Actualiser</button></div>
      <p class="note">Ce que les modèles ont retenu pour vous, à corriger ou effacer ici.
        <template v-if="usage">{{ num(usage.files) }} fichier{{ usage.files > 1 ? "s" : "" }},
          {{ num(usage.chars) }} car. sur {{ num(usage.max_chars) }}.</template></p>
    </template>
    <div class="split-body">
      <aside class="split-list">
        <div class="split-actions">
          <button type="button" class="btn" @click="fresh">Nouveau fichier</button>
          <button type="button" class="btn ghost" v-if="compact" @click="load">Actualiser</button>
        </div>
        <ul v-if="files.length">
          <li v-for="f in files" :key="f.path">
            <button type="button" :aria-current="String(f.path === selected)"
                    @click="open(f.path)">
              <span class="name">{{ short(f.path) }}</span>
              <span class="dim">{{ num(f.chars) }} car. · {{ when(f.updated) }}</span>
              <span class="dim expiry" v-if="f.expires">expire le {{ when(f.expires) }}</span>
            </button>
          </li>
        </ul>
        <p v-else class="note">Rien n'est encore retenu. Un modèle y écrit par
          l'outil <code>memory</code> (interrupteur « Mémoire » du chat, serveur
          MCP <code>/mcp</code>, ou <code>/v1/tools/memory</code>) ; on peut
          aussi créer un fichier ici.</p>
      </aside>
      <section class="split-detail">
        <label class="field">
          <span>Chemin</span>
          <input v-model="path" spellcheck="false" placeholder="/memories/notes.md">
        </label>
        <div class="field">
          <span>Durée de vie</span>
          <div class="memory-lifetime">
            <select v-model="lifetime" aria-label="Durée de vie">
              <option value="persistent">Persistant</option>
              <option value="until">Jusqu'au</option>
            </select>
            <input v-if="until" type="datetime-local" v-model="until" required
                   aria-label="Échéance">
          </div>
        </div>
        <label class="field grow">
          <span>Contenu</span>
          <textarea v-model="content" spellcheck="false"
                    placeholder="Texte libre, en général du Markdown."></textarea>
        </label>
        <div class="split-actions">
          <button type="button" class="btn" :disabled="busy || (!dirty && selected !== null)"
                  @click="save">{{ renaming ? "Renommer et enregistrer" : "Enregistrer" }}</button>
          <button type="button" class="btn danger" v-if="selected !== null" :class="{ armed: confirming }"
                  :disabled="busy" @click="remove">{{ confirming ? "Confirmer la suppression" : "Supprimer" }}</button>
          <span v-if="dirty" class="dim">modifié</span>
          <span class="status" :class="{ err: error }" role="status">{{ status }}</span>
        </div>
      </section>
    </div>
  </section>
  <!-- La première lecture a échoué : le dire, plutôt que rien. -->
  <p class="err" v-else-if="enabled === null && error && !compact" role="status">{{ status }}</p>
</template>
