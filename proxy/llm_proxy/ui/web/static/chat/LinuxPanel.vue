<script>
// @ts-check
/*
  Le panneau TERMINAL, à droite du fil (comme celui des artifacts) : la VM
  Linux de la conversation (tools/sandbox/linuxvm.js), celle où run_shell
  exécute les scripts du modèle — bash dans /work, sans réseau, tout dans
  le navigateur. Le terminal est posé dans le corps du panneau : fermer le
  panneau n'arrête pas la machine. « Réseau »
  l'ouvre à internet pour CETTE conversation (`conv.linuxNetwork`), après
  un avertissement, comme pour un artifact : la VM redémarre ;
  le bouton n'existe que si le compte a le relais du proxy ([ui].linux_relay).
  « Aperçu » montre à la place du terminal une appli web qui tourne dans
  la VM (LinuxPreview.vue).
  Une seule VM pour la page : quand une AUTRE conversation s'en sert (sa
  réponse continue en arrière-plan, et son modèle appelle run_shell), le
  panneau ne montre pas sa machine — il le dit, et propose de la reprendre.
  Largeur, Large, Réseau et son avertissement : SidePanel.vue, commun avec
  les artifacts (pas de plein écran).
*/
import * as Vue from "vue";
import * as linux from "./tools/sandbox/linuxvm.js";
import SidePanel from "./SidePanel.vue";
import LinuxPreview from "./LinuxPreview.vue";
import { download } from "../lib/files.js";

const { ref, computed, watch, onMounted, onUnmounted } = Vue;

const LinuxPanel = {
  components: { SidePanel, LinuxPreview },
  props: {
    conv: { type: Object, required: true },
  },
  emits: ["close"],
  setup(props) {
    const body = ref(null);
    const vm = linux.vm;
    const note = ref("");
    const preview = ref(false);            // l'aperçu à la place du terminal
    const wiping = ref(false);             // « Repartir de zéro » demande confirmation
    async function network(on) {
      note.value = "";
      try {
        await linux.setNetwork(props.conv, on);
      } catch (e) {
        note.value = e.message;
      }
    }
    const label = computed(() => ({
      off: "arrêtée", loading: "téléchargement de la VM…", starting: "démarrage…",
      ready: vm.typing ? "le modèle tape dans le terminal…" : vm.busy ? "le modèle exécute un script…" : "", failed: "en échec" }[vm.status] || ""));

    async function boot() {
      note.value = "";
      try {
        await linux.use(props.conv);
        linux.focus();
      } catch (e) {
        note.value = e.message;
      }
    }
    // La machine montrée : celle de cette conversation, pas une autre.
    const elsewhere = computed(() => !!vm.owner && vm.owner !== props.conv.id);
    watch(elsewhere, (away) => { if (away) linux.detach(); else if (body.value) linux.attach(body.value); });
    onMounted(() => { if (!elsewhere.value) linux.attach(body.value); boot(); });
    onUnmounted(() => { linux.detach(); });
    // Une autre conversation : la machine se tourne vers elle (/work, terminal neuf).
    watch(() => props.conv.id, (id, old) => { if (id !== old) boot(); });

    async function restart(wipe) {
      note.value = "";
      wiping.value = false;
      try {
        await linux.restart(props.conv, { wipe });
        linux.focus();
      } catch (e) {
        note.value = e.message;
      }
    }
    async function stop() {
      await linux.stop();
      note.value = "VM arrêtée ; elle reste gardée dans ce navigateur.";
    }
    async function saveWork() {
      try {
        const bytes = await linux.archive();
        download({ name: "work.tar.gz", content: bytes }, "application/gzip");
      } catch (e) {
        note.value = e.message;
      }
    }
    const running = computed(() => vm.status === "ready" && vm.owner === props.conv.id);
    return { body, vm, note, preview, wiping, label, running, elsewhere, boot, restart, stop, saveWork, network };
  },
};

export default LinuxPanel;
</script>

<template>
  <side-panel class="linux-side" storage="llm-proxy-terminal-width" :fullscreen="false" :network="vm.relay ? !!conv.linuxNetwork : null"
              :subject="conv.id" :network-titles="['Réseau ouvert à cette VM : couper (la VM redémarre, la machine est gardée)', 'Réseau coupé : l’ouvrir à cette VM']"
              @network="network" @close="$emit('close')">
    <template #head>
      <h3 title="Une VM Linux (Alpine) dans le navigateur : la même que celle du modèle (run_shell)">Terminal Linux</h3>
      <span class="tag" v-if="label">{{ label }}</span>
    </template>
    <template #actions>
      <button type="button" class="btn ghost art-btn" :disabled="!running" :aria-pressed="String(preview)" @click="preview = !preview"
              :title="preview ? 'Revenir au terminal' : 'Aperçu : une appli web qui tourne dans la VM'" aria-label="Aperçu">
        <svg v-if="preview" class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7l5 5-5 5M12 17h7"/></svg>
        <svg v-else class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg></button>
      <button type="button" class="btn ghost art-btn" :disabled="!running" @click="saveWork"
              title="Télécharger /work (work.tar.gz)" aria-label="Télécharger /work">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg></button>
    </template>
    <template #actions-end>
      <button type="button" class="btn ghost art-btn" :disabled="vm.status === 'loading' || vm.status === 'starting'"
              @click="restart(false)" title="Redémarrer la VM (la machine est gardée)" aria-label="Redémarrer">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5"/></svg></button>
      <button type="button" class="btn ghost art-btn" v-if="running" @click="stop"
              title="Arrêter la VM (la machine est gardée) : libère sa mémoire" aria-label="Arrêter">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7h10v10H7z"/></svg></button>
    </template>
    <template #network-warning>
      <b>Ouvrir le réseau à cette VM ?</b> Le code qui y tourne — écrit par le modèle ou par
      vous, maintenant ou plus tôt — pourra télécharger, et envoyer tout ce que contient la
      machine, dossiers des autres conversations compris, à n'importe quel site qui l'accepte.
      Le trafic passe par le proxy : un vrai accès à Internet (https, apk, git), sauf vers les
      réseaux privés ; il part de l'adresse du serveur.
      La VM redémarre, la machine est gardée.
    </template>
    <p class="linux-note" v-if="elsewhere" role="status">
      {{ note || "Une autre conversation se sert de la VM (son modèle y travaille) : ce terminal n'est pas le sien." }}
      <button type="button" class="btn ghost" @click="boot">La reprendre pour celle-ci</button>
    </p>
    <p class="linux-note" v-else-if="note || vm.status === 'failed' || vm.note || (running && !preview)" role="status">
      {{ note || (vm.status === 'failed' ? vm.error : vm.note) }}
      <button type="button" class="btn ghost" v-if="vm.status === 'off' || vm.status === 'failed'" @click="boot">Démarrer</button>
      <template v-if="running && !preview">
        <button type="button" class="btn ghost" v-if="!wiping" @click="wiping = true"
                title="Vider le /work de cette conversation">Repartir de zéro</button>
        <template v-else>
          <button type="button" class="btn danger" @click="restart(true)">Vider /work et redémarrer</button>
          <button type="button" class="btn ghost" @click="wiping = false">Annuler</button>
        </template>
      </template>
    </p>
    <linux-preview v-if="preview && running" />
    <div class="linux-term" ref="body" v-show="!(preview && running)"></div>
  </side-panel>
</template>
