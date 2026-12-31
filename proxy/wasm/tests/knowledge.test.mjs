// Les panneaux de la vue Connaissances (modules/memory/MemoryPanel.vue,
// modules/solutions/SolutionsPart.vue) devant des réponses qui tardent : le test
// répond à chaque requête quand il veut. Montés sans affichage : ce que le
// gabarit lit et appelle, rien du rendu.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import * as Vue from "vue";
import { renderToString } from "vue/server-renderer";
import { mount, pending, reply, settle } from "./mount.mjs";

const { default: MemoryPanel } = await import("../../llm_proxy/ui/web/static/modules/memory/MemoryPanel.vue");
const { default: SolutionsPart } = await import("../../llm_proxy/ui/web/static/modules/solutions/SolutionsPart.vue");
const { default: SolutionGraph } = await import("../../llm_proxy/ui/web/static/modules/solutions/SolutionGraph.vue");

// ── mémoire ─────────────────────────────────────────────────────────────

const NOTE = "/memories/note.md";
const FILE = "/ui/memory/file?path=" + encodeURIComponent(NOTE);

test("la relecture au retour sur la vue n'efface ni une frappe, ni le fichier choisi entre-temps", async () => {
  const { panel, props } = mount(MemoryPanel, { stamp: 0 });
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  panel.open(NOTE);
  await reply("GET", FILE, { path: NOTE, content: "abc" });

  // Sans rien toucher : le fichier se relit.
  props.stamp++;
  await settle();
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  await reply("GET", FILE, { path: NOTE, content: "abcd" });
  assert.equal(panel.content.value, "abcd");

  // Une frappe pendant la relecture : gardée, et toujours dite modifiée.
  props.stamp++;
  await settle();
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  panel.content.value = "abcd, ma frappe";
  await reply("GET", FILE, { path: NOTE, content: "abcd" });
  assert.equal(panel.content.value, "abcd, ma frappe");
  assert.ok(panel.dirty.value);

  // « Nouveau fichier » pendant la relecture : l'ancien ne revient pas.
  panel.content.value = "abcd";
  props.stamp++;
  await settle();
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  panel.fresh();
  await reply("GET", FILE, { path: NOTE, content: "abcd" });
  assert.equal(panel.selected.value, null);
});

test("l'ouverture demandée par le graphe ne perd pas une note modifiée", async () => {
  const { panel, props } = mount(MemoryPanel, { target: null });
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  panel.open(NOTE);
  await reply("GET", FILE, { path: NOTE, content: "abc" });
  panel.content.value = "brouillon non enregistré";
  props.target = { part: "memory", n: 1, path: "/memories/autre.md" };
  await settle();
  assert.equal(panel.content.value, "brouillon non enregistré");
  assert.equal(panel.selected.value, NOTE);
  assert.equal(pending.filter((request) => request.url.includes("autre")).length, 0);
});

test("une ouverture demandée avant le montage de Mémoire aboutit", async () => {
  const { panel } = mount(MemoryPanel, { target: { part: "memory", n: 1, path: NOTE } });
  await reply("GET", FILE, { path: NOTE, content: "abc" });
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  assert.equal(panel.selected.value, NOTE);
  assert.equal(panel.content.value, "abc");
});

test("la relecture de stamp ne concurrence pas la note demandée par le graphe", async () => {
  const requested = "/memories/demande.md";
  const requestedFile = "/ui/memory/file?path=" + encodeURIComponent(requested);
  const { panel, props } = mount(MemoryPanel, { stamp: 0, target: null });
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }, { path: requested }] });
  panel.open(NOTE);
  await reply("GET", FILE, { path: NOTE, content: "ancien" });

  props.target = { part: "memory", path: requested };
  props.stamp++;
  await settle();
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }, { path: requested }] });
  const oldReopened = pending.some((request) => request.url === FILE);
  await reply("GET", requestedFile, { path: requested, content: "demandée" });
  if (oldReopened) await reply("GET", FILE, { path: NOTE, content: "ancien" });
  assert.equal(oldReopened, false);
  assert.equal(panel.selected.value, requested);
  assert.equal(panel.content.value, "demandée");
});

