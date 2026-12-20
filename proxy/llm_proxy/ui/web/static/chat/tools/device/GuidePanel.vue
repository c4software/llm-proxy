<script>
// @ts-check
/*
  La FENÊTRE FLOTTANTE du guidage (Document Picture-in-Picture,
  screenshare.js) : l'étape en attente (session.step, posée par sa carte
  du fil), et entre deux étapes, ce que fait le modèle (activity) : la
  dernière étape faite, son état, la fin du texte qu'il écrit au fil du
  flux, puis sa réponse quand il a fini. Ses boutons répondent à la
  carte, comme ceux du fil. Elle se ferme quand le partage s'arrête.
*/
import * as Vue from "vue";
import GuideStep from "./GuideStep.vue";
import { session, end, activity, message } from "./screenshare.js";

const GuidePanel = {
  components: { GuideStep },
  setup() {
    // La réponse suivie : le texte montré est celui qui a bougé en dernier.
    /** @type {Vue.Ref<"content" | "reasoning">} */
    const kind = Vue.ref("reasoning");
    Vue.watch(() => ((message() || {}).reasoning || "").length, () => { kind.value = "reasoning"; });
    Vue.watch(() => ((message() || {}).content || "").length, () => { kind.value = "content"; });
    const now = Vue.computed(() => activity(kind.value));
    // Le texte défile avec le flux : sa fin reste visible.
    /** @type {Vue.Ref<HTMLElement | null>} */
    const box = Vue.ref(null);
    Vue.watch(() => now.value.text, async () => {
      await Vue.nextTick();
      if (box.value) box.value.scrollTop = box.value.scrollHeight;
    });
    return { session, end, now, box };
  },
};

export default GuidePanel;
</script>

<template>
  <div class="guide-panel">
    <GuideStep v-if="session.step" :w="session.step.w" :busy="session.step.busy"
               @act="(action) => session.step && session.step.act(action)"></GuideStep>
    <template v-else>
      <p class="guide-last dim" v-if="now.last">{{ now.stuck ? "Bloqué :" : "✓" }} {{ now.last }}</p>
      <p class="guide-status"><span class="guide-dot" v-if="now.busy"></span>{{ now.label }}</p>
      <div class="guide-live" ref="box" v-if="now.text">{{ now.text }}</div>
      <div class="card-actions">
        <button type="button" class="btn ghost" @click="end()">Arrêter le partage</button>
      </div>
    </template>
  </div>
</template>
