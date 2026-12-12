<template>
  <div class="music">
    <p class="err" v-if="error" role="alert">{{ error }}</p>

    <section class="panel">
      <div class="panel-head"><h2>Composer</h2>
        <span class="meta" v-if="limits">jusqu'à {{ limits.max_seconds }} s par morceau</span></div>
      <form class="music-form" @submit.prevent="generate">
        <label class="field">
          <span>Idée</span>
          <textarea v-model="form.idea" rows="2" :maxlength="limits ? limits.max_idea_chars : null"
                    placeholder="Une chanson sur un serveur qui tourne toute la nuit…"></textarea>
        </label>
        <div class="music-actions" v-if="limits && limits.assist">
          <button type="button" class="btn ghost" :disabled="!!assisting || !canAssist" @click="assist('lyrics')">
            {{ assisting === "lyrics" ? "Écriture…" : "Écrire les paroles" }}</button>
          <button type="button" class="btn ghost" :disabled="!!assisting || !canAssist" @click="assist('style')">
            {{ assisting === "style" ? "Recherche…" : "Proposer un style" }}</button>
          <span class="status">le modèle de chat propose, vous modifiez</span>
        </div>
        <label class="field">
          <span>Style</span>
          <input v-model="form.prompt" :maxlength="limits ? limits.max_prompt_chars : null" required
                 placeholder="indie pop, piano, voix féminine, 110 BPM, français">
        </label>
        <label class="field">
          <span>Paroles <small>([Verse], [Chorus], [Bridge]… ; vide : instrumental)</small></span>
          <textarea v-model="form.lyrics" rows="10" :maxlength="limits ? limits.max_lyrics_chars : null"></textarea>
        </label>
        <div class="music-row">
          <label class="field">
            <span>Durée (s)</span>
            <input type="number" v-model.number="form.duration" min="1" :max="limits ? limits.max_seconds : null">
          </label>
          <label class="field">
            <span>Graine <small>(facultative)</small></span>
            <input type="number" v-model="form.seed" min="0" placeholder="au hasard">
          </label>
        </div>
        <div class="music-actions">
          <button type="submit" class="btn" :disabled="running || !form.prompt.trim()">Générer</button>
          <template v-if="job">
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
          <details>
            <summary>{{ t.prompt }}</summary>
            <pre v-if="t.lyrics">{{ t.lyrics }}</pre>
          </details>
          <div class="music-actions">
            <a class="btn ghost" :href="audioUrl(t) + '?download=1'">Télécharger</a>
            <button type="button" class="btn ghost" :disabled="running" @click="regenerate(t)">Régénérer</button>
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
  L'onglet MUSIQUE (/ui/music, ui/music_routes.py) : une idée, les aides du
  modèle de chat (paroles, style) qui remplissent des champs modifiables,
  puis la génération par le modèle de musique, menée par le proxy dans une
  tâche de fond — la page peut se fermer, le morceau arrive dans la
  bibliothèque du compte. La génération en cours est relue toutes les
  POLL_MS tant qu'elle n'est pas finie et que la vue est affichée.
  « Régénérer » renvoie la même entrée sans graine (le proxy en tire une),
  « Reprendre » la remet dans le formulaire.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { size } from "../lib/format.js";

const { ref, reactive, computed, watch, onMounted, onUnmounted } = Vue;

const POLL_MS = 2000;

/** @param {number} s */
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
/** @param {number} ms */
const when = (ms) => new Date(ms).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

export default {
  props: {
    active: { type: Boolean, default: false },   // la vue affichée
  },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const limits = ref(null);
    const job = ref(null);
    const tracks = ref([]);
    const used = ref(0);
    const error = ref("");
    const assisting = ref("");
    const tick = ref(Date.now());
    // La durée : celle que le proxy propose ([music].seconds), à la première lecture.
    const form = reactive({ idea: "", prompt: "", lyrics: "", duration: null, seed: "" });
    let timer = null;
    let polling = false;
    // L'instant (horloge de la page) où l'état de la génération a été lu.
    let readAt = Date.now();

    const running = computed(() => !!job.value && ["queued", "running"].includes(job.value.state));
    const canAssist = computed(() => !!(form.idea.trim() || form.prompt.trim() || form.lyrics.trim()));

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
        if (form.duration === null) form.duration = r.limits.seconds;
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
        const was = job.value;
        job.value = r.job;
        readAt = Date.now();
        // Finie, ou oubliée par le proxy (redémarré) : la bibliothèque a pu changer.
        if (!r.job || (was && r.job.id === was.id && !running.value)) await load();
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
      if (j.state === "done") return "terminé : le morceau est dans la bibliothèque.";
      if (j.state === "cancelled") return "annulée.";
      return "échec : " + (j.error || "raison inconnue");
    });

    /** @param {"lyrics" | "style"} kind */
    async function assist(kind) {
      assisting.value = kind;
      try {
        const r = await call("POST", "/ui/music/assist/" + kind,
                             { idea: form.idea, prompt: form.prompt, lyrics: form.lyrics,
                               duration: form.duration || undefined });
        if (kind === "lyrics") form.lyrics = r.text;
        else form.prompt = r.text;
        error.value = "";
      } catch (e) { fail(e); } finally { assisting.value = ""; }
    }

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
      // Le titre : le proxy le tire de l'idée (coupé à sa borne), sinon du style.
      return start({ idea: form.idea,
                     prompt: form.prompt, lyrics: form.lyrics,
                     duration: form.duration || undefined,
                     seed: seed === "" ? undefined : Number(seed) });
    }

    /** @param {any} t */
    function regenerate(t) {
      return start({ idea: t.title, prompt: t.prompt, lyrics: t.lyrics, duration: t.duration });
    }

    /** @param {any} t */
    function reuse(t) {
      Object.assign(form, { prompt: t.prompt, lyrics: t.lyrics, duration: t.duration, seed: String(t.seed) });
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
    onUnmounted(() => clearInterval(timer));

    return { limits, job, tracks, used, error, assisting, form, running, canAssist, jobText,
             assist, generate, regenerate, reuse, cancel, remove, audioUrl, size, clock, when };
  },
};
</script>
