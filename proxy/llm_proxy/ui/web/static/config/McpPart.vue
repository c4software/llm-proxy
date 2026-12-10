<script>
// @ts-check
/*
  Configuration → MCP (/ui/mcp, mcp_routes.py) : les serveurs MCP du compte
  (« Mes serveurs », [user_mcp].enabled) et ceux du proxy (« Partagés »).

  « Ajouter un serveur » ouvre un assistant en deux étapes : l'adresse
  (le proxy l'essaie, sans clé), puis le nom, la connexion (aucune, ou une
  clé et l'en-tête qui la porte, plus des en-têtes supplémentaires) et,
  pour un admin, « pour moi » ou « pour tous les comptes » ; « Tester »
  essaie ces réglages sans rien enregistrer. Une carte ouvre la fiche du
  serveur : ses outils (à couper), sa connexion, « Essayer dans une
  conversation ». Une clé n'est jamais relue : la page n'en voit que
  l'en-tête qui la porte.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { stamp as when } from "../lib/format.js";
import { HEADERS, newForm, suggestName, probeBody, saveBody, missing } from "./mcp.js";

const { ref, reactive, computed, onMounted, nextTick } = Vue;

const McpPart = {
  props: { session: { type: Object, required: true } },
  emits: ["session", "try"],
  setup(props, { emit }) {
    const data = ref({ personal: { enabled: false, max: 0, servers: [] }, shared: [],
                       admin: false, can_share: false, base: "" });
    const error = ref("");
    const loaded = ref(false);
    // La fiche ouverte : { kind: "personal" | "shared", key: id ou nom }.
    const open = ref(null);
    const token = ref("");
    const busy = ref("");
    const armed = ref("");
    // L'assistant : null fermé ; sinon son étape, son formulaire, l'essai.
    const wizard = ref(null);

    async function load() {
      try {
        data.value = await call("GET", "/ui/mcp");
        error.value = "";
      } catch (e) { error.value = e.message; }
      loaded.value = true;
    }
    const mine = computed(() => data.value.personal.servers || []);
    const shared = computed(() => data.value.shared || []);
    const canAdd = computed(() => data.value.personal.enabled || data.value.can_share);
    const full = computed(() => data.value.personal.enabled
      && mine.value.length >= data.value.personal.max);
    const current = computed(() => {
      if (!open.value) return null;
      const list = open.value.kind === "personal" ? mine.value : shared.value;
      const key = open.value.kind === "personal" ? "id" : "name";
      return list.find((s) => s[key] === open.value.key) || null;
    });

    // L'état d'une carte, en un mot.
    function state(s, kind) {
      if (kind === "shared" && s.auth === "account" && !s.connected)
        return { text: "Non connecté", cls: "" };
      if (kind === "shared" && !s.configured) return { text: "Retiré", cls: "" };
      if (kind === "shared" && !s.enabled) return { text: "Coupé", cls: "" };
      if (s.last_error || s.up === false) return { text: "Erreur", cls: "bad" };
      if (s.up) return { text: "Connecté", cls: "ok" };
      return { text: "En attente", cls: "" };
    }
    function auth(s, kind) {
      if (kind === "personal") return s.header ? `Clé API (en-tête ${s.header})` : "Aucune";
      return s.auth === "account" ? `Jeton de chaque compte (en-tête ${s.header})`
        : s.auth === "common" ? "Clé commune du proxy" : "Aucune";
    }
    function show(kind, s) {
      open.value = { kind, key: kind === "personal" ? s.id : s.name };
      token.value = "";
      armed.value = "";
    }

    // ── l'assistant ───────────────────────────────────────────────────
    // Le premier champ de l'assistant, une fois affiché.
    const focusFirst = () => nextTick(() => {
      const field = /** @type {HTMLInputElement | null} */ (document.querySelector(".mcp-wizard input"));
      if (field) field.focus();
    });
    function startAdd() {
      const form = newForm();
      // Plus de place pour un serveur à soi : un admin ajoute pour tous.
      form.shared = !data.value.personal.enabled || (full.value && data.value.can_share);
      wizard.value = reactive({ step: 1, form, probe: null, testing: false, saving: false,
                                error: "" });
      focusFirst();
    }
    function startEdit(s, kind) {
      wizard.value = reactive({ step: 2, form: newForm(s, kind === "shared"), probe: null,
                                testing: false, saving: false, error: "" });
      focusFirst();
    }
    function close() { wizard.value = null; }
    async function probe() {
      const w = wizard.value;
      if ((w.error = missing(w.form, false))) return;
      w.testing = true;
      try { w.probe = await call("POST", "/ui/mcp/probe", probeBody(w.form)); }
      catch (e) { w.probe = null; w.error = e.message; }
      finally { w.testing = false; }
    }
    // Étape 1 → 2 : l'adresse essayée sans clé ; un serveur qui en demande
    // une choisit « Clé API ».
    async function next() {
      const w = wizard.value;
      w.form.auth = "none";
      await probe();
      if (w.error) return;
      if (w.probe && w.probe.needs_auth) w.form.auth = "common";
      if (!w.form.name) w.form.name = suggestName(w.probe && w.probe.server_name, w.form.url);
      w.step = 2;
    }
    async function save() {
      const w = wizard.value;
      if ((w.error = missing(w.form, true))) return;
      w.saving = true;
      try {
        const name = String(w.form.name).trim();
        let opened;
        if (w.form.shared) {
          await call("PUT", "/ui/mcp/shared/" + encodeURIComponent(name),
                     saveBody(w.form, data.value.base));
          opened = { kind: "shared", key: name };
        } else {
          const r = w.form.id
            ? await call("PUT", "/ui/mcp/servers/" + encodeURIComponent(w.form.id), saveBody(w.form))
            : await call("POST", "/ui/mcp/servers", saveBody(w.form));
          opened = { kind: "personal", key: r.server.id };
        }
        wizard.value = null;
        await load();
        open.value = opened;
        emit("session");
      } catch (e) { w.error = e.message; }
      finally { if (wizard.value) w.saving = false; }
    }
    function addHeader() { wizard.value.form.extra.push({ name: "", value: "" }); }

    // ── la fiche ──────────────────────────────────────────────────────
    async function run(label, fn) {
      busy.value = label;
      error.value = "";
      try { await fn(); await load(); }
      catch (e) { error.value = e.message; await load(); }
      finally { busy.value = ""; }
    }
    function armedFor(what) {
      if (armed.value === what) { armed.value = ""; return true; }
      armed.value = what;
      setTimeout(() => { if (armed.value === what) armed.value = ""; }, 3000);
      return false;
    }
    const sharedPath = (s) => "/ui/mcp/shared/" + encodeURIComponent(s.name);
    function connect(s) {
      const t = token.value.trim();
      if (!t) return;
      run("connect", async () => {
        await call("PUT", sharedPath(s) + "/token", { token: t });
        token.value = "";
        emit("session");
      });
    }
    function disconnect(s) {
      if (!armedFor("token")) return;
      run("token", async () => {
        await call("DELETE", sharedPath(s) + "/token");
        emit("session");
      });
    }
    function toggle(s, t) {
      const cut = s.tools.filter((x) => x.name === t.name ? x.enabled : !x.enabled).map((x) => x.name);
      if (open.value.kind === "personal")
        return run("tools", () => call("PATCH", "/ui/mcp/servers/" + encodeURIComponent(s.id),
                                       { disabled: cut }));
      if (s.auth === "account")
        return run("tools", () => call("PATCH", sharedPath(s) + "/token", { disabled: cut }));
      // Un partagé ordinaire : l'admin l'exclut pour tous ([tools.mcp.<nom>].exclude).
      const form = newForm(s, true);
      form.exclude = t.enabled ? [...form.exclude, t.name] : form.exclude.filter((x) => x !== t.name);
      return run("tools", () => call("PUT", sharedPath(s), saveBody(form, data.value.base)));
    }
    function remove(s) {
      if (!armedFor("remove")) return;
      const kind = open.value.kind;
      run("remove", async () => {
        if (kind === "personal") await call("DELETE", "/ui/mcp/servers/" + encodeURIComponent(s.id));
        else await call("DELETE", sharedPath(s) + "?base=" + encodeURIComponent(data.value.base));
        open.value = null;
        emit("session");
      });
    }
    const editable = (s, kind) => kind === "personal"
      || (data.value.can_share && s.configured && !!s.settings);
    // Un outil se coupe pour soi (personnel, jeton) ; pour tous (admin).
    const cuttable = (s, kind) => kind === "personal" || (s.auth === "account" && s.connected)
      || (s.auth !== "account" && editable(s, kind));
    const usable = (s, kind) => (s.tools || []).some((t) => t.enabled)
      && (kind === "personal" || s.auth !== "account" || s.connected);

    onMounted(load);
    return { data, error, loaded, open, token, busy, armed, wizard, mine, shared, canAdd, full,
             current, state, auth, show, startAdd, startEdit, close, probe, next, save, addHeader,
             connect, disconnect, toggle, remove, editable, cuttable, usable, when, HEADERS,
             tryIt: (s) => emit("try", "mcp:" + s.name) };
  },
};

