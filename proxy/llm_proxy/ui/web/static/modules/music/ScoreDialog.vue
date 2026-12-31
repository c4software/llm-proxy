<!--
  La PARTITION d'un morceau, dessinée par abcjs (vendor/abcjs.js, chargé à
  la première ouverture) et modifiable : une note se glisse vers le haut ou
  le bas (au clavier : Tab, flèches, Entrée), le tempo se règle, le texte
  ABC se retouche ou se remplace. Un modèle de conversation peut l'écrire
  (writer.js). Le proxy la contrôle à chaque changement et sait la mettre au
  format du modèle de musique. « Générer » la fait jouer ; avant la
  création d'un morceau (`fresh`), elle attend dans le formulaire. Les
  modifications (`draft`) sont tenues par l'onglet : fermer ne perd rien.
-->
<template>
  <dialog class="music-score" ref="dialog" aria-labelledby="music-score-title" @close="$emit('close')">
    <header class="music-score-head">
      <h2 id="music-score-title" tabindex="-1" autofocus>{{ track.title }}</h2>
      <label class="music-tempo" v-if="bpm !== null"><span>Tempo</span>
        <input type="number" min="30" max="300" :value="bpm" :disabled="!!writing" @input="setTempo" @change="setTempo"></label>
      <button type="button" class="btn ghost" :disabled="!!writing || draft === track.score"
              @click="$emit('edit', track.score)">{{ fresh ? "Effacer" : "Rétablir" }}</button>
      <button type="button" class="btn" v-if="fresh" @click="dialog.close()">Terminé</button>
      <button type="button" class="btn" v-else :disabled="!ready || !!writing || draft === track.score || !draft.trim()"
              @click="$emit('play')">Générer</button>
      <button type="button" class="btn ghost music-icon" aria-label="Fermer" @click="dialog.close()">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
    </header>
    <div class="music-score-body">
      <form class="music-writer" v-if="chat" @submit.prevent="compose">
        <input v-model="wish" :disabled="!!writing" aria-label="Demande au modèle"
               :placeholder="draft.trim() ? 'Retoucher : un refrain plus aigu…' : 'Précisions (facultatif) : refrain entraînant, 24 mesures…'">
        <select v-model="model" :disabled="!!writing" aria-label="Modèle qui écrit">
          <option value="" disabled>Modèle…</option>
          <option v-for="id in models" :key="id" :value="id">{{ id }}</option>
        </select>
        <button type="button" class="btn ghost" ref="cancel" v-if="writing" @click="stop">Annuler</button>
        <button type="submit" class="btn ghost" v-else :disabled="!model || !(wish.trim() || track.prompt.trim())">{{ wish.trim() && draft.trim() ? "Retoucher" : "Écrire" }}</button>
        <span class="status" v-if="writing" role="status">{{ writing }}</span>
      </form>
      <p class="err" v-if="refused" role="alert">{{ refused }}</p>
      <details class="music-abc" :open="bare">
        <summary>Texte ABC</summary>
        <textarea rows="16" spellcheck="false" aria-label="Partition, texte ABC" :maxlength="max" :readonly="!!writing"
                  :value="draft" @input="$emit('edit', /** @type {HTMLTextAreaElement} */ ($event.target).value)"></textarea>
      </details>
      <p class="err" v-if="unchecked" role="alert">{{ unchecked }}</p>
      <div aria-live="polite"><div class="music-problems" v-if="checked && checked.problems.length">
        <ul><li v-for="p in checked.problems.slice(0, SHOWN)" :key="p.text" :class="{ err: !p.fixable }">{{ p.fixable ? "" : "À corriger : " }}{{ problemText(p) }}</li>
          <li v-if="checked.problems.length > SHOWN">et {{ checked.problems.length - SHOWN }} de plus</li></ul>
        <button type="button" class="btn ghost" v-if="checked.score" :disabled="checked.of !== draft || !!writing"
                @click="$emit('edit', checked.score)">Mettre au format</button>
      </div></div>
      <p class="err" v-if="error" role="alert">{{ error }}</p>
      <div class="music-paper"><div class="music-sheet" ref="sheet" @keydown.up="lift"></div></div>
    </div>
  </dialog>
</template>
<script>
// @ts-check
import * as Vue from "vue";
import { vendorUrl } from "../../chat/tools/sandbox/vendor.js";
import { useLocalStorage } from "@vueuse/core";
import { catalog, catalogState } from "../../lib/catalog.js";
import { call } from "../../lib/http.js";
import { problemText, write } from "./writer.js";
import { drawn, moved, tempo, withTempo } from "./score.js";

const { ref, computed, watch, onMounted, onUnmounted } = Vue;

// Le dessin suit la frappe du texte, pas chaque touche.
const DRAW_MS = 250;
const CHECK_MS = 500;
// Les problèmes montrés, au plus.
const SHOWN = 8;

/** abcjs ; un échec est oublié. @type {Promise<any> | null} */
let loading = null;
function library() {
  if (!loading) {
    loading = vendorUrl("abcjs.js").then((u) => import(/* @vite-ignore */ u)).then((m) => m.abcjs);
    loading.catch(() => { loading = null; });
  }
  return loading;
}

