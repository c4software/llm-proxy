// @ts-check
/*
  La VM LINUX de la page (docs/linux.md) : le noyau Linux compilé en
  WebAssembly (unkernel) et une Alpine aarch64 en lecture seule
  (vendor/linux/linux.erofs, lue à la demande). Rien ne passe par le proxy,
  qui ne fait que servir ces fichiers : le code et les fichiers restent
  dans le navigateur.

  UNE MACHINE PAR COMPTE DANS CE NAVIGATEUR, gardée d'une session à
  l'autre : ses écritures (paquets installés, fichiers) vont au disque de
  données d'unkernel, dans IndexedDB, sous un nom tiré du compte. Elle tourne dans un Worker (vendor/linux/
  worker.js, la page reste fluide), le terminal xterm.js dans la page.
  Chaque conversation a son dossier, /conversations/<id> (sous /tmp pour
  une conversation incognito : rien n'en est gardé) ; /work y mène. La
  machine sert la conversation qui s'en sert (`owner`) : passer à une
  autre conversation déplace /work et ouvre un terminal neuf, sans
  redémarrer. Chaque opération (démarrer, tourner la machine, un script,
  un fichier) passe par une FILE (serial) : celle d'une conversation ne
  s'intercale pas dans celle d'une autre.

  Dès que le modèle se sert de la VM (run_shell, shell_read, shell_grep,
  shell_edit, shell_write), le panneau Terminal S'OUVRE s'il ne l'est pas
  (reveal) : l'utilisateur voit la machine, et les commandes du modèle
  s'y tapent.

  Deux accès à la même machine (vm.js, le pilote) :
    le modèle      run_shell → exec() : un programme sur des tubes, invisible ;
    l'utilisateur  le terminal du panneau : un bash sur un pty.

  Le DOSSIER ouvert dans la conversation (chat/workspace.js) se lit sous
  /folder, en lecture seule : les mêmes fichiers que pour folder_read. Pas
  tant que le réseau est ouvert (folderOf) : rien ne partirait d'un coup.

  Les PIÈCES JOINTES de la conversation sont dans /work sans être
  demandées (deposit) : copiées une fois, avant l'opération qui suit leur
  envoi.

  Le RÉSEAU est coupé, sauf si l'utilisateur l'ouvre pour la conversation
  (`conv.linuxNetwork`, bouton Réseau du panneau, après un avertissement)
  et que son compte a le RELAIS du proxy ([ui].linux_relay,
  POST /ui/linux/relay : un WebSocket Wisp, de vraies connexions TCP vers
  Internet — ui/linux_relay.py). Changer d'avis redémarre la machine.
*/
import * as Vue from "vue";
import * as sqlbase from "./sqlbase.js";
import { vendorFetch, vendorUrl, imageUrl } from "./vendor.js";
import { attachments } from "./files.js";
import { sources } from "../../workspace.js";
import { uuid } from "../../../lib/uuid.js";

/** L'état montré par le panneau et l'outil.
 * status : off | loading (téléchargement) | starting | ready | failed */
export const vm = Vue.reactive({ status: "off", owner: "", error: "", busy: false, typing: false, note: "",
                                  network: false,
                                  relay: false,      // le compte a le relais (/ui/session)
                                  account: "" });    // à qui est la machine : le compte, ou la clé (ChatPanel)

