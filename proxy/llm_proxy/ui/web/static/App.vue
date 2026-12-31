<script>
// @ts-check
/*
  L'application de la page : la SESSION et l'entrée, les VUES et le menu
  latéral (montée par main.js). Chaque vue est un composant dans son
  dossier (stats/, chat/, config/, knowledge/, music/, decision/) ; lib/ : appels, formats,
  fichiers, Markdown, thème.

  La page lit d'abord /ui/session : auth active sans clé valide (401), elle
  montre l'écran d'entrée — la clé saisie part à /ui/login, qui ouvre une
  session signée (cookie HttpOnly) ; avec les comptes OIDC (/ui/auth dit
  «oidc»), un bouton mène au fournisseur (/ui/auth/login), et un compte en
  attente ou bloqué ne voit que son état.

  L'accueil est Activité, onglet En direct (#live ; Statistiques :
  #stats) : à l'ouverture sans adresse, après la connexion, au clic sur
  le logo ou le titre. La vue est gardée dans l'URL (#chat, #config) ;
  l'ancienne #usage mène à En direct. Le chat reste monté : une réponse
  en cours continue pendant qu'on regarde les chiffres. /ui/health est lu ici (puis toutes les 30 s) et passé aux
  vues qui en ont besoin.
*/
import * as Vue from "vue";
import * as VueUse from "@vueuse/core";
import { ChatStore } from "./chat/store.js";
import * as replies from "./chat/replies.js";
import { useTheme } from "./lib/theme.js";
import { knowledgeParts } from "./knowledge/parts.js";
import { lazy } from "./lib/lazy.js";
import { call } from "./lib/http.js";

const { ref, reactive, computed, watch, onMounted, onUnmounted } = Vue;

// La configuration et les statistiques : lues à leur première ouverture
// seulement (le chat, lui, est là dès l'entrée).
const ConfigPanel = lazy(() => import("./config/ConfigPanel.vue"));
const StatsView = lazy(() => import("./stats/StatsView.vue"));
const LiveView = lazy(() => import("./stats/LiveView.vue"));
const MusicView = lazy(() => import("./music/MusicView.vue"));
const DecisionView = lazy(() => import("./decision/DecisionView.vue"));
const KnowledgeView = lazy(() => import("./knowledge/KnowledgeView.vue"));
const SetupPanel = lazy(() => import("./config/SetupPanel.vue"));
const REFRESH = 5000;
const HOME = "live";

