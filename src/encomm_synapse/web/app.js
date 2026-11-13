"use strict";

const KIND_COLORS = {
  file: "#8a8f98",
  class: "#a78bfa",
  function: "#2dd4bf",
  method: "#2dd4bf",
  interface: "#fbbf24",
  type: "#fbbf24",
  module: "#fbbf24",
};
const FALLBACK_COLOR = "#94a3b8";
const DIM_NODE_COLOR = "rgba(148, 163, 184, 0.12)";
const DIM_LINK_COLOR = "rgba(148, 163, 184, 0.04)";
const CONTAINS_LINK_COLOR = "rgba(148, 163, 184, 0.18)";
const SIGNAL_LINK_COLOR = "rgba(148, 163, 184, 0.45)";
const LABEL_ZOOM = 2.5;

const view = {
  rawNodes: [],
  rawLinks: [],
  rawById: new Map(),
  displayed: [],
  displayedById: new Map(),
  neighbours: new Map(),
  highlight: null,
  searchMatches: new Set(),
  hoverId: null,
  selectedId: null,
  filesOnly: false,
};

const container = document.getElementById("graph");
const searchInput = document.getElementById("search");
const filesOnlyInput = document.getElementById("files-only");
const panel = document.getElementById("panel");
const statusLine = document.getElementById("status");

const graph = new ForceGraph(container)
  .nodeId("id")
  .nodeVal((node) => 1 + Math.log2(1 + (node.degree || 0)))
  .nodeColor(nodeColor)
  .nodeLabel(nodeLabel)
  .linkColor(linkColor)
  .linkWidth((link) => (link.kind === "contains" ? 0.4 : 1.1))
  .onNodeClick((node) => selectNode(node.id))
  .onNodeHover((node) => setHover(node ? node.id : null))
  .nodeCanvasObjectMode(() => "after")
  .nodeCanvasObject(drawLabel)
  .cooldownTicks(300)
  .width(window.innerWidth)
  .height(window.innerHeight);

graph.graphData({ nodes: [], links: [] });

function endpointId(endpoint) {
  if (typeof endpoint === "string") return endpoint;
  if (endpoint && typeof endpoint.id === "string") return endpoint.id;
  return "";
}

function neighbourHood(id) {
  const set = new Set([id]);
  const neighbours = view.neighbours.get(id);
  if (neighbours) {
    for (const other of neighbours) set.add(other);
  }
  return set;
}

function refreshHighlight() {
  if (view.hoverId) {
    view.highlight = neighbourHood(view.hoverId);
  } else if (view.searchMatches.size > 0) {
    view.highlight = new Set(view.searchMatches);
  } else if (view.selectedId) {
    view.highlight = neighbourHood(view.selectedId);
  } else {
    view.highlight = null;
  }
  graph.nodeColor(nodeColor).linkColor(linkColor);
}

function nodeColor(node) {
  if (view.highlight && !view.highlight.has(node.id)) return DIM_NODE_COLOR;
  return KIND_COLORS[node.kind] || FALLBACK_COLOR;
}

function linkColor(link) {
  if (view.highlight) {
    const source = endpointId(link.source);
    const target = endpointId(link.target);
    if (!view.highlight.has(source) || !view.highlight.has(target)) return DIM_LINK_COLOR;
  }
  return link.kind === "contains" ? CONTAINS_LINK_COLOR : SIGNAL_LINK_COLOR;
}

function nodeLabel(node) {
  return `${node.kind} · ${node.id}`;
}

function drawLabel(node, ctx, globalScale) {
  const show =
    globalScale > LABEL_ZOOM || node.id === view.hoverId || node.id === view.selectedId;
  if (!show) return;
  const fontSize = 12 / globalScale;
  ctx.font = `${fontSize}px ui-sans-serif, system-ui, sans-serif`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillStyle = "rgba(226, 232, 240, 0.92)";
  ctx.fillText(node.name || node.id, node.x, node.y + 8 / globalScale);
}

function setHover(id) {
  if (view.hoverId === id) return;
  view.hoverId = id;
  refreshHighlight();
}

function buildNeighbours() {
  view.neighbours = new Map();
  for (const link of view.rawLinks) {
    const source = endpointId(link.source);
    const target = endpointId(link.target);
    if (!source || !target) continue;
    addNeighbour(source, target);
    addNeighbour(target, source);
  }
}

function addNeighbour(from, to) {
  let neighbours = view.neighbours.get(from);
  if (!neighbours) {
    neighbours = new Set();
    view.neighbours.set(from, neighbours);
  }
  neighbours.add(to);
}

function fileIdOf(id) {
  const node = view.rawById.get(id);
  if (!node) return "";
  return node.kind === "file" ? node.id : node.path;
}

function fileLinks() {
  const seen = new Set();
  const links = [];
  for (const link of view.rawLinks) {
    if (link.kind === "contains") continue;
    const source = fileIdOf(endpointId(link.source));
    const target = fileIdOf(endpointId(link.target));
    if (!source || !target || source === target) continue;
    const key = source < target ? `${source}\u0000${target}` : `${target}\u0000${source}`;
    if (seen.has(key)) continue;
    seen.add(key);
    links.push({ source, target, kind: "references", confidence: link.confidence });
  }
  return links;
}

