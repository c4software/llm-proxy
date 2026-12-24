// @ts-check
/*
  Le GRAPHE d'une solution gardée (SolutionGraph.vue le dessine), sans Vue :
  le problème en haut, les étapes du raisonnement, le résultat en bas. Une
  étape dit de quelles étapes elle découle (`after`, 0 = le problème,
  storage/solutions.py), toujours des précédentes : il n'y a pas de cycle.
  Le résultat découle des étapes que rien ne suit, hors pistes écartées ;
  à défaut, de la dernière étape qui n'en est pas une.

  Rangée d'un nœud : le plus long chemin depuis le problème ; le résultat a
  la sienne, sous toutes les autres. Un lien qui saute des rangées y passe
  par des points de passage, pour contourner les nœuds. Dans une rangée, l'ordre suit celui des voisins (barycentre), ce
  qui limite les croisements.
*/
export const NODE = { width: 176, height: 92 };
const GAP = { x: 20, y: 40 };
const PASS = 18;                    // largeur d'un point de passage
// Impair : le dernier passage range chaque nœud sous ceux dont il découle,
// y compris une piste écartée, que rien ne suit.
const SWEEPS = 5;

/** @typedef {{kind: string, text: string, after: number[]}} Step */
/** @typedef {{id: number, kind: string, text: string, x: number, y: number}} Node */
/** @typedef {{row: number, width: number, up: Item[], down: Item[], x: number}} Item */

/** Les nœuds et ce dont chacun découle : 0 le problème, 1…n les étapes,
 * n + 1 le résultat.
 * @param {{problem: string, steps: Step[], result: string}} solution */
export function graphOf({ problem, steps, result }) {
  const followed = new Set(steps.flatMap((s) => s.after));
  const tips = steps.map((_, i) => i + 1)
    .filter((n) => !followed.has(n) && steps[n - 1].kind !== "dead_end");
  return [{ id: 0, kind: "problem", text: problem, after: /** @type {number[]} */ ([]) },
          ...steps.map((s, i) => ({ id: i + 1, kind: s.kind, text: s.text, after: s.after })),
          { id: steps.length + 1, kind: "result", text: result,
            after: tips.length ? tips : [steps.findLastIndex((s) => s.kind !== "dead_end") + 1 || steps.length] }];
}

/** Les nœuds placés (coin haut gauche), les liens en tracés SVG, la taille.
 * @param {{problem: string, steps: Step[], result: string}} solution */
export function layout(solution) {
  const graph = graphOf(solution);
  /** @type {Item[]} */
  const items = [];
  /** @type {Item[][]} */
  const rows = [];
  /** @param {number} row @param {number} width */
  const add = (row, width) => {
    const item = { row, width, up: [], down: [], x: 0 };
    (rows[row] ||= []).push(item);
    return item;
  };
  for (const n of graph) {
    const row = n.kind === "result" ? rows.length
      : n.after.length ? 1 + Math.max(...n.after.map((a) => items[a].row)) : 0;
    items.push(add(row, NODE.width));
  }
  const links = graph.flatMap((n) => n.after.map((a) => {
    const path = [items[a]];
    for (let row = items[a].row + 1; row < items[n.id].row; row++) path.push(add(row, PASS));
    path.push(items[n.id]);
    path.slice(1).forEach((item, i) => { item.up.push(path[i]); path[i].down.push(item); });
    return { from: a, to: n.id, path };
  }));

  /** @param {Item[]} row */
  const span = (row) => row.reduce((w, i) => w + i.width + GAP.x, -GAP.x);
  const width = Math.max(...rows.map(span));
  /** Une rangée centrée, dans son ordre. @param {Item[]} row */
  const place = (row) => {
    let x = (width - span(row)) / 2;
    for (const i of row) { i.x = x; x += i.width + GAP.x; }
  };
  rows.forEach(place);
  /** @param {Item} i */
  const center = (i) => i.x + i.width / 2;
  /** @param {Item[]} row @param {"up" | "down"} side */
  const sort = (row, side) => {
    const at = new Map(row.map((i) => [i, i[side].length
      ? i[side].reduce((sum, o) => sum + center(o), 0) / i[side].length : center(i)]));
    row.sort((a, b) => /** @type {number} */ (at.get(a)) - /** @type {number} */ (at.get(b)));
    place(row);
  };
  for (let n = 0; n < SWEEPS; n++) {
    if (n % 2) rows.toReversed().forEach((row) => sort(row, "down"));
    else rows.forEach((row) => sort(row, "up"));
  }

  /** @param {number} row */
  const top = (row) => row * (NODE.height + GAP.y);
  return {
    width, height: top(rows.length - 1) + NODE.height,
    nodes: graph.map((n) => ({ id: n.id, kind: n.kind, text: n.text,
                               x: items[n.id].x, y: top(items[n.id].row) })),
    edges: links.map(({ from, to, path }) => ({ from, to, d: path.slice(1).map((item, i) => {
      // D'une rangée à la suivante, puis tout droit à travers elle.
      const x0 = center(path[i]), y0 = top(path[i].row) + NODE.height, x1 = center(item), y1 = top(item.row);
      return `${i ? "L" : "M"}${x0} ${y0}C${x0} ${y0 + GAP.y / 2} ${x1} ${y1 - GAP.y / 2} ${x1} ${y1}`;
    }).join("") })),
  };
}
