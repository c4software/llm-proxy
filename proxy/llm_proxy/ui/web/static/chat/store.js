// @ts-check
import * as Vue from "vue";
import { when } from "../lib/format.js";
import { download } from "../lib/files.js";
import * as history from "./history.js";
import * as replies from "./replies.js";
import { forget as forgetTools } from "./tools/index.js";

// Les CONVERSATIONS : un magasin partagé, lu par le chat (ChatPanel) ET par
// le menu latéral de la page (App.vue), qui en affiche la liste. Gardées
// par le proxy, une liste par compte connecté (chat/history.js).
export const ChatStore = (() => {
  const { reactive, computed, watch, toRaw } = Vue;
  const state = reactive({
    key: "", convs: [], currentId: null,
    listing: false,                 // la première page du menu arrive du proxy
    more: null,                     // la page suivante (son décalage), null : tout est là
    loadingMore: false,
    total: 0,                       // les conversations gardées par le proxy
    loadError: "",                  // la conversation affichée n'a pas pu être lue
    searching: false,               // la recherche du proxy est en cours
    found: [],                      // les ids qu'elle a trouvés
    confirming: null,               // id de la conversation à supprimer
    renaming: null, renameText: "",
    storageWarning: "",
    pins: {},                       // id → vrai : épinglée (tenu par le proxy, hors du document)
    copying: false,                 // une copie est demandée
    conflicts: {},                  // id → vrai : modifiée ailleurs, enregistrement suspendu
    query: "",                      // la recherche du menu latéral
  });
  // Ce qu'une conversation neuve reçoit (modèle, outils) : posé par le chat,
  // qui connaît le catalogue et la session.
  let defaults = () => ({ model: "", tools: [] });
  // Ce que le chat règle sur une conversation lue du proxy.
  /** @type {(conv: any) => void} */
  let prepare = () => {};
  const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  // Le menu tient des RÉSUMÉS (`stub` : id, titre, dates, `count` messages),
  // lus par pages ; une conversation n'arrive entière qu'ouverte.
  const count = (c) => (c.stub ? c.count : c.messages.length);
  const latest = (/** @type {any} */ a, /** @type {any} */ b) => b.updated - a.updated;
  const sorted = computed(() => [...state.convs].sort((a, b) =>
    Number(!!state.pins[b.id]) - Number(!!state.pins[a.id]) || latest(a, b)));
  // Celle à afficher quand rien n'est choisi : la plus récente, épinglée ou non.
  const newest = () => ([...state.convs].sort(latest)[0] || { id: null }).id;
  const current = computed(() => {
    const c = state.convs.find((x) => x.id === state.currentId);
    return c && !c.stub ? c : null;
  });
  // Est-elle encore là ? Ni supprimée ou quittée, ni remplacée par la
  // version du proxy : sinon, plus rien ne s'y écrit.
  const holds = (/** @type {any} */ c) => state.convs.includes(c);
  // La conversation affichée, encore un résumé : elle arrive.
  const pending = computed(() => state.convs.find((c) => c.id === state.currentId && c.stub) || null);
  // La recherche : chaque mot, sans casse ni accents, dans le titre ou
  // le texte d'un message ; celles que le menu n'a pas encore lues, le
  // proxy les cherche (state.found). La conversation affichée reste listée.
  const fold = (t) => String(t || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const words = computed(() => fold(state.query).split(/\s+/).filter(Boolean));
  function matches(c) {
    if (!words.value.length || state.found.includes(c.id)) return true;
    const text = fold(c.title + (c.stub ? "" : "\n" + c.messages.map((m) => m.content).join("\n")));
    return words.value.every((w) => text.includes(w));
  }
  const filtered = computed(() => sorted.value.filter((c) => c.id === state.currentId || matches(c)));

  // L'historique du COMPTE connecté, gardé par le proxy (chat/history.js).
  // Rien n'est relu si c'est déjà le sien. `ready` : la première page du
  // menu et la conversation affichée sont là.
  let ready = Promise.resolve();
  const saved = new Map();          // id → le JSON envoyé en dernier
  // id → la révision du proxy sur laquelle s'appuie la conversation
  // (conversations.py) : un enregistrement sur une révision dépassée — un
  // autre onglet l'a remplacée — est refusé (409) au lieu d'écraser.
  const revs = new Map();
  let wanted = null;                // l'id de l'adresse (#chat/<id>), avant la liste

  // Des résumés ajoutés au menu ; une conversation déjà là ne change pas.
  function merge(list) {
    for (const { pinned, ...s } of list) {
      state.pins[s.id] = !!pinned;
      const c = state.convs.find((x) => x.id === s.id);
      if (!c) state.convs.push({ ...s, stub: true });
      else if (c.stub) Object.assign(c, s);
    }
  }
  // Une conversation entière, à la place de son résumé.
  function adopt(doc) {
    if (Number.isInteger(doc.rev)) revs.set(doc.id, doc.rev);
    delete doc.rev;                 // tenue à part, pas dans le document
    // Ce que `prepare` complète (réglages par défaut, réponse interrompue)
    // n'est pas une modification : rien ne repart pour lui seul — un
    // onglet qui ne fait que LIRE n'écrase pas celui qui écrit.
    prepare(doc);
    saved.set(doc.id, JSON.stringify(doc));
    const i = state.convs.findIndex((c) => c.id === doc.id);
    if (i < 0) state.convs.push(doc);
    else if (state.convs[i].stub) state.convs.splice(i, 1, doc);
    return state.convs.find((c) => c.id === doc.id);
  }
  // La conversation `id` entière (lue du proxy si besoin) ; null : inconnue.
  const inflight = new Map();
  function full(id) {
    const c = state.convs.find((x) => x.id === id);
    if (c && !c.stub) return Promise.resolve(c);
    if (!inflight.has(id)) {
      const key = state.key;
      inflight.set(id, history.one(id).then((doc) => {
        if (state.key !== key) return null;
        return doc ? adopt(doc) : null;
      }).finally(() => inflight.delete(id)));
    }
    return inflight.get(id);
  }
  // La conversation affichée, si ce n'est qu'un résumé : lue.
  async function fetchCurrent() {
    const id = state.currentId;
    if (!pending.value) return;
    state.loadError = "";
    try {
      if (await full(id)) return;
      // Supprimée ailleurs entre-temps.
      state.convs = state.convs.filter((c) => c.id !== id);
      if (state.currentId === id) {
        state.currentId = newest();
        if (!state.currentId) newConv();
      }
    } catch (e) {
      if (state.currentId === id) state.loadError = "Conversation illisible : " + e.message;
    }
  }
  watch(() => state.currentId, fetchCurrent);

  function open(client) {
    const key = client || "open";
    if (state.key === key) return ready;
    // Une conversation commencée avant (pas encore gardée) reste ; celles
    // d'un autre compte partent.
    state.convs = state.convs.filter((c) => !c.stub && !saved.has(c.id));
    state.key = key;
    state.listing = true;
    saved.clear();
    revs.clear();
    state.conflicts = {};
    failures.clear();
    state.pins = {};
    history.forgetCache();
    // La conversation de l'adresse est lue EN MÊME TEMPS que la première
    // page du menu : elle peut être bien plus loin dans la liste.
    const first = wanted;
    wanted = null;
    ready = Promise.all([history.page(0), first ? history.one(first).catch(() => null) : null])
      .then(([page, doc]) => {
        if (state.key !== key) return;
        merge(page.list);
        state.more = page.next;
        state.total = page.total;
        if (doc) state.currentId = adopt(doc).id;
        else if (!state.currentId && state.convs.length) state.currentId = newest();
        state.storageWarning = "";
        return fetchCurrent();
      }).catch((e) => {
        state.storageWarning = "Historique indisponible : " + e.message;
      }).finally(() => { state.listing = false; });
    return ready;
  }

  // Une ligne de moins avant la page suivante (supprimée, désépinglée) :
  // elle commence une ligne plus tôt, plutôt que d'en sauter une.
  const oneLess = () => { if (state.more) state.more--; };
  // La page suivante du menu (au bout de la liste).
  async function loadMore() {
    if (state.more === null || state.loadingMore || state.listing) return;
    const key = state.key;
    state.loadingMore = true;
    try {
      const page = await history.page(state.more);
      if (state.key !== key) return;
      merge(page.list);
      state.more = page.next;
      state.total = page.total;
    } catch (e) {
      state.storageWarning = "Liste des conversations incomplète : " + e.message;
    } finally { state.loadingMore = false; }
  }

  // La recherche du menu, aussi chez le proxy (les conversations pas encore
  // lues), un peu après la frappe.
  let searchTimer = null, searchSeq = 0;
  watch(() => state.query, (q) => {
    clearTimeout(searchTimer);
    const seq = ++searchSeq;
    state.found = [];
    state.searching = !!q.trim() && !!state.key;
    if (!state.searching) return;
    searchTimer = setTimeout(async () => {
      try {
        const list = await history.search(q.trim());
        if (seq !== searchSeq) return;
        merge(list);
        state.found = list.map((c) => c.id);
      } catch { /* la recherche locale reste */ }
      finally { if (seq === searchSeq) state.searching = false; }
    }, 300);
  });

  // Enregistrement différé : un flux modifie le message des dizaines de
  // fois par seconde, le proxy n'a besoin que d'un état de temps en
  // temps — toutes les SAVE_MS, STREAM_SAVE_MS pendant un flux (chaque
  // enregistrement sérialise et envoie le document entier). Seules
  // partent les conversations qui ont changé — jamais une conversation
  // incognito, ni une conversation encore vide, ni une conversation en
  // conflit (state.conflicts : l'utilisateur choisit).
  const SAVE_MS = 1000, STREAM_SAVE_MS = 5000;
  let saveTimer = null;
  /** La tournée d'enregistrement en cours. @type {Promise<void> | null} */
  let running = null;
  let again = false;                  // demandée pendant une tournée : un tour de plus
  /** Les envois en vol, par conversation. @type {Map<string, Promise<void>>} */
  const sending = new Map();
  /** L'enregistrement refusé, par conversation : retenté à chaque tournée,
   * oublié quand il n'y a plus rien à enregistrer d'elle. @type {Map<string, string>} */
  const failures = new Map();
  // `forced` : une conversation encore vide à enregistrer quand même (saveNow).
  const forced = new Set();
  const kept = (c) => !c.stub && !c.incognito && (c.messages.length || forced.has(c.id));
  const due = (/** @type {any} */ c) => kept(c) && holds(c) && !state.conflicts[c.id]
    && saved.get(c.id) !== JSON.stringify(c);
  // Une tournée à la fois, une conversation après l'autre ; finie quand tout
  // ce qui avait changé à l'appel est parti.
  function persist() {
    clearTimeout(saveTimer);
    saveTimer = null;
    again = true;
    running ??= Promise.resolve().then(rounds);
    return running;
  }
  async function rounds() {
    try {
      while (again) {
        again = false;
        const all = toRaw(state.convs).filter(due);
        for (const id of failures.keys()) if (!all.some((c) => c.id === id)) failures.delete(id);
        warn();
        for (const c of all) {
          await sending.get(c.id);
          if (due(c)) await save(c);
        }
      }
    } finally { running = null; }
  }
  // La page se ferme : toutes partent ensemble, sans attendre celle qui est
  // en vol ; si la page reste, une tournée reprend ce qui a changé depuis.
  function flush() {
    if (!saveTimer && !running) return;
    for (const c of toRaw(state.convs).filter(due)) if (!sending.has(c.id)) save(c, true);
    persist();
  }
  const warn = () => { state.storageWarning = [...failures.values()].join(" "); };
  // L'envoi d'une conversation ; ce qui l'empêche est affiché.
  function save(/** @type {any} */ c, keepalive = false) {
    const sent = send(c, keepalive).finally(() => {
      sending.delete(c.id);
      warn();
    });
    sending.set(c.id, sent);
    return sent;
  }
  async function send(/** @type {any} */ c, /** @type {boolean} */ keepalive) {
    failures.delete(c.id);
    try {
      const r = await history.save(c, { rev: revs.has(c.id) ? revs.get(c.id) : null, keepalive });
      if (!holds(c)) return;          // supprimée ou relue pendant l'envoi
      saved.set(c.id, r.text);
      if (r.rev !== null) revs.set(c.id, r.rev);
    } catch (e) {
      if (!holds(c)) return;
      if (e.status !== 409) failures.set(c.id, `« ${c.title} » n'est pas enregistrée : ${e.message}`);
      else if (e.type === "task_running") {
        const lost = await taken(c);
        if (state.convs.some((x) => x.id === c.id)) replies.say(c.id, lost);
      }
      else state.conflicts[c.id] = true;
    }
  }
  // Une tâche longue écrit dans la conversation (ui/task_turn.py) : le
  // changement d'ici n'est pas gardé, la version du proxy revient — sauf le
  // titre, que le proxy laisse changer. Une réponse d'ici s'arrête. → ce qui
  // est perdu, en clair.
  async function taken(/** @type {any} */ c) {
    replies.stop(c.id);
    const lost = [];
    const before = saved.has(c.id) ? JSON.parse(saved.get(c.id)) : null;
    const renamed = before && c.title && c.title !== before.title;
    const only = renamed && JSON.stringify({ ...toRaw(c), title: before.title }) === saved.get(c.id);
    try {
      if (renamed) await history.retitle(c.id, c.title);
      if (!only) lost.push("Une tâche longue est en cours : la modification n'est pas gardée.");
    } catch (e) {
      lost.push("Titre non enregistré : " + e.message);
    }
    lost.push(await reload(c.id));
    return lost.filter(Boolean).join(" ");
  }
  // La conversation enregistrée tout de suite, même vide (une tâche longue
  // va y écrire) → sa révision ; l'échec remonte.
  async function saveNow(c) {
    forced.add(c.id);
    try {
      await persist();
    } finally { forced.delete(c.id); }
    if (saved.get(c.id) !== JSON.stringify(toRaw(c))) {
      const e = new Error(failures.get(c.id) || `« ${c.title} » n'est pas enregistrée.`);
      throw state.conflicts[c.id] ? Object.assign(e, { type: "conflict" }) : e;
    }
    return revs.get(c.id);
  }
  function schedule(ms) {
    if (!saveTimer) saveTimer = setTimeout(persist, ms);
  }
  watch(() => state.convs, () => schedule(replies.any() ? STREAM_SAVE_MS : SAVE_MS), { deep: true });
  // Une réponse qui commence (avec sa course, qu'une page rechargée relit)
  // ou qui finit part sans attendre le délai du flux.
  watch(() => state.convs.filter((c) => replies.busy(c.id)).map((c) => c.id).join(), () => {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; schedule(300); }
  });
  // La page quittée ou cachée : ce qui reste part tout de suite, en
  // `keepalive` (la requête survit à la fermeture de l'onglet).
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") flush();
  });

  // Les CONFLITS (state.conflicts) : une conversation enregistrée ailleurs
  // depuis qu'elle a été lue ici. Celui à trancher : la conversation
  // affichée d'abord. `reload` reprend la version du proxy (les changements
  // de cet onglet sont perdus), `overwrite` enregistre celle-ci par-dessus.
  const conflict = computed(() => {
    const c = [state.currentId, ...Object.keys(state.conflicts)].filter((id) => state.conflicts[id])
      .map((id) => state.convs.find((x) => x.id === id)).find(Boolean);
    return c ? { id: c.id, title: c.title } : null;
  });
  async function resolveConflict(choice) {
    const k = conflict.value;
    if (!k || replies.busy(k.id)) return;
    if (choice === "overwrite") {
      revs.delete(k.id);              // sans révision : pas de contrôle
      delete state.conflicts[k.id];
      return persist();
    }
    const unread = await reload(k.id);
    if (unread) state.storageWarning = unread;
    else delete state.conflicts[k.id];
  }
  // La version du proxy d'une conversation, à la place de celle d'ici → ce
  // qui l'a empêché, «» sinon.
  async function reload(id) {
    try {
      const doc = await history.one(id);
      const i = state.convs.findIndex((c) => c.id === id);
      if (!doc) {                   // supprimée : la conversation affichée reste (comme sync)
        if (i >= 0 && id !== state.currentId) state.convs.splice(i, 1);
        saved.delete(id); revs.delete(id);
        return "";
      }
      if (i < 0) return "";         // supprimée d'ici pendant la lecture
      state.convs.splice(i, 1, { ...doc, stub: true });   // remplacé par adopt
      adopt(doc);
      return "";
    } catch (e) {
      return "Conversation non relue : " + e.message;
    }
  }

  // Ce que le proxy a changé sans cet onglet (un message reçu par un
  // webhook, webhook_turn.py ; un autre appareil) : la première page du
  // menu relue — une conversation nouvelle y entre, une conversation
  // ouverte dont le proxy tient une révision plus récente est relue, si
  // rien d'ici n'attend d'être enregistré. Jamais celle où une réponse
  // s'écrit ici.
  let syncing = false;
  let pinned = 0;                    // les épingles changées d'ici : une liste lue avant est dépassée
  async function sync() {
    if (syncing || !state.key || state.listing || running || sending.size) return;
    syncing = true;
    const key = state.key, before = pinned;
    try {
      const page = await history.page(0);
      if (state.key !== key || pinned !== before) return;
      merge(page.list);
      // Les épinglées ouvrent la liste : toutes sont là dès qu'une autre suit.
      if (page.next === null || page.list.some((s) => !s.pinned)) {
        const pins = new Set(page.list.filter((s) => s.pinned).map((s) => s.id));
        for (const id in state.pins) state.pins[id] = pins.has(id);
      }
      state.total = page.total;
      for (const s of page.list) {
        const c = state.convs.find((x) => x.id === s.id);
        if (!c || c.stub || replies.busy(c.id) || !revs.has(c.id) || !(s.rev > revs.get(c.id))) continue;
        if (saved.get(c.id) !== JSON.stringify(toRaw(c)) || state.conflicts[c.id]) continue;
        const doc = await history.one(c.id);
        if (state.key !== key) return;
        if (replies.busy(c.id) || saved.get(c.id) !== JSON.stringify(toRaw(c))) continue;
        // Une réponse qu'un AUTRE onglet est en train d'écrire (ni finie, ni
        // menée par le proxy) : pas adoptée à mi-flux — prepare la croirait
        // interrompue. Elle le sera à sa révision suivante.
        const tail = doc && (doc.messages || [])[doc.messages.length - 1];
        if (tail && tail.role === "assistant" && tail.started && !tail.duration
            && !tail.error && !tail.serverTurn) continue;
        const i = state.convs.findIndex((x) => x.id === c.id);
        if (!doc) { if (i >= 0 && c.id !== state.currentId) state.convs.splice(i, 1); continue; }
        if (i >= 0) state.convs.splice(i, 1, { ...doc, stub: true });
        adopt(doc);
      }
    } catch { /* la prochaine fois */ }
    finally { syncing = false; }
  }

  function newConv(incognito = false) {
    // Une conversation vide (du même genre) est réutilisée plutôt que
    // dupliquée.
    const empty = state.convs.find((c) => !c.stub && !c.messages.length && !!c.incognito === incognito);
    if (empty) { state.currentId = empty.id; return; }
    // Les réglages de la conversation affichée sont repris — sauf ceux d'une
    // conversation créée par un webhook (son modèle, ses outils sont ceux du
    // webhook) : une nouvelle conversation part alors des réglages par défaut.
    const base = current.value && !current.value.webhook ? current.value : null;
    const fresh = defaults();
    const conv = {
      id: uid(), title: "Nouvelle conversation", created: Date.now(),
      updated: Date.now(), model: base ? base.model : fresh.model,
      system: base ? base.system : "", temperature: null,
      showReasoning: true, tools: base ? [...base.tools] : fresh.tools,
      reasoning: base ? (base.reasoning || "auto") : "auto",
      imageSize: base ? base.imageSize : undefined,
      imageCount: base ? base.imageCount || 1 : 1,
      imageSteps: base ? base.imageSteps || 0 : 0,
      imageLora: base ? base.imageLora || "" : "",
      imageAlone: base ? !!base.imageAlone : false,
      incognito, messages: [],
    };
    state.convs.unshift(conv);
    state.currentId = conv.id;
  }

  // Une conversation incognito qu'on quitte disparaît, avec sa réponse en
  // cours et ce que ses outils gardaient pour elle (un réveil programmé…).
  watch(() => state.currentId, (now, was) => {
    if (now) replies.seen(now);
    const left = state.convs.find((c) => c.id === was);
    if (left && left.incognito && now !== was) {
      state.convs = state.convs.filter((c) => c.id !== was);
      forget(was);
    }
  });

  // Une conversation qui n'est plus là : sa réponse, ce que ses outils gardaient.
  function forget(id) {
    replies.forget(id);
    forgetTools(id);
  }

  function select(id) {
    state.currentId = id;
    state.confirming = null;
  }

  // La conversation que nomme l'adresse : ouverte tout de suite si elle est
  // là, sinon dès que la liste arrive (introuvable : la plus récente).
  function want(id) {
    if (state.convs.some((c) => c.id === id)) return select(id);
    if (!state.key || state.listing) { wanted = id; return; }
    full(id).then((c) => { if (c) select(id); }).catch(() => {});
  }

  function remove(id) {
    if (state.confirming !== id) { state.confirming = id; return; }
    const gone = state.convs.find((c) => c.id === id);
    state.convs = state.convs.filter((c) => c.id !== id);
    forget(id);
    delete state.conflicts[id];
    delete state.pins[id];
    revs.delete(id);
    if (failures.delete(id)) warn();
    if (gone && !gone.incognito && (gone.stub || saved.has(id) || sending.has(id))) {
      if (gone.stub || saved.has(id)) { state.total = Math.max(0, state.total - 1); oneLess(); }
      saved.delete(id);
      // Après un enregistrement en cours, qui la recréerait.
      Promise.resolve(sending.get(id)).then(() => history.drop(id)).catch((e) => {
        state.storageWarning = "Suppression non enregistrée : " + e.message;
      });
    }
    state.confirming = null;
    if (state.currentId === id) {
      state.currentId = newest();
      if (!state.currentId) newConv();
    }
  }

  // Épingler en tête du menu, ou l'en retirer : chez le proxy tout de suite.
  async function pin(/** @type {any} */ c) {
    const on = !state.pins[c.id], key = state.key;
    try {
      // Connue du proxy suffit : ce qui s'y écrit encore ne compte pas.
      if (!c.stub && !saved.has(c.id)) await saveNow(c).catch((e) => { if (!saved.has(c.id)) throw e; });
      pinned++;
      await history.pin(c.id, on);
      pinned++;
      if (state.key !== key || !state.convs.some((x) => x.id === c.id)) return;
      state.pins[c.id] = on;
      if (!on) oneLess();
    } catch (e) {
      if (state.key === key) state.storageWarning = `« ${c.title} » n'est pas ${on ? "épinglée" : "désépinglée"} : ${e.message}`;
    }
  }

  // Une nouvelle conversation, copie de `c` jusqu'au message `until`
  // compris : affichée, sauf si une autre l'est entre-temps.
  async function duplicate(/** @type {any} */ c, /** @type {string} */ until) {
    if (state.copying) return;
    state.copying = true;
    const key = state.key;
    try {
      await saveNow(c);
      const made = await history.copy(c.id, until);
      if (state.key !== key) return;
      merge([made]);
      state.total++;
      if (state.currentId === c.id) state.currentId = made.id;
    } catch (e) {
      if (state.key === key) state.storageWarning = `« ${c.title} » n'est pas copiée : ${e.message}`;
    } finally { state.copying = false; }
  }

  function startRename(c) { state.renaming = c.id; state.renameText = c.title; }
  async function endRename(c) {
    if (state.renaming !== c.id) return;
    const t = state.renameText.trim();
    state.renaming = null;
    if (!t) return;
    c.title = t.slice(0, 120);
    // Un résumé : la conversation entière, pour que le titre soit gardé.
    if (c.stub) {
      try { const conv = await full(c.id); if (conv) conv.title = t.slice(0, 120); }
      catch (e) { state.storageWarning = "Titre non enregistré : " + e.message; }
    }
  }

  // Exporter : la conversation en Markdown, images comprises (data URL),
  // téléchargée par le navigateur. Le raisonnement n'y est pas.
  async function exportMd(c) {
    if (c.stub) c = await full(c.id);
    if (!c) return;
    const fence = (t) => "`".repeat(Math.max(3, ...(String(t).match(/`+/g) || [""]).map((b) => b.length + 1)));
    const out = [`# ${c.title}`, "", `*${new Date(c.created).toLocaleString("fr-FR")} · ${c.model}*`, ""];
    if (c.system && c.system.trim()) out.push("> Prompt système : " + c.system.trim().replace(/\n/g, "\n> "), "");
    for (const m of c.messages) {
      out.push(m.role === "user" ? "## Vous" : `## ${m.model || "Assistant"}`, "");
      for (const a of m.attachments || []) {
        if (a.kind === "image" && a.data) {
          const url = await history.dataUrl(a.data).catch(() => a.data);
          out.push(`![${a.name}](${url})`, "");
        }
        else if (a.kind === "text") { const f = fence(a.data); out.push(`\`${a.name}\``, "", f, a.data, f, ""); }
        else out.push(`*(${a.name} : ${a.kind === "image" ? "image absente" : "fichier joint"})*`, "");
      }
      if (m.content) out.push(m.content, "");
      if (m.error) out.push(`> Erreur : ${m.error}`, "");
      if ((m.sources || []).length) {
        out.push(...m.sources.map((x) => `- [${x.title || x.url}](${x.url})`), "");
      }
    }
    const name = (fold(c.title).replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "conversation") + ".md";
    download({ name, content: out.join("\n") }, "text/markdown;charset=utf-8");
  }


  return { state, sorted, filtered, matches, current, pending, conflict, holds, count, open, loadMore, fetchCurrent, full,
           newConv, persist, saveNow, reload, resolveConflict, sync, select, want, remove, pin, duplicate, startRename, endRename, exportMd, when, uid,
           setDefaults(fn) { defaults = fn; }, setPrepare(fn) { prepare = fn; } };
})();