function updateSearchMatches() {
  const query = searchInput.value.trim().toLowerCase();
  view.searchMatches = new Set();
  if (!query) return;
  for (const node of view.displayed) {
    if (node.id.toLowerCase().includes(query)) view.searchMatches.add(node.id);
  }
}

function applyFilter() {
  const nodes = view.filesOnly
    ? view.rawNodes.filter((node) => node.kind === "file")
    : view.rawNodes;
  const links = view.filesOnly ? fileLinks() : view.rawLinks;
  const shownNodes = nodes.map((node) => ({ ...node }));
  const shownLinks = links.map((link) => ({ ...link }));
  view.displayed = shownNodes;
  view.displayedById = new Map(shownNodes.map((node) => [node.id, node]));
  updateSearchMatches();
  graph.graphData({ nodes: shownNodes, links: shownLinks });
  refreshHighlight();
}

function setText(id, value) {
  const element = document.getElementById(id);
  if (element) element.textContent = String(value);
}

function countOr(value, fallback) {
  return typeof value === "number" ? value : fallback;
}

function renderHeader(data) {
  const summary = data.summary || {};
  document.getElementById("repo-name").textContent = data.root || "repository";
  const files = view.rawNodes.filter((node) => node.kind === "file").length;
  setText("count-files", countOr(summary.files, files));
  setText("count-nodes", countOr(summary.nodes, view.rawNodes.length));
  setText("count-edges", countOr(summary.edges, view.rawLinks.length));
  setText("count-unresolved", countOr(summary.unresolved_refs, 0));
}

async function load() {
  try {
    const response = await fetch("/api/graph");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    view.rawNodes = Array.isArray(data.nodes) ? data.nodes : [];
    view.rawLinks = Array.isArray(data.links) ? data.links : [];
    view.rawById = new Map(view.rawNodes.map((node) => [node.id, node]));
    buildNeighbours();
    renderHeader(data);
    applyFilter();
    statusLine.classList.add("hidden");
  } catch (error) {
    statusLine.textContent = `could not load graph: ${error.message}`;
  }
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function connectionList(title, edges, otherKey) {
  const fragment = document.createDocumentFragment();
  fragment.append(element("h3", "", `${title} (${edges.length})`));
  if (edges.length === 0) {
    fragment.append(element("div", "meta", "none"));
    return fragment;
  }
  const list = element("ul");
  for (const edge of edges) {
    const other = edge[otherKey];
    const item = element("li");
    const button = element("button", "edge");
    button.type = "button";
    button.append(element("span", "kind", edge.kind));
    button.append(document.createTextNode(other));
    button.addEventListener("click", () => selectNode(other));
    item.append(button);
    list.append(item);
  }
  fragment.append(list);
  return fragment;
}

function renderPanel(data) {
  const node = data.node;
  panel.replaceChildren();

  const closeButton = element("button", "close", "×");
  closeButton.type = "button";
  closeButton.setAttribute("aria-label", "Close panel");
  closeButton.addEventListener("click", () => {
    view.selectedId = null;
    panel.classList.add("hidden");
    refreshHighlight();
  });
  panel.append(closeButton);

  panel.append(element("h2", "", node.id));
  panel.append(
    element(
      "div",
      "meta",
      `${node.kind} · ${node.lang} · ${node.path}:${node.start_line}-${node.end_line}`,
    ),
  );
  panel.append(connectionList("Incoming", data.incoming, "src"));
  panel.append(connectionList("Outgoing", data.outgoing, "dst"));
  panel.append(element("h3", "", "Snippet"));
  panel.append(element("pre", "", data.snippet || ""));
}

async function selectNode(id) {
  view.selectedId = id;
  refreshHighlight();
  const node = view.displayedById.get(id);
  if (node && typeof node.x === "number") {
    graph.centerAt(node.x, node.y, 500);
  }
  panel.classList.remove("hidden");
  panel.replaceChildren(element("div", "meta", "loading…"));
  try {
    const response = await fetch(`/api/node/${encodeURIComponent(id)}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderPanel(await response.json());
  } catch (error) {
    panel.replaceChildren(element("div", "meta", `could not load ${id}: ${error.message}`));
  }
}

searchInput.addEventListener("input", () => {
  updateSearchMatches();
  refreshHighlight();
  const firstId = view.searchMatches.values().next().value;
  if (firstId) {
    const node = view.displayedById.get(firstId);
    if (node && typeof node.x === "number") {
      graph.centerAt(node.x, node.y, 700);
      graph.zoom(3, 700);
    }
  }
});

searchInput.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  searchInput.value = "";
  updateSearchMatches();
  refreshHighlight();
  graph.zoom(1.2, 500);
});

filesOnlyInput.addEventListener("change", () => {
  view.filesOnly = filesOnlyInput.checked;
  applyFilter();
});

window.addEventListener("resize", () => {
  graph.width(window.innerWidth).height(window.innerHeight);
});

load();