// localStorage, par disque : les dossiers à effacer au prochain démarrage gardé.
const forgottenKey = (/** @type {string} */ disk) => `${disk}-forget`;
function forgotten(/** @type {string} */ disk) {
  try {
    const dirs = JSON.parse(localStorage.getItem(forgottenKey(disk)) || "[]");
    return /** @type {string[]} */ (Array.isArray(dirs) ? dirs.filter((d) => typeof d === "string") : []);
  } catch {
    return [];                       // pas de localStorage, ou une liste illisible
  }
}
function safe(/** @type {string} */ id) {
  const s = String(id || "").replace(/[^A-Za-z0-9_-]/g, "");
  if (!s) throw new Error("conversation sans identifiant");
  return s;
}
// Le dossier d'une conversation ; en mémoire (/tmp) pour une incognito.
const dirOf = (/** @type {any} */ conv) => `${conv.incognito ? "/tmp" : ""}/conversations/${safe(conv.id)}`;
// Le relevé de ses pièces jointes déjà copiées (nom, message) : à côté du
// dossier, hors de portée d'un nettoyage de /work.
const placedOf = (/** @type {any} */ conv) => `${dirOf(conv)}.attachments`;
const wantsNetwork = (/** @type {any} */ conv) => !!conv.linuxNetwork && vm.relay;

/** @type {(conv: any) => any} */
let folders = () => null;
/** D'où vient le dossier ouvert d'une conversation (ChatPanel) : conv → le
 * dossier de workspace.js, ou rien. @param {(conv: any) => any} fn */
export function setFolders(fn) { folders = fn; }
/** Le dossier que la VM montre pour `conv`, ou null. @param {any} conv */
export const folderOf = (conv) => (wantsNetwork(conv) ? null : folders(conv) || null);

// Le nom du disque de la machine (et de son verrou entre onglets) : un
// condensé du compte — pas son adresse en clair.
async function diskName() {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`llm-proxy-linux\0${vm.account}`));
  return "llm-proxy-linux-" + Array.from(new Uint8Array(digest).subarray(0, 8), (b) => b.toString(16).padStart(2, "0")).join("");
}

// La FILE des opérations : une à la fois, de bout en bout.
/** @type {Promise<unknown>} */
let chain = Promise.resolve();
/** @template T @param {() => Promise<T>} fn @returns {Promise<T>} */
function serial(fn) {
  const run = chain.then(fn);
  chain = run.catch(() => {});
  return run;
}

// Les couleurs du terminal : celles de la page (dashboard.css).
function theme() {
  const css = getComputedStyle(document.documentElement);
  const v = (/** @type {string} */ n, /** @type {string} */ d) => css.getPropertyValue(n).trim() || d;
  return { background: v("--panel", "#fffefb"), foreground: v("--ink", "#191919"), cursor: v("--accent", "#d97757"),
           selectionBackground: v("--accent-soft", "#f4e2da") };
}
const FONT = 'ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, monospace';

// ── le terminal (xterm.js), créé une fois ───────────────────────────────
/** @type {any} */
let term = null;
/** @type {any} */
let fit = null;
/** @type {HTMLDivElement | null} */
let termEl = null;
/** @type {Promise<void> | null} */
let terminalReady = null;

function terminal() {
  if (!terminalReady) {
    terminalReady = (async () => {
      const [X, css] = await Promise.all([import(/* @vite-ignore */ await vendorUrl("xterm.js")), vendorFetch("xterm.css", "text")]);
      const style = document.createElement("style");
      style.textContent = css;
      document.head.append(style);
      termEl = document.createElement("div");
      termEl.className = "linux-xterm";
      park();
      term = new X.Terminal({ fontFamily: FONT, fontSize: 13, theme: theme(), cursorBlink: true, scrollback: 5000 });
      fit = new X.FitAddon();
      term.loadAddon(fit);
      term.open(termEl);
      term.onData((/** @type {string} */ s) => { if (turning) return; if (worker) worker.postMessage({ op: "type", data: s }); else early += s; });
      term.onResize((/** @type {{cols: number, rows: number}} */ { cols, rows }) => { if (worker) worker.postMessage({ op: "resize", cols, rows }); });
      new ResizeObserver(() => { if (slot) try { fit.fit(); } catch { /* caché */ } }).observe(termEl);
    })();
    terminalReady.catch(() => { terminalReady = null; });
  }
  return terminalReady;
}

