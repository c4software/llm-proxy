// Configuration → Proxy (config/proxy/form.js) : les en-têtes propres d'un
// backend, du fichier en place au TOML produit. Leurs valeurs ne s'écrivent
// jamais en clair : un renvoi au .env reste tel quel, une valeur en clair
// (masquée) devient un ${VAR} ; un nom que le proxy refuserait au démarrage
// est écarté avec un avertissement. De même pour les serveurs MCP
// ([tools.mcp.<nom>]), et ce que « Tester » leur envoie.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";

const { newForm, prefillForm, buildProxy, mcpEntry, mcpTestTable } =
  await import("../../llm_proxy/ui/web/static/config/proxy/form.js");

function built(headers, edit = (b) => b) {
  const px = newForm();
  prefillForm(px, { backends: { zen: { url: "https://zen.exemple.fr", headers } } });
  edit(px.backends[0]);
  const out = buildProxy(px);
  const env = out.files.find((f) => f.name === ".env").content.split("\n");
  const toml = out.partial.slice(out.partial.indexOf("[backends.zen.headers]"));
  return { toml: toml.slice(0, toml.indexOf("\n\n") + 1 || undefined), env, warn: out.warn };
}

test("une valeur qui renvoie au .env reste telle quelle, une valeur en clair devient un ${VAR}", () => {
  const { toml, env, warn } = built({
    Authorization: "Bearer ${ZEN_TOKEN}", "X-Equipe": "${EQUIPE}", "User-Agent": "••• masqué •••" });
  assert.match(toml, /"Authorization" = "Bearer \$\{ZEN_TOKEN\}"/);
  assert.match(toml, /"X-Equipe" = "\$\{EQUIPE\}"/);
  assert.match(toml, /"User-Agent" = "\$\{ZEN_HEADER_USER_AGENT\}"/);
  assert.ok(!toml.includes("masqué"), toml);
  assert.ok(env.includes("ZEN_HEADER_USER_AGENT="), env.join("\n"));
  assert.ok(warn.some((w) => w.includes("en clair")), warn.join("\n"));
});

test("un nom invalide ou réglé par le proxy est écarté, un renommage de casse garde sa valeur", () => {
  const { toml, warn } = built({ "X-Equipe": "${EQUIPE}" }, (b) => {
    b.headerNames = "x-equipe, X-A: v, Host, X-Équipe, x-EQUIPE";
  });
  assert.match(toml, /"x-equipe" = "\$\{EQUIPE\}"/);
  for (const bad of ["X-A: v", "Host", "X-Équipe"]) {
    assert.ok(!toml.includes(bad), `${bad} écrit : ${toml}`);
    assert.ok(warn.some((w) => w.includes(`« ${bad} »`)), `${bad} sans avertissement`);
  }
  assert.ok(warn.some((w) => w.includes("en double")), warn.join("\n"));
});

test("deux en-têtes au même nom de variable ne doublent pas la ligne du .env", () => {
  const { env } = built({}, (b) => { b.headerNames = "X-A, X_A"; });
  assert.equal(env.filter((l) => l === "ZEN_HEADER_X_A=").length, 1);
});

test("un serveur MCP : ses réglages écrits, ses en-têtes en ${VAR}, une valeur d'essai jamais écrite", () => {
  const px = newForm();
  prefillForm(px, { tools: { mcp: { timeout: 20, docs: {
    url: "https://mcp.exemple.fr/mcp", exclude: ["delete_*"], refresh: 60,
    headers: { Authorization: "Bearer ${DOCS_TOKEN}", "X-Equipe": "••• masqué •••" } } } } });
  const docs = px.mcp[0];
  docs.headerNames += ", User-Agent, Mcp-Session-Id";
  docs.tests = { authorization: "Bearer essai" };
  const wiki = mcpEntry("wiki", { url: "https://wiki.exemple.fr/mcp", per_account: true,
                                  account_help: "Profil → Jetons" });
  px.mcp.push(wiki);
  const out = buildProxy(px);
  const toml = out.partial;
  assert.match(toml, /\[tools\.mcp\]\n/);
  assert.match(toml, /\[tools\.mcp\.docs\]\nurl = "https:\/\/mcp\.exemple\.fr\/mcp"\nexclude = \["delete_\*"\]\n/);
  assert.match(toml, /"Authorization" = "Bearer \$\{DOCS_TOKEN\}"/);
  assert.match(toml, /"X-Equipe" = "\$\{MCP_DOCS_HEADER_X_EQUIPE\}"/);
  assert.match(toml, /\[tools\.mcp\.wiki\]\nurl = "[^"]+"\nper_account = true\naccount_help = "Profil → Jetons"\n/);
  for (const absent of ["essai", "masqué", "User-Agent\" =", "Mcp-Session-Id\" =", "refresh", "timeout"])
    assert.ok(!toml.includes(absent), `${absent} écrit : ${toml}`);
  for (const h of ["User-Agent", "Mcp-Session-Id"])
    assert.ok(out.warn.some((w) => w.includes(`« ${h} »`)), `${h} sans avertissement`);
  assert.deepEqual(mcpTestTable(docs).headers, {
    Authorization: "Bearer essai", "X-Equipe": "••• masqué •••" });
  assert.equal(mcpTestTable(wiki).headers, undefined);
});

test("le dernier serveur MCP retiré : la table [tools.mcp] s'écrit encore, vide", () => {
  const px = newForm();
  assert.ok(!buildProxy(px).partial.includes("[tools.mcp]"));
  prefillForm(px, { tools: { mcp: { docs: { url: "https://mcp.exemple.fr/mcp" } } } });
  px.mcp.splice(0, 1);
  assert.match(buildProxy(px).partial, /\[tools\.mcp\]\n\n\[mcp_server\]/);
});

test("un serveur MCP à jeton par compte garde ses en-têtes communs ; « Tester » envoie le masque d'une valeur en clair", () => {
  const px = newForm();
  prefillForm(px, { tools: { mcp: { wiki: { url: "https://wiki.exemple.fr/mcp", per_account: true,
    headers: { "X-Tenant": "${WIKI_TENANT}", "X-Cle": "••• masqué 0123456789 •••" } } } } });
  const wiki = px.mcp[0];
  assert.equal(wiki.access, "account");
  assert.match(buildProxy(px).partial,
    /\[tools\.mcp\.wiki\.headers\]\n"X-Tenant" = "\$\{WIKI_TENANT\}"\n"X-Cle" = "\$\{MCP_WIKI_HEADER_X_CLE\}"/);
  assert.deepEqual(mcpTestTable(wiki).headers, {
    "X-Tenant": "${WIKI_TENANT}", "X-Cle": "••• masqué 0123456789 •••" });
});
