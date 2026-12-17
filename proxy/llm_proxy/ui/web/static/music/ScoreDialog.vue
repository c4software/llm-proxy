<!--
  La PARTITION d'un morceau, dessinée par abcjs (vendor/abcjs.js, chargé à
  la première ouverture) et modifiable : une note se glisse vers le haut ou
  le bas (au clavier : Tab, flèches, Entrée), le tempo se règle, le texte
  ABC se retouche. « Générer » la fait jouer par le modèle. Les
  modifications (`draft`) sont tenues par l'onglet : fermer ne perd rien.
-->
<template>
  <dialog class="music-score" ref="dialog" aria-labelledby="music-score-title" @close="$emit('close')">
    <header class="music-score-head">
      <h2 id="music-score-title" tabindex="-1" autofocus>{{ track.title }}</h2>
      <label class="music-tempo" v-if="bpm !== null"><span>Tempo</span>
        <input type="number" min="30" max="300" :value="bpm" @input="setTempo" @change="setTempo"></label>
      <button type="button" class="btn ghost" :disabled="draft === track.score"
              @click="$emit('edit', track.score)">Rétablir</button>
      <button type="button" class="btn" :disabled="!ready || draft === track.score || !draft.trim()"
              @click="$emit('play')">Générer</button>
      <button type="button" class="btn ghost music-icon" aria-label="Fermer" @click="dialog.close()">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
    </header>
    <div class="music-score-body">
      <p class="err" v-if="error" role="alert">{{ error }}</p>
      <div class="music-paper"><div class="music-sheet" ref="sheet" @keydown.up="lift"></div></div>
      <details class="music-abc">
        <summary>Texte ABC</summary>
        <textarea rows="16" spellcheck="false" aria-label="Partition, texte ABC" :maxlength="max"
                  :value="draft" @input="$emit('edit', /** @type {HTMLTextAreaElement} */ ($event.target).value)"></textarea>
      </details>
    </div>
  </dialog>
</template>
<script>
// @ts-check
import * as Vue from "vue";
import { vendorUrl } from "../chat/tools/sandbox/vendor.js";
import { drawn, moved, tempo, withTempo } from "./score.js";

const { ref, computed, watch, onMounted, onUnmounted } = Vue;

// Le dessin suit la frappe du texte, pas chaque touche.
const DRAW_MS = 250;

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
  },
  emits: ["edit", "play", "close"],
  setup(props, { emit }) {
    /** @type {import("vue").Ref<HTMLDialogElement | null>} */
    const dialog = ref(null);
    /** @type {import("vue").Ref<HTMLElement | null>} */
    const sheet = ref(null);
    const error = ref("");
    const bpm = computed(() => tempo(props.draft));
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
            if (!drag?.step || el.startChar === undefined || props.draft !== source) return;
            emit("edit", moved(source, at[el.startChar], at[el.endChar], -drag.step));
            Vue.nextTick(draw);
          },
        });
        error.value = "";
        engraver = tune.engraver;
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

    watch(() => props.draft, () => { clearTimeout(timer); timer = setTimeout(draw, DRAW_MS); });
    onMounted(() => { dialog.value.showModal(); draw(); });
    onUnmounted(() => { gone = true; clearTimeout(timer); });

    return { dialog, sheet, error, bpm, setTempo, lift };
  },
};
</script>
