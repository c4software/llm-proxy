<script>
// @ts-check
/*
  La FENÊTRE FLOTTANTE du guidage (Document Picture-in-Picture,
  screenshare.js) : l'étape en attente (session.step, posée par sa carte
  du fil), ou ce qui se passe entre deux étapes. Ses boutons répondent à
  la carte, comme ceux du fil. Elle se ferme quand le partage s'arrête.
*/
import GuideStep from "./GuideStep.vue";
import { session, end } from "./screenshare.js";

const GuidePanel = {
  components: { GuideStep },
  setup() {
    return { session, end };
  },
};

export default GuidePanel;
</script>

<template>
  <div class="guide-panel">
    <GuideStep v-if="session.step" :w="session.step.w" :busy="session.step.busy"
               @act="(action) => session.step && session.step.act(action)"></GuideStep>
    <template v-else>
      <p class="dim">Partage d'écran actif. La prochaine étape du modèle s'affichera ici.</p>
      <div class="card-actions">
        <button type="button" class="btn ghost" @click="end()">Arrêter le partage</button>
      </div>
    </template>
  </div>
</template>
