// Le graphe d'une solution gardée (web/static/modules/solutions/solutiongraph.js) :
// ce qui relie les étapes, et leur mise en page.
import { test } from "vitest";
import assert from "node:assert/strict";
import { graphOf, layout, NODE } from "../../llm_proxy/ui/web/static/modules/solutions/solutiongraph.js";

/** Les abscisses d'un lien à la hauteur `y` (tracé M, C, L : « x y »). */
const crossing = (edge, y) => [...edge.d.matchAll(/(-?[\d.]+) (-?[\d.]+)/g)]
  .filter((m) => Number(m[2]) === y).map((m) => Number(m[1]));

const solution = (...steps) => ({ problem: "P", result: "R",
  steps: steps.map(([kind, ...after]) => ({ kind, text: kind, after })) });

test("le résultat découle des étapes que rien ne suit, hors pistes écartées", () => {
  for (const [s, want] of [
    [solution(["hypothesis", 0], ["dead_end", 1], ["cause", 0]), [3]],
    [solution(["finding", 0], ["finding", 0]), [1, 2]],
    [solution(["cause", 0], ["action", 1], ["dead_end", 1]), [2]],
    // Une piste écartée notée en dernier : le résultat reste sous l'action.
    [solution(["cause", 0], ["action", 1], ["dead_end", 2]), [2]],
    // Que des pistes écartées : la dernière, plutôt qu'un résultat isolé.
    [solution(["dead_end", 0], ["dead_end", 0]), [2]],
  ]) assert.deepEqual(graphOf(s).at(-1).after, want, JSON.stringify(s.steps));
});

test("chaque nœud est sous ceux dont il découle, sans recouvrement, dans le cadre", () => {
  // Deux pistes, un lien qui saute des rangées (0 → 5), une jonction.
  const s = solution(["hypothesis", 0], ["check", 1], ["dead_end", 2], ["hypothesis", 0], ["cause", 0, 2, 4],
                     ["action", 5]);
  const { nodes, edges, width, height } = layout(s);
  assert.equal(nodes.length, 8);
  assert.deepEqual(edges.map((e) => [e.from, e.to]),
                   [[0, 1], [1, 2], [2, 3], [0, 4], [0, 5], [2, 5], [4, 5], [5, 6], [6, 7]]);
  for (const { from, to } of edges) assert.ok(nodes[to].y >= nodes[from].y + NODE.height, `${from} → ${to}`);
  for (const a of nodes) {
    assert.ok(a.x >= 0 && a.x + NODE.width <= width && a.y >= 0 && a.y + NODE.height <= height, `${a.id} hors cadre`);
    for (const b of nodes) {
      assert.ok(a.id >= b.id || a.y !== b.y || Math.abs(a.x - b.x) >= NODE.width, `${a.id} sur ${b.id}`);
    }
  }
});

test("une piste écartée se range sous l'étape dont elle découle", () => {
  const { nodes, edges } = layout(solution(["check", 0], ["check", 0], ["dead_end", 2], ["check", 2]));
  assert.ok(nodes[1].x < nodes[2].x);
  // Le lien de 1 au résultat traverse la rangée de 3 : à sa gauche, comme 1 est à gauche de 2.
  const [x] = crossing(edges.find((e) => e.from === 1 && e.to === 5), nodes[3].y);
  assert.ok(x < nodes[3].x, "le lien de 1 croise celui de la piste 3");
});

test("le résultat est en bas, sous toutes les étapes", () => {
  for (const s of [solution(["hypothesis", 0], ["check", 1], ["finding", 2], ["dead_end", 3], ["hypothesis", 0], ["cause", 5]),
                   solution(["cause", 0], ["action", 1], ["dead_end", 2])]) {
    const { nodes, height } = layout(s);
    const result = nodes.at(-1);
    for (const n of nodes.slice(0, -1)) assert.ok(n.y + NODE.height < result.y, `${n.id} à côté du résultat ou dessous`);
    assert.equal(result.y + NODE.height, height);
  }
});

test("un lien qui saute une rangée passe à côté de ses nœuds", () => {
  const { nodes, edges } = layout(solution(["check", 0], ["finding", 1], ["cause", 0, 2]));
  const long = edges.find((e) => e.from === 0 && e.to === 3);
  const crossed = nodes.filter((n) => n.id === 1 || n.id === 2);
  for (const n of crossed) {
    const at = [...crossing(long, n.y), ...crossing(long, n.y + NODE.height)];
    assert.ok(at.length, `le lien traverse la rangée de ${n.id}`);
    for (const x of at) assert.ok(x < n.x || x > n.x + NODE.width, `le lien passe sur ${n.id}`);
  }
});
