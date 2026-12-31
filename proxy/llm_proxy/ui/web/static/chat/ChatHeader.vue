<script>
// @ts-check
// En-tête du chat : titre, sélecteur de modèle (les profils en tête), rechargement du catalogue et
// boutons d'ouverture des panneaux (Incognito, Artifacts, Images, Terminal,
// ceux des modules, Partager, Réglages).
export default {
  props: {
    current: { type: Object, required: true },
    models: { type: Array, required: true },
    modelGroups: { type: Array, required: true },
    profiles: { type: Array, default: () => [] },
    modelsLoading: { type: Boolean, default: false },
    modelsTitle: { type: String, default: "" },
    streaming: { type: Boolean, default: false },
    artifactsOpen: { type: Boolean, default: false },
    assetsCount: { type: Number, default: 0 },
    assetsOpen: { type: Boolean, default: false },
    linuxOffered: { type: Boolean, default: false },
    linuxOpen: { type: Boolean, default: false },
    panels: { type: Array, default: () => [] },         // ceux des modules (modules/index.js)
    panelOpen: { type: String, default: "" },           // l'id de celui qui est ouvert
    settingsOpen: { type: Boolean, default: false },
    shareable: { type: Boolean, default: false },
    shareWait: { type: Boolean, default: false },       // une réponse s'écrit, ici ou chez le proxy
  },
  emits: [
    "update:model", "use-profile", "reload-models", "toggle-incognito", "toggle-artifacts",
    "toggle-assets", "toggle-linux", "toggle-panel", "toggle-settings",
    "share",
  ],
  setup(props, { emit }) {
    // Un profil choisi (« profile:<id> ») : la liste montre toujours le modèle.
    function pick(/** @type {Event} */ e) {
      const list = /** @type {HTMLSelectElement} */ (e.target), id = list.value;
      if (!id.startsWith("profile:")) { emit("update:model", id); return; }
      list.value = props.current.model;
      emit("use-profile", id.slice("profile:".length));
    }
    return { pick };
  },
};
</script>

<template>
  <header class="chat-head">
    <h2 :title="current.title">{{ current.title }}</h2>
    <label class="model-pick" title="Modèle, ou profil">
      <select :value="current.model" :disabled="shareWait" :title="current.model"
              @change="pick">
        <option v-if="!models.length && current.model" :value="current.model">{{ modelsLoading ? "Chargement des modèles…" : current.model }}</option>
        <option v-if="!models.length && !current.model" value="" disabled>{{ modelsLoading ? "Chargement des modèles…" : "Aucun modèle" }}</option>
        <option v-if="current.model && models.length && !models.some((m) => m.id === current.model)"
                :value="current.model">{{ current.model }} ({{ modelsLoading ? "chargement…" : "absent du catalogue" }})</option>
        <optgroup v-if="profiles.length" label="Profils">
          <option v-for="p in profiles" :key="p.id" :value="'profile:' + p.id">{{ p.name }}</option>
        </optgroup>
        <optgroup v-for="g in modelGroups" :key="g.label" :label="g.label">
          <option v-for="m in g.models" :key="m.id" :value="m.id">{{ m.text }}</option>
        </optgroup>
      </select>
    </label>
    <button type="button" class="btn ghost reload-models" :class="{ busy: modelsLoading }"
            :disabled="modelsLoading" :title="modelsTitle" :aria-label="modelsTitle" @click="$emit('reload-models')">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5"/></svg></button>
    <button type="button" class="btn ghost ico-btn incognito-btn" :disabled="streaming"
            :aria-pressed="String(!!current.incognito)" @click="$emit('toggle-incognito')"
            :title="current.incognito ? 'Quitter le mode incognito' : 'Conversation incognito : rien n’est gardé'">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 11h20M5 11l2.5-6h9l2.5 6M10 16.5c1.3-.8 2.7-.8 4 0"/><circle cx="7" cy="16.5" r="3"/><circle cx="17" cy="16.5" r="3"/></svg>
      <span class="lbl">Incognito</span></button>
    <button type="button" class="btn ghost ico-btn" v-if="(current.artifacts || []).length"
            :aria-pressed="String(artifactsOpen)" @click="$emit('toggle-artifacts')"
            title="Les artifacts de la conversation (pages, documents, schémas)">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h16v16H4zM4 9h16M9 9v11"/></svg>
      <span class="lbl">Artifacts ({{ current.artifacts.length }})</span></button>
    <button type="button" class="btn ghost ico-btn" v-if="assetsCount"
            :aria-pressed="String(assetsOpen)" @click="$emit('toggle-assets')"
            title="Les images générées dans la conversation">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M21 16l-5-5-9 9"/></svg>
      <span class="lbl">Images ({{ assetsCount }})</span></button>
    <button type="button" class="btn ghost ico-btn" v-if="linuxOffered"
            :aria-pressed="String(linuxOpen)" @click="$emit('toggle-linux')"
            title="Terminal : la VM Linux de la conversation, celle où le modèle exécute ses scripts">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18v14H3zM7 10l3 2-3 2M12 15h5"/></svg>
      <span class="lbl">Terminal</span></button>
    <button type="button" class="btn ghost ico-btn" v-for="p in panels" :key="p.id"
            :aria-pressed="String(panelOpen === p.id)" @click="$emit('toggle-panel', p.id)" :title="p.panel.title">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path :d="p.panel.icon"/></svg>
      <span class="lbl">{{ p.label }}</span></button>
    <button type="button" class="btn ghost ico-btn share-btn" v-if="shareable"
            :disabled="shareWait" @click="$emit('share')"
            title="Partager la conversation par un lien, lisible sans compte">Partager</button>
    <button type="button" class="btn ghost ico-btn" :aria-pressed="String(settingsOpen)"
            @click="$emit('toggle-settings')" title="Réglages">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h10M18 7h2M4 17h4M12 17h8M16 5v4M10 15v4"/></svg>
      <span class="lbl">Réglages</span></button>
  </header>
</template>
