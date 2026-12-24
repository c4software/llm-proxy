// @ts-check
/*
  L'APERÇU d'une appli web lancée dans la VM Linux (LinuxPanel.vue) : sa
  page, dans un cadre isolé comme celui d'un artifact (artifacts.js) — ni
  la page du proxy, ni sa session. Le cadre ne joint rien lui-même : un
  PONT, en tête de son document, relaie à la page ce que l'appli demande à
  son serveur (liens, formulaires, fetch, XMLHttpRequest, images), et la
  page le demande à la VM (linuxvm.js, `http`) : au port affiché, ou à celui
  que nomme une adresse en localhost (une API à part). Rien d'autre n'est
  joint, et le réseau de la VM peut rester coupé.

  L'appli n'a pas d'adresse à elle : ses liens partent d'ORIGIN, qui ne
  mène nulle part. Ses feuilles de style et ses scripts sont mis en ligne
  (projectDoc) ; ce qu'elle garde (localStorage) vit avec l'aperçu.
*/
import { artifactDoc, fileDoc, linkedFiles, projectDoc } from "./artifacts.js";
import { dataUrl } from "../lib/files.js";

const ORIGIN = "http://vm.invalid";        // « .invalid » : jamais un vrai site

// Écrit comme une fonction : elle est copiée telle quelle dans le cadre.
function bridge(/** @type {string} */ ORIGIN, /** @type {string} */ at, /** @type {any} */ stored) {
  let seq = 0;
  const waiting = new Map();
  const ask = (m, transfer = []) => new Promise((resolve, reject) => {
    waiting.set(++seq, { resolve, reject });
    parent.postMessage({ vmPreview: seq, ...m }, "*", transfer);
  });
  addEventListener("message", (e) => {
    const w = e.source === parent && e.data && waiting.get(e.data.vmPreview);
    if (!w) return;
    waiting.delete(e.data.vmPreview);
    if (e.data.error) w.reject(new TypeError(e.data.error)); else w.resolve(e.data);
  });
  // Le cadre n'a pas d'adresse : `location.href` vaut « about:srcdoc » et
  // `location.origin` « null ». Une adresse bâtie dessus part de la page, et
  // son origine se dit de même : l'appli s'y reconnaît.
  const RealURL = window.URL;
  window.URL = class extends RealURL {
    constructor(url, base) { super(url, /^(about:srcdoc|null$)/.test(String(base)) ? document.baseURI : base); }
    /** @override */
    get origin() { return super.origin === ORIGIN ? "null" : super.origin; }
  };
  // Une adresse de la VM : celle de l'appli (port 0), ou localhost ; sinon null.
  const local = (url) => {
    const u = new RealURL(String(url).replace(/^null(?=\/)/, ""), document.baseURI), path = u.pathname + u.search;
    if (u.origin === ORIGIN) return { port: 0, path, hash: u.hash };
    return u.protocol === "http:" && /^(localhost|127\.0\.0\.1|0\.0\.0\.0)$/.test(u.hostname) ? { port: +u.port || 80, path, hash: u.hash } : null;
  };
  const bytesOf = async (body) => {
    const r = new Response(body);
    return { body: await r.arrayBuffer(), type: r.headers.get("content-type") };
  };
  const request = async (at, method, headers, body) => {
    const b = body == null ? null : await bytesOf(body);
    if (b && b.type && !headers.some(([n]) => n.toLowerCase() === "content-type")) headers.push(["content-type", b.type]);
    return ask({ op: "http", ...at, method, headers, body: b && b.body }, b ? [b.body] : []);
  };

  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const url = input instanceof Request ? input.url : String(input);
    const at = local(url);
    if (!at) return realFetch(input, init);
    const q = new Request(input instanceof Request ? input : ORIGIN + at.path, init);
    const r = await request(at, q.method, [...q.headers], /^(GET|HEAD)$/.test(q.method) ? null : await q.arrayBuffer());
    const res = new Response([204, 205, 304].includes(r.status) ? null : r.body, { status: r.status, headers: r.headers });
    Object.defineProperty(res, "url", { value: (r.port ? "http://localhost:" + r.port : ORIGIN) + r.path });
    return res;
  };

  // Celui du navigateur, à qui la réponse du pont est donnée à lire (blob:) :
  // ses événements, ses types de réponse et ses erreurs sont les vrais.
  // Asynchrone seulement.
  const NativeXhr = /** @type {any} */ (window.XMLHttpRequest);
  window.XMLHttpRequest = /** @type {any} */ (class extends NativeXhr {
    /** @type {any} */ asked = null;       // la requête ouverte
    /** @type {Response | null} */ got = null;
    open(method, url) {
      if (this.asked && this.asked.sent) super.abort();
      this.asked = { method: String(method).toUpperCase(), url: String(url), headers: [], sent: false };
      this.got = null;
      this.ending = false;
      super.open("GET", "blob:");
    }
    setRequestHeader(name, value) { this.asked.headers.push([name, String(value)]); }
    async send(body) {
      const { asked } = this, { method, url, headers } = asked;
      asked.sent = true;
      const r = await window.fetch(url, { method, headers, body: /^(GET|HEAD)$/.test(method) ? null : body }).catch(() => null);
      const bytes = r && await r.blob();
      if (this.asked !== asked) return;       // abandonnée, ou rouverte
      this.got = r;
      const blob = bytes && URL.createObjectURL(bytes);
      super.open("GET", blob || "blob:");     // rien à lire : une erreur de réseau
      super.send();
      if (blob) this.addEventListener("loadend", () => URL.revokeObjectURL(blob), { once: true });
    }
    abort() {
      this.ending = !!this.asked && this.asked.sent && !this.got;
      this.asked = null;
      super.abort();
      if (this.ending) for (const type of ["readystatechange", "abort", "loadend"]) this.dispatchEvent(new ProgressEvent(type));
      this.ending = false;
    }
    get readyState() { return this.ending ? 4 : super.readyState; }
    get done() { return this.readyState >= 2 ? this.got : null; }
    get status() { return this.done ? this.done.status : 0; }
    get statusText() { return ""; }
    get responseURL() { return this.done ? this.done.url : ""; }
    getResponseHeader(name) { return this.done ? this.done.headers.get(name) : null; }
    getAllResponseHeaders() { return this.done ? [...this.done.headers].map(([n, v]) => n + ": " + v + "\r\n").join("") : ""; }
  });

  // Une autre page de l'appli : la page du proxy la charge, dans un cadre neuf.
  const go = async (url, method = "GET", body = null) => {
    const at = local(url);
    if (!at) return;
    const b = body == null ? null : await bytesOf(body);
    parent.postMessage({ vmPreview: 0, op: "go", port: at.port, path: at.path + at.hash, method,
                         headers: b && b.type ? [["content-type", b.type]] : [], body: b && b.body }, "*");
  };
  addEventListener("click", (e) => {
    const a = e.target instanceof Element && /** @type {any} */ (e.target.closest("a[href]"));
    const to = a && a.getAttribute("href");      // celui d'un <svg> compris
    if (!a || e.defaultPrevented || e.button || !URL.canParse(to, document.baseURI)) return;
    const { href } = new URL(to, document.baseURI), cut = href.indexOf("#");
    if (!/^https?:/.test(href)) return;
    e.preventDefault();
    // Une ancre de la page : le navigateur y mène, et un routeur la lit.
    if (cut >= 0 && href.slice(0, cut) === document.baseURI.split("#")[0]) location.hash = href.slice(cut + 1); else go(href);
  });
  const submit = (form, by) => {
    const data = new FormData(form, by), get = (n) => (by && by.getAttribute("form" + n)) || form.getAttribute(n) || "";
    const method = (get("method").match(/^(post|dialog)$/i) || ["GET"])[0].toUpperCase(), url = new URL(get("action") || document.baseURI, document.baseURI);
    const fields = new URLSearchParams([...data].map(([n, v]) => [n, typeof v === "string" ? v : v.name]));
    if (method === "DIALOG") { form.closest("dialog")?.close(by ? by.value : ""); return; }
    if (method === "GET") { url.search = String(fields); go(url.href); return; }
    go(url.href, method, get("enctype").toLowerCase() === "multipart/form-data" ? data : fields);
  };
  addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    e.preventDefault();
    submit(e.target, e.submitter);
  });
  HTMLFormElement.prototype.submit = function () { submit(this, null); };
  // Une image de l'appli, bloquée par la politique du cadre : par le pont.
  addEventListener("error", async (e) => {
    const img = e.target;
    if (!(img instanceof HTMLImageElement) || !img.getAttribute("src") || /^(data|blob):/.test(img.src)) return;
    const { src } = img, at = local(src);
    if (!at) return;
    img.removeAttribute("srcset");
    const r = await request(at, "GET", [], null).catch(() => null);
    if (r && r.status === 200 && img.src === src) img.src = URL.createObjectURL(new Blob([r.body], { type: r.type }));
  }, true);

  // Sans origine, le navigateur refuse localStorage et les cookies : en mémoire.
  for (const kind of ["localStorage", "sessionStorage"]) {
    const map = new Map(Object.entries(stored[kind]));
    const keep = () => parent.postMessage({ vmPreview: 0, op: "store", kind, items: Object.fromEntries(map) }, "*");
    const api = {
      getItem: (k) => (map.has(String(k)) ? map.get(String(k)) : null),
      setItem: (k, v) => { map.set(String(k), String(v)); keep(); },
      removeItem: (k) => { map.delete(String(k)); keep(); },
      clear: () => { map.clear(); keep(); },
      key: (i) => [...map.keys()][i] ?? null,
    };
    Object.defineProperty(window, kind, { value: new Proxy({}, {
      get: (_, /** @type {any} */ k) => (typeof k === "symbol" ? undefined : k === "length" ? map.size : k in api ? api[k] : map.get(k)),
      has: (_, /** @type {any} */ k) => k in api || map.has(k),
      set: (_, k, v) => { api.setItem(k, v); return true; },
      deleteProperty: (_, k) => { api.removeItem(k); return true; },
      ownKeys: () => [...map.keys()],
      getOwnPropertyDescriptor: (_, /** @type {any} */ k) => (map.has(k) ? { value: map.get(k), enumerable: true, configurable: true, writable: true } : undefined),
    }) });
  }
  Object.defineProperty(document, "cookie", { get: () => "", set: () => {} });
  if (at) addEventListener("DOMContentLoaded", () => { location.hash = at; });
}