// ── le Worker ───────────────────────────────────────────────────────────
/** @type {Worker | null} */
let worker = null;
let running = "";                    // le disque de la machine démarrée
/** Le dossier que la machine montre sous /folder. @type {{ws: any, rev: number}} */
let shown = { ws: null, rev: 0 };
let persistent = false;              // elle est gardée (sinon : en mémoire, un autre onglet la garde)
/** Les conversations dont /work n'est qu'en mémoire : un redémarrage l'efface. @type {Set<string>} */
const volatile = new Set();
let turning = false;                 // le terminal passe d'une conversation à une autre
let early = "";                      // les frappes d'avant le Worker
/** @type {Map<string, {resolve: Function, reject: Function}>} */
const calls = new Map();
/** Le démarrage en cours : teardown le fait échouer. @type {{resolve: Function, reject: Function} | null} */
let booting = null;
let generation = 0;                  // chaque arrêt en ouvre une nouvelle : ce qui a commencé avant s'arrête
/** Lève `message` si la machine a été arrêtée depuis. @param {string} message */
function guard(message) {
  const gen = generation;
  return () => { if (gen !== generation) throw new Error(message); };
}

// La machine en échec : son Worker s'arrête et rend son verrou.
function fail(/** @type {string} */ error) {
  generation++;
  if (worker) worker.terminate();
  worker = null;
  running = "";
  shown = { ws: null, rev: 0 };
  volatile.clear();
  vm.status = "failed";
  vm.error = error;
  vm.owner = "";
  vm.busy = false;
  for (const c of calls.values()) c.reject(new Error(error));
  calls.clear();
}

/** Une méthode du pilote (vm.js), dans le Worker.
 * @param {string} method @param {...any} args @returns {Promise<any>} */
function call(method, ...args) {
  return new Promise((resolve, reject) => {
    if (!worker || vm.status !== "ready") { reject(new Error("la VM n'est pas démarrée")); return; }
    const id = uuid();
    calls.set(id, { resolve, reject });
    worker.postMessage({ op: "call", id, method, args });
  });
}

// L'adresse du relais Wisp du proxy (un jeton de 24 h, pour cette VM),
// ou « » : le relais a refusé (la VM reste sans réseau).
async function relayUrl() {
  try {
    const r = await fetch("/ui/linux/relay", { method: "POST" });
    if (!r.ok) return "";
    const { path } = await r.json();
    return (location.protocol === "https:" ? "wss://" : "ws://") + location.host + path;
  } catch {
    return "";
  }
}

function onMessage(/** @type {Worker} */ w, /** @type {any} */ d) {
  if (w !== worker) return;
  if (d.op === "console") term.write(d.bytes);
  else if (d.op === "reply") {
    const c = calls.get(d.id);
    calls.delete(d.id);
    if (c) { if (d.ok) c.resolve(d.value); else c.reject(new Error(d.error)); }
  } else if (d.op === "started") {
    persistent = !!d.persistent;
    if (!persistent) vm.note = `machine en mémoire seulement, rien n'en sera gardé${d.notice ? ` (${d.notice})` : ""}`;
    if (booting) booting.resolve(null);
  } else if (d.op === "fatal") {
    if (booting) booting.reject(new Error(d.error));
    else fail(d.error);
  } else if (d.op === "note") {
    vm.note = d.text;
  }
}

