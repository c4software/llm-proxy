<template>
  <div class="tab music">
    <p class="err" v-if="error" role="alert">{{ error }}</p>

    <!-- Large : Composer à gauche (collant), Bibliothèque à droite ; étroit :
         l'un sous l'autre (styles/tab.css). -->
    <div class="tab-cols">
    <section class="panel tab-ask" ref="composer">
      <div class="panel-head"><h2>Composer</h2></div>
      <form class="tab-form" @submit.prevent="generate">
        <label class="field">
          <span>Titre</span>
          <input v-model="form.title" :maxlength="limits ? limits.max_title_input : null">
        </label>
        <label class="field">
          <span>Style</span>
          <textarea class="music-style" v-model="form.prompt" rows="3" required
                    placeholder="pop rock, voix masculine, 120 BPM"></textarea>
        </label>
        <div class="seg" role="group" aria-label="Voix">
          <button type="button" :aria-pressed="String(!form.instrumental)" @click="form.instrumental = false">Chanson</button>
          <button type="button" :aria-pressed="String(form.instrumental)" @click="form.instrumental = true">Instrumental</button>
        </div>
        <div class="field" v-if="!form.instrumental">
          <label for="music-lyrics">Paroles</label>
          <div class="music-tags" role="group" aria-label="Insérer une partie">
            <button type="button" v-for="s in SECTIONS" :key="s" @click="insert(s)">{{ s }}</button>
          </div>
          <textarea id="music-lyrics" ref="lyrics" v-model="form.lyrics" rows="10"
                    :maxlength="limits ? limits.max_lyrics_chars : null"></textarea>
        </div>
        <div class="tab-actions">
          <button type="button" class="btn ghost" @click="scored = NEW">Partition</button>
          <template v-if="form.score.trim()">
            <span class="status">fournie : le modèle la jouera</span>
            <button type="button" class="btn ghost" @click="form.score = ''">Retirer</button>
          </template>
          <span class="status" v-else>écrite par le modèle de musique</span>
        </div>
        <details class="music-options">
          <summary>Options</summary>
          <label class="field music-seed">
            <span>Graine</span>
            <input type="number" v-model="form.seed" min="0" placeholder="au hasard">
          </label>
        </details>
        <div class="tab-actions">
          <button type="submit" class="btn" :disabled="!ready || !form.prompt.trim() || (!form.instrumental && !words)">Générer</button>
          <span class="status" v-if="!served">Modèle de musique indisponible.</span>
          <!-- En cours : la carte fantôme de la bibliothèque le montre. -->
          <span class="status err" v-else-if="job && job.state === 'failed'" role="status">{{ jobText }}</span>
        </div>
      </form>
    </section>

    <section class="panel music-library">
      <div class="panel-head"><h2>Bibliothèque</h2>
        <span class="meta" v-if="limits">{{ size(used) }} sur {{ size(limits.library_max_bytes) }}</span></div>
      <p class="tab-empty" v-if="!tracks.length && !running">Aucun morceau pour l'instant.</p>
      <ul class="tab-list" v-else>
        <!-- La génération en cours : une ligne au gabarit d'un morceau, à sa
             place : le morceau la remplace sans déplacer la suite. L'état
             visible bouge chaque seconde : il est caché aux lecteurs d'écran,
             qui n'entendent que ses étapes. -->
        <li v-if="running" aria-busy="true" ref="ghost">
          <div class="music-row">
            <span class="music-play music-bone"></span>
            <div class="music-main">
              <b class="music-title">{{ job.request.title }}</b>
              <span class="music-line" aria-hidden="true">{{ jobText }}</span>
              <span class="music-sr" role="status">{{ jobState }}</span>
            </div>
            <button type="button" class="btn ghost" @click="cancel">Annuler</button>
          </div>
        </li>
        <li v-for="t in tracks" :key="t.id" :class="{ on: playing.id === t.id }">
          <div class="music-row">
            <button type="button" class="music-play" @click="listen(t)"
                    :aria-label="(sounding(t) ? 'Pause : ' : 'Écouter : ') + t.title">
              <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path :d="sounding(t) ? 'M8 5v14M16 5v14' : 'M8 5l11 7-11 7z'"/></svg></button>
            <div class="music-main">
              <button type="button" class="music-title" :aria-expanded="String(!!opened[t.id])"
                      @click="opened[t.id] = !opened[t.id]">{{ t.title }}</button>
              <!-- Écouté : la barre de lecture prend la place du style. -->
              <span class="music-seek" v-if="playing.id === t.id">
                <input type="range" min="0" :max="t.seconds" step="0.1" :value="playing.at" @input="seek"
                       :style="{ '--at': 100 * playing.at / (t.seconds || 1) + '%' }"
                       aria-label="Position" :aria-valuetext="clock(playing.at)">
                <span>{{ clock(playing.at) }}</span></span>
              <span class="music-line" v-else>{{ t.prompt }}</span>
            </div>
            <span class="music-time">{{ clock(t.seconds) }}</span>
            <button type="button" class="btn ghost music-icon" :popovertarget="'music-menu-' + t.id"
                    :aria-label="'Actions : ' + t.title">
              <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h.01M12 12h.01M19 12h.01"/></svg></button>
            <div class="music-menu" popover :id="'music-menu-' + t.id" @click="closeMenu">
              <a :href="audioUrl(t) + '?download=1'">Télécharger</a>
              <button type="button" v-if="t.score" @click="scored = t">Partition</button>
              <button type="button" :disabled="!ready" @click="regenerate(t)">Régénérer</button>
              <button type="button" @click="reuse(t)">Reprendre</button>
              <button type="button" class="danger" @click="remove(t)">Supprimer</button>
            </div>
          </div>
          <div class="music-more" v-if="opened[t.id]">
            <p>{{ t.prompt }}</p>
            <pre v-if="t.lyrics">{{ t.lyrics }}</pre>
            <p class="dim">{{ when(t.created) }} · graine {{ t.seed }}</p>
          </div>
        </li>
      </ul>
    </section>
    </div>
    <!-- Un seul lecteur : écouter un morceau arrête le précédent. -->
    <audio ref="player" @timeupdate="playing.at = player.currentTime" @play="playing.on = true"
           @pause="playing.on = false" @error="unplayable"></audio>
    <ScoreDialog v-if="scored === NEW" :track="{ title: form.title || 'Nouvelle partition', prompt: form.prompt, lyrics: form.lyrics, score: '' }"
                 :draft="form.score" :sung="!form.instrumental" fresh :chat="chat" :max="limits ? limits.max_score_chars : null"
                 @edit="form.score = $event" @close="scored = null" @unauthorized="$emit('unauthorized')" />
    <ScoreDialog v-else-if="scored" :key="scored.id" :track="scored" :draft="drafts[scored.id] ?? scored.score"
                 :sung="sung(scored.lyrics)" :chat="chat" :ready="ready" :max="limits ? limits.max_score_chars : null"
                 @edit="drafts[scored.id] = $event" @play="rescore(scored)" @close="scored = null"
                 @unauthorized="$emit('unauthorized')" />
  </div>
