<script>
// @ts-check
/*
  Configuration → MCP : les serveurs MCP à jeton par compte que l'admin a
  déclarés (/ui/mcp, mcp_routes.py). Le compte y branche SON jeton
  (« Connecter » : le proxy l'essaie aussitôt et rend les outils que le
  serveur lui donne, ou l'erreur), coupe les outils qu'il ne veut pas
  présenter au modèle, ou retire le jeton. Le jeton n'est jamais relu.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { stamp as when } from "../lib/format.js";

const { ref, reactive, onMounted } = Vue;

const McpPart = {
  emits: ["session"],
  setup(props, { emit }) {
    const servers = ref([]);
    const error = ref("");
    const tokens = reactive({});       // nom → jeton saisi
    const busy = ref("");
    const armed = ref("");

    async function load() {
      try {
        servers.value = (await call("GET", "/ui/mcp")).servers || [];
        error.value = "";
      } catch (e) { error.value = e.message; }
    }
    function replace(entry) {
      const i = servers.value.findIndex((s) => s.name === entry.name);
      if (i >= 0) servers.value.splice(i, 1, entry);
    }
    async function connect(s) {
      const token = String(tokens[s.name] || "").trim();
      if (!token || busy.value) return;
      busy.value = s.name;
      error.value = "";
      try {
        const r = await call("PUT", "/ui/mcp/" + encodeURIComponent(s.name), { token });
        tokens[s.name] = "";
        replace(r.server);
        emit("session");
      } catch (e) { error.value = e.message; }
      finally { busy.value = ""; }
    }
    async function toggle(s, t) {
      const disabled = s.tools.filter((x) => x.name === t.name ? x.enabled : !x.enabled).map((x) => x.name);
      try {
        replace((await call("PATCH", "/ui/mcp/" + encodeURIComponent(s.name), { disabled })).server);
      } catch (e) { error.value = e.message; await load(); }
    }
    async function remove(s) {
      if (armed.value !== s.name) {
        armed.value = s.name;
        setTimeout(() => { if (armed.value === s.name) armed.value = ""; }, 3000);
        return;
      }
      armed.value = "";
      try {
        await call("DELETE", "/ui/mcp/" + encodeURIComponent(s.name));
        await load();
        emit("session");
      } catch (e) { error.value = e.message; }
    }
    onMounted(load);
    return { servers, error, tokens, busy, armed, connect, toggle, remove, when };
  },
};

export default McpPart;
</script>

<template>
    <div class="config-keys owned">
      <p class="err" v-if="error" role="status">{{ error }}</p>
      <section class="panel" v-for="s in servers" :key="s.name">
        <div class="panel-head"><h2>{{ s.name }}</h2>
          <div class="item-actions" v-if="s.connected">
            <button type="button" class="btn danger" :class="{ armed: armed === s.name }"
                    @click="remove(s)">{{ armed === s.name ? "Retirer le jeton ?" : "Retirer le jeton" }}</button></div></div>
        <p class="note" v-if="!s.configured">Ce serveur n'est plus déclaré par l'admin : son jeton est gardé
          mais ne sert plus.</p>
        <p class="note" v-else-if="!s.enabled">Ce serveur est coupé par l'admin.</p>
        <p class="note" v-if="s.help">{{ s.help }}</p>
        <form class="item-form" v-if="s.configured" @submit.prevent="connect(s)">
          <label>{{ s.connected ? "Remplacer le jeton" : "Votre jeton" }}
            <span class="dim">(envoyé dans l'en-tête {{ s.header }}<template
              v-if="s.header.toLowerCase() === 'authorization'"> ; « Bearer » est ajouté par le proxy</template> ;
              jamais montré, ni au modèle)</span>
            <input v-model="tokens[s.name]" type="password" autocomplete="off" spellcheck="false"
                   class="mono" maxlength="4000" required></label>
          <div class="item-actions">
            <button type="submit" class="btn" :disabled="busy === s.name || !tokens[s.name]">
              {{ busy === s.name ? "Connexion…" : s.connected ? "Remplacer" : "Connecter" }}</button></div>
        </form>
        <template v-if="s.connected">
          <p class="note">Branché le {{ when(s.created) }}<template v-if="s.last_used"> · dernier usage
            {{ when(s.last_used) }}</template>.</p>
          <p class="err" v-if="s.last_error">{{ s.last_error }}</p>
          <p class="note" v-else-if="!s.tools.length">Le serveur ne donne aucun outil à ce jeton.</p>
          <ul class="mcp-tools" v-if="s.tools.length">
            <li v-for="t in s.tools" :key="t.name">
              <label class="check"><input type="checkbox" :checked="t.enabled" @change="toggle(s, t)">
                <code>{{ t.function }}</code></label>
              <span class="dim">{{ t.description }}</span></li>
          </ul>
        </template>
      </section>
      <p class="note" v-if="!servers.length && !error">Aucun serveur MCP à jeton par compte.</p>
    </div>
</template>