// Démarrer la machine `disk` pour `conv` : /work → son dossier.
async function start(/** @type {any} */ conv, /** @type {string} */ disk) {
  const stopped = guard("VM arrêtée pendant son démarrage");
  vm.status = "loading";
  vm.error = "";
  vm.note = "";
  vm.network = wantsNetwork(conv);
  const manifest = await vendorFetch("linux/manifest.json", "text").then(JSON.parse).catch((e) => {
    throw new Error(`VM Linux absente de ce serveur (${e.message}) : elle est construite par `
      + "proxy/linux/build.sh, ce que fait l'image Docker");
  });
  const dir = manifest.sdk.slice(0, manifest.sdk.lastIndexOf("/") + 1);
  const [sdk, kernel, driver, script, distro, relay] = await Promise.all([vendorUrl(`linux/${manifest.sdk}`),
    vendorUrl(`linux/${dir}unkernel.wasm`), vendorUrl("linux/vm.js"), vendorUrl("linux/worker.js"), imageUrl("linux/linux.erofs"),
    vm.network ? relayUrl() : "", terminal()]);
  if (vm.network && !relay) vm.note = "réseau indisponible : le relais du proxy a refusé";
  stopped();
  vm.status = "starting";
  term.reset();                      // une machine neuve : l'écran de la précédente s'efface
  const w = worker = new Worker(script, { type: "module" });
  w.onmessage = (e) => onMessage(w, e.data || {});
  w.onerror = (err) => {
    err.preventDefault();
    if (worker !== w) return;
    const error = String(err.message || "erreur de la VM");
    if (booting) booting.reject(new Error(error)); else fail(error);
  };
  try {
    await new Promise((resolve, reject) => {
      booting = { resolve, reject };
      w.postMessage({ op: "start", sdk, kernel, driver, distro, relay, disk, dir: dirOf(conv), ephemeral: !!conv.incognito,
                      cols: term.cols, rows: term.rows });
      if (early) { w.postMessage({ op: "type", data: early }); early = ""; }
    });
  } finally {
    booting = null;
  }
  stopped();
  vm.status = "ready";
  vm.owner = conv.id;
  running = disk;
  await forgetPending(disk).catch((e) => { vm.note = `dossiers à effacer : ${e.message}`; });
  await migrate(conv);
}

// Les dossiers des conversations supprimées pendant que la machine gardée
// était arrêtée.
async function forgetPending(/** @type {string} */ disk) {
  const dirs = forgotten(disk);
  if (!persistent || !dirs.length) return;
  await call("remove", dirs);
  await call("sync");
  // Ceux qui se sont ajoutés pendant ce temps restent dans la liste.
  const left = forgotten(disk).filter((d) => !dirs.includes(d));
  if (left.length) localStorage.setItem(forgottenKey(disk), JSON.stringify(left));
  else localStorage.removeItem(forgottenKey(disk));
}

// Migration, une fois par conversation : le /work d'avant la machine
// persistante, gardé en tar.gz dans IndexedDB (sqlbase, « linux:<id> »),
// passe dans le dossier de la conversation — sur la machine gardée
// seulement.
async function migrate(/** @type {any} */ conv) {
  if (!persistent || !conv.id || conv.incognito) return;
  const old = await sqlbase.load(`linux:${conv.id}`).catch(() => null);
  if (!old || !old.length) return;
  try {
    await call("restore", old);
    await call("sync");
    await sqlbase.drop(`linux:${conv.id}`);
  } catch (e) {
    // L'ancienne archive reste : la machine démarre quand même.
    vm.note = `l'ancien /work n'a pas pu être repris : ${/** @type {Error} */ (e).message}`;
  }
}

// Arrêter la machine (ses écritures poussées avant : sync).
function teardown() {
  generation++;
  if (booting) booting.reject(new Error("VM arrêtée pendant son démarrage"));
  if (worker) worker.terminate();
  worker = null;
  running = "";
  shown = { ws: null, rev: 0 };
  volatile.clear();
  for (const c of calls.values()) c.reject(new Error("VM arrêtée"));
  calls.clear();
  vm.status = "off";
  vm.owner = "";
  vm.busy = false;
}

const sync = () => call("sync").catch(() => {});

// /folder → le dossier ouvert de `conv`, s'il a changé ; rien si CETTE
// machine a le réseau, même coupé depuis (elle redémarrera au prochain tour
// de la file). En échec, la machine sert sans lui ; avec celui d'une autre
// conversation, elle s'arrête : la prochaine est neuve.
async function share(/** @type {any} */ conv) {
  const ws = vm.network ? null : folderOf(conv);
  if (ws === shown.ws && (!ws || ws.rev === shown.rev)) return;
  const next = { ws, rev: ws ? ws.rev : 0 };
  try {
    await call("folder", ws ? sources(ws) : new Map());
    shown = next;
  } catch (e) {
    if (shown.ws && shown.ws !== ws) { teardown(); throw e; }
    vm.note = `dossier ouvert absent de la VM : ${/** @type {Error} */ (e).message}`;
  }
}

