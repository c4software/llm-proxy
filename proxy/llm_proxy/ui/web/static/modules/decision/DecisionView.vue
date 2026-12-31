<template>
  <div class="tab decision">
    <div class="tab-cols">
    <section class="panel tab-ask">
      <div class="panel-head"><h2>Demander</h2></div>
      <form class="tab-form" @submit.prevent="decide">
        <label class="field" v-if="models.length > 1">
          <span>Modèle</span>
          <select v-model="model"><option v-for="m in models" :key="m">{{ m }}</option></select>
        </label>
        <label class="field">
          <span>État</span>
          <textarea v-model="state" rows="8" placeholder="Ce sur quoi décider : un message, un journal, un objet JSON…"></textarea>
        </label>
        <div class="tab-actions">
          <button type="button" class="btn ghost" @click="picker.click()">Joindre une image</button>
          <input type="file" ref="picker" accept="image/png,image/jpeg,image/webp" multiple hidden @change="attach">
          <span class="decision-image" v-for="(img, i) in images" :key="i">
            <img :src="img.data" :alt="img.name">
            <button type="button" class="btn ghost" @click="images.splice(i, 1)" :aria-label="'Retirer ' + img.name">Retirer</button>
          </span>
        </div>
        <fieldset class="decision-question" v-for="(q, i) in questions" :key="i">
          <legend>Question {{ i + 1 }}</legend>
          <div class="tab-actions">
            <div class="seg" role="group" aria-label="Réponse attendue">
              <button type="button" v-for="t in TYPES" :key="t.id" :aria-pressed="String(q.type === t.id)"
                      @click="q.type = t.id">{{ t.label }}</button>
            </div>
            <button type="button" class="btn ghost" v-if="questions.length > 1" @click="questions.splice(i, 1)"
                    :aria-label="'Retirer la question ' + (i + 1)">Retirer</button>
          </div>
          <input v-model="q.text" aria-label="Question" placeholder="Ce message demande-t-il une réponse aujourd'hui ?">
          <label class="field" v-if="q.type !== 'noul'">
            <span>{{ q.type === "choice" ? "Options, une par ligne" : "Niveaux, du plus bas au plus haut" }}</span>
            <textarea v-model="q.options" rows="3"
                      :placeholder="q.type === 'choice' ? 'facturation : paiements, factures\ntechnique : panne, bug' : 'peut attendre\ncette semaine\naujourd\'hui'"></textarea>
          </label>
        </fieldset>
        <div class="tab-actions">
          <button type="button" class="btn ghost" @click="questions.push(newQuestion())">Ajouter une question</button>
          <button type="submit" class="btn" v-if="!running">Décider</button>
          <button type="button" class="btn ghost" v-else @click="running.abort()">Annuler</button>
        </div>
        <p class="err decision-err" v-if="error" ref="problem" role="alert">{{ error }}</p>
      </form>
    </section>

    <section class="panel" aria-live="polite">
      <div class="panel-head"><h2>Réponses</h2>
        <span class="meta" v-if="done && !running">{{ done.seconds }} s · {{ done.tokens }} tokens</span></div>
      <p class="tab-empty" v-if="running"><span class="spinner" aria-hidden="true"></span>
        Décision en cours… Un modèle déchargé peut mettre une minute à revenir.</p>
      <p class="tab-empty" v-else-if="!done">Le modèle ne rédige pas : il donne une probabilité à chaque réponse possible.</p>
      <ul class="tab-list" v-else>
        <li v-for="(r, i) in done.results" :key="i">
          <p class="decision-text">{{ r.text }}</p>
          <p class="decision-answer">{{ r.answer || "Sans réponse" }}
            <span class="status" v-if="r.max">moyenne {{ number(r.mean) }} sur {{ r.max }}</span></p>
          <div class="decision-bar" v-for="b in r.bars" :key="b.label">
            <span>{{ b.label }}</span>
            <i aria-hidden="true"><b :style="{ width: b.p * 100 + '%' }"></b></i>
            <span class="decision-p">{{ percent(b.p) }}</span>
          </div>
        </li>
      </ul>
    </section>
    </div>
  </div>