</template>
<script>
// @ts-check
/*
  L'onglet MUSIQUE (/ui/music, ui/music_routes.py) : un titre facultatif,
  le style, les paroles, puis la génération par le modèle de musique, menée
  par le proxy dans une tâche de fond — la page peut se fermer, le morceau
  arrive dans la bibliothèque du compte (useLibrary.js ; usePlayer.js,
  l'écoute d'un morceau).
  « Régénérer » renvoie la même entrée sans graine (le proxy en tire une),
  « Reprendre » la remet dans le formulaire, partition comprise,
  « Partition » (ScoreDialog.vue) la rejoue, même graine, sur une partition
  modifiée. Celle du formulaire, facultative, remplace celle que le modèle
  écrirait.
*/
import * as Vue from "vue";
import { call } from "../../lib/http.js";
import { clock, size } from "../../lib/format.js";
import { sung } from "./score.js";
import ScoreDialog from "./ScoreDialog.vue";
import { useLibrary } from "./useLibrary.js";
import { audioUrl, usePlayer } from "./usePlayer.js";

const { ref, shallowRef, reactive, computed, nextTick } = Vue;

// Les parties d'une chanson, telles que le modèle les lit.
const SECTIONS = ["Intro", "Verse", "Pre-Chorus", "Chorus", "Bridge", "Outro"];
// La partition du morceau à créer, à la place de celle d'un morceau.
const NEW = {};

/** @param {number} ms */
const when = (ms) => new Date(ms).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