export default {
  components: { ConfigPanel, StatsView, LiveView, MusicView, DecisionView, KnowledgeView, SetupPanel },
  setup() {
    // ── vues ────────────────────────────────────────────────────────────
    // Activité : deux onglets, En direct (live) et Statistiques (stats).
    const views = [{ id: "live", label: "En direct" }, { id: "stats", label: "Statistiques" },
                   { id: "chat", label: "Chat" }, { id: "music", label: "Musique" },
                   { id: "decision", label: "Décision" },
                   { id: "knowledge", label: "Connaissances" },
                   { id: "config", label: "Configuration" }];
    const ACTIVITY = ["live", "stats"];
    const ALIASES = { usage: "live" };
    const known = (id) => views.some((v) => v.id === id);
    // L'adresse : #<vue>, et pour le chat #chat/<id de la conversation>,
    // qu'un rechargement rouvre.
    const fromHash = () => {
      const [raw, conv] = location.hash.slice(1).split("/");
      const v = ALIASES[raw] || raw;
      return { view: known(v) ? v : null, conv: conv ? decodeURIComponent(conv) : null };
    };
    const view = ref(fromHash().view || HOME);
    // Les vues déjà ouvertes : montées une fois, gardées ensuite.
    const visited = reactive({ [view.value]: true });
    watch(view, (v) => { visited[v] = true; });
    const navOpen = ref(false);      // le menu latéral, sur mobile
    // Le menu latéral en rail d'icônes (grand écran), choix de ce navigateur.
    const navCompact = VueUse.useLocalStorage("llm-proxy-nav-compact", false);
    function setView(id) {
      navOpen.value = false;
      if (id === view.value || !known(id)) return;
      view.value = id;
    }

    // Les conversations du chat, listées dans le menu latéral.
    const chats = ChatStore;
    const chatState = chats.state;
    if (fromHash().conv) chats.want(fromHash().conv);
    // La vue et la conversation affichées, écrites dans l'adresse (sans
    // entrée d'historique) ; une adresse changée à la main est suivie.
    function writeHash() {
      const v = view.value, conv = chatState.currentId;
      // La liste pas encore là : l'id de l'adresse reste en attendant.
      if (v === "chat" && !conv && fromHash().view === "chat") return;
      const hash = "#" + v + (v === "chat" && conv ? "/" + encodeURIComponent(conv) : "");
      if (location.hash !== hash) history.replaceState(null, "", location.pathname + location.search + hash);
    }
    watch([view, () => chatState.currentId], writeHash, { immediate: true });
    window.addEventListener("hashchange", () => {
      const { view: v, conv } = fromHash();
      if (v) setView(v);
      if (conv) chats.want(conv);
      writeHash();
    });
    const chatList = chats.filtered;
    // Ctrl+K (⌘K) : la recherche des conversations, de toute vue — sauf dans
    // le terminal, où ce raccourci est celui du shell.
    const searchRef = ref(null);
    function toSearch(/** @type {KeyboardEvent} */ e) {
      if (e.key.toLowerCase() !== "k" || !(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || !searchRef.value
          || (e.target instanceof Element && e.target.closest(".linux-term"))) return;
      e.preventDefault();
      navCompact.value = false;
      navOpen.value = true;
      Vue.nextTick(() => searchRef.value.select());
    }
    // Du champ à la liste : ↓ et ↑ la parcourent, Entrée ouvre la première.
    function browse(/** @type {KeyboardEvent} */ e) {
      const from = /** @type {HTMLElement} */ (e.target);
      if (e.key === "Enter" && from === searchRef.value) {
        const first = chatList.value.find(chats.matches);
        if (first) { e.preventDefault(); searchRef.value.blur(); openChat(first.id); }
      }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const stops = [searchRef.value, .../** @type {HTMLElement} */ (e.currentTarget).querySelectorAll("button.conv")];
      const next = stops[stops.indexOf(from) + (e.key === "ArrowDown" ? 1 : -1)];
      if (!stops.includes(from) || !next) return;
      e.preventDefault();
      next.focus();
    }
    // La fin du menu en vue : sa page suivante.
    const moreRef = ref(null);
    VueUse.useIntersectionObserver(moreRef, ([entry]) => {
      if (entry && entry.isIntersecting) chats.loadMore();
    });
    // Où en est la réponse d'une conversation, à la place de sa date.
    const NEWS = { busy: "répond…", waiting: "attend votre réponse", error: "réponse en erreur", done: "réponse prête" };
    const convNews = (c) => (replies.busy(c.id) ? "busy"
      : !c.stub && c.messages.length && c.messages[c.messages.length - 1].waiting ? "waiting" : replies.news(c.id));
    function openChat(id) { chats.select(id); setView("chat"); navOpen.value = false; }
    function newChat() { chats.newConv(); setView("chat"); navOpen.value = false; }
    // « Essayer dans une conversation » (Configuration → MCP) : une
    // conversation neuve, le serveur coché — la session relue d'abord, pour
    // qu'il soit parmi les outils du chat.
    async function tryTool(type) {
      await loadSession();
      chats.newConv();
      const conv = chats.current.value;
      if (conv && !conv.tools.includes(type)) conv.tools.push(type);
      setView("chat");
    }

    // ── session et entrée ───────────────────────────────────────────────
    const session = ref(null);       // /ui/session ; null tant qu'inconnu
    // La version en bas du menu mène à son dépôt, à cet état : le tag
    // d'une version publiée (vAAAA.MM.JJ…), le commit d'un sha-xxxxxxx,
    // sinon la racine.
    const versionLink = computed(() => {
      const { version = "", source = "" } = session.value || {};
      if (/^v\d/.test(version)) return `${source}/tree/${version}`;
      if (/^sha-[0-9a-f]+$/.test(version)) return `${source}/commit/${version.slice(4)}`;
      return source;
    });
    // Les modèles de décision du compte ; null : pas encore lus. Lus à part
    // de la session (le catalogue d'un backend lent ne retient pas la page),
    // oubliés dès que le compte change.
    const decisionModels = ref(null);
    watch(session, (s, old) => {
      if (!s || s.client !== old?.client) decisionModels.value = null;
      if (s) call("GET", "/ui/decision").then((d) => { if (session.value === s) decisionModels.value = d.models; },
                                                 () => { if (session.value === s) decisionModels.value ??= []; });
    });
    // La vue Connaissances n'est au menu que si un de ses outils est actif.
    const hasKnowledge = computed(() => !!session.value && knowledgeParts(session.value).length > 0);
    const needLogin = ref(false);
    const loginKey = ref("");
    const loginError = ref("");
    const loginBusy = ref(false);
    // L'entrée : «oidc» (bouton vers le fournisseur) ou «key» (/ui/auth).
    const authMode = ref(null);
    const authLabel = ref("");
    // Un compte OIDC en attente ou bloqué : son état, et rien d'autre.
    const inactive = ref(null);
    // Premier démarrage, sans configuration : la page d'installation seule.
    const setup = ref(false);

    async function loadSession() {
      try {
        const r = await fetch("/ui/session", { headers: { accept: "application/json" } });
        if (r.status === 401) { await loadAuth(); needLogin.value = true; session.value = null; return; }
        if (!r.ok) throw new Error("HTTP " + r.status);
        const s = await r.json();
        needLogin.value = false;
        setup.value = !!s.setup;
        if (s.setup) { session.value = null; return; }
        if (s.account && !["admin", "user"].includes(s.account.role)) {
          inactive.value = s.account;
          session.value = null;
          return;
        }
        inactive.value = null;
        session.value = s;
      } catch (e) {
        // Proxy injoignable : réessayé dans 5 s.
        setTimeout(loadSession, REFRESH);
      }
    }

    async function loadAuth() {
      if (authMode.value) return;
      try {
        const a = await (await fetch("/ui/auth", { headers: { accept: "application/json" } })).json();
        authMode.value = a.mode || "key";
        authLabel.value = a.label || "Se connecter";
      } catch { authMode.value = "key"; }
    }

    async function login() {
      if (!loginKey.value.trim() || loginBusy.value) return;
      loginBusy.value = true;
      loginError.value = "";
      try {
        const r = await fetch("/ui/login", {
          method: "POST",
          headers: { "content-type": "application/json", accept: "application/json" },
          body: JSON.stringify({ key: loginKey.value.trim() }),
        });
        if (r.status === 401) { loginError.value = "Clé refusée."; return; }
        if (!r.ok) { loginError.value = "Le proxy a répondu " + r.status + "."; return; }
        loginKey.value = "";
        setView(HOME);
        await loadSession();
        loadHealth();
      } catch (e) {
        loginError.value = "Proxy injoignable.";
      } finally {
        loginBusy.value = false;
      }
    }

    async function logout() {
      try {
        await fetch("/ui/logout", { method: "POST",
          headers: { "content-type": "application/json" }, body: "{}" });
      } catch { /* le cookie partira au prochain 401 */ }
      session.value = null;
      inactive.value = null;
      await loadAuth();
      needLogin.value = true;
    }

    // Une vue a reçu un 401 (clé révoquée, cookie expiré) : l'entrée.
    function onUnauthorized() { needLogin.value = true; session.value = null; loadAuth(); }

    // ── état du déploiement ─────────────────────────────────────────────
    // /ui/health : /healthz détaillé, sous la session de la page. Un échec
    // passager garde le dernier état connu (pas de clignotement).
    const health = ref(null);
    function loadHealth() {
      fetch("/ui/health", { headers: { accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : null))
        .then((h) => { if (h || !health.value) health.value = h; })
        .catch(() => {});
    }

    // ── thème ───────────────────────────────────────────────────────────
    const { theme, themeLabel, cycleTheme } = useTheme();

    function onKey(e) {
      toSearch(e);
      if (e.key === "Escape" && navOpen.value) navOpen.value = false;
    }

    // L'application installable : son service worker (/ui/sw.js), qui ne
    // garde rien. Refusé hors HTTPS (sauf localhost) : sans effet alors.
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/ui/sw.js", { scope: "/ui" }).catch(() => {});
    }

    let timer = 0;
    onMounted(async () => {
      // Le retour d'une connexion OIDC refusée : dit sur l'écran d'entrée,
      // puis retiré de la barre d'adresse. Une «?key=» n'ouvre rien : retirée
      // aussi.
      const params = new URLSearchParams(location.search);
      if (params.has("auth_error")) loginError.value = params.get("auth_error");
      if (params.has("key") || params.has("auth_error")) {
        history.replaceState(null, "", location.pathname + location.hash);
      }
      await loadSession();
      // Installation : aucun backend à sonder.
      if (!setup.value) loadHealth();
      // /ui/health relu de temps en temps : le cache web bouge.
      timer = setInterval(() => { if (!document.hidden && session.value) loadHealth(); }, 6 * REFRESH);
      window.addEventListener("keydown", onKey);
    });
    onUnmounted(() => {
      clearInterval(timer);
      window.removeEventListener("keydown", onKey);
    });

    return { NEWS, convNews, views, view, visited, setView, ACTIVITY, HOME, navOpen, navCompact, chats, chatState, chatList, moreRef, searchRef, browse, openChat, tryTool,
             newChat, session, hasKnowledge, decisionModels, needLogin, loginKey, loginError,
             loginBusy, login, logout, onUnauthorized, authMode, authLabel,
             inactive, setup, loadSession, health, theme, themeLabel, cycleTheme, versionLink };
  },
};
</script>

<template>
<div class="shell" :class="{ 'has-nav': session, 'nav-open': navOpen, 'nav-compact': navCompact }">
  <aside class="sidenav" v-if="session" aria-label="Navigation">
    <div class="nav-top">
      <button type="button" class="brand" @click="setView(HOME)" title="Accueil : l'activité en direct"
              aria-label="llm-proxy — accueil : l'activité en direct">
        <span class="dot"></span><span class="brand-name">llm-proxy</span></button>
      <button type="button" class="nav-collapse" @click="navCompact = !navCompact" :aria-pressed="String(navCompact)"
              :title="navCompact ? 'Déplier le menu' : 'Menu compact : les icônes seules'" aria-label="Menu compact">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 4h16v16H4zM9 4v16"/><path :d="navCompact ? 'M13 10l2 2-2 2' : 'M16 10l-2 2 2 2'"/></svg></button>
    </div>
    <button type="button" class="nav-item" :aria-current="view === 'chat' ? 'page' : null"
            @click="setView('chat')" title="Chat">
      <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5h16v11H9l-5 4z"/></svg>
      <span>Chat</span></button>
    <div class="nav-chats" v-if="session.chat && session.chat.enabled" @keydown="browse">
      <button type="button" class="nav-new" @click="newChat" title="Nouvelle conversation">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
        <span>Nouvelle conversation</span></button>
      <input type="search" class="nav-search" ref="searchRef" v-model="chatState.query"
             v-if="chats.sorted.value.length > 1 || chatState.total > 1"
             placeholder="Rechercher… (Ctrl+K)" aria-label="Rechercher dans les conversations">
      <p class="nav-none dim" v-if="chatState.searching" role="status">Recherche…</p>
      <p class="nav-none dim" v-else-if="chatState.query && !chatList.some((c) => c.id !== chatState.currentId)">
        Aucune autre conversation ne contient « {{ chatState.query }} ».</p>
      <ul :aria-busy="String(chatState.listing)">
        <!-- La première page du menu arrive : des lignes vides à sa place. -->
        <template v-if="chatState.listing && chatList.length < 2">
          <li v-for="n in 5" :key="'s' + n" class="conv-skeleton" aria-hidden="true"><i></i><i></i></li>
        </template>
        <li v-for="c in chatList" :key="c.id"
            :class="{ current: view === 'chat' && c.id === chatState.currentId }">
          <input v-if="chatState.renaming === c.id" v-model="chatState.renameText" class="rename"
                 @keydown.enter.prevent="chats.endRename(c)" @keydown.esc="chatState.renaming = null"
                 @blur="chats.endRename(c)" maxlength="120">
          <button v-else type="button" class="conv"
                  :aria-current="view === 'chat' && c.id === chatState.currentId ? 'page' : null"
                  @click="openChat(c.id)" @dblclick="chats.startRename(c)" :title="c.title">
            <span class="title"><span class="tag-incognito" v-if="c.incognito">incognito</span><svg
              class="ico pin" v-if="chatState.pins[c.id]" viewBox="0 0 24 24" role="img" aria-label="Épinglée"><path d="M9 3h6l-1 7 4 4H6l4-4zM12 14v7"/></svg>{{ c.title }}</span>
            <span class="dim conv-news" :class="convNews(c)" v-if="convNews(c)">{{ NEWS[convNews(c)] }}</span>
            <span class="dim" v-else>{{ chats.when(c.updated) }} · {{ chats.count(c) }} msg</span>
          </button>
          <span class="conv-actions" v-if="chatState.renaming !== c.id">
            <button type="button" class="icon" v-if="!c.incognito" :disabled="!chats.count(c)" @click="chats.pin(c)"
                    :aria-pressed="String(!!chatState.pins[c.id])" :title="chatState.pins[c.id] ? 'Désépingler' : 'Épingler en tête du menu'">
              <svg class="ico pin" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6l-1 7 4 4H6l4-4zM12 14v7"/></svg></button>
            <button type="button" class="icon" title="Exporter en Markdown" :disabled="!chats.count(c)"
                    @click="chats.exportMd(c)">⤓</button>
            <button type="button" class="icon" title="Renommer" @click="chats.startRename(c)">✎</button>
            <button type="button" class="icon danger" :class="{ armed: chatState.confirming === c.id }"
                    :title="chatState.confirming === c.id ? 'Cliquer encore pour supprimer' : 'Supprimer'"
                    @click="chats.remove(c.id)">{{ chatState.confirming === c.id ? "Supprimer ?" : "×" }}</button>
          </span>
        </li>
        <!-- Au bout de la liste : la page suivante, chargée en y arrivant. -->
        <li class="nav-more" ref="moreRef" :key="chatState.more" v-if="chatState.more !== null && !chatState.query">
          <button type="button" class="link" :disabled="chatState.loadingMore" @click="chats.loadMore()">
            {{ chatState.loadingMore ? "Chargement…" : "Plus de conversations" }}</button>
        </li>
      </ul>
    </div>
    <div class="nav-bottom">
      <!-- Les vues et le thème : une ligne d'icônes, le nom en bulle (au
           survol) et en nom accessible. -->
      <div class="nav-icons">
        <button type="button" class="nav-item" :aria-current="ACTIVITY.includes(view) ? 'page' : null"
                @click="setView(HOME)" title="Activité" aria-label="Activité">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg></button>
        <!-- La musique (session.music) : son modèle servi, ou la bibliothèque
             d'un compte qui a déjà des morceaux. -->
        <button type="button" class="nav-item" v-if="session.music" :aria-current="view === 'music' ? 'page' : null"
                @click="setView('music')" title="Musique" aria-label="Musique">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/></svg></button>
        <button type="button" class="nav-item" v-if="decisionModels?.length" :aria-current="view === 'decision' ? 'page' : null"
                @click="setView('decision')" title="Décision" aria-label="Décision">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6.5l2 2 4-4M3 17l2 2 4-4M13 7h8M13 17.5h8"/></svg></button>
        <button type="button" class="nav-item" v-if="hasKnowledge" :aria-current="view === 'knowledge' ? 'page' : null"
                @click="setView('knowledge')" title="Connaissances : ce que les modèles ont gardé" aria-label="Connaissances">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5zM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/></svg></button>
        <button type="button" class="nav-item" :aria-current="view === 'config' ? 'page' : null"
                @click="setView('config')" title="Configuration" aria-label="Configuration">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M16 4v4M10 10v4M18 16v4"/></svg></button>
        <button type="button" class="nav-item" @click="cycleTheme" :aria-label="'Changer de thème (actuel : ' + themeLabel + ')'"
                :title="'Thème : ' + themeLabel + ' — cliquer pour changer (auto, clair, sombre)'">
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true" v-if="theme === 'dark'"><path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/></svg>
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true" v-else-if="theme === 'light'"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>
          <svg class="ico" viewBox="0 0 24 24" aria-hidden="true" v-else><circle cx="12" cy="12" r="8"/><path d="M12 4v16a8 8 0 0 0 0-16z"/></svg>
        </button>
      </div>
      <div class="nav-foot" v-if="session.account">
        <span :title="session.account.email">{{ session.account.name || session.account.email }}
          <span class="tag" v-if="session.account.role === 'admin'">admin</span></span>
        <button type="button" class="link" @click="logout">Se déconnecter</button>
      </div>
      <div class="nav-foot" v-else-if="session.auth_required">
        <span>clé <code title="condensé de la clé connectée">{{ session.client }}</code></span>
        <button type="button" class="link" @click="logout">Se déconnecter</button>
      </div>
      <a class="nav-version" v-if="session.version && session.source" :href="versionLink"
         target="_blank" rel="noopener noreferrer" title="Le dépôt de llm-proxy, à cette version">llm-proxy {{ session.version }}</a>
      <div class="nav-version" v-else-if="session.version" title="Version de llm-proxy">llm-proxy {{ session.version }}</div>
    </div>
  </aside>
  <div class="scrim" v-if="navOpen" @click="navOpen = false"></div>

