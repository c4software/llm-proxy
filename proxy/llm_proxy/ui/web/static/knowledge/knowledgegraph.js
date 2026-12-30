// @ts-check
/*
  La mise en page du graphe des connaissances, sans Vue et sans dépendance.
  Les nœuds sont triés par identifiant et partent de positions déterministes :
  les mêmes données donnent les mêmes coordonnées. Les forces refroidissent
  jusqu'à l'arrêt ; une séparation finale garantit des nœuds non superposés.
*/

/** @typedef {{id: string, kind: string, name: string, path?: string,
 * solution?: string, target?: string, ambiguous?: boolean,
 * candidates?: string[]}} KnowledgeNode */
/** @typedef {{source: string, target: string, kind: string,
 * candidates?: string[]}} KnowledgeLink */

const BASE_RADIUS = 14;
const LINK_DISTANCE = 92;
const MARGIN = 8; // espace minimal entre deux réserves (`clearance`)
const REPULSION = 500;
const GRAVITY = 0.12;
const DAMPING = 0.6;
const MIN_STEPS = 60;
const MAX_STEPS = 300;
const PAIR_BUDGET = 6e7; // paires visitées par les forces, hors MIN_STEPS
const SEPARATION_PASSES = 100;

const compareText = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const byId = (a, b) => compareText(a.id, b.id);
const finite = (value, fallback = 0) => Number.isFinite(value) ? value : fallback;

function labelOf(node) {
  const value = String(node.kind === "note" && node.path ? node.path : node.name || node.id);
  const basename = value.split("/").pop() || value;
  const label = node.kind === "note" ? basename.replace(/\.md$/i, "") : String(node.name || value);
  return label.length > 28 ? label.slice(0, 27) + "…" : label;
}

/** Écarte d'une passe les nœuds trop proches ; dit s'il y en avait. */
function separate(x, y, room) {
  let moved = false;
  for (let i = 0; i < x.length; i++) for (let j = i + 1; j < x.length; j++) {
    // 0.01 : deux nœuds confondus s'écartent aussi.
    const dx = x[j] - x[i] || 0.01, dy = y[j] - y[i], minimum = room[i] + room[j];
    const square = dx * dx + dy * dy;
    if (square >= minimum * minimum) continue;
    const push = (minimum / Math.sqrt(square) - 1) / 2;
    x[i] -= dx * push; y[i] -= dy * push;
    x[j] += dx * push; y[j] += dy * push;
    moved = true;
  }
  return moved;
}

/** Le facteur, d'au moins 1, dont dilater le dessin pour que rien ne se touche. */
function dilation(x, y, room) {
  let factor = 1;
  for (let i = 0; i < x.length; i++) for (let j = i + 1; j < x.length; j++) {
    const dx = x[j] - x[i], dy = y[j] - y[i], minimum = room[i] + room[j];
    factor = Math.max(factor, minimum * minimum / (dx * dx + dy * dy));
  }
  return Math.sqrt(factor);
}

/**
 * Place les nœuds par forces. `graph` est `{nodes, links}` ; les liens vers
 * un nœud absent sont ignorés. Les rayons crescent avec le nombre de liens.
 * @param {{nodes: KnowledgeNode[], links: KnowledgeLink[]}} graph
 */
