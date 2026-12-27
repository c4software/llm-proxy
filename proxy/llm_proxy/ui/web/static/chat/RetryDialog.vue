<script>
// @ts-check
// « Réessayer avec… », sous la dernière réponse : le modèle et le niveau de
// réflexion de celle qui la remplacera, au départ ceux de la conversation.
import { computed, onMounted, reactive, ref } from "vue";
import { REASONING } from "./useChatModels.js";

export default {
  props: {
    conv: { type: Object, required: true },
    modelGroups: { type: Array, default: () => [] },
  },
  emits: ["close", "retry"],
  setup(props) {
    const form = reactive({ model: props.conv.model, reasoning: props.conv.reasoning });
    const missing = computed(() => !props.modelGroups.some((/** @type {any} */ g) =>
      g.models.some((/** @type {any} */ o) => o.id === props.conv.model)));
    const first = ref(/** @type {HTMLSelectElement | null} */ (null));
    onMounted(() => { if (first.value) first.value.focus(); });
    return { REASONING, form, missing, first };
  },
};
</script>

<template>
  <teleport to="body">
    <div class="lightbox" @click.self="$emit('close')" role="dialog" aria-label="Réessayer avec">
      <form class="share-box" @submit.prevent="$emit('retry', { ...form })">
        <div class="share-head"><b>Réessayer avec</b>
          <button type="button" class="icon" title="Fermer" aria-label="Fermer" @click="$emit('close')">✕</button></div>
        <p class="dim">La dernière réponse est remplacée ; la conversation garde ensuite ces choix.</p>
        <div class="share-form">
          <label class="field"><span>Modèle</span>
            <select ref="first" v-model="form.model" required>
              <option v-if="missing && conv.model" :value="conv.model">{{ conv.model }}{{ modelGroups.length ? " (absent du catalogue)" : "" }}</option>
              <optgroup v-for="g in modelGroups" :key="g.label" :label="g.label">
                <option v-for="o in g.models" :key="o.id" :value="o.id">{{ o.text }}</option>
              </optgroup></select></label>
          <label class="field"><span>Réflexion</span>
            <select v-model="form.reasoning">
              <option v-for="[id, name] in REASONING" :key="id" :value="id">{{ name }}</option>
            </select></label>
        </div>
        <div class="share-actions">
          <button type="button" class="btn ghost" @click="$emit('close')">Annuler</button>
          <button type="submit" class="btn">Réessayer</button>
        </div>
      </form>
    </div>
  </teleport>
</template>