test("la cible du premier montage ne bloque pas la relecture suivante", async () => {
  const requested = "/memories/demande.md";
  const requestedFile = "/ui/memory/file?path=" + encodeURIComponent(requested);
  const { panel, props } = mount(MemoryPanel, {
    stamp: 0, target: { part: "memory", path: requested },
  });
  await reply("GET", requestedFile, { path: requested, content: "initiale" });
  await reply("GET", "/ui/memory", { data: [{ path: requested }] });
  assert.equal(panel.selected.value, requested);

  props.stamp++;
  await settle();
  await reply("GET", "/ui/memory", { data: [{ path: requested }] });
  await reply("GET", requestedFile, { path: requested, content: "relue" });
  assert.equal(panel.content.value, "relue");
});

test("une frappe pendant l'ouverture demandée par le graphe est gardée", async () => {
  const { panel } = mount(MemoryPanel);
  await reply("GET", "/ui/memory", { data: [{ path: NOTE }] });
  panel.open(NOTE);
  panel.content.value = "frappe pendant la lecture";
  await reply("GET", FILE, { path: NOTE, content: "abc" });
  assert.equal(panel.content.value, "frappe pendant la lecture");
  assert.equal(panel.selected.value, null);
});

// ── solutions ───────────────────────────────────────────────────────────

const A = { id: "a", title: "A", steps: [] }, B = { id: "b", title: "B", steps: [] };

test("une réponse tardive ne touche pas à la solution ouverte depuis", async () => {
  const { panel } = mount(SolutionsPart);
  await reply("GET", "/ui/solutions", { solutions: [A, B], max: 500 });

  // A demandée, puis B : ni A, ni son erreur ne remplacent B.
  for (const [body, status] of [[{ solution: A }, 200], [{ error: { message: "inconnue" } }, 404]]) {
    panel.read("a");
    panel.read("b");
    await reply("GET", "/ui/solutions/b", { solution: B });
    await reply("GET", "/ui/solutions/a", body, status);
    if (status === 404) await reply("GET", "/ui/solutions", { solutions: [B], max: 500 });
    assert.equal(panel.open.value.id, "b", String(status));
    assert.equal(panel.error.value, "", String(status));
  }

  // La suppression de A confirmée, puis B ouverte : B reste.
  panel.read("a");
  await reply("GET", "/ui/solutions/a", { solution: A });
  panel.remove();
  panel.remove();
  panel.read("b");
  await reply("GET", "/ui/solutions/b", { solution: B });
  await reply("DELETE", "/ui/solutions/a", { id: "a", deleted: true });
  assert.equal(panel.open.value?.id, "b");
});

test("une solution relue pendant sa suppression ne revient pas", async () => {
  const { panel } = mount(SolutionsPart);
  await reply("GET", "/ui/solutions", { solutions: [A], max: 500 });
  panel.read("a");
  await reply("GET", "/ui/solutions/a", { solution: A });
  panel.remove();
  panel.remove();
  panel.read("a");
  await reply("DELETE", "/ui/solutions/a", { id: "a", deleted: true });
  await reply("GET", "/ui/solutions/a", { solution: A });
  assert.equal(panel.open.value, null);
});

test("rien n'est dit de la liste avant sa première lecture", async () => {
  const html = await renderToString(Vue.createSSRApp(SolutionsPart));
  assert.match(html, /Chercher/);
  assert.doesNotMatch(html, /Aucune solution|au plus|Choisissez/);
});