export function layout(graph) {
  const sourceNodes = [...(graph.nodes || [])].sort(byId);
  const ids = new Set(sourceNodes.map((node) => node.id));
  const seen = new Set();
  const links = (graph.links || []).filter((link) => {
    const key = `${link.source}\u0000${link.target}\u0000${link.kind}`;
    if (!ids.has(link.source) || !ids.has(link.target) || link.source === link.target || seen.has(key)) return false;
    seen.add(key);
    return true;
  }).sort((a, b) => compareText(a.source, b.source)
    || compareText(a.target, b.target) || compareText(a.kind, b.kind));
  const degree = new Map(sourceNodes.map((node) => [node.id, 0]));
  for (const link of links) {
    degree.set(link.source, (degree.get(link.source) || 0) + 1);
    degree.set(link.target, (degree.get(link.target) || 0) + 1);
  }
  const count = sourceNodes.length;
  if (!count) return { width: 0, height: 0, nodes: [], edges: [] };
  /** @type {any[]} */
  const points = sourceNodes.map((node) => {
    const radius = BASE_RADIUS + Math.log2((degree.get(node.id) || 0) + 1) * 4;
    const label = labelOf(node);
    const labelWidth = Math.min(170, Math.max(36, label.length * 7));
    // Seules les formes réservent de la place dans les forces. Les noms,
    // masqués quand ils se gênent, sont traités à l'écran par graphview.js.
    const clearance = radius + 8;
    return { ...node, degree: degree.get(node.id) || 0, r: radius, label,
      labelWidth, clearance, x: 0, y: 0 };
  });
  const at = new Map(points.map((point) => [point.id, point]));
  const index = new Map(points.map((point, i) => [point.id, i]));

  // Ordre de départ : chaque composante en largeur, pour que les voisins
  // partent proches les uns des autres.
  const adjacency = new Map(points.map((point) => [point.id, []]));
  for (const link of links) {
    adjacency.get(link.source)?.push(link.target);
    adjacency.get(link.target)?.push(link.source);
  }
  const ordered = [], bfsSeen = new Set();
  for (const point of points) {
    if (bfsSeen.has(point.id)) continue;
    const queue = [point.id];
    bfsSeen.add(point.id);
    for (let head = 0; head < queue.length; head++) {
      const id = queue[head];
      ordered.push(index.get(id));
      for (const next of adjacency.get(id) || []) {
        if (!bfsSeen.has(next)) { bfsSeen.add(next); queue.push(next); }
      }
    }
  }
  // Départ en spirale de tournesol : un disque régulier, sans axe privilégié.
  const x = new Float64Array(count), y = new Float64Array(count);
  const vx = new Float64Array(count), vy = new Float64Array(count);
  const room = Float64Array.from(points, (point) => point.clearance + MARGIN / 2);
  const spacing = 2 * Math.max(...room);
  ordered.forEach((i, rank) => {
    const distance = spacing * Math.sqrt(rank + 0.5) / 2;
    const angle = rank * Math.PI * (3 - Math.sqrt(5));
    x[i] = distance * Math.cos(angle);
    y[i] = distance * Math.sin(angle);
  });

  // La raideur d'un lien est partagée entre les liens de son bout le moins
  // relié, et le bout le plus relié bouge le moins : un carrefour ne s'emballe
  // pas sous la somme de ses liens. Ses liens s'allongent aussi avec la place
  // que demande le disque de ses voisins.
  const springs = links.map((link) => {
    const a = index.get(link.source) ?? 0, b = index.get(link.target) ?? 0;
    const da = points[a].degree, db = points[b].degree;
    return { a, b, strength: 1 / Math.min(da, db), share: da / (da + db),
      length: Math.max(LINK_DISTANCE, room[a] + room[b] + 12,
        BASE_RADIUS * 2 * Math.sqrt(Math.max(da, db))) };
  });
  const steps = Math.max(MIN_STEPS,
    Math.min(MAX_STEPS, Math.ceil(PAIR_BUDGET / (count * count / 2))));
  for (let step = 0; step < steps; step++) {
    // Le refroidissement (de 1 à 0,001) amène la simulation à l'arrêt.
    const heat = 0.001 ** (step / steps);
    for (const { a, b, strength, share, length } of springs) {
      const dx = x[b] + vx[b] - x[a] - vx[a], dy = y[b] + vy[b] - y[a] - vy[a];
      const distance = Math.sqrt(dx * dx + dy * dy) || 1;
      const pull = (distance - length) / distance * strength * heat;
      vx[a] += dx * pull * (1 - share); vy[a] += dy * pull * (1 - share);
      vx[b] -= dx * pull * share; vy[b] -= dy * pull * share;
    }
    for (let i = 0; i < count; i++) {
      for (let j = i + 1; j < count; j++) {
        const dx = x[i] - x[j], dy = y[i] - y[j];
        const square = dx * dx + dy * dy;
        const push = REPULSION * heat / Math.max(square, 100);
        vx[i] += dx * push; vy[i] += dy * push;
        vx[j] -= dx * push; vy[j] -= dy * push;
      }
      // Une attraction vers le centre évite que les groupes s'éloignent.
      vx[i] -= x[i] * GRAVITY * heat;
      vy[i] -= y[i] * GRAVITY * heat;
    }
    for (let i = 0; i < count; i++) {
      x[i] += vx[i] *= DAMPING;
      y[i] += vy[i] *= DAMPING;
    }
    separate(x, y, room);
  }

  // Quelques passes écartent les dernières formes qui se touchent ; dilater
  // l'ensemble du peu qui manque encore garantit l'écart sans déformer.
  for (let pass = 0; pass < SEPARATION_PASSES && separate(x, y, room); pass++);
  const factor = dilation(x, y, room);
  points.forEach((point, i) => { point.x = x[i] * factor; point.y = y[i] * factor; });

  // Si le graphe est plus haut que large, le tourner préserve les distances
  // et les non-recouvrements tout en donnant un canevas plus large que haut.
  const rawMinX = Math.min(...points.map((point) => point.x - point.clearance));
  const rawMaxX = Math.max(...points.map((point) => point.x + point.clearance));
  const rawMinY = Math.min(...points.map((point) => point.y - point.clearance));
  const rawMaxY = Math.max(...points.map((point) => point.y + point.clearance));
  if (rawMaxY - rawMinY > rawMaxX - rawMinX) {
    const centerX = (rawMinX + rawMaxX) / 2, centerY = (rawMinY + rawMaxY) / 2;
    for (const point of points) {
      const oldX = point.x;
      point.x = centerX + point.y - centerY;
      point.y = centerY - oldX + centerX;
    }
  }

  const extentX = (point) => Math.max(point.clearance, point.labelWidth / 2 + 10);
  const minX = Math.min(...points.map((point) => point.x - extentX(point)));
  const maxX = Math.max(...points.map((point) => point.x + extentX(point)));
  const minY = Math.min(...points.map((point) => point.y - point.clearance));
  const maxY = Math.max(...points.map((point) => point.y
    + Math.max(point.r + 38, point.clearance)));
  const offsetX = 72 - minX, offsetY = 42 - minY;
  for (const point of points) { point.x += offsetX; point.y += offsetY; }
  const publicNodes = points.map((point) => ({
    ...point, x: finite(point.x), y: finite(point.y),
  }));
  return {
    width: finite(maxX - minX + 144, 0),
    height: finite(maxY - minY + 42 + 62, 0),
    nodes: publicNodes,
    edges: links.map((link) => {
      const a = at.get(link.source), b = at.get(link.target);
      return { ...link, x1: finite(a.x), y1: finite(a.y),
        x2: finite(b.x), y2: finite(b.y) };
    }),
  };
}