// Les pièces jointes de `conv` → /work, chacune une fois : ce qui y a été
// changé ou effacé depuis le reste ; le même nom joint de nouveau remplace
// le fichier. Une copie en échec sera refaite à la prochaine opération.
const ABSENT = "pièces jointes non copiées dans /work : ";
async function deposit(/** @type {any} */ conv) {
  const files = attachments(conv);
  const note = (/** @type {string} */ text) => { if (text || vm.note.startsWith(ABSENT)) vm.note = text && ABSENT + text; };
  if (!files.length) return note("");
  const alive = guard("VM arrêtée");
  /** @type {Map<string, string>} */
  let placed = new Map();
  try {
    const r = await call("readFiles", placedOf(conv), { maxFiles: 1 });
    placed = new Map(JSON.parse(new TextDecoder().decode(r.outputs[0].bytes)));
  } catch (e) {
    alive();
    // Relevé illisible (pas absent) : tout recopier écraserait ce qui a changé.
    if (!/n’existe pas/.test(/** @type {Error} */ (e).message)) return note("leur relevé est illisible ; « Repartir de zéro » les recopie");
  }
  const fresh = files.filter((f) => placed.get(f.name) !== f.from);
  const missing = [];
  for (const f of fresh) {
    alive();
    try {
      await call("writeFile", `/work/${f.name}`, await f.bytes());
      placed.set(f.name, f.from);
    } catch (e) {
      missing.push(`« ${f.name} » (${/** @type {Error} */ (e).message})`);
    }
  }
  alive();
  note(missing.join(", "));
  if (missing.length === fresh.length) return;
  await call("writeFile", placedOf(conv), new TextEncoder().encode(JSON.stringify([...placed])));
  sync();
}

// Avant un redémarrage pour `conv` : refusé s'il effaçait les fichiers d'une
// autre conversation du compte.
function spare(/** @type {any} */ conv, /** @type {string} */ disk) {
  if (running !== disk || ![...volatile].some((id) => id !== conv.id)) return;
  throw new Error("la VM garde en mémoire les fichiers d'une autre conversation : la redémarrer les effacerait. "
    + "L'utilisateur peut l'arrêter depuis le Terminal de cette conversation");
}

// La machine du compte, démarrée et tournée vers `conv` (dans la file).
async function turn(/** @type {any} */ conv) {
  const disk = await diskName();
  if (vm.status === "failed") teardown();
  // Un autre compte, ou le réseau changé pour cette conversation : la machine redémarre.
  if (worker && (running !== disk || vm.network !== wantsNetwork(conv))) {
    spare(conv, disk);
    await sync();
    teardown();
  }
  if (!worker) {
    const gen = generation;
    await start(conv, disk).catch((e) => {
      if (gen === generation) fail(e.message);    // arrêtée entre-temps (teardown) : pas un échec
      throw e;
    });
  } else if (vm.owner !== conv.id) {
    turning = true;                  // une frappe n'y arrive pas : elle visait l'autre
    try {
      term.reset();                  // le terminal neuf d'une autre conversation
      await call("open", dirOf(conv), { cols: term.cols, rows: term.rows, ephemeral: !!conv.incognito });
      vm.owner = conv.id;
    } finally { turning = false; }
    await migrate(conv);
  }
  if (conv.incognito || !persistent) volatile.add(conv.id);
  await share(conv);
}

// La même, avec ses pièces jointes.
async function ensure(/** @type {any} */ conv) {
  await turn(conv);
  await deposit(conv);
}

/** La machine, démarrée et tournée vers cette conversation. @param {any} conv */
export const use = (conv) => serial(() => ensure(conv));

