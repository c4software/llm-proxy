<script>
// @ts-check
/*
  Connaissances → Graphe : les notes, les notes à écrire et les solutions,
  reliés par `[[cible]]` et par les corrections. La disposition est dans
  knowledgegraph.js (pure) ; ce composant ne fait que le dessin SVG, les
  interactions et l'ouverture des parties Mémoire et Solutions.
*/
import * as Vue from "vue";
import { call } from "../lib/http.js";
import { layout } from "./knowledgegraph.js";
import { hitRadius, screenScale, shapeRadius, svgFontSize, visibleLabels, zoomLimit } from "./graphview.js";

const { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } = Vue;

const KnowledgeGraph = {
  props: { stamp: { type: Number, default: 0 } },
  emits: ["unauthorized", "open"],
  setup(props, { emit }) {
    const nodes = ref(/** @type {any[]} */ ([]));
    const links = ref(/** @type {any[]} */ ([]));
    const enabled = ref(/** @type {boolean | null} */ (null));
    const error = ref("");
    const query = ref("");
    const hideIsolated = ref(false);
    const selected = ref(/** @type {string | null} */ (null));
    const hovered = ref(/** @type {string | null} */ (null));
    const zoom = ref(1);
    const pan = ref({ x: 0, y: 0 });
    const svg = ref(/** @type {SVGSVGElement | null} */ (null));
    const viewport = ref({ width: 0, height: 0 });
    let turn = 0;
    let resizeObserver = null;
    let observedElement = null;

    // La disposition ne dépend que des données. La recherche et le filtre
    // des isolés ne font que changer ce qui est affiché ou estompé.
    const drawing = computed(() => layout({ nodes: nodes.value, links: links.value }));
    const wanted = computed(() => query.value.trim().toLocaleLowerCase());
    const matches = computed(() => {
      const found = new Set();
      if (!wanted.value) return found;
      for (const node of nodes.value) {
        if (String(node.name).toLocaleLowerCase().includes(wanted.value)
          || String(node.path || "").toLocaleLowerCase().includes(wanted.value)) {
          found.add(node.id);
        }
      }
      return found;
    });
    const matchCount = computed(() => matches.value.size);
    const degree = computed(() => {
      const result = new Map(nodes.value.map((node) => [node.id, 0]));
      for (const link of links.value) {
        result.set(link.source, (result.get(link.source) || 0) + 1);
        result.set(link.target, (result.get(link.target) || 0) + 1);
      }
      return result;
    });
    const visible = computed(() => {
      const ids = new Set(drawing.value.nodes
        .filter((node) => !hideIsolated.value || (degree.value.get(node.id) || 0) > 0)
        .map((node) => node.id));
      return {
        nodes: drawing.value.nodes.filter((node) => ids.has(node.id)),
        edges: drawing.value.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)),
      };
    });
    const nodeById = computed(() => new Map(nodes.value.map((node) => [node.id, node])));
    const selectedNode = computed(() => selected.value ? nodeById.value.get(selected.value) || null : null);
    const active = computed(() => hovered.value || selected.value);
    const neighbors = computed(() => {
      const near = new Set();
      if (active.value) {
        near.add(active.value);
        for (const link of links.value) {
          if (link.source === active.value) near.add(link.target);
          if (link.target === active.value) near.add(link.source);
        }
      }
      return near;
    });
    const outgoing = computed(() => selected.value
      ? links.value.filter((link) => link.source === selected.value) : []);
    const backlinks = computed(() => selected.value
      ? links.value.filter((link) => link.target === selected.value) : []);
    const otherEnd = (link, outgoingLink) => nodeById.value.get(
      outgoingLink ? link.target : link.source);
    const isDim = (id) => active.value
      ? !neighbors.value.has(id) : !!wanted.value && !matches.value.has(id);
    const isNear = (id) => active.value
      ? neighbors.value.has(id) : !!wanted.value && matches.value.has(id);
    const isNearLink = (link) => active.value
      ? link.source === active.value || link.target === active.value
      : !!wanted.value && (matches.value.has(link.source) || matches.value.has(link.target));
    const isDimLink = (link) => (active.value || wanted.value) && !isNearLink(link);
    const kindLabel = (node) => node.kind === "note" ? "Note"
      : node.kind === "solution" ? "Solution" : node.ambiguous ? "Ambigu" : "Manquant";
    const fullName = (node) => node.path || node.name || node.id;
    const linkLabel = (link) => {
      if (link.kind === "note") return "";
      if (link.kind === "missing") {
        const target = nodeById.value.get(link.target);
        return String(target?.target || "").toLowerCase().startsWith("solution:")
          ? "solution manquante" : "manquant";
      }
      return { ambiguous: "ambigu", solution: "solution", correction: "correction" }[link.kind] || link.kind;
    };
    const diamond = (node, radius = node.r) => `M0 ${-radius}L${radius} 0L0 ${radius}L${-radius} 0Z`;

    function select(id) {
      selected.value = id;
      hovered.value = null;
    }
    function missingPath(target) {
      const relative = target.replace(/^\/memories\//i, "").replace(/^\/+/, "");
      const basename = relative.split("/").at(-1) || "";
      return "/memories/" + relative + (/\.(md|txt)$/i.test(basename) ? "" : ".md");
    }
    function openNode(node = selectedNode.value) {
      if (!node) return;
      if (node.kind === "note") emit("open", { part: "memory", path: node.path });
      else if (node.kind === "solution") emit("open", { part: "solutions", id: node.solution });
      else if (!node.ambiguous && !String(node.target).toLowerCase().startsWith("solution:")) {
        emit("open", { part: "memory", path: missingPath(node.target), create: true });
      }
    }
    const actionLabel = computed(() => {
      const node = selectedNode.value;
      if (!node) return "";
      if (node.kind === "note") return "Ouvrir dans Mémoire";
      if (node.kind === "solution") return "Ouvrir dans Solutions";
      return !node.ambiguous && !String(node.target).toLowerCase().startsWith("solution:")
        ? "Préparer la création" : "";
    });

    async function load() {
      const mine = ++turn;
      try {
        const data = await call("GET", "/ui/knowledge/graph");
        if (mine !== turn) return;
        nodes.value = [...(data.nodes || [])];
        links.value = [...(data.links || [])];
        enabled.value = true;
        error.value = "";
        if (selected.value && !nodeById.value.has(selected.value)) selected.value = null;
        fit();
        nextTick(measure);
      } catch (e) {
        if (mine !== turn) return;
        if (e.status === 401) emit("unauthorized");
        if (e.status === 404) enabled.value = false;
        error.value = e.message;
      }
    }
    function measure() {
      const element = svg.value;
      if (!element) return;
      const rect = element.getBoundingClientRect();
      viewport.value = { width: rect.width, height: rect.height };
      if (zoom.value > zoomMaximum.value) zoom.value = zoomMaximum.value;
      if (typeof ResizeObserver !== "undefined") {
        if (!resizeObserver) resizeObserver = new ResizeObserver(measure);
        if (observedElement !== element) {
          resizeObserver.disconnect();
          resizeObserver.observe(element);
          observedElement = element;
        }
      }
    }
    onMounted(() => {
      load();
      nextTick(measure);
      if (typeof window !== "undefined") window.addEventListener("resize", measure);
    });
    onBeforeUnmount(() => {
      resizeObserver?.disconnect();
      if (typeof window !== "undefined") window.removeEventListener("resize", measure);
    });
    watch([enabled, drawing], () => nextTick(measure));
    watch(() => props.stamp, load);

    const viewBoxObject = computed(() => {
      const width = drawing.value.width || 800, height = drawing.value.height || 500;
      const vw = width / zoom.value, vh = height / zoom.value;
      const cx = width / 2 + pan.value.x, cy = height / 2 + pan.value.y;
      return { x: cx - vw / 2, y: cy - vh / 2, width: vw, height: vh };
    });
    const viewBox = computed(() => {
      const box = viewBoxObject.value;
      return `${box.x} ${box.y} ${box.width} ${box.height}`;
    });
    const scale = computed(() => screenScale(viewBoxObject.value,
      viewport.value.width, viewport.value.height) || 1);
    const fontSize = computed(() => svgFontSize(scale.value, 12));
    const textStrokeWidth = computed(() => svgFontSize(scale.value, 2));
    const labelOffset = computed(() => svgFontSize(scale.value, 16));
    const zoomMaximum = computed(() => zoomLimit(drawing.value,
      viewport.value.width, viewport.value.height));
    const labelIds = computed(() => {
      if (!viewport.value.width || !viewport.value.height) {
        return new Set(visible.value.nodes.map((node) => node.id));
      }
      return visibleLabels(visible.value.nodes, {
        scale: scale.value, viewBox: viewBoxObject.value,
        width: viewport.value.width, height: viewport.value.height,
        selected: selected.value, hovered: hovered.value,
        neighbors: neighbors.value, matches: matches.value,
      });
    });
    const shapeRadiusFor = (node) => shapeRadius(node, scale.value);
    const hitRadiusFor = (node) => hitRadius(node, scale.value);
    function fit() { zoom.value = 1; pan.value = { x: 0, y: 0 }; }
    function zoomBy(factor) {
      zoom.value = Math.max(0.35, Math.min(zoomMaximum.value, zoom.value * factor));
    }
    function numbers(box) { return box.split(" ").map(Number); }
    function wheel(event) {
      if (!svg.value) return;
      const old = numbers(viewBox.value), rect = svg.value.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const fx = (event.clientX - rect.left) / rect.width;
      const fy = (event.clientY - rect.top) / rect.height;
      const x = old[0] + fx * old[2], y = old[1] + fy * old[3];
      const next = Math.max(0.35, Math.min(zoomMaximum.value,
        zoom.value * (event.deltaY < 0 ? 1.12 : 1 / 1.12)));
      const width = (drawing.value.width || 800) / next;
      const height = (drawing.value.height || 500) / next;
      pan.value = { x: x - fx * width + width / 2 - (drawing.value.width || 800) / 2,
        y: y - fy * height + height / 2 - (drawing.value.height || 500) / 2 };
      zoom.value = next;
    }
    let drag = null;
    let suppressClick = false;
    const DRAG_THRESHOLD = 5;
    function pointerDown(event) {
      if (event.button !== undefined && event.button !== 0) return;
      suppressClick = false;
      const element = event.target?.closest?.("[data-node-id]");
      drag = { id: event.pointerId, x: event.clientX, y: event.clientY,
        pan: { ...pan.value }, nodeId: element?.dataset.nodeId || null,
        moved: false, captured: false };
      // La capture retarde le click au SVG si elle est prise trop tôt. On ne
      // la prend qu'après un vrai glissement, jamais sur un simple appui.
    }
    function pointerMove(event) {
      if (!drag || drag.id !== event.pointerId || !svg.value) return;
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
      if (!drag.moved) {
        drag.moved = true;
        if (svg.value.setPointerCapture) {
          svg.value.setPointerCapture(event.pointerId);
          drag.captured = true;
        }
      }
      const box = numbers(viewBox.value), rect = svg.value.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      pan.value = { x: drag.pan.x - dx * box[2] / rect.width,
        y: drag.pan.y - dy * box[3] / rect.height };
    }
    function finishPointer(event, cancelled) {
      if (!drag || drag.id !== event.pointerId) return;
      const current = drag;
      drag = null;
      suppressClick = true;
      if (current.captured && svg.value?.hasPointerCapture?.(event.pointerId)) {
        svg.value.releasePointerCapture(event.pointerId);
      }
      if (!cancelled && !current.moved) {
        if (current.nodeId) select(current.nodeId);
        else selected.value = null;
      }
    }
    function pointerUp(event) { finishPointer(event, false); }
    function pointerCancel(event) { finishPointer(event, true); }
    function nodeClick(id) {
      if (suppressClick) { suppressClick = false; return; }
      select(id);
    }
    function backgroundClick(event) {
      if (suppressClick) { suppressClick = false; return; }
      if (event.target === event.currentTarget) selected.value = null;
    }
    function keydown(event) {
      if (event.key === "+" || event.key === "=") { zoomBy(1.2); event.preventDefault(); }
      else if (event.key === "-") { zoomBy(1 / 1.2); event.preventDefault(); }
      else if (event.key === "Home") { fit(); event.preventDefault(); }
      else if (event.key.startsWith("Arrow")) {
        const step = 45 / zoom.value;
        if (event.key === "ArrowLeft") pan.value.x -= step;
        if (event.key === "ArrowRight") pan.value.x += step;
        if (event.key === "ArrowUp") pan.value.y -= step;
        if (event.key === "ArrowDown") pan.value.y += step;
        event.preventDefault();
      }
    }

    return { nodes, links, enabled, error, query, wanted, matchCount, hideIsolated,
      selected, hovered, visible, drawing, selectedNode, outgoing, backlinks, nodeById,
      active, neighbors, isDim, isNear, isNearLink, isDimLink, kindLabel, fullName, linkLabel, diamond,
      select, openNode, actionLabel, missingPath, otherEnd, load, zoom, pan, svg, viewport,
      viewBox, viewBoxObject, scale, fontSize, textStrokeWidth, labelOffset, labelIds,
      zoomMaximum, shapeRadiusFor, hitRadiusFor, measure,
      fit, zoomBy, wheel, pointerDown, pointerMove, pointerUp, pointerCancel, nodeClick,
      backgroundClick, keydown };
  },
};
export default KnowledgeGraph;
</script>

