// Le graphe des connaissances : disposition pure et interactions du composant.
import "./setup.mjs";
import { test } from "vitest";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import * as Vue from "vue";
import { renderToString } from "vue/server-renderer";
import { layout } from "../../llm_proxy/ui/web/static/knowledge/knowledgegraph.js";
import { knowledgeParts } from "../../llm_proxy/ui/web/static/knowledge/parts.js";
import { mount, reply, settle } from "./mount.mjs";

const { default: KnowledgeGraph } = await import("../../llm_proxy/ui/web/static/knowledge/KnowledgeGraph.vue");

async function renderGraph(data, change = () => {}) {
  const Component = {
    ...KnowledgeGraph,
    setup(props, context) {
      const state = KnowledgeGraph.setup(props, context);
      state.nodes.value = [...data.nodes];
      state.links.value = [...data.links];
      state.enabled.value = true;
      change(state);
      return state;
    },
  };
  return renderToString(Vue.createSSRApp(Component));
}

const GRAPH = {
  nodes: [
    { id: "note:a", kind: "note", name: "/memories/a.md", path: "/memories/a.md" },
    { id: "note:b", kind: "note", name: "/memories/b.md", path: "/memories/b.md" },
    { id: "missing:c", kind: "missing", name: "c", target: "c", ambiguous: false },
    { id: "solution:s", kind: "solution", name: "Solution S", solution: "s" },
    { id: "note:isolated", kind: "note", name: "/memories/isolated.md", path: "/memories/isolated.md" },
  ],
  links: [
    { source: "note:a", target: "note:b", kind: "note" },
    { source: "note:a", target: "missing:c", kind: "missing" },
    { source: "note:a", target: "solution:s", kind: "solution" },
    { source: "solution:s", target: "note:b", kind: "correction" },
  ],
};

test("le graphe est la troisième partie dès qu'un outil est actif", () => {
  assert.deepEqual(knowledgeParts({ memory: true, solutions: false }).map((part) => part.id),
    ["memory", "graph"]);
  assert.deepEqual(knowledgeParts({ memory: false, solutions: true }).map((part) => part.id),
    ["solutions", "graph"]);
  assert.deepEqual(knowledgeParts({ memory: false, solutions: false }), []);
});

// ── disposition ─────────────────────────────────────────────────────────

test("la disposition est déterministe, finie et sépare les nœuds", () => {
  const first = layout(GRAPH);
  const second = layout({ nodes: [...GRAPH.nodes].reverse(), links: [...GRAPH.links].reverse() });
  assert.deepEqual(first, second);
  for (const node of first.nodes) {
    assert.ok(Number.isFinite(node.x) && Number.isFinite(node.y), node.id);
    assert.ok(node.r >= 14, node.id);
  }
  for (let i = 0; i < first.nodes.length; i++) for (let j = i + 1; j < first.nodes.length; j++) {
    const a = first.nodes[i], b = first.nodes[j];
    assert.ok(Math.hypot(a.x - b.x, a.y - b.y) >= a.r + b.r + 7.9, `${a.id} / ${b.id}`);
  }
  const a = first.nodes.find((node) => node.id === "note:a");
  const isolated = first.nodes.find((node) => node.id === "note:isolated");
  assert.ok(a.r > isolated.r); // la taille suit le nombre de liens
});

test("mille notes et mille solutions restent une disposition bornée", () => {
  const nodes = Array.from({ length: 1000 }, (_, i) => ({
    id: `n${i}`, kind: i < 500 ? "note" : "solution", name: `Nœud ${i}`,
  }));
  const links = Array.from({ length: 1000 }, (_, i) => ({
    source: `n${i}`, target: `n${(i * 37 + 11) % 1000}`, kind: "note",
  }));
  const result = layout({ nodes, links });
  assert.equal(result.nodes.length, 1000);
  assert.equal(result.edges.length, 1000);
  assert.ok(result.nodes.every((node) => Number.isFinite(node.x) && Number.isFinite(node.y)));
  for (let i = 0; i < result.nodes.length; i++) for (let j = i + 1; j < result.nodes.length; j++) {
    const a = result.nodes[i], b = result.nodes[j];
    if (Math.hypot(a.x - b.x, a.y - b.y) < a.clearance + b.clearance + 7.9) {
      assert.fail(`${a.id} superpose ${b.id} ou son libellé`);
    }
  }
});

