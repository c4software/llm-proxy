<script>
// @ts-check
/*
  Les FICHIERS de /work, à la place du terminal (LinuxPanel.vue) : une
  arborescence, la taille et la date de chacun ; un clic l'ouvre (`open` :
  l'aperçu des fichiers produits, un binaire se télécharge), ↓ le
  télécharge. Relus à l'ouverture, à la fin d'un script du modèle et par ↻.
*/
import * as Vue from "vue";
import * as linux from "./tools/sandbox/linuxvm.js";
import { fileTree } from "./artifacts.js";
import { download } from "../lib/files.js";
import { size, when } from "../lib/format.js";

const { ref, computed, watch, onMounted } = Vue;

const LinuxFiles = {
  props: {
    conv: { type: Object, required: true },
  },
  emits: ["open"],
  setup(props, { emit }) {
    /** @type {import("vue").Ref<{path: string, size: number, at: number}[] | null>} */
    const files = ref(null);               // null : pas encore lus
    const more = ref(false), error = ref(""), reading = ref("");
    const collapsed = ref(new Set());      // les dossiers repliés
    const rows = computed(() => {
      const known = new Map((files.value || []).map((f) => [f.path, f]));
      const hidden = (key) => [...collapsed.value].some((dir) => key.startsWith(dir + "/"));
      return fileTree(files.value || []).filter((r) => !hidden(r.key)).map((r) => ({ ...r, file: known.get(r.key) }));
    });
    let last = 0;
    async function refresh() {
      const mine = ++last;
      error.value = "";
      try {
        const got = await linux.list(props.conv);
        if (mine !== last) return;
        files.value = got.files;
        more.value = got.more;
      } catch (e) {
        if (mine === last) error.value = e.message;
      }
    }
    function toggle(dir) {
      const next = new Set(collapsed.value);
      if (!next.delete(dir)) next.add(dir);
      collapsed.value = next;
    }
    // Un fichier lu, puis rendu à `then` ; un seul à la fois.
    async function take(file, then) {
      if (reading.value) return;
      reading.value = file.path;
      error.value = "";
      try {
        then({ name: file.path.split("/").pop(), size: file.size, type: "application/octet-stream",
               content: await linux.bytesOf(props.conv, file.path) });
      } catch (e) {
        error.value = e.message;
      } finally {
        reading.value = "";
      }
    }
    const open = (file) => take(file, (f) => emit("open", f));
    const save = (file) => take(file, (f) => download(f, f.type));
    onMounted(refresh);
    watch(() => linux.vm.busy, (busy) => { if (!busy) refresh(); });
    return { files, more, error, reading, collapsed, rows, refresh, toggle, open, save, size, when };
  },
};

export default LinuxFiles;
</script>

<template>
  <p class="linux-note" role="status">
    <template v-if="error">{{ error }}</template>
    <template v-else-if="!files">Lecture de /work…</template>
    <template v-else-if="!files.length">/work est vide (les fichiers cachés ne sont pas montrés).</template>
    <template v-else>{{ more ? `Les ${files.length} premiers fichiers de /work` : files.length > 1 ? `${files.length} fichiers dans /work` : "1 fichier dans /work" }}</template>
    <button type="button" class="btn ghost art-btn" @click="refresh" title="Relire /work" aria-label="Relire /work">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5"/></svg></button>
  </p>
  <ul class="linux-files" aria-label="Fichiers de /work">
    <li v-for="r in rows" :key="r.key">
      <button type="button" class="art-node dir" v-if="r.dir" :style="{ paddingLeft: (8 + r.depth * 14) + 'px' }"
              :aria-expanded="String(!collapsed.has(r.key))" :title="r.key"
              @click="toggle(r.key)">{{ collapsed.has(r.key) ? "▸ " : "▾ " }}{{ r.name }}</button>
      <template v-else>
        <button type="button" class="art-node" :style="{ paddingLeft: (8 + r.depth * 14) + 'px' }" :disabled="!!reading"
                :title="r.key" @click="open(r.file)">{{ r.name }}</button>
        <span class="dim">{{ reading === r.key ? "lecture…" : `${size(r.file.size)} · ${when(r.file.at * 1000)}` }}</span>
        <button type="button" class="btn ghost art-btn" :disabled="!!reading" @click="save(r.file)"
                :title="'Télécharger ' + r.name" :aria-label="'Télécharger ' + r.name">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg></button>
      </template>
    </li>
  </ul>
</template>