</template>

<script>
// @ts-check
/*
  L'onglet DÉCISION (/ui/decision, ui/decision_routes.py) : un état (texte,
  JSON, images) et des questions typées, posés à un modèle de décision, qui
  rend la probabilité de chaque réponse. Rien n'est gardé : le formulaire vit
  tant que la page est ouverte.
*/
import * as Vue from "vue";
import { call } from "../../lib/http.js";
import { readAttachment } from "../../chat/attachments.js";
import { TYPES, newQuestion, toRequest, toResults } from "./form.js";

const { ref, shallowRef, watch, nextTick, onUnmounted } = Vue;

const number = (/** @type {number} */ n) => n.toLocaleString("fr-FR", { maximumFractionDigits: 2 });
const percent = (/** @type {number} */ p) => p.toLocaleString("fr-FR", { style: "percent", maximumFractionDigits: 1 });

export default {
  props: {
    active: { type: Boolean, default: false },   // la vue affichée
    models: { type: Array, required: true },     // les modèles de décision du compte
  },
  emits: ["unauthorized"],
  setup(props, { emit }) {
    const model = ref(String(props.models[0]));
    watch(() => props.models, (served) => { if (!served.includes(model.value)) model.value = String(served[0]); });
    const state = ref("");
    /** @type {import("vue").Ref<{name: string, data: string}[]>} */
    const images = ref([]);
    const questions = ref([newQuestion()]);
    const error = ref("");
    /** @type {import("vue").ShallowRef<AbortController | null>} */
    const running = shallowRef(null);
    /** @type {import("vue").ShallowRef<{results: any[], seconds: string, tokens: number} | null>} */
    const done = shallowRef(null);
    /** @type {import("vue").Ref<HTMLInputElement | null>} */
    const picker = ref(null);
    /** @type {import("vue").Ref<HTMLElement | null>} */
    const problem = ref(null);
    /** Le formulaire dépasse l'écran : l'erreur vient se montrer, même répétée. */
    function fail(/** @type {string} */ message) {
      error.value = message;
      nextTick(() => problem.value?.scrollIntoView({ block: "nearest" }));
    }

    async function attach(/** @type {any} */ e) {
      const files = [...e.target.files];
      e.target.value = "";                  // le même fichier peut revenir
      error.value = "";
      for (const file of files) {
        try {
          if (!/^image\/(png|jpeg|webp)$/.test(file.type)) throw new Error("image PNG, JPEG ou WebP attendue");
          images.value.push(await readAttachment(file, null));
        } catch (err) { fail(`${file.name} : ${/** @type {Error} */ (err).message}`); }
      }
    }

    async function decide() {
      if (running.value) return;
      error.value = "";
      // Les questions posées : le formulaire peut changer pendant l'attente.
      const asked = questions.value.map((q) => ({ ...q }));
      const abort = new AbortController();
      try {
        const body = toRequest(model.value, state.value, asked, images.value.map((i) => i.data));
        running.value = abort;
        const started = performance.now();
        const got = await call("POST", "/ui/decision", body, { signal: abort.signal });
        if (abort.signal.aborted) return;
        done.value = { results: toResults(asked, got?.answers), tokens: got?.usage?.input_tokens ?? 0,
                       seconds: number((performance.now() - started) / 1000) };
      } catch (err) {
        const e = /** @type {Error & {status?: number}} */ (err);
        if (e.status === 401) emit("unauthorized");
        else if (!abort.signal.aborted) fail(e.message);
      } finally {
        running.value = null;
      }
    }

    onUnmounted(() => running.value?.abort());

    return { TYPES, newQuestion, model, state, images, questions, error, problem, running, done, picker, attach, decide, number, percent };
  },
};
</script>
