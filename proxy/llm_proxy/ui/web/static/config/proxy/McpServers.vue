<script>
// @ts-check
/*
  Configuration → Proxy, section « Serveurs MCP » : les serveurs
  [tools.mcp.<nom>] du formulaire (`servers`, px.mcp de form.js). Ajouter
  ou modifier ouvre une fiche : nom, URL, accès (aucun, en-têtes communs,
  jeton de chaque compte), puis « Tester » essaie le serveur avec ces
  réglages sans rien enregistrer (POST /ui/mcp/test) et rend ses outils, à
  cocher (un outil décoché va dans `exclude`) ou l'erreur. La fiche
  validée rejoint le formulaire ; « Enregistrer » (barre du haut) écrit
  config.toml, que le proxy applique à chaud. L'état de chaque serveur en
  vigueur vient de GET /ui/health.
*/
import * as Vue from "vue";
import { call } from "../../lib/http.js";
import { MCP_NAME, mcpEntry, mcpTestTable } from "./form.js";

const { ref, reactive, watch, onMounted } = Vue;

const ACCESS = { none: "aucun en-tête", headers: "en-têtes communs (l'admin)",
                 account: "jeton de chaque compte" };

const McpServers = {
  props: {
    servers: { type: Array, required: true },
    // Change à chaque configuration relue (après un enregistrement) :
    // l'état en vigueur est relu.
    revision: { type: String, default: "" },
  },
  setup(props) {
    const live = ref({});           // nom → entrée de /ui/health (tools.mcp)
    const liveError = ref("");
    async function loadLive() {
      try {
        const h = await call("GET", "/ui/health");
        live.value = Object.fromEntries(((h.tools || {}).mcp || []).map((s) => [s.name, s]));
        liveError.value = "";
      } catch (e) { liveError.value = e.message; }
    }
    onMounted(loadLive);
    watch(() => props.revision, loadLive);

    // La fiche ouverte : une copie, posée dans `servers` par « Valider ».
    const draft = ref(null);
    const index = ref(-1);          // sa place dans `servers`, -1 : nouveau
    const test = reactive({ busy: false, result: null, token: "", error: "" });
    function open(i = -1) {
      const s = i >= 0 ? props.servers[i] : mcpEntry();
      draft.value = { ...JSON.parse(JSON.stringify(s)), tests: {} };
      index.value = i;
      Object.assign(test, { busy: false, result: null, token: "", error: "" });
    }
    const close = () => { draft.value = null; };
    const headerList = (d) => String(d.headerNames || "").split(",").map((x) => x.trim()).filter(Boolean);
    const taken = (name) => props.servers.some((s, i) => i !== index.value && s.name === name);
    const problem = (d) => !MCP_NAME.test(d.name) ? "Nom : lettres, chiffres, - et _ (32 au plus)."
      : taken(d.name) ? "Un autre serveur porte ce nom."
      : !/^https?:\/\/[^/]/.test(d.url.trim()) ? "Une URL http(s) est requise." : "";
    function save() {
      if (problem(draft.value)) return;
      const { tests, ...entry } = draft.value;
      if (index.value >= 0) props.servers.splice(index.value, 1, entry);
      else props.servers.push(entry);
      close();
    }
    async function probe() {
      const d = draft.value;
      Object.assign(test, { busy: true, result: null, error: "" });
      try {
        test.result = await call("POST", "/ui/mcp/test", {
          name: d.name || "essai", server: mcpTestTable(d),
          ...(d.access === "account" && test.token ? { token: test.token } : {}) });
      } catch (e) { test.error = e.message; }
      finally { test.busy = false; }
    }
    // Décocher un outil l'exclut (son nom dans `exclude`) ; le recocher
    // le rend. Un outil écarté par un motif (`tools`, `exclude`) ne se
    // coche pas ici.
    function toggle(t) {
      const ex = draft.value.exclude;
      const at = ex.indexOf(t.name);
      if (at >= 0) ex.splice(at, 1); else ex.push(t.name);
      t.kept = at >= 0;
    }
    const byPattern = (t) => !t.kept && !draft.value.exclude.includes(t.name);
    const armed = ref(-1);
    function remove(i) {
      if (armed.value !== i) {
        armed.value = i;
        setTimeout(() => { if (armed.value === i) armed.value = -1; }, 3000);
        return;
      }
      armed.value = -1;
      props.servers.splice(i, 1);
    }
    return { ACCESS, live, liveError, draft, index, test, open, close, save, probe, toggle, byPattern,
             headerList, problem, armed, remove };
  },
};