export default {
  props: {
    track: { type: Object, required: true },
    draft: { type: String, required: true },      // la partition, modifiée ou non
    ready: { type: Boolean, default: false },     // une génération peut partir
    max: { type: Number, default: null },         // sa longueur au plus
    sung: { type: Boolean, default: true },       // une chanson, pas un instrumental
    fresh: { type: Boolean, default: false },     // le morceau n'existe pas encore
    chat: { type: Boolean, default: false },      // le chat de la page est ouvert
  },
  emits: ["edit", "play", "close", "unauthorized"],
  setup(props, { emit }) {
    /** @type {import("vue").Ref<HTMLDialogElement | null>} */
    const dialog = ref(null);
    /** @type {import("vue").Ref<HTMLElement | null>} */
    const sheet = ref(null);
    const error = ref("");
    const bpm = computed(() => tempo(props.draft));
    // Rien à dessiner à l'ouverture : le texte est déplié, pour le coller.
    const bare = !props.draft.trim();
    let timer = null;
    let gone = false;
    /** @type {any} */
    let engraver = null;

    /** Dessine la partition ; la note sous le clavier y reste. */
    async function draw() {
      clearTimeout(timer);
      try {
        const abcjs = await library();
        if (gone) return;
        const source = props.draft;
        const { text, at } = drawn(source);
        const held = /** @type {HTMLElement} */ (document.activeElement);
        const focus = sheet.value.contains(held) ? Number(held.dataset.index) : -1;
        const [tune] = abcjs.renderAbc(sheet.value, text, {
          responsive: "resize", staffwidth: 900, add_classes: true, foregroundColor: "currentColor",
          selectionColor: "var(--accent)", dragColor: "var(--accent)", dragging: true, selectTypes: ["note"],
          // Glissée : `drag.step` degrés vers le BAS. Le texte a changé
          // depuis ce dessin : les places n'y valent plus, il va se refaire.
          clickListener: (el, _n, _classes, _analysis, drag) => {
            if (writing.value || !drag?.step || el.startChar === undefined || props.draft !== source) return;
            emit("edit", moved(source, at[el.startChar], at[el.endChar], -drag.step));
            Vue.nextTick(draw);
          },
        });
        error.value = "";
        engraver = tune?.engraver;
        engraver?.selectables?.[focus]?.svgEl?.focus({ preventScroll: true });
      } catch (e) {
        if (gone) return;
        sheet.value.innerHTML = "";
        error.value = `Partition non affichée : ${e.message}`;
      }
    }

    /** abcjs 6.7.3 oublie que Flèche haut est un geste au clavier : sans
     * cela, Tab perdrait le déplacement. */
    function lift() { if (engraver) engraver.dragMechanism = "keyboard"; }

    /** @param {Event} e à chaque frappe ; une valeur refusée n'est remplacée qu'à la sortie */
    function setTempo(e) {
      const input = /** @type {HTMLInputElement} */ (e.target);
      if (input.value && input.checkValidity()) emit("edit", withTempo(props.draft, Math.round(input.valueAsNumber)));
      else if (e.type === "change") input.value = String(bpm.value);
    }

    // ── le contrôle ──
    /** La partition contrôlée (`of`), ce qui y gêne, et elle au format.
     * @type {import("vue").Ref<{of: string, score: string | null, problems: any[]} | null>} */
    const checked = ref(null);
    const unchecked = ref("");
    let checking = null;
    /** @type {AbortController | null} */
    let asked = null;
    /** Une session expirée se dit à la page ; vrai si c'en est une. @param {any} e */
    const expired = (e) => { if (e.status === 401) emit("unauthorized"); return e.status === 401; };
    async function check() {
      clearTimeout(checking);
      asked?.abort();
      const of = props.draft;
      checked.value = null;
      unchecked.value = "";
      if (!of.trim()) return;
      const own = asked = new AbortController();
      try {
        const r = await call("POST", "/ui/music/score", { score: of, sung: props.sung }, { signal: own.signal });
        if (!own.signal.aborted) checked.value = { of, ...r };
      } catch (e) {
        if (!own.signal.aborted && !expired(e)) unchecked.value = `Partition non contrôlée : ${e.message}`;
      }
    }

    // ── l'écriture par un modèle ──
    const models = computed(() => catalogState.data.filter((m) => m.chat).map((m) => m.id).sort());
    const kept = useLocalStorage("llm-proxy-score-model", "");
    const model = computed({ get: () => (models.value.includes(kept.value) ? kept.value : ""),
                             set: (id) => { kept.value = id; } });
    const wish = ref("");
    const writing = ref("");
    const refused = ref("");
    const cancel = ref(null);
    /** @type {AbortController | null} */
    let ctrl = null;
    const stop = () => ctrl?.abort();
    async function compose() {
      const own = ctrl = new AbortController();
      refused.value = "";
      writing.value = "écriture…";
      Vue.nextTick(() => cancel.value?.focus());
      try {
        const score = await write(
          // Sans précision, une partition neuve ; avec, la retouche de celle-ci.
          { style: props.track.prompt, lyrics: props.track.lyrics, sung: props.sung, wish: wish.value,
            score: wish.value.trim() ? props.draft : "" },
          { model: model.value, signal: own.signal, onState: (text) => { writing.value = text; } });
        if (own.signal.aborted) return;
        emit("edit", score);
        wish.value = "";
      } catch (e) {
        if (!own.signal.aborted && !expired(e)) refused.value = `Partition non écrite : ${e.message}`;
      } finally { writing.value = ""; }
    }

    watch(() => props.draft, () => {
      clearTimeout(timer);
      clearTimeout(checking);
      timer = setTimeout(draw, DRAW_MS);
      checking = setTimeout(check, CHECK_MS);
    });
    onMounted(() => {
      dialog.value.showModal();
      draw();
      check();
      if (props.chat) catalog().catch((e) => { if (!expired(e)) refused.value = `Catalogue illisible : ${e.message}`; });
    });
    onUnmounted(() => { gone = true; clearTimeout(timer); clearTimeout(checking); asked?.abort(); stop(); });

    return { dialog, sheet, error, bpm, bare, setTempo, lift, checked, unchecked, problemText, SHOWN,
             models, model, wish, writing, refused, cancel, compose, stop };
  },
};
</script>