<div class="wrap" :class="{ 'is-chat': session && view === 'chat', 'is-stats': session && ACTIVITY.includes(view) }">
  <header>
    <div class="mobilebar">
      <button type="button" class="icon menu-btn" v-if="session" @click="navOpen = true"
              aria-label="Menu" title="Menu">
        <svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
      </button>
      <button type="button" class="brand" v-if="session" @click="setView(HOME)" title="Accueil : l'activité en direct"
              aria-label="llm-proxy — accueil : l'activité en direct">
        <span class="dot"></span> llm-proxy</button>
      <div class="brand" v-else><span class="dot"></span> llm-proxy</div>
    </div>
    <h1 v-if="setup">Installation</h1>
    <h1 v-else-if="needLogin || inactive">Connexion</h1>
    <template v-else-if="session && ACTIVITY.includes(view)">
      <h1><button type="button" class="title-link" @click="setView(HOME)" title="Accueil : l'activité en direct">Activité</button></h1>
      <div class="range" role="group" aria-label="Activité">
        <button v-for="v in views.filter((x) => ACTIVITY.includes(x.id))" :key="v.id" type="button"
                :aria-pressed="String(view === v.id)" @click="setView(v.id)">{{ v.label }}</button>
      </div>
    </template>
    <h1 v-else-if="view === 'music'">Musique</h1>
    <h1 v-else-if="view === 'decision'">Décision</h1>
    <h1 v-else-if="view === 'knowledge'">Connaissances</h1>
    <h1 v-else-if="view === 'config'">Configuration</h1>
  </header>

  <div class="panel login" v-if="needLogin && authMode === 'oidc'">
    <p>Connectez-vous avec votre compte : vous y gérez <b>vos</b> clés pour
      vos clients, et ne voyez que <b>vos</b> statistiques et <b>vos</b> conversations.</p>
    <div class="login-bar">
      <a class="btn" href="/ui/auth/login">{{ authLabel }}</a>
      <span class="err" role="status">{{ loginError }}</span>
    </div>
  </div>

  <div class="panel login" v-if="inactive">
    <p v-if="inactive.role === 'pending'">Compte <b>{{ inactive.email || inactive.name }}</b>
      créé : il attend qu'un admin l'accepte. Revenez ensuite sur cette page.</p>
    <p v-else>Le compte <b>{{ inactive.email || inactive.name }}</b> est bloqué.
      Voyez avec un admin du proxy.</p>
    <div class="login-bar">
      <button type="button" class="btn" @click="loadSession">Vérifier à nouveau</button>
      <button type="button" class="btn ghost" @click="logout">Se déconnecter</button>
    </div>
  </div>

  <form class="panel login" v-if="needLogin && authMode !== 'oidc'" @submit.prevent="login">
    <p>Ce proxy demande une clé. Elle reste dans un cookie de ce navigateur,
      illisible par la page ; vous ne verrez que <b>vos</b> statistiques
      et <b>vos</b> conversations.</p>
    <label class="field">
      <span>Clé du proxy</span>
      <input type="password" v-model="loginKey" autocomplete="current-password"
             spellcheck="false" placeholder="sk-…" autofocus>
    </label>
    <div class="login-bar">
      <button type="submit" class="btn" :disabled="loginBusy || !loginKey.trim()">Entrer</button>
      <span class="err" role="status">{{ loginError }}</span>
    </div>
  </form>

  <div class="boot" role="status" v-if="!session && !needLogin && !inactive && !setup">
    <span class="spinner" aria-hidden="true"></span> Chargement…</div>

  <setup-panel v-if="setup"></setup-panel>

  <!-- Le chat reste monté d'une vue à l'autre : une réponse en cours
       continue pendant qu'on regarde les chiffres. -->
  <chat-panel v-if="session" v-show="view === 'chat'" :session="session" :shown="view === 'chat'"
              :key="session.client || 'open'" @unauthorized="onUnauthorized"></chat-panel>

  <config-panel v-if="session && visited.config" v-show="view === 'config'" :session="session"
                :health="health" @session="loadSession" @try="tryTool"></config-panel>

  <knowledge-view v-if="session && visited.knowledge" v-show="view === 'knowledge'" :session="session"
                  :active="view === 'knowledge'" @unauthorized="onUnauthorized"></knowledge-view>

  <stats-view v-if="session && visited.stats" v-show="view === 'stats'" :session="session" :health="health"
              :active="view === 'stats'" @unauthorized="onUnauthorized"></stats-view>

  <live-view v-if="session && visited.live" v-show="view === 'live'"
             :active="view === 'live'" @unauthorized="onUnauthorized"></live-view>

  <music-view v-if="session && session.music && visited.music" v-show="view === 'music'"
              :active="view === 'music'" :served="session.music.served" :chat="!!(session.chat && session.chat.enabled)"
              @unauthorized="onUnauthorized"></music-view>
  <div class="panel login" v-if="session && !session.music && view === 'music'">
    <p>La génération de musique n'est pas disponible sur ce proxy pour l'instant.</p></div>

  <decision-view v-if="session && decisionModels?.length && visited.decision" v-show="view === 'decision'"
                 :key="session.client || 'open'" :models="decisionModels" @unauthorized="onUnauthorized"></decision-view>
  <div class="panel login" v-if="session && decisionModels && !decisionModels.length && view === 'decision'">
    <p>Aucun modèle de décision n'est servi pour l'instant.</p></div>
</div>
</div>
</template>
