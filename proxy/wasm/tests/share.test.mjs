// Le partage d'une conversation : la fenêtre « Partager »
// (chat/ShareDialog.vue) et la page de qui a le lien (share/SharedView.vue).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import * as Vue from "vue";
import { renderToString } from "vue/server-renderer";
import { mount, pending, reply, settle } from "./mount.mjs";
import { buildPage } from "./page-build.mjs";

const { default: ShareDialog } = await import("../../llm_proxy/ui/web/static/chat/ShareDialog.vue");
const { default: SharedView } = await import("../../llm_proxy/ui/web/static/share/SharedView.vue");

// ── la fenêtre ──────────────────────────────────────────────────────────

const ROUTE = "/ui/conversations/c1/share";
const share = (extra) => ({ conversation: "c1", title: "Essai", url: "/share/jeton", days: 30, created: 1, expires: 2,
                            details: true, changed: false, ...extra });
const open = (save = async () => 4) => mount(ShareDialog, { conv: { id: "c1" }, save, options: { days: [1, 7, 30, 0], default: 7 } }).panel;

test("la conversation est enregistrée avant d'être partagée ; un échec d'enregistrement ne partage rien", async () => {
  let saved;
  const panel = open(() => new Promise((resolve) => { saved = resolve; }));
  await reply("GET", "/ui/shares", { shares: [] });
  panel.share();
  await settle();
  assert.equal(pending.length, 0, "rien ne part avant l'enregistrement");
  saved(3);
  await settle();
  assert.equal(pending[0].headers["if-match"], "3", "la version que l'auteur a sous les yeux");
  assert.deepEqual(await reply("POST", ROUTE, { share: share() }), { days: 7, details: false });
  await reply("GET", "/ui/shares", { shares: [share()] });
  assert.match(panel.link(panel.own.value), /^https?:\/\/[^/]+\/share\/jeton$/);

  const failing = open(async () => { throw new Error("non enregistrée"); });
  await reply("GET", "/ui/shares", { shares: [] });
  await failing.share();
  assert.equal(failing.error.value, "non enregistrée");
  assert.equal(pending.length, 0);
});

test("refaire un partage reprend sa durée et ce qu'il montre ; ceux des autres conversations s'arrêtent d'ici", async () => {
  const panel = open();
  await reply("GET", "/ui/shares", { shares: [share(), share({ conversation: "c2" })] });
  panel.share();
  await settle();
  assert.deepEqual(await reply("POST", ROUTE, { share: share() }), { days: 30, details: true });
  await reply("GET", "/ui/shares", { shares: [share(), share({ conversation: "c2" })] });
  panel.revoke(panel.others.value[0].conversation);
  await reply("DELETE", "/ui/conversations/c2/share", { deleted: true });
  await reply("GET", "/ui/shares", { shares: [share()] });
  assert.equal(panel.others.value.length, 0);
});

// ── la page du lien ─────────────────────────────────────────────────────

/** Le HTML de la page pour cette copie. */
const page = (messages, title = "Essai") => renderToString(Vue.createSSRApp({ ...SharedView, setup(props, ctx) {
  const s = SharedView.setup(props, ctx);
  s.conv.value = { title, created: 0, messages };
  return s;
} }));

test("une conversation piégée reste du texte chez qui ouvre le lien", async () => {
  const trap = '<img src=x onerror=alert(1)><script>alert(1)</script>';
  const html = await page([
    { id: "1", role: "user", content: trap, attachments: [{ kind: "file", name: trap }] },
    { id: "2", role: "assistant", content: `${trap} ![x](/\\\\hote/p.png) [j](javascript:alert(1))`, reasoning: trap, model: trap, partial: true,
      sources: [{ url: "https://exemple.fr/", title: trap }], files: [{ name: trap }],
      tools: [{ id: "t", name: trap, arguments: trap, status: "done", chars: 3, preview: trap }] }], trap);
  assert.ok(html.includes("&lt;script&gt;"), "le texte est là");
  assert.doesNotMatch(html, /<script|<img|href="javascript/i);
});

test("la page montre l'ordre des tours, d'où vient une question, et qu'une réponse est incomplète", async () => {
  const html = await page([
    { id: "1", role: "user", content: "Alerte", origin: "webhook" },
    { id: "2", role: "assistant", content: "Je cherche.Voilà.\n\n![V](chart:v)", model: "m", partial: true, sources: [], files: [],
      attachments: [{ kind: "image", name: "g.png", asset: "abc" }],
      reasoning: "", tools: [{ id: "t", name: "sql", arguments: '{"query":"select 1"}', status: "done", chars: 3 }],
      steps: [{ content: "Je cherche.", contentEnd: 11, reasoningEnd: 0, toolsEnd: 1, calls: [{ id: "t" }] }] }]);
  const at = ["reçu par un webhook", "Je cherche.", "select 1", "/assets/abc", "Voilà.", "non partagé", "Réponse incomplète"].map((t) => html.indexOf(t));
  assert.ok(at.every((v, k) => v > (k ? at[k - 1] : 0)), String(at));
});

test("la page construite ne demande rien hors de /share/, et sa politique n'admet que ses propres scripts", async () => {
  const { dir } = await buildPage("share");
  const html = readFileSync(join(dir, "share.html"), "utf8");
  const urls = [...html.matchAll(/(?:src|href)="([^"]+)"/g)].map((m) => m[1]);
  assert.ok(urls.length >= 3 && urls.every((u) => u.startsWith("/share/static/")), String(urls));
  for (const f of readdirSync(join(dir, "assets"))) {
    assert.doesNotMatch(readFileSync(join(dir, "assets", f), "utf8"), /["'(`]\/ui\//, f);
  }
  const policy = Object.fromEntries(/http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(html)[1]
    .split(";").map((d) => d.trim()).map((d) => [d.split(" ")[0], d.split(" ").slice(1).join(" ")]));
  assert.equal(policy["default-src"], "'none'");
  for (const only of ["script-src", "connect-src", "style-src"]) assert.equal(policy[only], "'self'", only);
  assert.equal(policy["base-uri"], "'none'");
  assert.doesNotMatch(html, /<script(?![^>]*\ssrc=)/, "aucun script en ligne");
  assert.match(html, /<meta name="referrer" content="no-referrer">/);
});
