<script>
// @ts-check
/*
  Configuration → Rappels : ceux du compte connecté (/ui/reminders,
  reminder_routes.py). Le modèle les crée (l'outil `reminder`) ; ici, on
  les voit (échéance, cron et fuseau, outils, dernier passage, erreur), on
  suspend ou reprend un récurrent, on en supprime un. La réponse de chaque
  passage est dans la conversation où il a été créé, ou dans la sienne
  (lien Ouvrir).
*/
import * as Vue from "vue";
import { call } from "../../lib/http.js";
import { stamp as when } from "../../lib/format.js";

const { ref, onMounted } = Vue;

const RemindersPart = {
  setup() {
    const list = ref([]);
    const max = ref(0);
    const perDay = ref(0);
    const error = ref("");
    const armed = ref(null);            // suppression : deuxième clic attendu

    async function load() {
      try {
        const d = await call("GET", "/ui/reminders");
        list.value = d.reminders || [];
        max.value = d.max || 0;
        perDay.value = d.max_per_day || 0;
        error.value = "";
      } catch (e) { error.value = e.message; }
    }
    /** @param {any} r */
    const state = (r) => (r.next ? "prévu"
      : r.cron && r.expires * 1000 > Date.now() ? "suspendu" : "terminé");
    /** @param {any} r @param {boolean} paused */
    async function pause(r, paused) {
      try {
        await call("PUT", "/ui/reminders/" + encodeURIComponent(r.id), { paused });
        await load();
      } catch (e) { error.value = e.message; }
    }
    /** @param {any} r */
    async function remove(r) {
      if (armed.value !== r.id) {
        armed.value = r.id;
        setTimeout(() => { if (armed.value === r.id) armed.value = null; }, 3000);
        return;
      }
      armed.value = null;
      try {
        await call("DELETE", "/ui/reminders/" + encodeURIComponent(r.id));
        await load();
      } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    return { list, max, perDay, error, armed, load, state, pause, remove, when };
  },
};
export default RemindersPart;
</script>
<template>
    <div class="config-keys owned">
      <p class="err" v-if="error" role="status">{{ error }}</p>
      <section class="panel">
        <div class="panel-head"><h2>Rappels</h2>
          <button type="button" class="btn ghost" @click="load">Actualiser</button></div>
        <p class="note">Des tâches que le modèle a programmées à votre demande (outil <code>reminder</code>) :
          le proxy les mène lui-même à leur heure, sans navigateur, avec le modèle choisi à leur création.
          Chaque passage a lieu dans la conversation où le rappel a été demandé, avec son historique,
          ou, si vous l'avez demandé, dans une conversation à lui, avec sa seule consigne.
          {{ max }} rappels au plus, {{ perDay }} passages par 24 h.</p>
        <p class="note" v-if="!list.length">Aucun rappel. Demandez-en un au modèle : « chaque matin à 8 h,
          résume… », « demain à 9 h, vérifie… ».</p>
        <div class="scroll" v-else><table>
          <thead><tr><th>Nom</th><th>Quand</th><th>Prochain</th><th>Modèle, outils</th>
            <th>Dernier passage</th><th></th></tr></thead>
          <tbody>
            <tr v-for="r in list" :key="r.id">
              <td>{{ r.name }}<div class="dim" :title="r.prompt">{{ r.prompt.length > 80 ? r.prompt.slice(0, 80) + "…" : r.prompt }}</div></td>
              <td><code v-if="r.cron">{{ r.cron }}</code><span v-else>une fois</span>
                <div class="dim">{{ r.tz }}<template v-if="r.cron && r.expires"> · jusqu'au {{ when(r.expires) }}</template></div></td>
              <td>{{ r.next ? when(r.next) : "—" }}<div class="dim">{{ state(r) }}</div></td>
              <td>{{ r.model }}<div class="dim">{{ r.tools === null ? (r.conversation ? "aucun outil" : "outils de la conversation")
                : r.tools.length ? r.tools.join(", ") : "aucun outil" }}</div>
                <div class="dim">{{ r.origin && !r.conversation ? "dans la conversation d'origine" : "dans sa conversation" }}</div></td>
              <td>{{ when(r.last_run) }}<span class="dim" v-if="r.runs"> · {{ r.runs }}</span>
                <div class="err" v-if="r.last_error">{{ r.last_error }}</div></td>
              <td><div class="row-actions">
                <a class="btn ghost" v-if="r.conversation || r.origin"
                   :href="'#chat/' + (r.conversation || r.origin)">Ouvrir</a>
                <button type="button" class="btn ghost" v-if="r.cron && r.next" @click="pause(r, true)">Suspendre</button>
                <button type="button" class="btn ghost" v-if="state(r) === 'suspendu'" @click="pause(r, false)">Reprendre</button>
                <button type="button" class="btn ghost" :class="{ armed: armed === r.id }" @click="remove(r)">
                  {{ armed === r.id ? "Confirmer" : "Supprimer" }}</button>
              </div></td>
            </tr>
          </tbody>
        </table></div>
      </section>
    </div>
</template>
