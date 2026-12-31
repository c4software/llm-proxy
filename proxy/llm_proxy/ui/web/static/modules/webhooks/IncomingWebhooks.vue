<script>
// @ts-check
/*
  Les webhooks ENTRANTS : une adresse secrète (POST /hooks/<jeton>, format
  Slack), son modèle (fixé, ou demandé par le corps si permis), son prompt
  système facultatif, ses outils hébergés, sa conversation (une nouvelle à
  chaque message, toujours la même, ou aucune : le passe plat) et le sortant
  où part la réponse. L'adresse se réaffiche (bouton Adresse : relue au
  proxy, GET …/token).
*/
import { computed, onMounted, reactive, ref } from "vue";
import { call } from "../../lib/http.js";
import { stamp as when } from "../../lib/format.js";
import { useCopy } from "../../lib/files.js";
import { useCatalog } from "../../config/shared.js";

const blankIn = () => ({ id: null, name: "", model: "", model_override: false, system: "",
                         tools: [], target: "new", conversation: "", reply: "" });

export default {
  props: {
    hooks: { type: Object, required: true },       // useWebhooks()
    tools: { type: Array, default: () => [] },
  },
  setup(props) {
    const { modelChoices } = useCatalog();
    const { copied, copy } = useCopy();
    const form = reactive(blankIn());
    const editing = ref(false);         // le formulaire est ouvert
    const fresh = ref(null);            // { name, url } : l'adresse affichée (création, Adresse)
    const convs = ref([]);              // les conversations du compte (le choix « toujours la même »)

    const toolGroups = computed(() => props.tools
      .map((/** @type {any} */ g) => ({ type: g.type, label: g.type.startsWith("mcp:") ? "MCP " + g.type.slice(4) : g.tools.join(", ") })));
    const outName = (id) => (props.hooks.outgoing.find((o) => o.id === id) || {}).name || "";
    const convTitle = (id) => (convs.value.find((c) => c.id === id) || {}).title || id;

    async function loadConvs() {
      try {
        const d = await call("GET", "/ui/conversations?summary=1&limit=200");
        convs.value = d.data || [];
      } catch { convs.value = []; }
    }
    const urlOf = (token) => location.origin + props.hooks.path + token;

    function openIn(h = null) {
      Object.assign(form, blankIn(), h ? { ...h, tools: [...(h.tools || [])] } : {});
      editing.value = true;
      loadConvs();
    }
    function toggleTool(t) {
      const i = form.tools.indexOf(t);
      if (i < 0) form.tools.push(t); else form.tools.splice(i, 1);
    }
    async function saveIn() {
      props.hooks.error = "";
      const body = { name: form.name, model: form.model, model_override: form.model_override,
                     system: form.system, tools: form.tools, target: form.target,
                     conversation: form.target === "conversation" ? form.conversation : "",
                     reply: form.reply };
      try {
        if (form.id) await call("PUT", "/ui/webhooks/in/" + encodeURIComponent(form.id), body);
        else {
          const r = await call("POST", "/ui/webhooks/in", body);
          fresh.value = { name: r.webhook.name, url: urlOf(r.token) };
        }
        editing.value = false;
        await props.hooks.load();
      } catch (e) { props.hooks.error = e.message; }
    }
    async function rotate(h) {
      if (props.hooks.armed !== "rotate:" + h.id) { props.hooks.arm("rotate:" + h.id); return; }
      props.hooks.armed = null;
      try {
        const r = await call("POST", "/ui/webhooks/in/" + encodeURIComponent(h.id) + "/rotate", {});
        fresh.value = { name: r.webhook.name, url: urlOf(r.token) };
        await props.hooks.load();
      } catch (e) { props.hooks.error = e.message; }
    }
    // L'adresse d'un entrant, relue au proxy (elle ne voyage pas avec la
    // liste) : le panneau de la création, avec Copier et l'exemple curl.
    async function showLink(h) {
      props.hooks.error = "";
      try {
        const r = await call("GET", "/ui/webhooks/in/" + encodeURIComponent(h.id) + "/token");
        fresh.value = { name: h.name, url: urlOf(r.token) };
        window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (e) { props.hooks.error = e.message; }
    }
    const curl = (url) => `curl -X POST -H 'Content-Type: application/json' \\\n  -d '{"text": "Bonjour !"}' ${url}`;

    onMounted(loadConvs);

    return { form, editing, fresh, convs, toolGroups, outName, convTitle, modelChoices,
             openIn, toggleTool, saveIn, rotate, curl, copied, copy, showLink, when };
  },
};
</script>

<template>
  <section class="panel key-fresh" v-if="fresh">
    <div class="panel-head"><h2>Adresse du webhook « {{ fresh.name }} »</h2>
      <button type="button" class="btn ghost" @click="fresh = null">Fermer</button></div>
    <p class="note">Elle vaut droit d'écrire dans votre historique et de dépenser vos tokens : à garder
      comme une clé. Le bouton Adresse du webhook la réaffiche ; Régénérer en donne une autre et ferme celle-ci.</p>
    <div class="key-copy">
      <code>{{ fresh.url }}</code>
      <button type="button" class="btn ghost" @click="copy({ name: 'hook', content: fresh.url })">{{ copied === "hook" ? "Copié" : "Copier" }}</button>
    </div>
    <p class="note">Le corps est celui d'un webhook entrant de Slack :</p>
    <pre>{{ curl(fresh.url) }}</pre>
  </section>

  <section class="panel">
    <div class="panel-head"><h2>Webhooks entrants</h2>
      <button type="button" class="btn" v-if="!editing" @click="openIn()">Nouveau</button></div>
    <p class="note">Un message reçu (<code>{"text": "…"}</code>, comme Slack) va dans une conversation
      du chat, et le modèle y répond, à votre nom. La réponse part vers le webhook sortant choisi.</p>
    <form class="item-form" v-if="editing" @submit.prevent="saveIn">
      <label>Nom <input v-model="form.name" maxlength="80" required placeholder="Alertes, Zabbix, formulaire…"></label>
      <label>Modèle
        <select v-model="form.model">
          <option value="">— celui de la conversation, sinon le modèle par défaut —</option>
          <option v-for="m in modelChoices(form.model)" :key="m" :value="m">{{ m }}</option>
        </select></label>
      <label class="check"><input type="checkbox" v-model="form.model_override">
        le message peut en demander un autre (champ <code>model</code> du corps)</label>
      <label>Prompt système <span class="dim">(facultatif : à la place de celui de la conversation)</span>
        <textarea v-model="form.system" rows="4" maxlength="20000"
                  placeholder="Tu reçois des alertes de supervision. Résume en une phrase et dis s'il faut agir."></textarea></label>
      <fieldset v-if="toolGroups.length"><legend>Outils hébergés</legend>
        <label class="check" v-for="g in toolGroups" :key="g.type">
          <input type="checkbox" :checked="form.tools.includes(g.type)" @change="toggleTool(g.type)">
          {{ g.type }} <span class="dim">{{ g.label }}</span></label>
        <p class="note">Aucun coché : ceux de la conversation. Ceux de la page (navigateur, appareil)
          n'existent pas ici.</p>
      </fieldset>
      <fieldset><legend>Conversation</legend>
        <label class="check"><input type="radio" value="new" v-model="form.target">
          une nouvelle à chaque message</label>
        <label class="check"><input type="radio" value="conversation" v-model="form.target">
          toujours la même</label>
        <label class="check" :title="form.reply ? '' : 'Choisir d’abord un webhook sortant de réponse'">
          <input type="radio" value="none" v-model="form.target" :disabled="!form.reply">
          aucune, passe plat <span class="dim">(rien n'est gardé : la réponse va seulement au sortant)</span></label>
        <p class="note">Le modèle ne reçoit que le message reçu (et le prompt système), jamais
          l'historique de la conversation.<template v-if="form.target === 'none'"> Passe plat : rien n'est
          gardé (incognito) — ni l'outil mémoire, et un fichier produit n'est lisible que 15 min.</template></p>
        <select v-if="form.target === 'conversation'" v-model="form.conversation" aria-label="Conversation">
          <option value="">— une conversation dédiée, créée au premier message —</option>
          <option v-if="form.conversation && !convs.some((c) => c.id === form.conversation)" :value="form.conversation">{{ form.conversation }}</option>
          <option v-for="c in convs" :key="c.id" :value="c.id">{{ c.title }}</option>
        </select>
      </fieldset>
      <label>Réponse envoyée à
        <select v-model="form.reply">
          <option value="">— aucun webhook sortant (la conversation seulement) —</option>
          <option v-for="o in hooks.outgoing" :key="o.id" :value="o.id">{{ o.name }}</option>
        </select></label>
      <div class="item-actions">
        <button type="submit" class="btn">{{ form.id ? "Enregistrer" : "Créer" }}</button>
        <button type="button" class="btn ghost" @click="editing = false">Annuler</button>
      </div>
    </form>
    <div class="scroll" v-if="hooks.incoming.length"><table>
      <thead><tr><th>Nom</th><th>Adresse</th><th>Modèle</th><th>Conversation</th><th>Réponse</th>
        <th>Dernier message</th><th></th></tr></thead>
      <tbody>
        <tr v-for="h in hooks.incoming" :key="h.id">
          <td>{{ h.name }}<span class="tag" v-if="h.system" title="Prompt système du webhook">prompt</span></td>
          <td><code title="début du jeton">…/hooks/wh-{{ h.hint }}…</code></td>
          <td>{{ h.model || "—" }}<span class="dim" v-if="h.model_override"> (ou celui du message)</span></td>
          <td>{{ h.target === "none" ? "aucune (passe plat)" : h.target === "new" ? "nouvelle à chaque fois" : h.conversation ? convTitle(h.conversation) : "dédiée (créée au premier message)" }}</td>
          <td>{{ h.reply ? outName(h.reply) : "—" }}</td>
          <td>{{ when(h.last_used) }}<span class="dim" v-if="h.calls"> · {{ h.calls }}</span>
            <div class="err" v-if="h.last_error">{{ h.last_error }}</div></td>
          <td><div class="row-actions">
            <button type="button" class="btn ghost" @click="showLink(h)"
                    :title="h.copyable ? 'Afficher l’adresse du webhook, à copier' : 'Créé avant que l’adresse soit gardée : le régénérer pour pouvoir l’afficher'"
                    >Adresse</button>
            <button type="button" class="btn ghost" @click="openIn(h)">Modifier</button>
            <button type="button" class="btn ghost" :class="{ armed: hooks.armed === 'rotate:' + h.id }"
                    @click="rotate(h)">{{ hooks.armed === "rotate:" + h.id ? "Régénérer ?" : "Régénérer" }}</button>
            <button type="button" class="btn danger" :class="{ armed: hooks.armed === 'in:' + h.id }"
                    @click="hooks.remove('in', h)">{{ hooks.armed === "in:" + h.id ? "Supprimer ?" : "Supprimer" }}</button></div></td>
        </tr>
      </tbody>
    </table></div>
    <p class="note" v-else-if="!editing">Aucun webhook entrant.</p>
  </section>
</template>