// Comment ouvrir le panneau Terminal (ChatPanel) : rend vrai s'il l'a
// ouvert (la conversation est celle affichée).
let opener = (/** @type {any} */ conv) => false;
/** @param {(conv: any) => boolean} fn */
export function setOpener(fn) { opener = fn; }

/** Le modèle se sert de la VM de `conv` : le panneau Terminal s'ouvre
 * s'il ne l'est pas (la conversation affichée). @param {any} conv */
async function reveal(conv) {
  if (slot || !opener(conv)) return;
  for (let i = 0; i < 20 && !slot; i++) await new Promise((r) => setTimeout(r, 25));
}

/** Le terminal de `conv` est-il sous les yeux de l'utilisateur (panneau
 * ouvert sur sa conversation, machine démarrée) ? @param {any} conv */
export const visible = (conv) => !!slot && !!worker && vm.owner === conv.id && vm.status === "ready";

const MAX_TYPED = 6000;              // caractères d'un script tapé dans le terminal

/**
 * Un script du modèle (run_shell), dans la VM de `conv`. Panneau ouvert
 * (visible) : il est TAPÉ dans le terminal de l'utilisateur (typeExec) —
 * une ligne telle quelle, un script de plusieurs lignes en un bloc
 * `( … )` (bash l'affiche ligne à ligne, l'exécute d'un coup ; un sous-
 * shell : son `exit` ou son `cd` ne touchent pas celui de l'utilisateur).
 * Le canal invisible sinon : `terminal: false`, un terminal pas libre
 * (une commande en cours, une ligne entamée), un script de plus de
 * MAX_TYPED caractères ou avec des tabulations (tapées, elles complètent).
 * Rend aussi `terminal` (tapé), `running` (toujours en cours dans le
 * terminal), `busy` (terminal pas libre), `long` (trop long pour lui).
 * @param {any} conv @param {string} script @param {any} opts
 * @returns {Promise<{log: Uint8Array, exitCode: number, outputs: {name: string, bytes: Uint8Array}[],
 *   terminal?: boolean, running?: boolean, busy?: boolean, long?: boolean}>}
 */
export function exec(conv, script, opts) {
  return serial(async () => {
    await reveal(conv);
    await ensure(conv);
    vm.busy = true;
    try {
      const line = script.trim();
      const typed = line.includes("\n") ? `(\n${line}\n)` : line;
      if (opts.terminal === false || !visible(conv) || !line) return await call("exec", script, opts);
      if (typed.length > MAX_TYPED || typed.includes("\t")) return { ...(await call("exec", script, opts)), long: true };
      // Les fichiers fournis et le repère de /out d'abord, par le canal ; puis
      // la commande, tapée ; puis ce qu'elle a écrit sous /out depuis le repère.
      const mark = uuid().replace(/-/g, "").slice(0, 12);
      await call("exec", ":", { timeout: 60, inputs: opts.inputs || [], mark });
      vm.typing = true;
      let r;
      try { r = await call("typeExec", typed, { timeout: opts.timeout }); } finally { vm.typing = false; }
      if (r.busy) return { ...(await call("exec", script, { ...opts, inputs: [] })), busy: true };
      const o = opts.out ? await call("exec", ":", { timeout: 60, out: true, mark }) : { outputs: [] };
      return { ...r, outputs: o.outputs, terminal: true };
    } finally {
      vm.busy = false;
      sync();
    }
  });
}

// ── les fichiers de la VM (shell_read, shell_grep, shell_edit, shell_write) ──
const MAX_TEXT = 2_000_000;          // octets d'un fichier lu ou écrit
/** Un chemin du modèle : absolu, ou relatif à /work. @param {string} path */
export const absolute = (path) => {
  const p = String(path || "").trim() || ".";
  return (p.startsWith("/") ? p : `/work/${p}`).replace(/\/\.?(?=\/|$)/g, "").replace(/\/+/g, "/") || "/";
};
const isText = (/** @type {Uint8Array} */ b) => !b.subarray(0, 8192).includes(0);

