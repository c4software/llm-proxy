<script>
// @ts-check
/*
  Une ÉTAPE du guidage (screen_guide, guide.js) : la consigne, la dernière
  image de l'écran avec la zone visée, un commentaire pour le modèle, et
  Fait, Je bloque, Arrêter. Montrée dans le fil (GuideCard) et dans la
  fenêtre flottante (GuidePanel).
*/
import * as Vue from "vue";

const GuideStep = {
  props: ["w", "busy"],
  emits: ["act"],
  setup(props) {
    const box = Vue.computed(() => {
      const a = props.w.area;
      if (!a) return null;
      const pct = (v) => `${(v * 100).toFixed(2)}%`;
      return { left: pct(a.left), top: pct(a.top), width: pct(a.width), height: pct(a.height) };
    });
    return { box };
  },
};

export default GuideStep;
</script>

<template>
  <p class="guide-text">{{ w.instruction }}</p>
  <div class="guide-shot" v-if="w.shot">
    <img :src="w.shot" alt="Le dernier écran vu par le modèle, la zone visée entourée">
    <span class="guide-area" v-if="box" :style="box"></span>
  </div>
  <input class="ask-other" v-model="w.comment" :disabled="busy"
         placeholder="Un mot pour le modèle (facultatif)">
  <div class="card-actions">
    <button type="button" class="btn" :disabled="busy" @click="$emit('act', 'done')">Fait</button>
    <button type="button" class="btn ghost" :disabled="busy" @click="$emit('act', 'stuck')">Je bloque</button>
    <button type="button" class="btn ghost" :disabled="busy" @click="$emit('act', 'stop')">Arrêter</button>
  </div>
</template>
