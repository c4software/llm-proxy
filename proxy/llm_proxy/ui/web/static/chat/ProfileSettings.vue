<script>
// @ts-check
// La section « Profils » des Réglages : enregistrer les réglages de la
// conversation sous un nom, appliquer ou supprimer un profil
// (useChatProfiles.js).
import { ref, computed } from "vue";

const ProfileSettings = {
  props: {
    profiles: { type: Array, required: true },
    named: { type: Function, required: true },        // (nom) → le profil qui le porte
    save: { type: Function, required: true },         // (nom) → vrai : enregistré
    disabled: { type: Boolean, default: false },
  },
  emits: ["use", "remove"],
  setup(props, { emit }) {
    const name = ref("");
    const busy = ref(false);
    const confirming = ref("");                       // le profil dont la suppression est à confirmer
    const old = computed(() => props.named(name.value));
    async function keep() {
      if (!name.value.trim() || busy.value) return;
      busy.value = true;
      try {
        if (await props.save(name.value)) name.value = "";
      } finally { busy.value = false; }
    }
    function remove(p) {
      if (confirming.value !== p.id) { confirming.value = p.id; return; }
      confirming.value = "";
      emit("remove", p);
    }
    return { name, busy, confirming, old, keep, remove };
  },
};

export default ProfileSettings;
</script>

<template>
  <div class="field wide profiles">
    <span>Profils</span>
    <div class="profile-list" v-if="profiles.length">
      <span class="chip" v-for="p in profiles" :key="p.id">
        <button type="button" class="link" :disabled="disabled" @click="$emit('use', p.id)"
                :title="'Appliquer à cette conversation · ' + (p.model || 'sans modèle')">{{ p.name }}</button>
        <button type="button" class="icon" :class="{ armed: confirming === p.id }" @click="remove(p)" @blur="confirming = ''"
                :title="'Supprimer le profil ' + p.name">{{ confirming === p.id ? "Supprimer ?" : "×" }}</button></span>
    </div>
    <div class="profile-new">
      <input type="text" v-model="name" maxlength="80" placeholder="Nom du profil" aria-label="Nom du profil"
             @keydown.enter.prevent="keep">
      <button type="button" class="btn ghost" :disabled="!name.trim() || busy" @click="keep"
              title="Le modèle, le prompt système, la réflexion, la température et les outils de cette conversation">{{
        old ? "Remplacer « " + old.name + " »" : "Enregistrer ces réglages" }}</button>
    </div>
  </div>
</template>