<template>
  <section class="panel knowledge-graph">
    <div class="panel-head"><h2>Graphe</h2>
      <button type="button" class="btn ghost" @click="load">Actualiser</button></div>
    <p class="note">Les notes se relient avec <code>[[cible]]</code> ou
      <code>[[cible|texte affiché]]</code> ; <code>[[solution:identifiant]]</code> cite une solution.</p>
    <p class="err" v-if="error" role="status">{{ error }}</p>
    <p class="note" v-if="enabled === null && !error">Lecture du graphe…</p>
    <template v-if="enabled">
      <div class="graph-tools">
        <input type="search" v-model="query" placeholder="Chercher un nom…" aria-label="Chercher un nœud">
        <label><input type="checkbox" v-model="hideIsolated"> Masquer les nœuds isolés</label>
        <span class="dim">{{ visible.nodes.length }} nœud{{ visible.nodes.length > 1 ? "s" : "" }}</span>
        <span class="dim" v-if="wanted">{{ matchCount }} correspondant{{ matchCount > 1 ? "s" : "" }}</span>
      </div>
      <div class="graph-legend" aria-label="Légende des formes">
        <span><i class="legend-shape legend-note"></i>Note</span>
        <span><i class="legend-shape legend-missing"></i>Manquant</span>
        <span><i class="legend-shape legend-solution"></i>Solution</span>
      </div>
      <p class="graph-no-match note" v-if="wanted && !matchCount && visible.nodes.length">
        Aucun nœud ne correspond ; les autres restent estompés à l'écran.
      </p>
      <div class="empty" v-if="!nodes.length">
        Aucune connaissance reliée. Créez une note dans <strong>Mémoire</strong> et écrivez
        <code>[[autre-note]]</code> dans son contenu pour créer un lien.
      </div>
      <div class="empty" v-else-if="!visible.nodes.length">
        Aucun nœud affiché. Affichez les nœuds isolés ou changez la recherche.
      </div>
      <div v-else class="knowledge-graph-body">
        <div class="graph-canvas">
          <svg ref="svg" :viewBox="viewBox" role="img" aria-label="Graphe des connaissances"
               tabindex="0" @wheel.prevent="wheel" @keydown="keydown"
               @pointerdown="pointerDown" @pointermove="pointerMove" @pointerup="pointerUp"
               @pointercancel="pointerCancel" @click="backgroundClick">
            <line v-for="link in visible.edges" :key="`${link.source}-${link.target}-${link.kind}`"
                  vector-effect="non-scaling-stroke"
                  :x1="link.x1" :y1="link.y1" :x2="link.x2" :y2="link.y2"
                  :class="{ near: isNearLink(link), dim: isDimLink(link) }">
              <title>{{ linkLabel(link) || "lien" }}</title>
            </line>
            <g v-for="node in visible.nodes" :key="node.id" :transform="`translate(${node.x} ${node.y})`"
               class="knowledge-node" :class="{ dim: isDim(node.id), near: isNear(node.id) }"
               :data-kind="node.kind" :data-node-id="node.id" role="button" tabindex="0"
               :aria-label="`${kindLabel(node)} : ${fullName(node)}`" :aria-pressed="String(selected === node.id)"
               @click="nodeClick(node.id)" @keydown.enter.prevent="select(node.id)" @keydown.space.prevent="select(node.id)"
               @mouseenter="hovered = node.id" @mouseleave="hovered = null"
               @focus="hovered = node.id" @blur="hovered = null">
              <title>{{ fullName(node) }}</title>
              <circle :r="hitRadiusFor(node)" fill="transparent" stroke="none" pointer-events="all"></circle>
              <circle v-if="node.kind === 'note'" class="node-shape" :r="shapeRadiusFor(node)" vector-effect="non-scaling-stroke"></circle>
              <rect v-else-if="node.kind === 'solution'" class="node-shape" :x="-shapeRadiusFor(node)" :y="-shapeRadiusFor(node)"
                    :width="shapeRadiusFor(node) * 2" :height="shapeRadiusFor(node) * 2" rx="4"
                    vector-effect="non-scaling-stroke"></rect>
              <path v-else class="node-shape" :d="diamond(node, shapeRadiusFor(node))" vector-effect="non-scaling-stroke"></path>
              <text v-if="labelIds.has(node.id)" class="node-name" :y="shapeRadiusFor(node) + labelOffset"
                    :font-size="fontSize" :stroke-width="textStrokeWidth">{{ node.label }}</text>
            </g>
          </svg>
          <div class="graph-controls" role="group" aria-label="Zoom et cadrage">
            <button type="button" class="btn ghost" aria-label="Zoom avant" @click="zoomBy(1.25)">+</button>
            <button type="button" class="btn ghost" aria-label="Zoom arrière" @click="zoomBy(0.8)">−</button>
            <button type="button" class="btn ghost" @click="fit">Tout voir</button>
          </div>
        </div>
        <aside class="graph-details" v-if="selectedNode">
          <div class="graph-detail-head"><h3>{{ fullName(selectedNode) }}</h3>
            <span class="tag">{{ kindLabel(selectedNode) }}</span></div>
          <p class="dim" v-if="selectedNode.ambiguous">Cible ambiguë : aucun fichier n'a été choisi.</p>
          <div class="graph-detail-section" v-if="outgoing.length">
            <h4>Liens sortants</h4>
            <button type="button" class="btn ghost" v-for="link in outgoing" :key="`out-${link.target}-${link.kind}`"
                    @click="select(otherEnd(link, true)?.id)">{{ otherEnd(link, true)?.name || link.target }}
              <span class="dim" v-if="linkLabel(link)">{{ linkLabel(link) }}</span></button>
          </div>
          <div class="graph-detail-section" v-if="backlinks.length">
            <h4>Rétroliens</h4>
            <button type="button" class="btn ghost" v-for="link in backlinks" :key="`back-${link.source}-${link.kind}`"
                    @click="select(otherEnd(link, false)?.id)">{{ otherEnd(link, false)?.name || link.source }}
              <span class="dim" v-if="linkLabel(link)">{{ linkLabel(link) }}</span></button>
          </div>
          <div class="graph-detail-section" v-if="selectedNode.candidates?.length">
            <h4>Candidates possibles</h4>
            <button type="button" class="btn ghost" v-for="path in selectedNode.candidates" :key="path"
                    @click="select('note:' + path)">{{ path }}</button>
          </div>
          <p class="note" v-if="!outgoing.length && !backlinks.length">Ce nœud n'a ni lien ni rétrolien.</p>
          <button type="button" class="btn" v-if="actionLabel" @click="openNode()">{{ actionLabel }}</button>
          <p class="note" v-else-if="selectedNode.kind === 'missing' && selectedNode.ambiguous">
            Précisez un chemin ou choisissez une candidate.</p>
          <p class="note" v-else-if="selectedNode.kind === 'missing'">Cette solution est absente du compte.</p>
        </aside>
        <aside class="graph-details graph-help" v-else>
          <h3>Explorer le graphe</h3>
          <p>Survolez ou choisissez un nœud pour voir ses voisins. Les liens et rétroliens du détail sont cliquables.</p>
          <p class="dim">Molette ou boutons pour zoomer, glisser pour déplacer, <kbd>Entrée</kbd> pour choisir.</p>
        </aside>
      </div>
    </template>
  </section>
</template>
