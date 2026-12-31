<script>
// @ts-check
/*
  Les webhooks SORTANTS : une URL Apprise (le salon y est), et s'il est
  exposé à l'outil `webhook` du chat (décoché par défaut) ; sinon il ne sert
  qu'aux réponses des entrants. L'URL entière (rendue à son compte
  seulement) se copie et préremplit le formulaire ; le tableau n'en montre
  que le schéma et l'hôte.
*/
import { reactive, ref } from "vue";
import { call } from "../../lib/http.js";
import { stamp as when } from "../../lib/format.js";
import { useCopy } from "../../lib/files.js";

export default {
  props: { hooks: { type: Object, required: true } },      // useWebhooks()
  setup(props) {
    const { copied, copy } = useCopy();
    const outForm = reactive({ id: null, name: "", url: "", was: "", tool: false });
    const outEditing = ref(false);
    const testing = ref(null);
    const tested = ref({});             // id → « envoyé » ou l'erreur

    // L'URL d'un sortant dans le tableau : son schéma et son hôte, sans ce
    // qui vaut droit d'écrire (chemin, identifiants, jeton d'un bot
    // Telegram avant « : »). Copier et Modifier donnent l'URL entière.
    function shortUrl(url) {
      const m = /^([a-z][a-z0-9+.-]*:\/\/)(?:[^/?#@]*@)?([^/?#:]*)/i.exec(url || "");
      if (!m) return "…";
      const host = m[2].length > 24 ? m[2].slice(0, 24) + "…" : m[2];
      return m[1] + host + "/…";
    }
    function openOut(o = null) {
      Object.assign(outForm, { id: o ? o.id : null, name: o ? o.name : "", url: o ? o.url : "",
                               was: o ? o.url : "", tool: o ? !!o.tool : false });
      outEditing.value = true;
    }
    async function saveOut() {
      props.hooks.error = "";
      try {
        // L'URL n'est renvoyée que changée : redonnée, elle effacerait le
        // salon d'un sortant JSON.
        const body = { name: outForm.name, tool: outForm.tool,
                       ...(outForm.url !== outForm.was ? { url: outForm.url } : {}) };
        if (outForm.id) await call("PUT", "/ui/webhooks/out/" + encodeURIComponent(outForm.id), body);
        else await call("POST", "/ui/webhooks/out", body);
        outEditing.value = false;
        await props.hooks.load();
      } catch (e) { props.hooks.error = e.message; }
    }
    async function test(o) {
      testing.value = o.id;
      try {
        await call("POST", "/ui/webhooks/out/" + encodeURIComponent(o.id) + "/test", {});
        tested.value = { ...tested.value, [o.id]: "envoyé" };
      } catch (e) { tested.value = { ...tested.value, [o.id]: e.message }; }
      finally { testing.value = null; await props.hooks.load(); }
    }

    return { outForm, outEditing, testing, tested, openOut, saveOut, test, shortUrl, copied, copy, when };
  },
};
</script>

<template>
  <section class="panel">
    <div class="panel-head"><h2>Webhooks sortants</h2>
      <button type="button" class="btn" v-if="!outEditing" @click="openOut()">Nouveau</button></div>
    <p class="note">Une URL <a href="https://github.com/caronc/apprise/wiki" target="_blank" rel="noopener">Apprise</a>
      (Slack, Mattermost, Discord, Teams, Telegram, ntfy, e-mail…) : le proxy y envoie la réponse d'un webhook
      entrant, et ce que le modèle envoie par l'outil « Webhooks » du chat, quand vous le lui demandez.</p>
    <form class="item-form" v-if="outEditing" @submit.prevent="saveOut">
      <label>Nom <span class="dim">(c'est par lui que le modèle le désigne)</span>
        <input v-model="outForm.name" maxlength="80" required placeholder="Équipe, Ops…"></label>
      <label>URL
        <input v-model="outForm.url" maxlength="2000" required spellcheck="false"
               placeholder="slack://T…/B…/X…/#alertes, mmost://chat.exemple.fr/clé, discord://…">
        <span class="dim">Le salon fait partie de l'URL quand le service le permet. L'URL d'un webhook
          (<code>https://hooks.slack.com/…</code>, <code>https://discord.com/api/webhooks/…</code>) est aussi
          reconnue ; une autre URL <code>https://</code> reçoit <code>{"text": "…"}</code>.</span></label>
      <label class="check"><input type="checkbox" v-model="outForm.tool">
        exposé à l'outil « Webhooks » du chat <span class="dim">(sinon : réponses des webhooks entrants seulement)</span></label>
      <div class="item-actions">
        <button type="submit" class="btn">{{ outForm.id ? "Enregistrer" : "Créer" }}</button>
        <button type="button" class="btn ghost" @click="outEditing = false">Annuler</button>
      </div>
    </form>
    <div class="scroll" v-if="hooks.outgoing.length"><table>
      <thead><tr><th>Nom</th><th>Service</th><th>URL</th><th>Dernier envoi</th><th></th></tr></thead>
      <tbody>
        <tr v-for="o in hooks.outgoing" :key="o.id">
          <td>{{ o.name }}<span class="tag" v-if="o.tool" title="Le modèle peut y poster par l'outil Webhooks">outil</span></td>
          <td>{{ o.service }}<span class="dim" v-if="o.channel"> · {{ o.channel }}</span>
            <span class="tag" v-if="o.legacy" title="Envoi JSON compatible Slack, hors Apprise : ressaisir l'URL en URL Apprise">à ressaisir</span></td>
          <td><code>{{ shortUrl(o.url) }}</code></td>
          <td>{{ when(o.last_used) }}<span class="dim" v-if="o.calls"> · {{ o.calls }}</span>
            <div class="err" v-if="o.last_error">{{ o.last_error }}</div>
            <div class="dim" v-else-if="tested[o.id]">essai : {{ tested[o.id] }}</div></td>
          <td><div class="row-actions">
            <button type="button" class="btn ghost" @click="copy({ name: 'out:' + o.id, content: o.url })">{{ copied === 'out:' + o.id ? "Copié" : "Copier" }}</button>
            <button type="button" class="btn ghost" :disabled="testing === o.id" @click="test(o)">Essayer</button>
            <button type="button" class="btn ghost" @click="openOut(o)">Modifier</button>
            <button type="button" class="btn danger" :class="{ armed: hooks.armed === 'out:' + o.id }"
                    @click="hooks.remove('out', o)">{{ hooks.armed === "out:" + o.id ? "Supprimer ?" : "Supprimer" }}</button></div></td>
        </tr>
      </tbody>
    </table></div>
    <p class="note" v-else-if="!outEditing">Aucun webhook sortant.</p>
  </section>
</template>