export default McpPart;
</script>

<template>
    <div class="config-keys owned mcp-part">
      <p class="err" v-if="error" role="status">{{ error }}</p>

      <!-- La fiche d'un serveur -->
      <template v-if="current">
        <section class="panel">
          <div class="panel-head">
            <button type="button" class="btn ghost" @click="open = null">← Serveurs</button>
            <h2>{{ current.name }}</h2>
            <span class="mcp-state" :class="state(current, open.kind).cls">{{ state(current, open.kind).text }}</span>
            <div class="item-actions">
              <button type="button" class="btn" v-if="usable(current, open.kind)"
                      @click="tryIt(current)">Essayer dans une conversation</button>
              <button type="button" class="btn ghost" v-if="editable(current, open.kind)"
                      @click="startEdit(current, open.kind)">Modifier</button>
              <button type="button" class="btn danger" v-if="editable(current, open.kind)"
                      :class="{ armed: armed === 'remove' }" :disabled="!!busy" @click="remove(current)">
                {{ armed === 'remove' ? (open.kind === 'personal' ? 'Retirer ?' : 'Retirer pour tous ?') : 'Retirer' }}</button>
            </div>
          </div>
          <p class="note" v-if="open.kind === 'shared' && !current.configured">Ce serveur n'est plus
            déclaré par l'admin : votre jeton est gardé mais ne sert plus.</p>
          <p class="note" v-else-if="open.kind === 'shared' && !current.enabled">Ce serveur est coupé
            par l'admin.</p>

          <!-- Le jeton du compte, pour un partagé à jeton par compte -->
          <form class="item-form" v-if="open.kind === 'shared' && current.auth === 'account' && current.configured"
                @submit.prevent="connect(current)">
            <p class="note" v-if="current.help">{{ current.help }}</p>
            <label>{{ current.connected ? "Remplacer votre jeton" : "Votre jeton" }}
              <span class="dim">(envoyé dans l'en-tête {{ current.header }}<template
                v-if="current.header.toLowerCase() === 'authorization'"> ; « Bearer » est ajouté par le proxy</template> ;
                jamais montré, ni au modèle)</span>
              <input v-model="token" type="password" autocomplete="off" spellcheck="false"
                     class="mono" maxlength="4000" required></label>
            <div class="item-actions">
              <button type="submit" class="btn" :disabled="busy === 'connect' || !token">
                {{ busy === 'connect' ? "Connexion…" : current.connected ? "Remplacer" : "Connecter" }}</button>
              <button type="button" class="btn danger" v-if="current.connected"
                      :class="{ armed: armed === 'token' }" @click="disconnect(current)">
                {{ armed === 'token' ? "Déconnecter ?" : "Déconnecter" }}</button>
            </div>
          </form>
          <template v-else-if="open.kind === 'shared' && current.connected && !current.configured">
            <div class="item-actions"><button type="button" class="btn danger"
                 :class="{ armed: armed === 'token' }" @click="disconnect(current)">
              {{ armed === 'token' ? "Retirer le jeton ?" : "Retirer le jeton" }}</button></div>
          </template>

          <h3 class="mcp-sub">Outils</h3>
          <p class="note" v-if="!current.tools.length">{{ current.last_error ? "Aucun outil : le serveur n'a pas répondu."
            : open.kind === 'shared' && current.auth === 'account' && !current.connected
              ? "Connectez votre jeton pour voir vos outils." : "Le serveur ne donne aucun outil." }}</p>
          <ul class="mcp-tools" v-else>
            <li v-for="t in current.tools" :key="t.name">
              <label class="check" :title="cuttable(current, open.kind) ? '' : 'Réglé par l\'admin'">
                <input type="checkbox" :checked="t.enabled" :disabled="!cuttable(current, open.kind) || !!busy"
                       @change="toggle(current, t)"> <code>{{ t.function }}</code></label>
              <span class="dim">{{ t.description }}</span></li>
          </ul>

          <h3 class="mcp-sub">Sécurité et accès</h3>
          <dl class="kv">
            <dt>Données envoyées à</dt><dd><code>{{ current.host || "—" }}</code></dd>
            <template v-if="open.kind === 'personal'"><dt>Adresse</dt><dd><code>{{ current.url }}</code></dd></template>
            <dt>Autorisation</dt><dd>{{ auth(current, open.kind) }}</dd>
            <template v-if="open.kind === 'personal' && current.extra.length"><dt>En-têtes</dt>
              <dd>{{ current.extra.join(", ") }}</dd></template>
            <template v-if="current.protocol"><dt>Protocole</dt><dd>{{ current.protocol }}</dd></template>
            <template v-if="current.created"><dt>Ajouté</dt><dd>{{ when(current.created) }}</dd></template>
            <template v-if="current.last_used"><dt>Dernier échange</dt><dd>{{ when(current.last_used) }}</dd></template>
            <template v-if="current.last_error"><dt>Dernière erreur</dt><dd class="err">{{ current.last_error }}</dd></template>
          </dl>
          <p class="note">Ce serveur reçoit ce que le modèle lui envoie, et ses réponses entrent
            dans la conversation : n'utilisez que des serveurs de confiance.</p>
        </section>
      </template>

      <!-- La liste -->
      <template v-else>
        <section class="panel" v-if="data.personal.enabled || canAdd">
          <div class="panel-head"><h2>Mes serveurs</h2>
            <div class="item-actions">
              <button type="button" class="btn" v-if="canAdd" :disabled="full && !data.can_share"
                      :title="full && !data.can_share ? `${data.personal.max} serveurs au plus` : ''"
                      @click="startAdd">Ajouter un serveur</button></div></div>
          <div class="mcp-cards" v-if="mine.length">
            <button type="button" class="mcp-card" v-for="s in mine" :key="s.id" @click="show('personal', s)">
              <b>{{ s.name }}</b><span class="dim">{{ s.host }}</span>
              <span class="mcp-state" :class="state(s, 'personal').cls">{{ state(s, 'personal').text }}</span>
              <span class="dim">{{ s.tools.length }} outil(s)</span></button>
          </div>
          <p class="note" v-else-if="data.personal.enabled">Aucun serveur. Ajoutez l'adresse d'un serveur MCP
            (HTTP) : ses outils seront proposés au modèle, pour vous seul — dans le chat, par l'API
            avec vos clés, les webhooks et les rappels.</p>
          <p class="note" v-else>Les serveurs personnels sont inactifs sur ce proxy ([user_mcp].enabled) :
            vous pouvez ajouter des serveurs partagés, pour tous les comptes.</p>
        </section>

        <section class="panel" v-if="shared.length">
          <div class="panel-head"><h2>Partagés</h2></div>
          <p class="note">Déclarés par l'admin, pour tous les comptes.<template v-if="shared.some((s) => s.auth === 'account')">
            « Non connecté » : le serveur attend votre propre jeton.</template></p>
          <div class="mcp-cards">
            <button type="button" class="mcp-card" v-for="s in shared" :key="s.name" @click="show('shared', s)">
              <b>{{ s.name }}</b><span class="dim">{{ s.host }}</span>
              <span class="mcp-state" :class="state(s, 'shared').cls">{{ state(s, 'shared').text }}</span>
              <span class="dim">{{ s.tools.length }} outil(s)</span></button>
          </div>
          <p class="note" v-if="data.admin && !data.can_share">Sans comptes OIDC, la page n'écrit pas
            config.toml : les serveurs partagés se déclarent dans [tools.mcp.&lt;nom&gt;], puis Recharger.</p>
        </section>
        <p class="note" v-if="loaded && !canAdd && !shared.length && !error">Aucun serveur MCP.</p>
      </template>

      <!-- L'assistant -->
      <teleport to="body">
        <div class="lightbox mcp-wizard" v-if="wizard" role="dialog" aria-modal="true"
             :aria-label="wizard.form.editing ? 'Modifier un serveur MCP' : 'Ajouter un serveur MCP'"
             @keydown.esc="close">
          <form class="mcp-box item-form" @submit.prevent="wizard.step === 1 ? next() : save()">
            <h3>{{ wizard.form.editing ? `Modifier « ${wizard.form.name} »` : "Ajouter un serveur MCP" }}
              <span class="dim" v-if="!wizard.form.editing">— étape {{ wizard.step }} sur 2</span></h3>

            <template v-if="wizard.step === 1">
              <label>Adresse du serveur
                <input v-model="wizard.form.url" type="url" class="mono" required
                       placeholder="https://mcp.exemple.fr/mcp" spellcheck="false"></label>
              <p class="note warn">N'ajoutez que des serveurs de confiance. Le proxy enverra à cet hôte ce
                que le modèle lui demande (dont des extraits de vos conversations), et ses réponses
                entreront dans la conversation.</p>
            </template>

            <template v-else>
              <label>Adresse du serveur
                <input v-model="wizard.form.url" type="url" class="mono" required spellcheck="false"></label>
              <label>Nom <span class="dim">(préfixe de ses outils : {{ wizard.form.name || "nom" }}_&lt;outil&gt;)</span>
                <input v-model="wizard.form.name" required maxlength="32" spellcheck="false"
                       :readonly="wizard.form.editing && wizard.form.shared" pattern="[A-Za-z0-9_\-]{1,32}"></label>
              <fieldset v-if="data.can_share && data.personal.enabled && !wizard.form.editing">
                <legend>Pour</legend>
                <label class="check"><input type="radio" :value="false" v-model="wizard.form.shared"> moi seul</label>
                <label class="check"><input type="radio" :value="true" v-model="wizard.form.shared"> tous les comptes
                  <span class="dim">(écrit dans config.toml)</span></label>
              </fieldset>
              <fieldset>
                <legend>Méthode de connexion</legend>
                <label class="check"><input type="radio" value="none" v-model="wizard.form.auth"> Aucune</label>
                <label class="check"><input type="radio" value="common" v-model="wizard.form.auth"> Clé API
                  <span class="dim" v-if="wizard.form.shared">(la même pour tous)</span></label>
                <label class="check" v-if="wizard.form.shared"><input type="radio" value="account"
                       v-model="wizard.form.auth"> Chaque compte branche sa clé</label>
              </fieldset>
              <template v-if="wizard.form.auth !== 'none'">
                <label v-if="wizard.form.auth === 'common'">Clé
                  <input v-model="wizard.form.key" type="password" autocomplete="off" class="mono" spellcheck="false"
                         :placeholder="wizard.form.hasKey ? 'inchangée' : ''" maxlength="4000"></label>
                <label v-else>Aide montrée aux comptes <span class="dim">(où obtenir leur jeton)</span>
                  <input v-model="wizard.form.help" maxlength="500"></label>
                <label>Envoyer en tant que
                  <select v-model="wizard.form.choice">
                    <option v-for="c in HEADERS" :key="c.id" :value="c.id">{{ c.label }}</option></select></label>
                <label v-if="wizard.form.choice === 'other'">Nom de l'en-tête
                  <input v-model="wizard.form.header" class="mono" spellcheck="false" required></label>
              </template>
              <fieldset v-if="wizard.form.extra.length">
                <legend>En-têtes supplémentaires</legend>
                <div class="mcp-header-row" v-for="(e, i) in wizard.form.extra" :key="i">
                  <input v-model="e.name" class="mono" placeholder="X-Equipe" spellcheck="false" aria-label="Nom">
                  <input v-model="e.value" type="password" autocomplete="off" class="mono" aria-label="Valeur"
                         :placeholder="wizard.form.editing ? 'inchangée' : 'valeur'">
                  <button type="button" class="btn ghost" aria-label="Retirer"
                          @click="wizard.form.extra.splice(i, 1)">✕</button></div>
              </fieldset>
              <div><button type="button" class="btn ghost" @click="addHeader">+ Ajouter un en-tête supplémentaire</button></div>
            </template>

            <div class="mcp-probe" v-if="wizard.probe" role="status">
              <p v-if="wizard.probe.ok" class="ok">Joint ({{ wizard.probe.protocol }}) :
                {{ wizard.probe.tools.length }} outil(s)<template v-if="wizard.probe.tools.length"> —
                {{ wizard.probe.tools.map((t) => t.name).join(", ") }}</template>.</p>
              <p v-else-if="wizard.probe.needs_auth" class="note">Le serveur demande une clé.</p>
              <p v-else class="err">{{ wizard.probe.error }}</p>
            </div>
            <p class="err" v-if="wizard.error">{{ wizard.error }}</p>

            <div class="item-actions">
              <button type="button" class="btn ghost" @click="close">Annuler</button>
              <button type="button" class="btn ghost" v-if="wizard.step === 2 && !wizard.form.editing"
                      @click="wizard.step = 1; wizard.probe = null">Retour</button>
              <button type="button" class="btn ghost" v-if="wizard.step === 2" :disabled="wizard.testing"
                      @click="probe">{{ wizard.testing ? "Essai…" : "Tester" }}</button>
              <button type="submit" class="btn" :disabled="wizard.testing || wizard.saving">
                {{ wizard.step === 1 ? (wizard.testing ? "Essai…" : "Continuer")
                  : wizard.saving ? "Enregistrement…" : wizard.form.editing ? "Enregistrer" : "Ajouter" }}</button>
            </div>
          </form>
        </div>
      </teleport>
    </div>
</template>