/** Le texte d'un fichier de la VM de `conv` ; lève une Error lisible
 * (absent, dossier, binaire, trop gros). @param {any} conv @param {string} path */
export function readFile(conv, path) {
  return serial(async () => {
    await reveal(conv);
    await ensure(conv);
    const f = absolute(path);
    const files = await call("readFiles", f, { maxFiles: 1, maxSize: MAX_TEXT }).then((r) => r.outputs);
    const file = files.find((/** @type {any} */ x) => x.name === f);
    if (!file) throw new Error(`« ${f} » est un dossier`);
    if (!isText(file.bytes)) throw new Error(`« ${f} » est un fichier binaire`);
    return new TextDecoder().decode(file.bytes);
  });
}

/** Les fichiers texte sous `path` (un fichier, ou un dossier : récursif,
 * cachés exclus) → [{name, text}]. @param {any} conv @param {string} path */
export function readTexts(conv, path) {
  return serial(async () => {
    await reveal(conv);
    await ensure(conv);
    const r = await call("readFiles", absolute(path));
    return r.outputs.filter((/** @type {any} */ f) => isText(f.bytes))
      .map((/** @type {any} */ f) => ({ name: f.name, text: new TextDecoder().decode(f.bytes) }));
  });
}

/** Écrire `text` dans un fichier de la VM de `conv` (ses dossiers créés ;
 * un fichier existant garde ses droits). @param {any} conv @param {string} path @param {string} text */
export function writeFile(conv, path, text) {
  return serial(async () => {
    await reveal(conv);
    await ensure(conv);
    const f = absolute(path);
    const bytes = new TextEncoder().encode(text);
    if (bytes.length > MAX_TEXT) throw new Error(`plus de ${MAX_TEXT / 1e6} Mo`);
    await call("writeFile", f, bytes);
    sync();
    return { path: f, bytes: bytes.length, lines: text.split("\n").length };
  });
}

/** Redémarrer la machine pour `conv` ; `wipe` : vider d'abord son /work.
 * @param {any} conv @param {{wipe?: boolean}} [o] */
export function restart(conv, { wipe = false } = {}) {
  return serial(async () => {
    const fresh = !worker;           // arrêtée : la démarrer suffit
    spare(conv, await diskName());
    await turn(conv);
    if (wipe) {
      await call("empty", dirOf(conv));
      await call("remove", [placedOf(conv)]);
    }
    await sync();
    if (!fresh) teardown();
    await ensure(conv);              // /work vidé : ses pièces jointes y reviennent
  });
}

/** Ouvrir ou couper le réseau de la VM de `conv` (gardé avec la
 * conversation) ; démarrée, elle redémarre — refusé, le réglage revient.
 * @param {any} conv @param {boolean} on */
export async function setNetwork(conv, on) {
  const was = conv.linuxNetwork;
  conv.linuxNetwork = !!on;
  try {
    await follow(conv);
  } catch (e) {
    conv.linuxNetwork = was;
    throw e;
  }
}

/** La machine, si elle sert `conv`, suit ce qui vient d'y changer (réseau,
 * dossier ouvert). @param {any} conv */
export function follow(conv) {
  return serial(async () => { if (worker && vm.owner === conv.id) await ensure(conv); });
}

/** Arrêter la machine (elle reste gardée) ; hors de la file : un
 * démarrage en cours s'arrête aussi. Demandé de nouveau pendant qu'elle
 * pousse ses écritures (machine figée), il ne les attend plus. */
export async function stop() {
  const gen = generation;
  if (!stopping) {
    stopping = true;
    await sync();
    stopping = false;
  }
  if (gen === generation) teardown();
}
let stopping = false;

/** La conversation est supprimée : son dossier aussi (au prochain
 * démarrage de la machine gardée, si elle n'est pas là). @param {string} convId */