export default McpServers;
</script>

<template>
  <div class="config-fields mcp-servers">
    <p class="note">Des serveurs MCP distants (HTTP) dont les outils rejoignent ceux du proxy. Accès par
      des en-têtes communs (leurs valeurs dans le .env), ou par le jeton de chaque compte, qu'il
      branche dans Configuration → MCP. « Enregistrer » les applique sans redémarrage.</p>
    <p class="err" v-if="liveError">{{ liveError }}</p>
    <div class="scroll" v-if="servers.length"><table>
      <thead><tr><th>Nom</th><th>Adresse</th><th>Accès</th><th>État</th><th></th></tr></thead>
      <tbody>
        <tr v-for="(s, i) in servers" :key="i">
          <td class="mono">{{ s.name }}<span class="dim" v-if="!s.enabled"> (coupé)</span></td>
          <td><code>{{ s.url }}</code></td>
          <td>{{ ACCESS[s.access] }}</td>
          <td>
            <template v-if="!live[s.name]"><span class="dim">pas encore enregistré</span></template>
            <template v-else-if="!live[s.name].enabled"><span class="dim">coupé</span></template>
            <template v-else-if="live[s.name].per_account">{{ live[s.name].accounts }} compte(s) branché(s)</template>
            <template v-else-if="live[s.name].up">joint, {{ live[s.name].tools.length }} outil(s)
              <span class="dim">({{ live[s.name].protocol }})</span></template>
            <span class="err" v-else>injoignable</span>
            <div class="err" v-if="live[s.name] && live[s.name].error">{{ live[s.name].error }}</div>
          </td>
          <td><div class="row-actions">
            <button type="button" class="btn ghost" @click="open(i)">Modifier</button>
            <button type="button" class="btn danger" :class="{ armed: armed === i }"
                    @click="remove(i)">{{ armed === i ? "Retirer ?" : "Retirer" }}</button></div></td>
        </tr>
      </tbody>
    </table></div>
    <button type="button" class="btn ghost" v-if="!draft" @click="open()">Ajouter un serveur</button>

    <form class="item-form" v-if="draft" @submit.prevent="save">
      <h3>{{ index >= 0 ? "Modifier « " + servers[index].name + " »" : "Ajouter un serveur MCP" }}</h3>
      <label>Nom <span class="dim">(préfixe de ses outils : nom_outil)</span>
        <input v-model.trim="draft.name" maxlength="32" required spellcheck="false" class="mono"
               placeholder="docs"></label>
      <label>URL du serveur <span class="dim">(Streamable HTTP)</span>
        <input v-model="draft.url" type="url" required spellcheck="false" class="mono"
               placeholder="https://mcp.exemple.fr/mcp"></label>
      <label>Accès
        <select v-model="draft.access">
          <option v-for="(label, a) in ACCESS" :key="a" :value="a">{{ label }}</option>
        </select></label>
      <template v-if="draft.access !== 'none'">
        <label>{{ draft.access === "account" ? "En-têtes communs en plus du jeton" : "En-têtes" }}
          <span class="dim">(noms séparés par des virgules ; leurs valeurs vont dans le .env{{
            draft.access === "account" ? " ; facultatif" : "" }})</span>
          <input v-model="draft.headerNames" spellcheck="false" class="mono" placeholder="Authorization"></label>
        <label v-for="h in headerList(draft)" :key="h">Valeur de {{ h }} pour l'essai
          <span class="dim">(facultatif, jamais enregistrée ; vide : celle en vigueur)</span>
          <input v-model="draft.tests[h.toLowerCase()]" type="password" autocomplete="off" spellcheck="false"
                 class="mono" :placeholder="h.toLowerCase() === 'authorization' ? 'Bearer …' : ''"></label>
      </template>
      <template v-if="draft.access === 'account'">
        <label>En-tête du jeton <span class="dim">(Authorization : « Bearer » ajouté par le proxy)</span>
          <input v-model.trim="draft.accountHeader" spellcheck="false" class="mono"></label>
        <label>Aide montrée aux comptes <span class="dim">(où obtenir le jeton ; 500 caractères)</span>
          <input v-model="draft.accountHelp" maxlength="500"
                 placeholder="Profil → Jetons d'accès, portée « lecture »"></label>
        <label>Un jeton pour l'essai <span class="dim">(jamais enregistré)</span>
          <input v-model="test.token" type="password" autocomplete="off" spellcheck="false" class="mono"></label>
      </template>
      <details>
        <summary>Réglages fins</summary>
        <label class="check"><input type="checkbox" v-model="draft.enabled"> actif</label>
        <label>Préfixe des outils <span class="dim">(vide : aucun)</span>
          <input :value="draft.prefix === null ? draft.name : draft.prefix"
                 @input="draft.prefix = $event.target.value" spellcheck="false" class="mono"></label>
        <label>Délai d'un appel (s) <span class="dim">(vide : celui de [tools.mcp])</span>
          <input v-model.number="draft.timeout" type="number" min="1" class="num"></label>
        <label class="check"><input type="checkbox" v-model="draft.verifySsl"> vérifier le certificat TLS</label>
        <p class="note" v-if="draft.allow.length">Seuls les outils : <code>{{ draft.allow.join(", ") }}</code>
          (<code>tools</code>, dans Avancé).</p>
      </details>
      <div class="item-actions">
        <button type="button" class="btn ghost" @click="probe"
                :disabled="test.busy || !!problem(draft) || (draft.access === 'account' && !test.token)"
                :title="draft.access === 'account' && !test.token ? 'Un jeton pour l’essai est requis' : ''">
          {{ test.busy ? "Essai…" : "Tester" }}</button>
        <button type="submit" class="btn" :disabled="!!problem(draft)">{{ index >= 0 ? "Valider" : "Ajouter" }}</button>
        <button type="button" class="btn ghost" @click="close">Annuler</button>
      </div>
      <p class="err" v-if="problem(draft) && (draft.name || draft.url)">{{ problem(draft) }}</p>
      <div class="settings-check" role="status" v-if="test.result || test.error">
        <p class="err" v-if="test.error">{{ test.error }}</p>
        <p class="err" v-else-if="!test.result.ok">Échec : {{ test.result.error }}</p>
        <template v-else>
          <p class="ok">Joint : protocole {{ test.result.protocol }}
            ({{ test.result.era === "legacy" ? "à session" : "sans session" }}),
            {{ test.result.tools.length }} outil(s).</p>
          <p class="note" v-if="draft.access === 'account'">Ce sont les outils de CE jeton : chaque compte verra
            ceux du sien, moins ceux décochés ici.</p>
          <ul class="mcp-tools">
            <li v-for="t in test.result.tools" :key="t.name">
              <label class="check" :title="byPattern(t) ? 'Écarté par un motif (tools, exclude)' : ''">
                <input type="checkbox" :checked="t.kept" :disabled="byPattern(t)" @change="toggle(t)">
                <code>{{ t.name }}</code></label>
              <span class="dim">{{ t.description }}</span></li>
          </ul>
        </template>
      </div>
    </form>
  </div>
</template>

