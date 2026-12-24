// L'aperçu d'une appli web de la VM Linux (web/static/chat/preview.js) : le
// document du cadre isolé, et le pont par lequel il joint son serveur. Le
// serveur est une doublure ; le vrai, joint dans la vraie machine, est
// vérifié à la construction de l'image (proxy/linux/image.mjs).
import { test } from "vitest";
import assert from "node:assert/strict";
import { resolveObjectURL } from "node:buffer";
import vm from "node:vm";
import "./setup.mjs";
import { createPreview } from "../../llm_proxy/ui/web/static/chat/preview.js";

const bytes = (s) => new TextEncoder().encode(s);
// Une appli, sur le port 80 : chemin → [type, contenu, statut, chemin et port atteints].
function served(site) {
  const asked = [];
  const http = async (port, path, request = {}) => {
    asked.push(`${port === 80 ? "" : port}${request.method || "GET"} ${path}`);
    const [type, content, status = 200, at = path, to = port] = site[path] || ["text/html", "absent", 404];
    return { status, port: to, path: at, headers: [["content-type", type]], body: bytes(content) };
  };
  return { asked, http };
}
const PAGE = '<head><link rel="stylesheet" href="s.css"><script src="/js/a.js"></script></head><body>corps</body>';

test("une page : ses styles et scripts en ligne, images des styles comprises, sous la politique d'un artifact", async () => {
  const { http, asked } = served({ "/entrer": ["text/html; charset=utf-8", PAGE, 200, "/app/accueil?x=1&copy=2", 5001],
    "/app/s.css": ["text/css", "h1 { background: url('../i.png?v=2') } p { background: url(absente.png) }"],
    "/i.png?v=2": ["image/png", "png"], "/js/a.js": ["text/javascript", "lancer()"] });
  const page = await createPreview(http, () => {}).load(80, "/entrer#bas", { method: "POST" });
  assert.deepEqual([page.status, page.port, page.path], [200, 5001, "/app/accueil?x=1&copy=2#bas"], "l'adresse atteinte, redirection suivie");
  assert.match(page.doc, /^<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none';[^"]*form-action 'none'">/);
  assert.ok(page.doc.includes('<base href="http://vm.invalid/app/accueil?x=1&amp;copy=2">'));
  assert.ok(page.doc.includes(`url("data:image/png;base64,${btoa("png")}")`) && page.doc.includes("url(absente.png)"));
  assert.ok(page.doc.includes("<script>lancer()</script>"));
  assert.deepEqual(asked.sort(), ["5001GET /app/absente.png", "5001GET /app/s.css", "5001GET /i.png?v=2", "5001GET /js/a.js", "POST /entrer"],
                   "la suite vient du serveur atteint");
});

test("ce qui n'est pas une page se lit en texte, sans rien exécuter ; une image s'affiche", async () => {
  const { http } = served({ "/j": ["application/json", '{"a":"<script>"}'], "/i": ["image/png", "png"], "/z": ["application/zip", "PK"] });
  const doc = async (path) => (await createPreview(http, () => {}).load(80, path)).doc;
  assert.match(await doc("/j"), /&lt;script&gt;/);
  assert.match(await doc("/i"), /<img src="data:image\/png;base64,/);
  assert.match(await doc("/z"), /application\/zip, 2 octets/);
});

// Le script du pont, tiré du document, dans un cadre sans affichage.
function frameOf(doc, answer) {
  const on = {}, outside = [];
  const parent = { postMessage: (m) => answer({ data: m, source: frame }) };
  const frame = { postMessage: (data) => frame.receive({ data, source: parent }), receive: (e) => on.message.forEach((f) => f(e)) };
  // Un XMLHttpRequest qui ne sait lire qu'une adresse blob:.
  class XMLHttpRequest extends EventTarget {
    #state = 0; responseText = "";
    get readyState() { return this.#state; }
    open(method, url) { this.url = url; this.#state = 1; }
    abort() { this.#state = 0; }
    async send() {
      const blob = resolveObjectURL(this.url);
      if (blob) this.responseText = await blob.text();
      this.#state = 4;
      for (const type of [blob ? "load" : "error", "loadend"]) this.dispatchEvent(new Event(type));
    }
  }
  const window = { URL, XMLHttpRequest, fetch: async (url) => { outside.push(String(url)); throw new TypeError("bloqué"); } };
  const base = /<base href="([^"]*)"/.exec(doc)[1].replace(/&amp;/g, "&"), location = { hash: "" };
  class Element { constructor(attrs) { this.attrs = attrs; } closest() { return this; } getAttribute(n) { return this.attrs[n] ?? null; } }
  const context = vm.createContext({ window, parent, location, Element, Request, Response, Headers, URL, URLSearchParams, document: { baseURI: base },
    ProgressEvent: Event,
    FormData: class { constructor(form, by) { return [...form.fields, ...(by ? [by.field] : [])]; } },
    HTMLFormElement: class {}, addEventListener: (type, f) => { (on[type] ||= []).push(f); } });
  vm.runInContext(/<script>([^]*?)<\/script>/.exec(doc)[1], context);
  const fire = (type, e) => on[type].forEach((f) => f({ button: 0, preventDefault() {}, ...e }));
  // Un clic sur un lien, que l'appli a déjà traité ou non ; un formulaire envoyé.
  const click = (href, defaultPrevented = false) => fire("click", { target: new Element({ href }), defaultPrevented });
  const submit = (attrs, fields, by, dialog) => fire("submit", { target: Object.assign(new Element(attrs), { fields, closest: () => dialog }), submitter: by });
  return { frame, window, outside, location, Element, click, submit };
}

test("le pont : l'appli joint son serveur et localhost, rien d'autre ; ce qu'elle garde la suit d'une page à l'autre", async () => {
  const { http, asked } = served({ "/": ["text/html", "<p>"], "/api?a=1": ["application/json", '{"n":1}'], "/vide": ["text/plain", "", 204] });
  const went = [], preview = createPreview(http, (path, request) => went.push([path, request.port]));
  let app;
  const open = async () => { app = frameOf((await preview.load(80, "/")).doc, (e) => preview.answer(e, app.frame, 80)); };
  await open();
  const r = await app.window.fetch("api?a=1", { method: "POST", body: "x" });
  assert.deepEqual([r.status, r.url, (await r.json()).n], [200, "http://vm.invalid/api?a=1", 1]);
  const other = await app.window.fetch("//localhost:5001/rien");
  assert.deepEqual([other.status, other.url], [404, "http://localhost:5001/rien"]);
  const built = new app.window.URL("/api?a=1", "about:srcdoc");
  assert.deepEqual([built.href, built.origin, new app.window.URL("https://exemple.fr/a").origin], [r.url, "null", "https://exemple.fr"], "une adresse bâtie sur location");
  assert.equal((await app.window.fetch("null/api?a=1")).status, 200, "ou sur location.origin");
  assert.deepEqual([(await app.window.fetch("/vide")).status, await (await app.window.fetch("/vide")).text()], [204, ""]);
  await assert.rejects(app.window.fetch("https://exemple.fr/ui/api"), /bloqué/);
  assert.deepEqual(app.outside, ["https://exemple.fr/ui/api"], "laissée au navigateur, que la politique arrête");
  assert.deepEqual(asked, ["GET /", "POST /api?a=1", "5001GET /rien", "GET /api?a=1", "GET /vide", "GET /vide"]);

  app.window.localStorage.setItem("panier", "</script>3");
  await open();
  assert.equal(app.window.localStorage.panier, "</script>3");
  assert.deepEqual([app.window.localStorage.length, "panier" in app.window.localStorage, "rien" in app.window.localStorage], [1, true, false]);
  await preview.answer({ data: { vmPreview: 0, op: "store", kind: "localStorage", items: { n: 1n } }, source: app.frame }, app.frame, 80);
  await open();
  assert.equal(app.window.localStorage.n, "1", "un message forgé n'empêche pas la page suivante");

  asked.length = 0;
  for (const source of [{ postMessage() {} }, null]) await preview.answer({ data: { vmPreview: 0, op: "go", path: "/x" }, source }, app.frame, 80);
  await preview.answer({ data: { vmPreview: 1, op: "http", path: "/x" }, source: null }, null, 80);
  await preview.answer({ data: { vmPreview: 0, op: "go", path: null }, source: app.frame }, app.frame, 80);
  assert.deepEqual([went, asked], [[], []], "un message sans adresse, ou d'un autre que le cadre affiché, est ignoré");
  app.click("#100%#fin");
  app.click("https://exemple.fr/");
  app.click("/traite", true);
  assert.deepEqual([went, app.location.hash], [[], "100%#fin"], "une ancre reste dans la page ; un autre site n'est pas suivi");
  app.click("notes?p=2#bas");
  app.click("http://localhost:5001/#haut");
  assert.deepEqual(went, [["/notes?p=2#bas", 0], ["/#haut", 5001]]);
});

test("le pont : un formulaire part avec sa méthode, ses champs et son bouton ; celui d'un <dialog> le ferme", async () => {
  const went = [], preview = createPreview(served({ "/": ["text/html", "<p>"] }).http,
                                           (path, r) => went.push([r.method, r.port, path, new TextDecoder().decode(r.body || new Uint8Array())]));
  const app = frameOf((await preview.load(80, "/")).doc, (e) => preview.answer(e, app.frame, 80));
  const button = Object.assign(new app.Element({ formaction: "http://localhost:5001/envoi", formmethod: "post" }), { field: ["ok", "1"], value: "1" });
  const dialog = { close(v) { this.closed = v; } };
  app.submit({ action: "/chercher" }, [["q", "é t"]]);
  app.submit({ action: "/chercher" }, [["q", "a"]], button);
  app.submit({ method: "dialog" }, [], Object.assign(new app.Element({}), { field: ["b", "oui"], value: "oui" }), dialog);
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(went, [["GET", 0, "/chercher?q=%C3%A9+t", ""], ["POST", 5001, "/envoi", "q=a&ok=1"]]);
  assert.equal(dialog.closed, "oui");
});

test("le pont : XMLHttpRequest joint le serveur de l'appli ; abandonné, il le dit et ne rend plus rien", async () => {
  const { http, asked } = served({ "/": ["text/html", "<p>"], "/api": ["application/json", "[1]", 201] });
  const preview = createPreview(http, () => {});
  const app = frameOf((await preview.load(80, "/")).doc, (e) => preview.answer(e, app.frame, 80));
  const x = new app.window.XMLHttpRequest(), said = [];
  for (const type of ["readystatechange", "abort", "load", "error", "loadend"]) x.addEventListener(type, () => said.push(`${type} ${x.readyState} ${x.status}`));
  const over = () => new Promise((r) => x.addEventListener("loadend", r, { once: true }));
  x.open("DELETE", "/api");
  x.send();
  x.abort();
  assert.deepEqual([said.splice(0), x.readyState], [["readystatechange 4 0", "abort 4 0", "loadend 4 0"], 0]);
  x.addEventListener("abort", () => x.open("GET", "/api"), { once: true });
  x.open("DELETE", "/api");
  x.send();
  x.abort();
  assert.deepEqual([said.splice(0), x.readyState], [["readystatechange 4 0", "abort 4 0", "loadend 1 0"], 1], "rouverte pendant l'abandon");
  x.open("PUT", "/api");
  x.send("corps");
  await over();
  assert.deepEqual([said.splice(0), x.responseText, x.getResponseHeader("content-type"), x.responseURL],
                   [["load 4 201", "loadend 4 201"], "[1]", "application/json", "http://vm.invalid/api"]);
  x.open("GET", "https://exemple.fr/");
  x.send();
  await over();
  assert.deepEqual([said, asked], [["error 4 0", "loadend 4 0"], ["GET /", "DELETE /api", "DELETE /api", "PUT /api"]]);
});