test("vider la recherche rend la liste entière, même si la réponse filtrée arrive ensuite", async () => {
  const { panel } = mount(SolutionsPart);
  await reply("GET", "/ui/solutions", { solutions: [A, B], max: 500 });
  panel.query.value = "a";
  panel.load();
  await settle();
  panel.query.value = "";
  await settle();
  await reply("GET", "/ui/solutions", { solutions: [A, B], max: 500 });
  await reply("GET", "/ui/solutions?q=a", { solutions: [A], max: 500 });
  assert.deepEqual(panel.list.value.map((s) => s.id), ["a", "b"]);
  assert.equal(panel.searched.value, "");
});

test("une suppression ne part qu'une fois", async () => {
  const { panel } = mount(SolutionsPart);
  await reply("GET", "/ui/solutions", { solutions: [A], max: 500 });
  panel.read("a");
  await reply("GET", "/ui/solutions/a", { solution: A });
  for (let clic = 0; clic < 4; clic++) panel.remove();
  assert.equal(pending.filter((r) => r.method === "DELETE").length, 1);
});

test("l'étape choisie dit de quoi elle découle et ce qu'elle amène", () => {
  const steps = [["hypothesis", 0], ["dead_end", 1], ["check", 0], ["cause", 1, 3]]
    .map(([kind, ...after]) => ({ kind, text: kind, after }));
  const { panel } = mount(SolutionGraph, { solution: { id: "a", problem: "P", steps, result: "R" } });
  for (const [id, before, after] of [[0, [], [1, 3]], [1, [0], [2, 4]], [2, [1], []], [4, [1, 3], [5]], [5, [4], []]]) {
    panel.chosen.value = id;
    assert.deepEqual([panel.before.value, panel.after.value].map((l) => l.map((n) => n.id)), [before, after], `étape ${id}`);
  }
});

// ── les deux ────────────────────────────────────────────────────────────

test("une session expirée ramène à l'entrée, sauf si un fichier est en cours de modification", async () => {
  for (const [component, url] of [[MemoryPanel, "/ui/memory"], [SolutionsPart, "/ui/solutions"]]) {
    const { events } = mount(component);
    await reply("GET", url, {}, 401);
    assert.deepEqual(events, ["unauthorized"], url);
  }
  const { panel, events } = mount(MemoryPanel);
  await reply("GET", "/ui/memory", { data: [] });
  panel.content.value = "pas encore enregistré";
  panel.load();
  await reply("GET", "/ui/memory", {}, 401);
  assert.deepEqual(events, []);
  assert.match(panel.status.value, /Lecture impossible/);
});

test("une suppression attend sa confirmation, que relire la liste annule ; refusée, elle ramène à l'entrée", async () => {
  for (const [component, url, open, one, armed, file] of [
    [MemoryPanel, "/ui/memory", "open", FILE, "confirming", { path: NOTE, content: "abc" }],
    [SolutionsPart, "/ui/solutions", "read", "/ui/solutions/a", "armed", { solution: A }]]) {
    const { panel, props, events } = mount(component, { stamp: 0 });
    await reply("GET", url, {});
    panel[open](component === MemoryPanel ? NOTE : "a");
    await reply("GET", one, file);
    panel.remove();
    assert.ok(panel[armed].value, url);
    props.stamp++;
    await settle();
    assert.ok(!panel[armed].value, `${url} : encore armé au retour sur la vue`);
    await reply("GET", url, {});
    if (component === MemoryPanel) await reply("GET", one, file);

    panel.remove();
    panel.remove();
    await reply("DELETE", one, {}, 401);
    assert.deepEqual(events, ["unauthorized"], url);
  }
});

test("l'erreur d'une lecture s'efface à la suivante, réussie", async () => {
  for (const [component, url, message] of [[MemoryPanel, "/ui/memory", (p) => p.status.value],
                                           [SolutionsPart, "/ui/solutions", (p) => p.error.value]]) {
    const { panel, events } = mount(component);
    await reply("GET", url, { error: { message: "base illisible" } }, 500);
    assert.match(message(panel), /base illisible/, url);
    assert.deepEqual(events, [], url);
    panel.load();
    await reply("GET", url, {});
    assert.equal(message(panel), "", url);
  }
});
