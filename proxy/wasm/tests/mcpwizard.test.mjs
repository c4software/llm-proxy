// L'assistant « Ajouter un serveur MCP » (config/mcp.js) : le nom proposé,
// l'en-tête choisi, et ce qui part au proxy — une clé ou une valeur
// d'en-tête vide à la modification n'est pas envoyée comme valeur (le proxy
// garde l'enregistrée).
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";

const { suggestName, newForm, probeBody, saveBody, missing, headerChoice } =
  await import("../../llm_proxy/ui/web/static/config/mcp.js");

test("le nom proposé : celui du serveur, sinon son hôte, réduit aux caractères permis", () => {
  for (const [given, url, want] of [
    ["Docs Wiki", "https://x.exemple.fr/mcp", "Docs-Wiki"],
    ["", "https://www.notes.exemple.fr/mcp", "notes"],
    ["", "pas une url", "mcp"],
    ["", "http://127.0.0.1:8765/mcp", "mcp"],
    ["é", "https://mcp.exemple.fr", "mcp"],
    ["a".repeat(40), "", "a".repeat(32)],
  ]) assert.equal(suggestName(given, url), want, `${given} ${url}`);
});

test("un serveur du compte : la clé dans l'en-tête choisi, rien sans méthode", () => {
  const form = newForm();
  Object.assign(form, { url: " https://mcp.exemple.fr/mcp ", name: "docs", auth: "common",
                        choice: "x-api-key", key: "k1" });
  form.extra.push({ name: "X-Equipe", value: "bleue" }, { name: " ", value: "" });
  assert.deepEqual(saveBody(form), { name: "docs", url: "https://mcp.exemple.fr/mcp",
    extra: { "X-Equipe": "bleue" }, header: "X-API-Key", key: "k1" });
  form.auth = "none";
  assert.deepEqual(saveBody(form), { name: "docs", url: "https://mcp.exemple.fr/mcp",
                                     extra: { "X-Equipe": "bleue" } });
  assert.equal(probeBody(form).id, undefined);
});

test("modifier : clé et valeurs vides gardées, l'essai désigne le serveur enregistré", () => {
  const mine = newForm({ id: "abc", name: "docs", url: "https://mcp.exemple.fr/mcp",
                         header: "Authorization", has_key: true, extra: ["X-Equipe"] });
  assert.equal(missing(mine, true), "");
  assert.deepEqual(probeBody(mine), { url: "https://mcp.exemple.fr/mcp", auth: "common",
    extra: { "X-Equipe": "" }, header: "Authorization", name: "docs", id: "abc" });
  const shared = newForm({ name: "wiki", settings: { url: "https://wiki.exemple.fr/mcp",
    auth: "account", header: "X-Token", extra: [], account_help: "Profil", exclude: ["del"],
    enabled: true } }, true);
  assert.equal(headerChoice("x-token"), "other");
  assert.deepEqual(saveBody(shared, "b1"), { base: "b1", url: "https://wiki.exemple.fr/mcp",
    auth: "account", extra: {}, exclude: ["del"], enabled: true, header: "X-Token",
    account_help: "Profil" });
  assert.equal(probeBody(shared).shared, "wiki");
});

test("ce qui manque se dit avant d'appeler le proxy", () => {
  const form = newForm();
  assert.match(missing(form, false), /adresse/);
  form.url = "https://mcp.exemple.fr/mcp";
  assert.equal(missing(form, false), "");
  assert.match(missing(form, true), /Nom/);
  Object.assign(form, { name: "docs", auth: "common" });
  assert.match(missing(form, true), /clé/);
  Object.assign(form, { choice: "other", header: "", key: "k" });
  assert.match(missing(form, true), /en-tête/);
});