export default {
  components: { ScoreDialog },
  props: {
    active: { type: Boolean, default: false },   // la vue affichée
    served: { type: Boolean, default: true },    // le modèle de musique est servi
    chat: { type: Boolean, default: false },     // le chat de la page est ouvert
  },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const error = ref("");
    // Les morceaux dépliés dans la bibliothèque.
    const opened = reactive({});
    const form = reactive({ title: "", prompt: "", lyrics: "", seed: "", score: "", instrumental: false });
    // Le morceau dont la partition est ouverte, et les partitions modifiées.
    const scored = shallowRef(null);
    const drafts = reactive({});
    /** @type {import("vue").Ref<HTMLTextAreaElement | null>} */
    const lyrics = ref(null);
    /** @type {import("vue").Ref<HTMLElement | null>} */
    const composer = ref(null);

    /** @param {any} e */
    function fail(e) {
      if (e.status === 401) emit("unauthorized");
      else error.value = e.message;
    }
    const { limits, tracks, used, load, job, running, jobText, jobState, launch, cancel } = useLibrary({
      active: () => props.active, fail, ok: () => { error.value = ""; } });
    const { player, playing, sounding, listen, seek, unplayable, forget } = usePlayer({
      failed: () => { error.value = "Morceau illisible."; } });
    const ready = computed(() => props.served && !running.value);
    const words = computed(() => sung(form.lyrics));

    /** @type {import("vue").Ref<HTMLElement | null>} */
    const ghost = ref(null);
    // Sur une colonne, la génération lancée et le formulaire repris sont
    // hors de l'écran : on y va (doucement, sauf prefers-reduced-motion).
    // Déjà visibles (deux colonnes) : rien.
    /** @param {HTMLElement | null} el @param {ScrollLogicalPosition} block */
    function show(el, block) {
      if (!el) return;
      const r = el.getBoundingClientRect();
      if (r.top >= 0 && (block === "start" ? r.top < window.innerHeight / 2 : r.bottom <= window.innerHeight)) return;
      const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      el.scrollIntoView({ behavior: still ? "auto" : "smooth", block });
    }

    /** @param {any} body */
    async function start(body) {
      try {
        await launch(body);
        await nextTick();
        show(ghost.value, "nearest");
        return true;
      } catch (e) { fail(e); }
    }

    function generate() {
      const seed = String(form.seed).trim();
      // Le titre : le proxy le coupe au mot à sa borne ; vide, il prend le style.
      return start({ title: form.title,
                     prompt: form.prompt, lyrics: form.instrumental ? "" : form.lyrics,
                     score: form.score, seed: seed === "" ? undefined : Number(seed) });
    }

    /** @param {any} t */
    function regenerate(t) {
      return start({ title: t.title, prompt: t.prompt, lyrics: t.lyrics });
    }

    /** @param {any} t */
    function reuse(t) {
      Object.assign(form, { title: t.title, prompt: t.prompt, lyrics: t.lyrics, seed: String(t.seed),
                            score: t.score, instrumental: !sung(t.lyrics) });
      show(composer.value, "start");
    }

    /** Rejoue la partition modifiée d'un morceau ; elle reste si le proxy
     * refuse. @param {any} t */
    async function rescore(t) {
      scored.value = null;
      const score = drafts[t.id];
      if (await start({ title: t.title, prompt: t.prompt, lyrics: t.lyrics, seed: t.seed,
                        score }) && drafts[t.id] === score) delete drafts[t.id];
    }

    /** Une balise à l'endroit du curseur (avant le texte sélectionné), sur
     * sa ligne. @param {string} name */
    function insert(name) {
      const el = lyrics.value;
      const before = el.value.slice(0, el.selectionStart).trimEnd();
      const after = el.value.slice(el.selectionStart).trimStart();
      const head = `${before && before + "\n\n"}[${name}]\n`;
      form.lyrics = head + (after && "\n" + after);
      nextTick(() => { el.focus(); el.setSelectionRange(head.length, head.length); });
    }

    /** @param {MouseEvent} e */
    const closeMenu = (e) => /** @type {HTMLElement} */ (e.currentTarget).hidePopover();

    /** @param {any} t */
    async function remove(t) {
      if (!window.confirm(`Supprimer « ${t.title} » ?`)) return;
      try { await call("DELETE", `/ui/music/tracks/${t.id}`); forget(t.id); await load(); } catch (e) { fail(e); }
    }

    return { limits, job, tracks, used, error, form, ready, words, running, jobText, jobState, opened, ghost,
             composer, lyrics, scored, drafts, playing, player, SECTIONS, NEW, sung,
             generate, regenerate, reuse, rescore, cancel, remove, insert, listen, sounding, seek, unplayable,
             closeMenu, audioUrl, size, clock, when };
  },
};
</script>
