<script>
// @ts-check
/*
  L'onglet « Configuration » : un sélecteur de PARTIES, chacune un
  composant à part, dans ce dossier :

    ClientsPart.vue   les fichiers à poser pour brancher un client
    KeysPart.vue      ses clés (comptes OIDC) ; ToolRights.vue, le choix
                      des droits d'une clé, et rights.js, leur libellé
    WebhooksPart.vue  ses webhooks entrants et sortants (si actifs)
    RemindersPart.vue ses rappels (si actifs)
    ReposPart.vue     ses sources de dépôts (si [repos] est actif)
    McpPart.vue       ses serveurs MCP ([user_mcp]) et ceux du proxy (son
                      jeton ; l'admin les gère)
    BackendsPart.vue  ses backends (si [user_backends] est actif)
    RuntimePart.vue   les bacs de l'exécuteur (les siens ; tous pour un
                      admin) et les caches du proxy (admin), à nettoyer
    ../memory/        ce que l'outil `memory` a gardé (si actif)
    QuotasPart.vue    l'état du limiteur des backends à quotas (admin, ou
                      proxy sans comptes)
    ExtensionsPart.vue les extensions chargées, à éteindre ou rallumer
                      (admin, ou proxy sans comptes)
    PromptsPart.vue   les textes que le modèle lit, à modifier ou
                      rétablir (admin, ou proxy sans comptes)
    AccountsPart.vue  les comptes, leur part et leurs modèles permis, la
                      sauvegarde (admin)
    ProxyPart.vue     toute la configuration du proxy (admin, ou proxy
                      sans comptes) — proxy/form.js, proxy/advanced.js
    shared.js         ce qu'elles partagent : TOML, clé du poste,
                      catalogue des modèles, comptes

  Proxy, Prompts et Extensions ENREGISTRENT dans data/config.toml : le
  fichier est mis à jour valeur par valeur (core/config_file.py).
  La partie choisie est gardée dans le navigateur.
*/
import * as Vue from "vue";
import * as VueUse from "@vueuse/core";
import ClientsPart from "./ClientsPart.vue";
import KeysPart from "./KeysPart.vue";
import WebhooksPart from "./WebhooksPart.vue";
import RemindersPart from "./RemindersPart.vue";
import ReposPart from "./ReposPart.vue";
import McpPart from "./McpPart.vue";
import BackendsPart from "./BackendsPart.vue";
import RuntimePart from "./RuntimePart.vue";
import ExtensionsPart from "./ExtensionsPart.vue";
import PromptsPart from "./PromptsPart.vue";
import QuotasPart from "./QuotasPart.vue";
import AccountsPart from "./AccountsPart.vue";
import ProxyPart from "./ProxyPart.vue";
import { useAccount, useUsers } from "./shared.js";

const { computed, onMounted, ref } = Vue;
const STORE_PART = "llm-proxy-config-part";

// L'onglet MCP : des serveurs personnels permis, des partagés (ou un jeton
// qui reste au compte), ou un admin qui peut en déclarer.
const mcpTab = (m) => !!m && (m.personal || m.shared || m.admin);

