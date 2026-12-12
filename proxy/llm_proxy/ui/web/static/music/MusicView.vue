<template>
  <div class="music">
    <p class="err" v-if="error" role="alert">{{ error }}</p>

    <section class="panel">
      <div class="panel-head"><h2>Composer</h2></div>
      <form class="music-form" @submit.prevent="generate">
        <label class="field">
          <span>Titre</span>
          <input v-model="form.title" :maxlength="limits ? limits.max_title_input : null">
        </label>
        <label class="field">
          <span>Style</span>
          <textarea class="music-style" v-model="form.prompt" rows="3" required
                    placeholder="pop rock, voix masculine, 120 BPM"></textarea>
        </label>
        <label class="field">
          <span>Paroles</span>
          <textarea v-model="form.lyrics" rows="10" :maxlength="limits ? limits.max_lyrics_chars : null"
                    :placeholder="'[Verse]\n…\n\n[Chorus]\n…'"></textarea>
        </label>
        <label class="field music-seed">
          <span>Graine</span>
          <input type="number" v-model="form.seed" min="0" placeholder="au hasard">
        </label>
        <div class="music-actions">
          <button type="submit" class="btn" :disabled="!served || running || !form.prompt.trim()">Générer</button>
          <span class="status" v-if="!served">Modèle de musique indisponible.</span>
          <template v-else-if="jobText">
            <span class="status" :class="{ err: job.state === 'failed' }" role="status">{{ jobText }}</span>
            <button type="button" class="btn ghost" v-if="running" @click="cancel">Annuler</button>
          </template>
        </div>
      </form>
    </section>

    <section class="panel">
      <div class="panel-head"><h2>Bibliothèque</h2>
        <span class="meta" v-if="limits">{{ size(used) }} sur {{ size(limits.library_max_bytes) }}</span></div>
      <p class="music-empty" v-if="!tracks.length">Aucun morceau pour l'instant.</p>
      <ul class="music-list" v-else>
        <li v-for="t in tracks" :key="t.id">
          <div class="music-track-head">
            <b>{{ t.title }}</b>
            <span class="dim">{{ clock(t.seconds) }} · graine {{ t.seed }} · {{ when(t.created) }}</span>
          </div>
          <audio controls preload="none" :src="audioUrl(t)" :aria-label="'Écouter « ' + t.title + ' »'"></audio>
          <!-- Le style, d'une ligne replié ; déplié, la ligne n'est plus que le
               marqueur (nommé « Style » pour un lecteur d'écran) et le style
               s'écrit en entier dessous, avec les paroles. -->
          <details @toggle="opened[t.id] = /** @type {HTMLDetailsElement} */ ($event.target).open">
            <summary :aria-label="opened[t.id] ? 'Style' : undefined"><span class="music-style-line">{{ t.prompt }}</span></summary>
            <p class="music-style-full">{{ t.prompt }}</p>
            <pre v-if="t.lyrics">{{ t.lyrics }}</pre>
          </details>
          <div class="music-actions">
            <a class="btn ghost" :href="audioUrl(t) + '?download=1'">Télécharger</a>
            <button type="button" class="btn ghost" :disabled="!served || running" @click="regenerate(t)">Régénérer</button>
            <button type="button" class="btn ghost" @click="reuse(t)">Reprendre</button>
            <button type="button" class="btn danger" @click="remove(t)">Supprimer</button>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>
<script>
// @ts-check
/*
  L'onglet MUSIQUE (/ui/music, ui/music_routes.py) : un titre facultatif,
  le style, les paroles, puis la génération par le modèle de musique, menée
  par le proxy dans une tâche de fond — la page peut se fermer, le morceau arrive dans la
  bibliothèque du compte. La génération en cours est relue toutes les
  POLL_MS tant qu'elle n'est pas finie et que la vue est affichée.
  « Régénérer » renvoie la même entrée sans graine (le proxy en tire une),
  « Reprendre » la remet dans le formulaire.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { clock, size } from "../lib/format.js";

const { ref, reactive, computed, watch, onMounted, onUnmounted } = Vue;

const POLL_MS = 2000;

/** @param {number} ms */
const when = (ms) => new Date(ms).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

export default {
  props: {
    active: { type: Boolean, default: false },   // la vue affichée
    served: { type: Boolean, default: true },    // le modèle de musique est servi
  },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const limits = ref(null);
    const job = ref(null);
    const tracks = ref([]);
    const used = ref(0);
    const error = ref("");
    const tick = ref(Date.now());
    // Les styles dépliés dans la bibliothèque, par morceau.
    const opened = reactive({});
    const form = reactive({ title: "", prompt: "", lyrics: "", seed: "" });
    let timer = null;
    let polling = false;
    // L'instant (horloge de la page) où l'état de la génération a été lu.
    let readAt = Date.now();

    const running = computed(() => !!job.value && ["queued", "running"].includes(job.value.state));

    /** @param {any} e */
    function fail(e) {
      if (e.status === 401) emit("unauthorized");
      else error.value = e.message;
    }

    async function load() {
      try {
        const r = await call("GET", "/ui/music");
        limits.value = r.limits;
        job.value = r.job;
        readAt = Date.now();
        tracks.value = r.tracks;
        used.value = r.used;
        error.value = "";
      } catch (e) { fail(e); }
    }

    // Une lecture à la fois : une réponse lente ne se croise pas avec la suivante.
    async function poll() {
      tick.value = Date.now();
      if (polling || !props.active || document.hidden || !running.value) return;
      polling = true;
      try {
        const r = await call("GET", "/ui/music/jobs/current");
        job.value = r.job;
        readAt = Date.now();
        // Finie (celle-ci ou une autre du compte, lancée d'un autre onglet),
        // ou oubliée par le proxy (redémarré) : la bibliothèque a pu changer.
        // Une seule fois : sans génération en cours, poll ne lit plus rien.
        if (!r.job || !running.value) await load();
      } catch (e) { fail(e); } finally { polling = false; }
    }

    const jobText = computed(() => {
      const j = job.value;
      if (!j) return "";
      // Le temps écoulé selon l'horloge du proxy (`now`, à la lecture),
      // plus ce qui s'est passé dans la page depuis cette lecture : aucun
      // écart d'horloge entre les deux n'entre dans le calcul.
      const since = (t) => Math.max(0, Math.round((j.now - t + (tick.value - readAt)) / 1000));
      if (j.state === "queued") return "en file d'attente…";
      if (j.state === "running") return `composition en cours depuis ${since(j.started)} s…`;
      // Terminée, le morceau entre dans la bibliothèque ; annulée, la page
      // vient de le demander : rien à dire de plus. Seul un échec se dit.
      if (j.state === "failed") return "échec : " + (j.error || "raison inconnue");
      return "";
    });

    /** @param {any} body */
    async function start(body) {
      try {
        job.value = await call("POST", "/ui/music/jobs", body);
        readAt = Date.now();
        error.value = "";
      } catch (e) { fail(e); }
    }

    function generate() {
      const seed = String(form.seed).trim();
      // Le titre : le proxy le coupe au mot à sa borne ; vide, il prend le style.
      return start({ title: form.title,
                     prompt: form.prompt, lyrics: form.lyrics,
                     seed: seed === "" ? undefined : Number(seed) });
    }

    /** @param {any} t */
    function regenerate(t) {
      return start({ title: t.title, prompt: t.prompt, lyrics: t.lyrics });
    }

    /** @param {any} t */
    function reuse(t) {
      Object.assign(form, { title: t.title, prompt: t.prompt, lyrics: t.lyrics, seed: String(t.seed) });
    }

    async function cancel() {
      try { await call("DELETE", "/ui/music/jobs/current"); await load(); } catch (e) { fail(e); }
    }

    /** @param {any} t */
    async function remove(t) {
      if (!window.confirm(`Supprimer « ${t.title} » ?`)) return;
      try { await call("DELETE", `/ui/music/tracks/${t.id}`); await load(); } catch (e) { fail(e); }
    }

    /** @param {any} t */
    const audioUrl = (t) => `/ui/music/tracks/${encodeURIComponent(t.id)}/audio`;

    watch(() => props.active, (on) => { if (on) load(); });
    onMounted(() => { load(); timer = setInterval(poll, POLL_MS); });
    // Quitter la page (fermer l'onglet, recharger, aller ailleurs) pendant
    // une génération du compte : le navigateur demande confirmation, avec
    // son propre texte. Changer de vue dans l'application, non : la
    // génération continue côté proxy.
    /** @param {BeforeUnloadEvent} e */
    function stay(e) {
      e.preventDefault();
      e.returnValue = "";
    }
    watch(running, (on) => {
      if (on) window.addEventListener("beforeunload", stay);
      else window.removeEventListener("beforeunload", stay);
    }, { immediate: true });
    onUnmounted(() => {
      clearInterval(timer);
      window.removeEventListener("beforeunload", stay);
    });

    return { limits, job, tracks, used, error, form, running, jobText, opened,
             generate, regenerate, reuse, cancel, remove, audioUrl, size, clock, when };
  },
};
</script>