test("vingt et un nœuds restent dans un canevas large et compact", () => {
  const nodes = Array.from({ length: 21 }, (_, i) => ({
    id: `n${i}`, kind: "note", name: `/memories/n${i}.md`, path: `/memories/n${i}.md`,
  }));
  const links = Array.from({ length: 25 }, (_, i) => ({
    source: `n${i}`, target: `n${(i * 7 + 3) % 21}`, kind: "note",
  }));
  const result = layout({ nodes, links });
  assert.ok(result.width > result.height, `${result.width} × ${result.height}`);
  assert.ok(result.width * result.height < 1_000_000,
    `canevas trop étalé : ${result.width} × ${result.height}`);
});

test("la disposition vient des forces, quelles que soient la taille et la forme du graphe", () => {
  const shapes = {
    "liens croisés": (i, n) => i % 4 ? [Math.floor(i / 3)] : [Math.floor(i / 3), (i * 37) % n],
    "arbre": (i) => i ? [Math.floor((i - 1) / 3)] : [],
    "carrefours": (i) => [i % 10],
    "sans lien": () => [],
    "complet": (i, n) => Array.from({ length: n - 1 - i }, (_, k) => i + 1 + k),
  };
  for (const [shape, targets] of Object.entries(shapes)) {
    for (const count of shape === "complet" ? [100] : shape === "liens croisés" ? [200, 480, 1000] : [300]) {
      const name = `${shape}, ${count} nœuds`;
      const graph = {
        nodes: Array.from({ length: count }, (_, i) => ({ id: `n${i}`, kind: "note", name: `n${i}` })),
        links: Array.from({ length: count }, (_, i) => targets(i, count)
          .map((target) => ({ source: `n${i}`, target: `n${target}`, kind: "note" }))).flat(),
      };
      const { nodes, edges } = layout(graph);
      assert.deepEqual(layout(graph).nodes, nodes, name);
      let total = 0;
      for (let i = 0; i < count; i++) for (let j = i + 1; j < count; j++) {
        const a = nodes[i], b = nodes[j], distance = Math.hypot(a.x - b.x, a.y - b.y);
        // Écrit ainsi, un NaN échoue aussi.
        if (!(distance >= a.r + b.r)) assert.fail(`${name} : ${a.id} superpose ${b.id}`);
        total += distance;
      }
      for (const axis of ["x", "y"]) {
        const distinct = new Set(nodes.map((node) => Math.round(node[axis]))).size;
        assert.ok(distinct > 5 * Math.sqrt(count), `${name} : grille, ${distinct} ${axis} distincts`);
      }
      // Sans lien, ou quand tout est lié à tout, il n'y a rien à rapprocher.
      if (shape === "sans lien" || shape === "complet") continue;
      const linked = edges.reduce((sum, edge) =>
        sum + Math.hypot(edge.x1 - edge.x2, edge.y1 - edge.y2), 0) / edges.length;
      const arbitrary = total / (count * (count - 1) / 2);
      assert.ok(linked < arbitrary * 0.4,
        `${name} : liens ${linked.toFixed(1)}, paires ${arbitrary.toFixed(1)}`);
    }
  }
}, 30_000);

test("les liens restent plus courts que les paires quelconques", () => {
  for (const count of [300, 1000]) {
    const nodes = Array.from({ length: count }, (_, i) => ({
      id: `n${i}`, kind: "note", name: `/memories/n${i}.md`, path: `/memories/n${i}.md`,
    }));
    const links = Array.from({ length: Math.floor(count * 1.2) }, (_, i) => ({
      source: `n${i}`, target: `n${(i * 37 + 11) % count}`, kind: "note",
    }));
    const result = layout({ nodes, links });
    const at = new Map(result.nodes.map((node) => [node.id, node]));
    const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
    const linked = result.edges.reduce((sum, edge) =>
      sum + distance(at.get(edge.source), at.get(edge.target)), 0) / result.edges.length;
    let total = 0, pairs = 0;
    for (let i = 0; i < count; i += 7) for (let j = i + 1; j < count; j += 11) {
      total += distance(result.nodes[i], result.nodes[j]);
      pairs++;
    }
    const arbitrary = total / pairs;
    assert.ok(linked < arbitrary * 0.65,
      `${count} nœuds : liens ${linked.toFixed(1)}, paires ${arbitrary.toFixed(1)}`);
    for (const node of result.nodes) {
      assert.ok(node.clearance >= node.r, `${node.id} n'a pas de place pour son libellé`);
    }
  }
});

