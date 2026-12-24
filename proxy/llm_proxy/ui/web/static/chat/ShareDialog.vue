<script>
// @ts-check
/*
  Partager la conversation par un lien lisible sans compte (ui/share_routes.py,
  [ui].share) : le faire, le refaire à jour (même lien), l'arrêter — et les
  autres conversations partagées du compte, pour les arrêter d'ici aussi.
  Le proxy partage la version ENREGISTRÉE : `save` l'enregistre d'abord et
  rend sa révision, qu'il compare — un onglet en retard ne partage pas des
  messages qu'il n'affiche pas.
*/
import { computed, onMounted, reactive, ref } from "vue";
import { call } from "../lib/http.js";
import { useCopy } from "../lib/files.js";
import { fullDay } from "../lib/format.js";

export default {
  props: {
    conv: { type: Object, required: true },
    options: { type: Object, required: true },    // {days (0 : sans limite), default}
    save: { type: Function, required: true },
  },
  emits: ["close"],
  setup(props) {
    const shares = ref(/** @type {any[]} */ ([]));
    const form = reactive({ days: props.options.default, details: false });
    const busy = ref(true);
    const error = ref("");
    const { copied, copy } = useCopy();
    const own = computed(() => shares.value.find((s) => s.conversation === props.conv.id));
    const others = computed(() => shares.value.filter((s) => s.conversation !== props.conv.id));
    const link = (/** @type {any} */ s) => new URL(s.url, location.href).href;
    const route = (/** @type {string} */ id) => `/ui/conversations/${encodeURIComponent(id)}/share`;

    /** Une opération, puis la liste relue. @param {() => Promise<any>} [fn] */
    async function run(fn) {
      busy.value = true;
      error.value = "";
      try {
        if (fn) await fn();
        shares.value = (await call("GET", "/ui/shares")).shares;
      } catch (e) {
        error.value = e.type === "conflict"
          ? "La conversation a changé dans un autre onglet ou appareil : rechargez la page avant de la partager." : e.message;
      } finally { busy.value = false; }
    }
    const share = () => run(async () => {
      const rev = await props.save(props.conv);
      await call("POST", route(props.conv.id), { days: form.days, details: form.details },
                 { headers: { "if-match": String(rev) } });
    });
    const revoke = (/** @type {string} */ id) => run(() => call("DELETE", route(id)));
    onMounted(async () => {
      await run();
      if (own.value) Object.assign(form, { days: own.value.days, details: own.value.details });
    });
    return { form, busy, error, copied, copy, own, others, link, share, revoke, day: fullDay };
  },
};
</script>

<template>
  <teleport to="body">
    <div class="lightbox" @click.self="$emit('close')" role="dialog" aria-label="Partager la conversation">
      <div class="share-box">
        <div class="share-head"><b>Partager la conversation</b>
          <button type="button" class="icon" title="Fermer" aria-label="Fermer" @click="$emit('close')">✕</button></div>
        <p>Toute personne qui a le lien et accède à ce proxy lit la conversation, sans compte. C'est une copie :
          la suite de l'échange n'y paraît pas.</p>
        <p class="dim">Y figurent vos messages, les réponses, leurs images, leur audio et leurs sources. Le prompt
          système, les artifacts et les autres fichiers n'y sont pas.</p>
        <template v-if="own">
          <div class="share-link">
            <input type="text" readonly :value="link(own)" aria-label="Lien de partage"
                   @focus="/** @type {HTMLInputElement} */ ($event.target).select()">
            <button type="button" class="btn" @click="copy({ name: 'lien', content: link(own) })">{{ copied ? "Copié" : "Copier" }}</button>
          </div>
          <p class="dim">Partagée le {{ day(own.created) }}, {{ own.expires ? "jusqu'au " + day(own.expires) : "sans limite de durée" }}.
            <template v-if="own.changed">La conversation a changé depuis.</template></p>
        </template>
        <div class="share-form">
          <label class="field"><span>Durée du lien</span>
            <select v-model="form.days" :disabled="busy">
              <option v-for="d in options.days" :key="d" :value="d">{{ d === 0 ? "Sans limite" : d === 1 ? "1 jour" : d + " jours" }}</option>
            </select></label>
          <label class="check"><input type="checkbox" v-model="form.details" :disabled="busy">
            <span>Montrer aussi le raisonnement et les appels d'outils
              <span class="dim">(leurs résultats peuvent citer vos fichiers ou votre mémoire)</span></span></label>
        </div>
        <p class="msg-error" v-if="error" role="alert">{{ error }}</p>
        <div class="share-actions">
          <button type="button" class="btn ghost" v-if="own" :disabled="busy" @click="revoke(own.conversation)">Arrêter le partage</button>
          <button type="button" class="btn" :disabled="busy" @click="share">{{ own ? "Mettre à jour" : "Créer le lien" }}</button>
        </div>
        <details v-if="others.length">
          <summary>Autres conversations partagées ({{ others.length }})</summary>
          <ul>
            <li v-for="s in others" :key="s.conversation">
              <a :href="link(s)" target="_blank" rel="noopener">{{ s.title || "Sans titre" }}</a>
              <span class="dim">{{ s.expires ? "jusqu'au " + day(s.expires) : "sans limite" }}</span>
              <button type="button" class="link" :disabled="busy" @click="revoke(s.conversation)">Arrêter</button>
            </li>
          </ul>
        </details>
      </div>
    </div>
  </teleport>
</template>