// Les adresses d'une feuille de style : url(x), url("x"), url('x').
const CSS_URL = /url\(\s*(["']?)([^"')]+)\1\s*\)/gi;
const decode = (/** @type {Uint8Array} */ bytes) => new TextDecoder().decode(bytes);
const typeOf = (/** @type {any} */ r) => (/^\s*([\w.+-]+\/[\w.+-]+)\s*(;|$)/.exec(new Headers(r.headers).get("content-type") || "") || ["", ""])[1].toLowerCase();
// Une valeur dans un <script> en ligne : du JSON, sans rien qui le ferme.
const literal = (/** @type {any} */ v) => JSON.stringify(v).replace(/</g, "\\u003c");

/** L'aperçu des serveurs de la VM, joints par `http` ({status, port, path,
 * headers, body} : ce qui est atteint, redirections suivies) ;
 * `go(path, request)` : le cadre demande une autre page. `request.port` : 0
 * (le serveur de la page), ou le port d'une adresse en localhost.
 * @param {(port: number, path: string, request?: any) => Promise<any>} http
 * @param {(path: string, request?: any) => void} go */
export function createPreview(http, go) {
  /** Ce que l'appli de chaque port garde, d'une page à l'autre. @type {Map<number, Record<string, Record<string, string>>>} */
  const kept = new Map();
  function storedOf(/** @type {number} */ port) {
    if (!kept.has(port)) kept.set(port, { localStorage: {}, sessionStorage: {} });
    return kept.get(port) || {};
  }

  // Une feuille de style, ses images et ses polices en ligne.
  async function sheet(/** @type {number} */ port, /** @type {string} */ css, /** @type {string} */ path) {
    const inlined = new Map();
    for (const [, , href] of css.matchAll(CSS_URL)) {
      const u = URL.canParse(href, ORIGIN + path) ? new URL(href, ORIGIN + path) : null;
      if (!u || u.origin !== ORIGIN || inlined.has(href)) continue;
      const r = await http(port, u.pathname + u.search).catch(() => null);
      if (r && r.status === 200) inlined.set(href, await dataUrl(r.body, typeOf(r)));
    }
    return css.replace(CSS_URL, (all, _, href) => (inlined.has(href) ? `url("${inlined.get(href)}")` : all));
  }

  async function linked(/** @type {number} */ port, /** @type {string} */ path) {
    const r = await http(port, "/" + path).catch(() => null);
    if (!r || r.status !== 200) return [];
    return [{ path, content: typeOf(r) === "text/css" ? await sheet(port, decode(r.body), "/" + path) : decode(r.body) }];
  }

  return {
    /** Une page de l'appli : son document, son port, son adresse et son statut.
     * @param {number} port @param {string} to @param {any} [request] */
    async load(port, to, request = {}) {
      const { pathname, search, hash } = new URL(ORIGIN + to);
      const r = await http(port, pathname + search, { ...request, headers: [["accept", "text/html,*/*;q=0.8"], ...(request.headers || [])] });
      const url = new URL(ORIGIN + r.path), type = typeOf(r), path = url.pathname.slice(1);
      const page = (/** @type {string} */ doc) => ({ doc, status: r.status, port: r.port, path: url.pathname + url.search + hash });
      if (type.startsWith("image/")) return page(artifactDoc({ type: "svg", content: `<img src="${await dataUrl(r.body, type)}">` }));
      if (type !== "text/html") {
        const shown = !type || /^text\/|json|xml|javascript/.test(type);
        return page(fileDoc({ path, content: shown ? decode(r.body) : `${type}, ${r.body.length} octets : pas une page.` }, null));
      }
      const html = decode(r.body);
      const files = (await Promise.all(linkedFiles(html, path).map((file) => linked(r.port, file)))).flat();
      const head = `<base href="${url.href.replace(/&/g, "&amp;")}"><script>(${bridge})(${literal(ORIGIN)}, ${literal(hash.slice(1))}, ${literal(storedOf(r.port))});</script>`;
      return page(projectDoc({ files: [...files, { path, content: html }] }, path, { head }));
    },

    /** Un message reçu par la page : ceux du cadre affiché, et eux seuls ;
     * `port` : celui de sa page.
     * @param {MessageEvent} e @param {Window | null | undefined} frame @param {number} port */
    async answer(e, frame, port) {
      const d = e.data;
      if (!frame || e.source !== frame || !d || typeof d.vmPreview !== "number") return;
      if (d.op === "store") {
        const stored = storedOf(port);
        if (Object.hasOwn(stored, d.kind)) stored[d.kind] = Object.fromEntries(Object.entries(d.items || {}).map(([k, v]) => [k, String(v)]));
      } else if (typeof d.path !== "string") return;
      else if (d.op === "go") go(d.path, d);
      else if (d.op === "http") {
        const reply = await http(d.port || port, d.path, d).then((r) => ({ ...r, port: r.port === port ? 0 : r.port, type: typeOf(r) }), (err) => ({ error: String(err.message) }));
        frame.postMessage({ vmPreview: d.vmPreview, ...reply }, "*");
      }
    },
  };
}
