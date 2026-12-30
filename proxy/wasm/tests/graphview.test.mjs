// Les calculs purs de lisibilité à l'écran du graphe des connaissances.
import { test } from "vitest";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { screenScale, svgFontSize, visibleLabels, zoomLimit } from "../../llm_proxy/ui/web/static/knowledge/graphview.js";

const box = (x, y, width, height) => ({ x, y, width, height });

test("l'échelle et la taille du texte suivent le SVG réel", () => {
  const scale = screenScale(box(0, 0, 200, 100), 100, 100);
  assert.equal(scale, 0.5);
  assert.equal(svgFontSize(scale, 12), 24);
  assert.equal(screenScale(box(0, 0, 100, 200), 100, 100), 0.5);
});

test("les noms prioritaires sont choisis sans se chevaucher et le zoom en révèle", () => {
  const nodes = [
    { id: "active", label: "active", x: 0, y: 0, r: 10, degree: 1 },
    { id: "near", label: "near", x: 100, y: 0, r: 10, degree: 2 },
    { id: "match", label: "match", x: 200, y: 0, r: 10, degree: 3 },
    { id: "other", label: "other", x: 260, y: 0, r: 10, degree: 4 },
  ];
  const options = { scale: 0.5, viewBox: box(-100, -100, 800, 400), width: 400, height: 200,
    selected: "active", neighbors: new Set(["active", "near"]), matches: new Set(["match"]) };
  const first = visibleLabels(nodes, options);
  assert.ok(first.has("active"));
  assert.ok(first.has("near"));
  assert.ok(!first.has("other"));
  const zoomed = visibleLabels(nodes, { ...options, scale: 1, viewBox: box(-100, -100, 400, 200) });
  assert.ok(zoomed.size >= first.size);
  assert.ok(zoomed.has("other"));
});

test("un résultat de recherche prime sur le degré des autres noms", () => {
  const nodes = [
    { id: "busy", label: "busy", x: 0, y: 0, r: 10, degree: 99 },
    { id: "found", label: "found", x: 0, y: 0, r: 10, degree: 0 },
  ];
  const visible = visibleLabels(nodes, { scale: 1, viewBox: box(-100, -100, 200, 200),
    width: 200, height: 200, matches: new Set(["found"]) });
  assert.ok(visible.has("found"));
  assert.ok(!visible.has("busy"));
});

test("les nœuds estompés restent lisibles en thème sombre", () => {
  const css = readFileSync(join(import.meta.dirname,
    "../../llm_proxy/ui/web/static/styles/knowledge.css"), "utf8");
  assert.match(css, /\.knowledge-node\.dim \{ opacity: \.48; \}/);
  assert.match(css, /\.graph-canvas line\.dim \{ opacity: \.28; \}/);
});

test("la limite de zoom dépend de la taille du dessin", () => {
  assert.ok(zoomLimit({ width: 10000, height: 8000 }, 671, 540) > 5);
  assert.ok(zoomLimit({ width: 400, height: 300 }, 671, 540) >= 2);
});
