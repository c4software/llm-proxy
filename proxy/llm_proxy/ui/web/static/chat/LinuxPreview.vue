<script>
// @ts-check
/*
  L'APERÇU, à côté du terminal (LinuxPanel.vue) : la page d'une appli web
  qui tourne dans la VM, sur l'un des ports où un serveur y écoute. Le
  document et le pont du cadre isolé : preview.js.
*/
import * as Vue from "vue";
import * as linux from "./tools/sandbox/linuxvm.js";
import { createPreview } from "./preview.js";

const { ref, onMounted, onUnmounted } = Vue;

const LinuxPreview = {
  setup() {
    const ports = ref([]), port = ref(0);
    const page = ref(null);                // {doc, path, status}, affichée
    const path = ref("/"), error = ref(""), loading = ref(false);
    const frame = ref(null);
    const shown = ref(0);                  // un cadre neuf à chaque page
    const preview = createPreview(linux.http, open);
    let last = 0;
    async function open(to, request = {}) {
      const mine = ++last;
      loading.value = true;
      error.value = "";
      try {
        const got = await preview.load(request.port || port.value, to.startsWith("/") ? to : "/" + to, request);
        if (mine !== last) return;
        page.value = got;
        path.value = got.path;
        port.value = got.port;               // un lien ou une redirection vers un autre serveur
        if (!ports.value.includes(got.port)) ports.value = [...ports.value, got.port];
        shown.value++;
      } catch (e) {
        if (mine === last) error.value = e.message;
      } finally {
        if (mine === last) loading.value = false;
      }
    }
    // Un autre serveur : une autre appli, ou plus aucune (0).
    function pick(p) {
      port.value = p;
      page.value = null;
      last++;
      loading.value = false;
      if (p) open("/");
    }
    // Les serveurs de la machine ; la page affichée est rechargée. Aucun :
    // l'aperçu en guette un (un serveur met quelques secondes à démarrer).
    let timer = 0, scan = 0;               // seule la dernière recherche compte
    async function refresh() {
      const mine = ++scan;
      clearTimeout(timer);
      error.value = "";
      const found = await linux.ports().catch((e) => e);
      if (mine !== scan) return;
      if (found instanceof Error) { error.value = found.message; return; }
      ports.value = found;
      if (!ports.value.includes(port.value)) pick(ports.value[0] || 0);
      else open(path.value);
      if (!port.value) timer = setTimeout(refresh, 2000);
    }
    const onMessage = (e) => { preview.answer(e, frame.value && frame.value.contentWindow, port.value); };
    onMounted(() => { window.addEventListener("message", onMessage); refresh(); });
    onUnmounted(() => { scan++; last++; clearTimeout(timer); window.removeEventListener("message", onMessage); });
    return { ports, port, page, path, error, loading, frame, shown, open, pick, refresh };
  },
};

export default LinuxPreview;
</script>

<template>
  <form class="linux-address" @submit.prevent="port ? open(path) : refresh()">
    <select :value="port" @change="pick(+$event.target.value)" v-if="ports.length" aria-label="Port du serveur" title="Les serveurs de la VM">
      <option v-for="p in ports" :key="p" :value="p">:{{ p }}</option></select>
    <input type="text" v-model="path" :disabled="!port" aria-label="Adresse dans l'appli" spellcheck="false" autocapitalize="off">
    <span class="tag" v-if="page && page.status >= 400">{{ page.status }}</span>
    <button type="button" class="btn ghost art-btn" @click="refresh" :disabled="loading" title="Recharger" aria-label="Recharger">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5"/></svg></button>
  </form>
  <p class="linux-note" v-if="error" role="alert">{{ error }}</p>
  <p class="linux-note" v-else-if="!port" role="status">
    <span>Aucun serveur n'écoute dans la VM. Lancez-en un, par exemple <code>python3 -m http.server 8000</code> : il s'affichera ici.</span>
  </p>
  <iframe v-if="page" class="artifact-frame" ref="frame" :key="shown" :srcdoc="page.doc" sandbox="allow-scripts allow-forms"
          referrerpolicy="no-referrer" title="Aperçu de l'appli"></iframe>
</template>
