<script>
// @ts-check
/*
  Le bouton « Enregistrer dans le dossier ouvert » d'un fichier produit ou
  d'un artifact. `put(known)` enregistre, ou rend les chemins déjà pris sans
  rien écrire : le bouton demande « Remplacer ? », et un second clic remplace
  ceux-là (`known`) ; null : refusé, déjà dit. À clé sur le dossier (et la
  cible, si elle change) : la réponse à une question ne vaut que pour lui.
*/
import { ref, onUnmounted } from "vue";

const ToFolder = {
  props: {
    name: { type: String, required: true },
    put: { type: Function, required: true },
  },
  setup(props) {
    const state = ref("");             // « busy », « ask », « done »
    const taken = ref([]);
    let timer = 0;
    async function save() {
      if (state.value === "busy") return;
      clearTimeout(timer);
      const known = state.value === "ask" ? taken.value : [];
      state.value = "busy";
      const got = await props.put(known);
      taken.value = got || [];
      state.value = !got ? "" : got.length ? "ask" : "done";
      if (state.value === "done") timer = window.setTimeout(() => { state.value = ""; }, 1400);
    }
    // Le bouton quitté : la question ne reste pas armée.
    const leave = () => { if (state.value === "ask") state.value = ""; };
    onUnmounted(() => clearTimeout(timer));
    return { state, taken, save, leave };
  },
};

export default ToFolder;
</script>

<template>
  <!-- Jamais `disabled` : il perdrait le focus, et @blur ne le désarmerait plus. -->
  <button type="button" :aria-disabled="String(state === 'busy')" :class="{ armed: state === 'ask' }" @click="save" @blur="leave"
          :aria-label="state === 'ask' ? 'Remplacer dans le dossier' : 'Enregistrer dans le dossier ouvert'"
          :title="state === 'ask' ? 'Déjà dans le dossier : ' + taken.join(', ') : state === 'done' ? 'Enregistré dans le dossier'
            : 'Enregistrer ' + name + ' dans le dossier ouvert'">
    <template v-if="state === 'ask'">Remplacer ?</template>
    <svg v-else-if="state === 'done'" class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>
    <svg v-else class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h6l2 2h10v11H3zM12 11v5M9.5 13.5L12 16l2.5-2.5"/></svg></button>
</template>
