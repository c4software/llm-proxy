// @ts-check
/* Calculs purs de lisibilité à l'écran : échelle SVG, taille du texte,
   choix des noms et limite de zoom. Aucune dépendance à Vue ou au DOM. */

export const MIN_SHAPE_PX = 3;
export const MIN_HIT_PX = 10;
const LABEL_FONT_PX = 12;
const LABEL_HEIGHT_PX = 16;

/** Échelle écran (pixels par unité SVG), avec preserveAspectRatio meet. */
export function screenScale(viewBox, width, height) {
  if (!(viewBox.width > 0 && viewBox.height > 0 && width > 0 && height > 0)) return 0;
  return Math.min(width / viewBox.width, height / viewBox.height);
}

/** Taille de police en unités SVG pour obtenir `pixels` à l'écran. */
export function svgFontSize(scale, pixels = LABEL_FONT_PX) {
  return scale > 0 ? pixels / scale : pixels;
}

/** Rayon visible minimal, pour qu'un grand graphe reste lisible au repos. */
export function shapeRadius(node, scale) {
  return Math.max(node.r, scale > 0 ? MIN_SHAPE_PX / scale : node.r);
}

/** Zone tactile minimale, distincte de la forme visible. */
export function hitRadius(node, scale) {
  return Math.max(node.r, scale > 0 ? MIN_HIT_PX / scale : node.r);
}

/** Zoom permettant d'atteindre une échelle d'environ un pixel par unité SVG. */
export function zoomLimit(drawing, width, height) {
  const base = screenScale({ x: 0, y: 0,
    width: drawing.width || 1, height: drawing.height || 1 }, width, height);
  if (!base) return 5;
  return Math.max(2, Math.min(100, 1 / base));
}

const overlaps = (a, b) => a.left < b.right && a.right > b.left
  && a.top < b.bottom && a.bottom > b.top;

/**
 * Choisit les noms qui tiennent dans le viewport, sans chevauchement.
 * Priorité : actif, voisins, résultats, puis degré décroissant et identifiant.
 * @param {any[]} nodes
 */
export function visibleLabels(nodes, options) {
  const { scale, viewBox, width, height, selected = null, hovered = null,
    neighbors = new Set(), matches = new Set() } = options;
  if (!(scale > 0 && width > 0 && height > 0)) return new Set(nodes.map((node) => node.id));
  const active = hovered || selected;
  const ranked = nodes.map((node) => {
    const rank = active
      ? node.id === active ? 0 : neighbors.has(node.id) ? 1 : matches.has(node.id) ? 2 : 3
      : matches.has(node.id) ? 0 : 1;
    return { node, rank };
  }).sort((a, b) => a.rank - b.rank
    || (b.node.degree || 0) - (a.node.degree || 0)
    || (a.node.id < b.node.id ? -1 : a.node.id > b.node.id ? 1 : 0));
  const placed = [];
  const visible = new Set();
  const offsetX = (width - viewBox.width * scale) / 2;
  const offsetY = (height - viewBox.height * scale) / 2;
  for (const { node } of ranked) {
    const label = String(node.label || node.name || node.id);
    const labelWidth = Math.min(190, Math.max(30, label.length * 7 + 8));
    const x = offsetX + (node.x - viewBox.x) * scale;
    const y = offsetY + (node.y - viewBox.y) * scale;
    const radius = Math.max(node.r * scale, MIN_SHAPE_PX);
    const rect = { left: x - labelWidth / 2, right: x + labelWidth / 2,
      top: y + radius + 4, bottom: y + radius + 4 + LABEL_HEIGHT_PX };
    if (rect.left < 0 || rect.right > width || rect.top < 0 || rect.bottom > height) continue;
    if (placed.some((other) => overlaps(rect, other))) continue;
    placed.push(rect);
    visible.add(node.id);
  }
  return visible;
}
