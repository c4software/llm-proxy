// @ts-check
/*
  La mise en page du graphe des connaissances, sans Vue et sans dépendance.
  Les nœuds sont triés par identifiant et les forces utilisent des positions
  initiales déterministes : les mêmes données donnent les mêmes coordonnées.
  La simulation est bornée pour rester utilisable avec 500 notes et 500
  solutions ; une passe de séparation garantit des nœuds non superposés.
*/

/** @typedef {{id: string, kind: string, name: string, path?: string,
 * solution?: string, target?: string, ambiguous?: boolean,
 * candidates?: string[]}} KnowledgeNode */
/** @typedef {{source: string, target: string, kind: string,
 * candidates?: string[]}} KnowledgeLink */

const BASE_RADIUS = 14;
const LINK_DISTANCE = 92;
const MAX_ITERATIONS = 60;

const compareText = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const byId = (a, b) => compareText(a.id, b.id);
const finite = (value, fallback = 0) => Number.isFinite(value) ? value : fallback;

function labelOf(node) {
  const value = String(node.kind === "note" && node.path ? node.path : node.name || node.id);
  const basename = value.split("/").pop() || value;
  const label = node.kind === "note" ? basename.replace(/\.md$/i, "") : String(node.name || value);
  return label.length > 28 ? label.slice(0, 27) + "…" : label;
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
      labelWidth, clearance, x: 0, y: 0, vx: 0, vy: 0 };
  });
  const at = new Map(points.map((point) => [point.id, point]));
  const index = new Map(points.map((point, i) => [point.id, i]));

  // Une initialisation en largeur d'abord place d'abord les voisins dans
  // chaque composante. Les forces les affinent sans repartir d'une grille.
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
      ordered.push(at.get(id));
      for (const next of adjacency.get(id) || []) {
        if (!bfsSeen.has(next)) { bfsSeen.add(next); queue.push(next); }
      }
    }
  }
  const spacing = Math.max(120, ...points.map((point) => point.clearance * 2 + 24));
  const initialColumns = Math.min(32, Math.max(1, Math.ceil(Math.sqrt(count))));
  ordered.forEach((point, i) => {
    point.x = (i % initialColumns) * spacing;
    point.y = Math.floor(i / initialColumns) * spacing;
  });
  const iterations = count > 500 ? 35 : count > 200 ? 60 : MAX_ITERATIONS;

  for (let step = 0; step < iterations; step++) {
    const forces = points.map(() => ({ x: 0, y: 0 }));
    // Répulsion : les paires sont bornées par le nombre de nœuds, et le
    // nombre d'itérations diminue quand le graphe devient grand.
    for (let i = 0; i < count; i++) {
      const a = points[i];
      for (let j = i + 1; j < count; j++) {
        const b = points[j];
        let dx = a.x - b.x, dy = a.y - b.y;
        let distance = Math.hypot(dx, dy);
        if (distance < 0.001) {
          const angle = ((i + 1) * 2.399963 + (j + 1) * 0.731) % (Math.PI * 2);
          dx = Math.cos(angle) * 0.01;
          dy = Math.sin(angle) * 0.01;
          distance = 0.01;
        }
        const minimum = a.clearance + b.clearance + 12;
        const force = 4200 / Math.max(distance * distance, 100)
          + Math.max(0, minimum - distance) * 20;
        const fx = dx / distance * force, fy = dy / distance * force;
        forces[i].x += fx; forces[i].y += fy;
        forces[j].x -= fx; forces[j].y -= fy;
      }
    }
    for (const link of links) {
      const a = at.get(link.source), b = at.get(link.target);
      const ai = index.get(link.source), bi = index.get(link.target);
      if (!a || !b || ai === undefined || bi === undefined) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const distance = Math.max(0.001, Math.hypot(dx, dy));
      const desired = Math.max(LINK_DISTANCE, a.clearance + b.clearance + 20);
      const force = (distance - desired) * 0.15;
      const fx = dx / distance * force, fy = dy / distance * force;
      forces[ai].x += fx; forces[ai].y += fy;
      forces[bi].x -= fx; forces[bi].y -= fy;
    }
    for (let i = 0; i < count; i++) {
      const point = points[i];
      // Une attraction vers le centre évite que les groupes s'éloignent.
      forces[i].x -= point.x * 0.002;
      forces[i].y -= point.y * 0.002;
      point.vx = finite((point.vx + forces[i].x) * 0.82, 0);
      point.vy = finite((point.vy + forces[i].y) * 0.82, 0);
      point.vx = Math.max(-35, Math.min(35, point.vx));
      point.vy = Math.max(-35, Math.min(35, point.vy));
      point.x = finite(point.x + point.vx, 0);
      point.y = finite(point.y + point.vy, 0);
    }
  }

  // Séparation déterministe par grille spatiale : deux formes ne se
  // recouvrent pas, même dans une densité élevée.
  const separate = (passes) => {
    const cellSize = Math.max(1, ...points.map((point) => point.clearance * 2 + 16));
    for (let pass = 0; pass < passes; pass++) {
      let moved = false;
      const cells = new Map();
      const resolve = (i, j) => {
        const a = points[i], b = points[j];
        let dx = b.x - a.x, dy = b.y - a.y;
        let distance = Math.hypot(dx, dy);
        const minimum = a.clearance + b.clearance + 8;
        if (distance >= minimum) return;
        if (distance < 0.001) {
          const angle = (i * 1.7 + j * 2.3) % (Math.PI * 2);
          dx = Math.cos(angle); dy = Math.sin(angle); distance = 1;
        }
        const push = (minimum - distance) / 2 + 0.02;
        const px = dx / distance * push, py = dy / distance * push;
        a.x -= px; a.y -= py; b.x += px; b.y += py;
        moved = true;
      };
      for (let i = 0; i < count; i++) {
        const point = points[i];
        const cx = Math.floor(point.x / cellSize), cy = Math.floor(point.y / cellSize);
        // La taille de cellule couvre le plus grand rayon : seuls les
        // voisinages 3×3 peuvent contenir une paire en chevauchement.
        for (let ox = -1; ox <= 1; ox++) for (let oy = -1; oy <= 1; oy++) {
          for (const j of cells.get(`${cx + ox},${cy + oy}`) || []) resolve(j, i);
        }
        const key = `${cx},${cy}`;
        if (!cells.has(key)) cells.set(key, []);
        cells.get(key).push(i);
      }
      if (!moved) break;
    }
  };
  separate(count > 200 ? 180 : 60);
  const overlaps = () => {
    for (let i = 0; i < count; i++) for (let j = i + 1; j < count; j++) {
      const a = points[i], b = points[j];
      if (Math.hypot(a.x - b.x, a.y - b.y) < a.clearance + b.clearance + 7.9) return true;
    }
    return false;
  };
  // Secours réservé aux graphes très denses où la séparation ne suffit pas.
  // Les graphes usuels (1,2 lien en moyenne par nœud) ne l'atteignent pas
  // dans les cas testés.
  if (overlaps()) {
    const radius = Math.max(...points.map((point) => point.clearance));
    const spacing = radius * 2 + 16;
    const cols = Math.max(1, Math.ceil(Math.sqrt(count)));
    points.forEach((point, index) => {
      point.x = (index % cols) * spacing;
      point.y = Math.floor(index / cols) * spacing;
    });
  }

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
  const publicNodes = points.map(({ vx, vy, ...point }) => ({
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