export function forget(convId) {
  return serial(async () => {
    await sqlbase.drop(`linux:${convId}`).catch(() => {});
    const kept = [dirOf({ id: convId }), placedOf({ id: convId })];
    const dirs = [...kept, ...kept.map((d) => `/tmp${d}`)];
    if (vm.owner === convId) vm.owner = "";
    volatile.delete(convId);
    const disk = await diskName();
    // La machine du compte tourne : ses dossiers partent (en mémoire aussi).
    if (worker && vm.status === "ready" && running === disk) {
      const gone = await call("remove", dirs).then(() => call("sync")).then(() => true, () => false);
      if (gone && persistent) return;
    }
    // Gardée mais pas ici, ou sans réponse : effacé à son prochain démarrage gardé.
    try {
      localStorage.setItem(forgottenKey(disk), JSON.stringify([...new Set([...forgotten(disk), ...kept])]));
    } catch { /* pas de localStorage : le dossier reste */ }
  });
}

// Les fichiers de /work pour l'utilisateur (LinuxFiles.vue), hors de la
// file : une commande peut tourner. Par le dossier de la conversation, vers
// lequel /work mène.
const MAX_OPENED = 100_000_000;      // octets d'un fichier ouvert ou téléchargé
/** @param {any} conv @returns {Promise<{files: {path: string, size: number, at: number}[], more: boolean}>} */
export const list = (conv) => call("list", dirOf(conv));
/** Les octets d'un fichier de /work (chemin relatif). @param {any} conv @param {string} path @returns {Promise<Uint8Array>} */
export async function bytesOf(conv, path) {
  const name = `${dirOf(conv)}/${path}`;
  const [file] = (await call("read", name, { maxFiles: 1, maxSize: MAX_OPENED })).outputs;
  if (!file || file.name !== name) throw new Error(`« ${path} » n'est plus un fichier`);
  return file.bytes;
}

/** Les ports où un serveur de la VM écoute. @returns {Promise<number[]>} */
export const ports = async () => (await call("ports")).ports;

/** Une requête à un serveur de la VM (preview.js), hors de la file : une
 * commande peut tourner. @param {number} port @param {string} path
 * @param {{method?: string, headers?: [string, string][], body?: ArrayBuffer | null}} [request]
 * @returns {Promise<{status: number, path: string, headers: [string, string][], body: Uint8Array}>} */
export const http = (port, path, { method, headers, body } = {}) => call("http", port, path, { method, headers, body });

/** /work de la conversation de la VM, en tar.gz (le bouton Télécharger). */
export function archive() {
  return serial(async () => (await call("archive")).log);
}

// ── la place du terminal ────────────────────────────────────────────────
// Le terminal est un élément de la page : posé dans le corps du panneau
// quand il est ouvert, rangé hors de l'écran sinon (sa taille gardée).
/** @type {HTMLElement | null} */
let slot = null;

function park() {
  if (!termEl) return;
  Object.assign(termEl.style, { position: "fixed", left: "-10000px", top: "0", width: "640px", height: "400px" });
  document.body.appendChild(termEl);
}

/** Le terminal dans `el` (le corps du panneau Terminal) — seulement quand
 * la machine sert la conversation du panneau (LinuxPanel). @param {HTMLElement} el */
export async function attach(el) {
  slot = el;
  await terminal();
  if (slot !== el || !termEl) return;
  Object.assign(termEl.style, { position: "", left: "", top: "", width: "100%", height: "100%" });
  el.appendChild(termEl);
  try { fit.fit(); } catch { /* caché */ }
  term.refresh(0, term.rows - 1);
  if (worker) worker.postMessage({ op: "redraw" });
}

export function detach() {
  slot = null;
  park();
}

/** Le focus au terminal. */
export function focus() {
  if (term) term.focus();
}

// Le thème de la page change : celui du terminal suit.
if (typeof window !== "undefined" && window.matchMedia) {
  const retheme = () => { if (term) term.options.theme = theme(); };
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", retheme);
  if (typeof MutationObserver !== "undefined" && document.documentElement) {
    new MutationObserver(retheme).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") sync(); });
}