// ── composant ───────────────────────────────────────────────────────────

test("choisir un nœud montre ses liens et ouvre la note ou la solution", async () => {
  const { panel, events } = mount(KnowledgeGraph);
  await reply("GET", "/ui/knowledge/graph", GRAPH);
  panel.select("note:a");
  assert.equal(panel.selectedNode.value.path, "/memories/a.md");
  assert.deepEqual(panel.outgoing.value.map((link) => link.target), ["note:b", "missing:c", "solution:s"]);
  assert.equal(panel.backlinks.value.length, 0);
  panel.openNode();
  assert.deepEqual(events.at(-1), { open: { part: "memory", path: "/memories/a.md" } });
  panel.select("solution:s");
  panel.openNode();
  assert.deepEqual(events.at(-1), { open: { part: "solutions", id: "s" } });
  assert.equal(panel.missingPath("v1.2"), "/memories/v1.2.md");
  assert.equal(panel.missingPath("note.txt"), "/memories/note.txt");
  assert.equal(panel.missingPath("note.md"), "/memories/note.md");
  panel.select("missing:c");
  panel.openNode();
  assert.deepEqual(events.at(-1), { open: { part: "memory", path: "/memories/c.md", create: true } });
  const count = events.length;
  panel.nodes.value = [...panel.nodes.value, { id: "missing:upper", kind: "missing", name: "SOLUTION:x",
    target: "SOLUTION:x", ambiguous: false }];
  panel.select("missing:upper");
  panel.openNode();
  assert.equal(events.length, count);
});

test("seuls les liens touchant le nœud actif sont mis en avant", async () => {
  const html = await renderGraph(GRAPH, (state) => state.select("note:a"));
  const correction = html.match(/<line[^>]*><title>correction<\/title><\/line>/)?.[0];
  assert.ok(correction);
  assert.match(correction, /dim/);
  assert.doesNotMatch(correction, /near/);
});

test("la zone de clic agrandie reste invisible et cliquable", async () => {
  const html = await renderGraph(GRAPH);
  const hits = html.match(/<circle[^>]*pointer-events="all"[^>]*>/g) || [];
  assert.equal(hits.length, GRAPH.nodes.length);
  for (const hit of hits) {
    assert.match(hit, /fill="transparent" stroke="none"/);
    assert.doesNotMatch(hit, /class=/);
  }
  assert.equal(html.match(/class="node-shape"/g)?.length, GRAPH.nodes.length);
  // Une règle de la feuille l'emporte sur ces attributs : aucune ne doit viser
  // les cercles par leur balise.
  const css = readFileSync(join(import.meta.dirname,
    "../../llm_proxy/ui/web/static/styles/knowledge.css"), "utf8");
  assert.match(css, /\.node-shape/);
  assert.doesNotMatch(css, /\bcircle\b/);
});

test("la recherche estompe sans recalculer et les isolés partent sans déplacer", async () => {
  const { panel } = mount(KnowledgeGraph);
  await reply("GET", "/ui/knowledge/graph", GRAPH);
  const before = panel.drawing.value;
  const positions = new Map(before.nodes.map((node) => [node.id, [node.x, node.y]]));
  panel.query.value = "solution";
  await settle();
  assert.equal(panel.drawing.value, before);
  assert.equal(panel.visible.value.nodes.length, GRAPH.nodes.length);
  assert.equal(panel.matchCount.value, 1);
  assert.ok(panel.isDim("note:a"));
  assert.ok(!panel.isDim("solution:s"));
  panel.query.value = "";
  panel.hideIsolated.value = true;
  await settle();
  assert.equal(panel.drawing.value, before);
  assert.ok(!panel.visible.value.nodes.some((node) => node.id === "note:isolated"));
  for (const node of panel.visible.value.nodes) {
    assert.deepEqual([node.x, node.y], positions.get(node.id));
  }
});

