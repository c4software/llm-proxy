<script>
// @ts-check
/*
  La CARTE d'une étape du guidage dans le fil (screen_guide, guide.js) :
  l'étape (GuideStep), et tant qu'elle est montée et que le partage est
  celui de sa conversation, la même étape dans la fenêtre flottante
  (session.step, que GuidePanel affiche). Sans fenêtre ouverte, un bouton
  l'ouvre (le navigateur exige un clic).
*/
import * as Vue from "vue";
import GuideStep from "./GuideStep.vue";
import { session, sharing, floatable } from "./screenshare.js";

const GuideCard = {
  components: { GuideStep },
  props: ["w", "busy", "ctx"],
  emits: ["act"],
  setup(props, { emit }) {
    /** @param {string} action @param {any} [payload] */
    const act = (action, payload) => emit("act", action, payload);
    const step = Vue.reactive({ w: props.w, busy: !!props.busy, act });
    // L'étape n'est dans la fenêtre que si le partage est celui de sa conversation.
    const shared = Vue.computed(() => sharing(props.ctx && props.ctx.conv && props.ctx.conv.id));
    Vue.watchEffect(() => {
      step.w = props.w;
      step.busy = !!props.busy;
      if (shared.value) session.step = step;
      else if (session.step === step) session.step = null;
    });
    Vue.onBeforeUnmount(() => { if (session.step === step) session.step = null; });
    const canFloat = Vue.computed(() => shared.value && floatable() && !session.pip);
    return { act, canFloat };
  },
};

export default GuideCard;
</script>

<template>
  <div class="tool-card device-card">
    <p class="write-head"><b>Étape du guidage</b></p>
    <GuideStep :w="w" :busy="busy" @act="act"></GuideStep>
    <div class="card-actions" v-if="canFloat">
      <button type="button" class="btn ghost" :disabled="busy" @click="act('float')">Ouvrir la fenêtre flottante</button>
      <span class="dim">l'étape reste au-dessus des autres applications</span>
    </div>
  </div>
</template>