const ConfigPanel = {
  components: { ClientsPart, KeysPart, WebhooksPart, RemindersPart, ReposPart, McpPart, BackendsPart, RuntimePart, ExtensionsPart, PromptsPart, QuotasPart, AccountsPart, ProxyPart },
  props: {
    session: { type: Object, required: true },
    health: { type: Object, default: null },
  },
  emits: ["session", "try"],
  setup(props) {
    const { account, isAdmin } = useAccount(props);
    const { pendingCount, loadUsers } = useUsers();
    const parts = computed(() => [
      { id: "clients", label: "Clients" },
      ...(account.value ? [{ id: "keys", label: "Clés" }] : []),
      ...(props.session.memory ? [{ id: "memory", label: "Mémoire" }] : []),
      ...(props.session.webhooks ? [{ id: "webhooks", label: "Webhooks" }] : []),
      ...(props.session.reminders ? [{ id: "reminders", label: "Rappels" }] : []),
      ...(props.session.repos ? [{ id: "repos", label: "Dépôts" }] : []),
      ...(mcpTab(props.session.mcp) ? [{ id: "mcp", label: "MCP" }] : []),
      ...(props.session.backends ? [{ id: "backends", label: "Backends" }] : []),
      ...(props.session.executor ? [{ id: "runtime", label: "Exécution" }] : []),
      ...(!account.value || isAdmin.value ? [{ id: "quotas", label: "Quotas" }] : []),
      ...(!account.value || isAdmin.value ? [{ id: "extensions", label: "Extensions" }] : []),
      ...(!account.value || isAdmin.value ? [{ id: "prompts", label: "Prompts" }] : []),
      ...(isAdmin.value ? [{ id: "accounts", label: "Comptes" }] : []),
      ...(!account.value || isAdmin.value ? [{ id: "proxy", label: "Proxy" }] : []),
    ]);
    const stored = VueUse.useLocalStorage(STORE_PART, "clients");
    // « settings », encore gardé par un navigateur : la partie Proxy.
    const part = computed(() => {
      const want = stored.value === "settings" ? "proxy" : stored.value;
      return parts.value.some((p) => p.id === want) ? want : "clients";
    });
    function setPart(p) {
      stored.value = p;
    }
    // Sur un téléphone, les parties défilent dans leur pastille : la partie
    // ouverte y est amenée en vue.
    const tabs = ref(null);
    onMounted(() => {
      // Admin : le nombre de comptes en attente, sur le sélecteur.
      if (isAdmin.value) loadUsers();
      const on = tabs.value && tabs.value.querySelector('[aria-pressed="true"]');
      if (on) {
        const box = tabs.value.getBoundingClientRect(), b = on.getBoundingClientRect();
        tabs.value.scrollLeft += b.left - box.left - (box.width - b.width) / 2;
      }
    });

    return { parts, part, setPart, pendingCount, tabs };
  },
};

export default ConfigPanel;
</script>

<template>
  <div class="config-view">
    <div class="toolbar">
      <div class="range" ref="tabs" role="group" aria-label="Partie">
        <button type="button" v-for="p in parts" :key="p.id" :aria-pressed="String(part === p.id)"
                @click="setPart(p.id)">{{ p.label }}<template
                v-if="p.id === 'accounts' && pendingCount"> ({{ pendingCount }})</template></button>
      </div>
    </div>
    <clients-part v-if="part === 'clients'" :session="session" :health="health"
                  @goto="setPart"></clients-part>
    <keys-part v-else-if="part === 'keys'" :session="session" @goto="setPart"></keys-part>
    <webhooks-part v-else-if="part === 'webhooks'" :session="session"></webhooks-part>
    <reminders-part v-else-if="part === 'reminders'"></reminders-part>
    <repos-part v-else-if="part === 'repos'"></repos-part>
    <mcp-part v-else-if="part === 'mcp'" :session="session" @session="$emit('session')"
              @try="$emit('try', $event)"></mcp-part>
    <backends-part v-else-if="part === 'backends'" :session="session"></backends-part>
    <runtime-part v-else-if="part === 'runtime'"></runtime-part>
    <div class="config-keys" v-else-if="part === 'memory'">
      <memory-panel expanded></memory-panel>
    </div>
    <quotas-part v-else-if="part === 'quotas'"></quotas-part>
    <extensions-part v-else-if="part === 'extensions'"></extensions-part>
    <prompts-part v-else-if="part === 'prompts'"></prompts-part>
    <accounts-part v-else-if="part === 'accounts'" :session="session"></accounts-part>
    <proxy-part v-else-if="part === 'proxy'" :session="session"
                @session="$emit('session')"></proxy-part>
  </div>
</template>