test("un appui choisit, un glissement déplace et un clic vide annule", async () => {
  const { panel } = mount(KnowledgeGraph);
  await reply("GET", "/ui/knowledge/graph", GRAPH);
  let captures = 0;
  panel.svg.value = {
    setPointerCapture() { captures++; },
    hasPointerCapture() { return captures > 0; },
    releasePointerCapture() { captures--; },
    getBoundingClientRect() { return { width: 100, height: 100, left: 0, top: 0 }; },
  };
  const onNode = { closest: () => ({ dataset: { nodeId: "note:a" } }) };
  panel.pointerDown({ button: 0, pointerId: 1, clientX: 0, clientY: 0, target: onNode });
  assert.equal(captures, 0);
  panel.pointerUp({ pointerId: 1 });
  assert.equal(panel.selected.value, "note:a");

  panel.pointerDown({ button: 0, pointerId: 2, clientX: 0, clientY: 0, target: onNode });
  panel.pointerMove({ pointerId: 2, clientX: 20, clientY: 0 });
  panel.pointerUp({ pointerId: 2 });
  assert.notEqual(panel.pan.value.x, 0);
  assert.equal(panel.selected.value, "note:a");
  panel.nodeClick("note:b");
  assert.equal(panel.selected.value, "note:a");

  panel.pointerDown({ button: 0, pointerId: 3, clientX: 0, clientY: 0, target: { closest: () => null } });
  panel.pointerUp({ pointerId: 3 });
  assert.equal(panel.selected.value, null);
});

test("les outils restent visibles quand la recherche ou les isolés vident le dessin", async () => {
  for (const change of [
    (state) => { state.query.value = "introuvable"; },
    (state) => {
      state.nodes.value = [{ id: "iso", kind: "note", name: "/memories/iso.md", path: "/memories/iso.md" }];
      state.links.value = [];
      state.hideIsolated.value = true;
    },
  ]) {
    const html = await renderGraph(GRAPH, change);
    assert.match(html, /aria-label="Chercher un nœud"/);
    assert.match(html, /Masquer les nœuds isolés/);
  }
});

test("les libellés sont courts, avec légende et natures de liens en français", async () => {
  const html = await renderGraph(GRAPH, (state) => state.select("note:a"));
  assert.match(html, /class="node-name"[^>]*>a<\/text>/);
  assert.doesNotMatch(html, /node-kind/);
  assert.match(html, /graph-legend/);
  assert.match(html, /\/memories\/a\.md/);
  assert.match(html, /manquant/);
  assert.doesNotMatch(html, />missing</);
  const solution = await renderGraph(GRAPH, (state) => state.select("solution:s"));
  assert.match(solution, /correction/);
  assert.doesNotMatch(html, />note</);
});

test("le texte, les formes et le zoom restent lisibles sur un grand graphe", async () => {
  const { panel } = mount(KnowledgeGraph);
  await reply("GET", "/ui/knowledge/graph", GRAPH);
  panel.viewport.value = { width: 671, height: 540 };
  assert.ok(Math.abs(panel.fontSize.value * panel.scale.value - 12) < 1e-9);
  const node = panel.visible.value.nodes[0];
  assert.ok(panel.shapeRadiusFor(node) * panel.scale.value >= 3);
  assert.ok(panel.hitRadiusFor(node) * panel.scale.value >= 10);

  panel.nodes.value = Array.from({ length: 1000 }, (_, i) => ({
    id: `n${i}`, kind: "note", name: `/memories/n${i}.md`, path: `/memories/n${i}.md`,
  }));
  panel.links.value = Array.from({ length: 1200 }, (_, i) => ({
    source: `n${i}`, target: `n${(i * 37 + 11) % 1000}`, kind: "note",
  }));
  await settle();
  const limit = panel.zoomMaximum.value;
  assert.ok(limit > 5);
  const initialLabels = panel.labelIds.value.size;
  assert.ok(initialLabels < 1000);
  panel.zoomBy(1000);
  await settle();
  assert.equal(panel.zoom.value, limit);
  assert.equal(panel.scale.value, 1);
  assert.ok(panel.labelIds.value.size > 0);
  const html = await renderGraph(GRAPH);
  assert.match(html, /vector-effect="non-scaling-stroke"/);
});

test("l'état vide explique comment créer un lien", async () => {
  const { panel } = mount(KnowledgeGraph);
  await reply("GET", "/ui/knowledge/graph", { nodes: [], links: [] });
  assert.equal(panel.enabled.value, true);
  assert.equal(panel.visible.value.nodes.length, 0);
  const html = await renderGraph({ nodes: [], links: [] });
  assert.match(html, /Aucune connaissance reliée[\s\S]*\[\[autre-note\]\]/);
});
