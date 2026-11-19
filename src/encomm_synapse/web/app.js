"use strict";

// ---------------------------------------------------------------------------
// constants
// ---------------------------------------------------------------------------

const KIND_COLORS = {
  package: "#f0a64a",
  file: "#2dd4bf",
  class: "#a78bfa",
  function: "#2dd4bf",
  method: "#2dd4bf",
};
const OTHER_COLOR = "#fbbf24";
const CHANGED_COLOR = "#60a5fa";
const FAILURE_COLOR = "#f87171";
const HEAT_AMBER = "#fbbf24";
const HEAT_RED = "#ef4444";
const GOLD = "232, 194, 122";
const BLUE = "96, 165, 250";
const RED = "248, 113, 113";
const LEFT_MARGIN = 340;
const RIGHT_MARGIN = 360;
const PULSE_MS = 8000;
const TINT_MS = 10 * 60 * 1000;
const LABEL_ZOOM = 1.6;
const MAX_FEED = 50;
const MAX_EVENTS = 500;
const ZOOM_MIN = 0.3;
const ZOOM_MAX = 6;

const state = {
  root: "repository",
  summary: null,
  view: null,
  index: new Map(),
  level: "packages",
  scope: "",
  scopeIsFile: false,
  viewSeq: 0,
  viewToken: 0,
  boards: [],
  drawn: 0.15,
  hover: null,
  selected: null,
  searchMatches: new Set(),
  pulse: new Map(),
  tint: new Map(),
  changedAt: new Map(),
  changeTimes: [],
  feed: [],
  feedKeys: new Set(),
  pendingSelect: null,
  pan: { x: 0, y: 0 },
  zoom: 1,
  pointer: null,
  dirty: true,
  lastTintDraw: 0,
  geometry: null,
  ws: null,
  retry: 0,
  tests: {
    running: false,
    adapter: null,
    autoRun: false,
    lastRun: null,
    failures: [],
    failuresRun: null,
    selected: null,
    selection: null,
    coverageTests: 0,
    coverageNodes: 0,
    progress: null,
    trigger: null,
    lastFull: null,
    knownTests: 0,
    recentChanges: false,
  },
  suspects: [],
  problems: [],
  diagnostics: [],
  runtimeErrors: [],
  untested: [],
  runs: [],
  diagnosisNode: null,
  nodePaths: new Map(),
  lastFailureDraw: 0,
};

// ---------------------------------------------------------------------------
// DOM
// ---------------------------------------------------------------------------

const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const searchInput = document.getElementById("search");
const card = document.getElementById("card");
const detail = document.getElementById("detail");
const feedBody = document.getElementById("feed-body");
const failuresBody = document.getElementById("failures-body");
const suspectsBody = document.getElementById("suspects-body");
const testPill = document.getElementById("test-pill");
const testRun = document.getElementById("test-run");
const testAuto = document.getElementById("test-auto");
const coverageLabel = document.getElementById("coverage");

let width = 1;
let height = 1;
let dpr = 1;

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

function fmt(value) {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function setText(id, text) {
  const element = document.getElementById(id);
  if (element) element.textContent = String(text);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function dirname(path) {
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

function parentScope(scope) {
  if (!scope) return "";
  return scope.split("/").slice(0, -1).join("/");
}

function groupOf(path, depth) {
  const parts = path.split("/").slice(0, -1);
  return parts.slice(0, depth).join("/") || "(root)";
}

function formatTime(ms) {
  const date = new Date(ms);
  const pad = (value) => String(value).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function duration(ms) {
  const seconds = Math.floor(Math.max(0, Number(ms) || 0) / 1000);
  return seconds < 60 ? `${seconds} sec` : `${Math.floor(seconds / 60)} min`;
}

const colorCache = new Map();

function rgbOf(color) {
  const cached = colorCache.get(color);
  if (cached) return cached;
  let rgb = [128, 128, 128];
  if (color.startsWith("#") && color.length === 7) {
    rgb = [
      parseInt(color.slice(1, 3), 16),
      parseInt(color.slice(3, 5), 16),
      parseInt(color.slice(5, 7), 16),
    ];
  }
  colorCache.set(color, rgb);
  return rgb;
}

function withAlpha(color, alpha) {
  const [red, green, blue] = rgbOf(color);
  return `rgba(${red}, ${green}, ${blue}, ${alpha})`;
}

function blend(from, to, amount) {
  const a = rgbOf(from);
  const b = rgbOf(to);
  const mix = (index) => Math.round(a[index] + (b[index] - a[index]) * amount);
  return `rgb(${mix(0)}, ${mix(1)}, ${mix(2)})`;
}

// ---------------------------------------------------------------------------
// canvas sizing and geometry
// ---------------------------------------------------------------------------

function resize() {
  const rect = canvas.parentElement.getBoundingClientRect();
  width = Math.max(1, Math.round(rect.width));
  height = Math.max(1, Math.round(rect.height));
  dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  state.geometry = null;
  state.dirty = true;
  if (state.view) fitCamera();
}

function geometry() {
  const view = state.view;
  if (!view) {
    return {
      geoms: new Map(),
      left: 0,
      right: 0,
      top: 0,
      bottom: 0,
      bands: 1,
      bandHeight: 0,
    };
  }
  const cached = state.geometry;
  if (cached && cached.view === view && cached.width === width && cached.height === height) {
    return cached.value;
  }
  const left = Math.min(LEFT_MARGIN, Math.max(90, width * 0.3));
  const right = Math.max(left + 80, width - RIGHT_MARGIN);
  const top = 14;
  const bottom = Math.max(top + 80, height - 18);
  const bands = Math.max(1, view.layers + (view.unconnected_layer !== null ? 1 : 0));
  const bandHeight = (bottom - top) / bands;

  const subRows = new Map();
  for (const node of view.nodes) {
    subRows.set(node.layer, Math.max(subRows.get(node.layer) || 1, node.sub + 1));
  }

  const maxSize = Math.max(1, ...view.nodes.map((node) => node.size));
  const geoms = new Map();
  for (const node of view.nodes) {
    const rows = subRows.get(node.layer) || 1;
    const x = left + (right - left) * node.x;
    const y = top + node.layer * bandHeight + ((node.sub + 0.5) * bandHeight) / rows;
    const radius = 3 + 9 * Math.sqrt(Math.max(0, node.size) / maxSize);
    geoms.set(node.id, { node, x, y, r: radius });
  }
  const value = { geoms, left, right, top, bottom, bands, bandHeight };
  state.geometry = { view, width, height, value };
  return value;
}

function topQuartile(nodes) {
  if (nodes.length === 0) return 0;
  const sizes = nodes.map((node) => node.size).sort((a, b) => a - b);
  const index = Math.max(0, Math.ceil(sizes.length * 0.75) - 1);
  return sizes[index];
}

function fitCamera() {
  if (!state.view) return;
  const geo = geometry();
  const pad = 24;
  const boxWidth = Math.max(1, geo.right - geo.left);
  const boxHeight = Math.max(1, geo.bottom - geo.top);
  const zoom = clamp(
    Math.min((width - 2 * pad) / boxWidth, (height - 2 * pad) / boxHeight),
    ZOOM_MIN,
    1,
  );
  state.zoom = zoom;
  state.pan.x = width / 2 - (zoom * (geo.left + geo.right)) / 2;
  state.pan.y = height / 2 - (zoom * (geo.top + geo.bottom)) / 2;
  state.dirty = true;
}

// ---------------------------------------------------------------------------
// drawing
// ---------------------------------------------------------------------------

function draw(now) {
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, width, height);
  const view = state.view;
  if (!view) return;
  const geo = geometry();
  ctx.save();
  ctx.translate(state.pan.x, state.pan.y);
  ctx.scale(state.zoom, state.zoom);
  drawBands(view, geo);
  drawLinks(view, geo, now);
  drawRuntimePaths(geo);
  drawFailurePath(view, geo, now);
  drawNodes(view, geo, now, failureTouched());
  drawLabels(view, geo);
  ctx.restore();
}

function drawRuntimePaths(geo) {
  ctx.strokeStyle = "#e879f9";
  ctx.lineWidth = 3 / state.zoom;
  for (const error of state.runtimeErrors) {
    const points = (error.nodes || []).map((id) => geo.geoms.get(memberForId(id))).filter(Boolean);
    if (!points.length) continue;
    ctx.beginPath();
    ctx.moveTo(points[0].x, points[0].y);
    for (const point of points.slice(1)) ctx.lineTo(point.x, point.y);
    ctx.stroke();
    for (const point of points) {
      ctx.beginPath();
      ctx.arc(point.x, point.y, point.r + 9, 0, Math.PI * 2);
      ctx.stroke();
    }
  }
}

function drawBands(view, geo) {
  const unconnected = view.unconnected_layer;
  const unconnectedCount =
    unconnected === null ? 0 : view.nodes.filter((node) => node.layer === unconnected).length;
  const scale = 1 / state.zoom;
  const left = -state.pan.x / state.zoom;
  const right = (width - state.pan.x) / state.zoom;
  ctx.textAlign = "left";
  ctx.textBaseline = "top";
  ctx.font = `600 ${10 * scale}px ui-monospace, Consolas, monospace`;
  for (let band = 0; band < geo.bands; band += 1) {
    const top = geo.top + band * geo.bandHeight;
    ctx.fillStyle = band % 2 ? "rgba(255,255,255,.012)" : "rgba(255,255,255,.028)";
    ctx.fillRect(left, top, right - left, geo.bandHeight);
    ctx.fillStyle = "#5d6573";
    const label =
      unconnected !== null && band === unconnected
        ? `${unconnectedCount}  UNCONNECTED`
        : `${band + 1}  LAYER`;
    ctx.fillText(label, geo.left + 8, top + 8 * scale);
  }
}

function drawnLinks(view) {
  const total = view.links.length;
  if (total === 0 || state.drawn >= 1) return view.links;
  if (state.drawn < 0.5) {
    const count = Math.max(Math.min(30, total), Math.ceil(total * 0.15));
    return view.links.slice(0, Math.min(total, count));
  }
  return view.links.slice(0, Math.ceil(total * 0.5));
}

function focusSet() {
  if (state.hover) return neighbourSet(state.hover);
  if (state.searchMatches.size > 0) return state.searchMatches;
  if (state.selected) return neighbourSet(state.selected);
  return null;
}

function neighbourSet(id) {
  const set = new Set([id]);
  for (const link of state.view ? state.view.links : []) {
    if (link.source === id) set.add(link.target);
    if (link.target === id) set.add(link.source);
  }
  return set;
}

function offscreen(geom, geo) {
  const x = state.pan.x + state.zoom * geom.x;
  const y = state.pan.y + state.zoom * geom.y;
  return x < -60 || x > width + 60 || y < geo.top - 60 || y > geo.bottom + 60;
}

function pulseActive(id, now) {
  const expiry = state.pulse.get(id);
  return expiry !== undefined && expiry > now;
}

function curveOf(from, to) {
  const dy = Math.max(40, Math.abs(to.y - from.y) * 0.5);
  const down = to.y > from.y;
  return {
    c1x: from.x,
    c1y: from.y + (down ? dy : -dy),
    c2x: to.x,
    c2y: to.y + (down ? -dy : dy),
  };
}

function curvePoint(from, curve, to, t) {
  const mt = 1 - t;
  const a = mt * mt * mt;
  const b = 3 * mt * mt * t;
  const c = 3 * mt * t * t;
  const d = t * t * t;
  return {
    x: a * from.x + b * curve.c1x + c * curve.c2x + d * to.x,
    y: a * from.y + b * curve.c1y + c * curve.c2y + d * to.y,
  };
}

function drawLinks(view, geo, now) {
  const links = drawnLinks(view);
  if (links.length === 0) return;
  const maxWeight = Math.max(1, ...links.map((link) => link.weight));
  const focus = focusSet();
  const pulseLinks = [];
  for (const link of links) {
    const from = geo.geoms.get(link.source);
    const to = geo.geoms.get(link.target);
    if (!from || !to) continue;
    if (offscreen(from, geo) && offscreen(to, geo)) continue;
    const curve = curveOf(from, to);
    const sourcePulsing = pulseActive(link.source, now);
    const targetPulsing = pulseActive(link.target, now);
    const forward = to.node.layer > from.node.layer;
    let stroke;
    if (sourcePulsing || targetPulsing) {
      stroke = `rgba(${BLUE}, .8)`;
      pulseLinks.push({ from, to, curve, sourcePulsing });
    } else {
      stroke = `rgba(${GOLD}, ${forward ? 0.55 : 0.22})`;
    }
    if (link.http) stroke = "rgba(45, 212, 191, .85)";
    let alpha = 1;
    if (focus && !(focus.has(link.source) && focus.has(link.target))) alpha = 0.1;
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = stroke;
    ctx.lineWidth = (0.6 + 3.2 * Math.sqrt(link.weight / maxWeight)) / state.zoom;
    ctx.setLineDash(link.http || !forward ? [4 / state.zoom, 4 / state.zoom] : []);
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.bezierCurveTo(curve.c1x, curve.c1y, curve.c2x, curve.c2y, to.x, to.y);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  ctx.globalAlpha = 1;

  for (const link of pulseLinks) {
    const start = link.sourcePulsing ? link.from : link.to;
    const end = link.sourcePulsing ? link.to : link.from;
    const reverse = !link.sourcePulsing;
    for (let index = 0; index < 3; index += 1) {
      const phase = ((now / 1200 + index / 3) % 1 + 1) % 1;
      const t = reverse ? 1 - phase : phase;
      const point = curvePoint(start, curveOf(start, end), end, t);
      ctx.fillStyle = withAlpha(CHANGED_COLOR, 0.9);
      ctx.beginPath();
      ctx.arc(point.x, point.y, 2.2 / state.zoom, 0, Math.PI * 2);
      ctx.fill();
    }
  }
}

function nodeColor(node, now) {
  const base = KIND_COLORS[node.kind] || OTHER_COLOR;
  const stamp = Math.max(state.changedAt.get(node.id) || 0, state.tint.get(node.id) || 0);
  if (!stamp) return base;
  const age = now - stamp;
  if (age < 0 || age >= TINT_MS) return base;
  return blend(base, CHANGED_COLOR, 1 - age / TINT_MS);
}

function drawPulse(geom, now) {
  const expiry = state.pulse.get(geom.node.id);
  if (expiry === undefined) return;
  const progress = 1 - (expiry - now) / PULSE_MS;
  for (const offset of [0, 0.4]) {
    const phase = ((progress + offset) % 1 + 1) % 1;
    ctx.strokeStyle = withAlpha(CHANGED_COLOR, 0.6 * (1 - phase));
    ctx.lineWidth = 2 / state.zoom;
    ctx.beginPath();
    ctx.arc(geom.x, geom.y, geom.r + 6 + phase * 44, 0, Math.PI * 2);
    ctx.stroke();
  }
}

function drawNodes(view, geo, now, touched) {
  const focus = focusSet();
  const untestedMembers = new Set(state.untested.map((item) => memberForId(item.id)));
  const testMembers = new Map();
  for (const item of state.testRingResults || []) {
    const member = memberForId(item.test_id);
    const rank = item.status === "error" || item.status === "failed" ? 3 : item.status === "passed" ? 2 : 1;
    testMembers.set(member, Math.max(testMembers.get(member) || 0, rank));
  }
  for (const node of view.nodes) {
    const geom = geo.geoms.get(node.id);
    if (!geom || offscreen(geom, geo)) continue;
    const dim = focus !== null && !focus.has(node.id);
    ctx.globalAlpha = dim ? 0.15 : 1;
    let color = nodeColor(node, now);
    if (touched && touched.has(node.id)) color = blend(color, FAILURE_COLOR, 0.45);
    const score = Number(node.suspicion) || 0;
    if (score > 0 && !dim) {
      const weight = Math.min(1, score);
      const heat = blend(HEAT_AMBER, HEAT_RED, weight);
      const radius = geom.r + 9 + weight * 16;
      ctx.fillStyle = withAlpha(heat, 0.1 + 0.16 * weight);
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, radius, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = withAlpha(heat, 0.35 + 0.4 * weight);
      ctx.lineWidth = 1.4 / state.zoom;
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, radius, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.fillStyle = withAlpha(color, 0.13);
    ctx.beginPath();
    ctx.arc(geom.x, geom.y, geom.r + 7, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6 / state.zoom;
    ctx.beginPath();
    ctx.arc(geom.x, geom.y, geom.r + 3, 0, Math.PI * 2);
    ctx.stroke();
    if (testMembers.has(node.id)) {
      ctx.strokeStyle = ["", "#94a3b8", "#22c55e", "#ef4444"][testMembers.get(node.id)];
      ctx.lineWidth = 2 / state.zoom;
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, geom.r + 20, 0, Math.PI * 2);
      ctx.stroke();
    }
    if (untestedMembers.has(node.id)) {
      ctx.strokeStyle = "#9ca3af";
      ctx.lineWidth = 1.8 / state.zoom;
      ctx.setLineDash([4 / state.zoom, 3 / state.zoom]);
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, geom.r + 16, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    const diagnostics = state.diagnostics.filter((item) => memberForId(item.node_id) === node.id);
    if (diagnostics.some((item) => item.severity === "error")) {
      ctx.strokeStyle = "#fb923c";
      ctx.lineWidth = 3 / state.zoom;
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, geom.r + 11, 0, Math.PI * 2);
      ctx.stroke();
    }
    if (diagnostics.some((item) => item.severity === "warning")) {
      ctx.fillStyle = "#facc15";
      ctx.beginPath();
      ctx.arc(geom.x + geom.r, geom.y - geom.r, 4 / state.zoom, 0, Math.PI * 2);
      ctx.fill();
    }
    if (node.id === state.diagnosisNode) {
      ctx.strokeStyle = "#d8b4fe";
      ctx.lineWidth = 3 / state.zoom;
      ctx.beginPath();
      ctx.arc(geom.x, geom.y, geom.r + 13, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(geom.x, geom.y, Math.max(2, geom.r * 0.45), 0, Math.PI * 2);
    ctx.fill();
    if (pulseActive(node.id, now)) drawPulse(geom, now);
  }
  ctx.globalAlpha = 1;
}

function drawLabels(view, geo) {
  const threshold = topQuartile(view.nodes.filter((node) => node.kind !== "package"));
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  const fontSize = 11 / state.zoom;
  ctx.font = `600 ${fontSize}px ui-sans-serif, system-ui, sans-serif`;
  const occupied = [];
  for (const node of view.nodes) {
    const geom = geo.geoms.get(node.id);
    if (!geom || offscreen(geom, geo)) continue;
    const show =
      node.kind === "package" ||
      node.size >= threshold ||
      node.id === state.hover ||
      node.id === state.selected ||
      state.zoom >= LABEL_ZOOM;
    if (!show) continue;
    const shortLabel = node.label.length > 34 ? `${node.label.slice(0, 31)}…` : node.label;
    const label = node.kind === "package" ? `${shortLabel} · ${node.files} files` : shortLabel;
    const offset = (geom.r + 8) / state.zoom;
    const x = geom.x + offset;
    const width = ctx.measureText(label).width;
    const height = 14 / state.zoom;
    const positions = [geom.y + 1 / state.zoom, geom.y - height, geom.y + height];
    const y = positions.find((candidate) => !occupied.some((box) => x < box.right && x + width > box.left && candidate - height / 2 < box.bottom && candidate + height / 2 > box.top));
    if (y === undefined) continue;
    occupied.push({left: x, right: x + width, top: y - height / 2, bottom: y + height / 2});
    ctx.fillStyle = "rgba(230, 233, 239, .92)";
    ctx.fillText(label, x, y);
  }
}

// ---------------------------------------------------------------------------
// failures on the map
// ---------------------------------------------------------------------------

function memberForId(id) {
  const view = state.view;
  if (!view) return null;
  const path = state.nodePaths.get(id) || String(id).split("::")[0];
  if (state.level === "packages") return groupOf(path, view.depth || 1);
  if (state.level === "files") return path;
  return id;
}

function failureMembers(failure) {
  const view = state.view;
  if (!view || !failure) return [];
  const members = [];
  for (const id of failure.failure_path || []) {
    const member = memberForId(id);
    if (!member || !state.index.has(member)) continue;
    if (members[members.length - 1] !== member) members.push(member);
  }
  return members;
}

function selectedFailure() {
  const selected = state.tests.selected;
  if (selected && state.tests.failures.includes(selected)) return selected;
  return state.tests.failures.length > 0 ? state.tests.failures[0] : null;
}

function failureTouched() {
  const touched = new Set();
  if (!state.view) return touched;
  for (const failure of state.tests.failures) {
    for (const member of failureMembers(failure)) touched.add(member);
  }
  return touched;
}

function drawFailurePath(view, geo, now) {
  const failure = selectedFailure();
  if (!failure) return;
  const points = failureMembers(failure)
    .map((id) => geo.geoms.get(id))
    .filter((geom) => geom !== undefined);
  if (points.length === 0) return;

  for (let index = 0; index < points.length - 1; index += 1) {
    const from = points[index];
    const to = points[index + 1];
    const curve = curveOf(from, to);
    ctx.strokeStyle = `rgba(${RED}, .8)`;
    ctx.lineWidth = 2.2 / state.zoom;
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.bezierCurveTo(curve.c1x, curve.c1y, curve.c2x, curve.c2y, to.x, to.y);
    ctx.stroke();
    for (let dot = 0; dot < 3; dot += 1) {
      const phase = (((now / 900 + dot / 3) % 1) + 1) % 1;
      const point = curvePoint(from, curve, to, phase);
      ctx.fillStyle = `rgba(${RED}, .95)`;
      ctx.beginPath();
      ctx.arc(point.x, point.y, 2.4 / state.zoom, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  for (const point of points) {
    ctx.strokeStyle = `rgba(${RED}, .9)`;
    ctx.lineWidth = 1.8 / state.zoom;
    ctx.beginPath();
    ctx.arc(point.x, point.y, point.r + 5, 0, Math.PI * 2);
    ctx.stroke();
  }

  const last = points[points.length - 1];
  const phase = (now / 1400) % 1;
  ctx.strokeStyle = `rgba(${RED}, ${0.7 * (1 - phase)})`;
  ctx.lineWidth = 2 / state.zoom;
  ctx.beginPath();
  ctx.arc(last.x, last.y, last.r + 8 + phase * 24, 0, Math.PI * 2);
  ctx.stroke();

  const failingId =
    failure.failure_path && failure.failure_path.length > 0
      ? failure.failure_path[failure.failure_path.length - 1]
      : failure.test_id;
  const label = symbolName(failingId) || failure.name || failure.test_id;
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  ctx.font = `700 ${11 / state.zoom}px ui-monospace, Consolas, monospace`;
  ctx.fillStyle = `rgba(${RED}, .95)`;
  ctx.fillText(label, last.x, last.y + (last.r + 10) / state.zoom);
}

// ---------------------------------------------------------------------------
// camera and hit testing
// ---------------------------------------------------------------------------

function zoomAround(px, py, factor) {
  const next = clamp(state.zoom * factor, ZOOM_MIN, ZOOM_MAX);
  const ratio = next / state.zoom;
  state.pan.x = px - (px - state.pan.x) * ratio;
  state.pan.y = py - (py - state.pan.y) * ratio;
  state.zoom = next;
  state.dirty = true;
}

function hitTest(px, py) {
  if (!state.view) return null;
  const geo = geometry();
  const wx = (px - state.pan.x) / state.zoom;
  const wy = (py - state.pan.y) / state.zoom;
  let best = null;
  let bestDistance = Infinity;
  for (const geom of geo.geoms.values()) {
    const distance = Math.hypot(wx - geom.x, wy - geom.y);
    if (distance <= geom.r + 8 / state.zoom && distance < bestDistance) {
      best = geom.node;
      bestDistance = distance;
    }
  }
  return best;
}

function centerNode(id) {
  const geo = geometry();
  const geom = geo.geoms.get(id);
  if (!geom) return;
  state.pan.x = (geo.left + geo.right) / 2 - state.zoom * geom.x;
  state.pan.y = (geo.top + geo.bottom) / 2 - state.zoom * geom.y;
  state.dirty = true;
}

// ---------------------------------------------------------------------------
// data loading
// ---------------------------------------------------------------------------

async function loadGraph() {
  try {
    const response = await fetch("api/graph");
    if (!response.ok) return;
    const data = await response.json();
    state.root = data.root || "repository";
    state.summary = data.summary || null;
    state.nodePaths = new Map((data.nodes || []).map((node) => [node.id, node.path]));
    setText("repo-name", state.root);
    setText("nav-project", state.root);
    updateStats();
  } catch (error) {
    console.error("graph request failed", error);
  }
}

async function loadView(keepCamera) {
  const token = ++state.viewToken;
  const params = new URLSearchParams({ level: state.level, scope: state.scope });
  try {
    const response = await fetch(`api/view?${params.toString()}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const view = await response.json();
    if (token !== state.viewToken) return;
    state.view = view;
    state.viewSeq = view.seq || 0;
    state.boards = Array.isArray(view.boards) ? view.boards : [];
    state.index = new Map(view.nodes.map((node) => [node.id, node]));
    state.changedAt = new Map();
    for (const node of view.nodes) {
      if (node.changed_at) {
        const stamp = Date.parse(node.changed_at);
        if (!Number.isNaN(stamp)) state.changedAt.set(node.id, stamp);
      }
    }
    state.hover = null;
    state.selected = null;
    state.searchMatches = new Set();
    state.geometry = null;
    if (!keepCamera) fitCamera();
    state.dirty = true;
    renderBoards();
    renderCrumbs();
    renderLegend();
    updateCard();
    applySearch(false);
    if (state.pendingSelect) {
      const id = state.pendingSelect;
      state.pendingSelect = null;
      openDetail(id);
    }
  } catch (error) {
    console.error("view request failed", error);
  }
}

async function loadFeed(after = 0) {
  try {
    const response = await fetch(`api/feed?after=${after}&limit=200`);
    if (!response.ok) return;
    const rows = await response.json();
    for (const row of rows.slice().reverse()) {
      state.feedSeq = Math.max(state.feedSeq || 0, row.seq);
      if (row.kind === "change") {
        if (after === 0) {
          const stamp = Date.parse(row.ts);
          state.changeTimes.push(Number.isNaN(stamp) ? Date.now() : stamp);
        }
        addFeedRow(row.seq, row.ts, row.change);
      } else addNoticeRow(row.seq, row.ts, row.text, row.tone, row.area);
    }
    renderFeed();
    updateStats();
  } catch (error) {
    console.error("feed request failed", error);
  }
}

let feedRefresh = null;
function refreshFeedSoon() {
  if (feedRefresh !== null) return;
  feedRefresh = window.setTimeout(() => {
    feedRefresh = null;
    loadFeed(state.feedSeq || 0);
  }, 400);
}

// ---------------------------------------------------------------------------
// header, boards, crumbs, stats, legend
// ---------------------------------------------------------------------------

function updateStats() {
  const summary = state.summary || {};
  const dataLanguages = new Set(["css", "csv", "diff", "html", "json", "markdown", "toml", "vimdoc", "yaml", "xml", "ini", "properties", "requirements", "bibtex", "rst"]);
  const missing = (summary.missing_grammars || []).filter((item) => typeof item === "object" && item.files > 0 && !dataLanguages.has(item.language));
  const banner = document.getElementById("missing-grammars");
  banner.hidden = missing.length === 0;
  if (missing.length) banner.textContent = `${missing.reduce((sum, item) => sum + item.files, 0)} files in ${missing.map((item) => item.language).join(", ")} are not mapped: run synapse grammars fetch`;
  setText("stat-files", fmt(summary.files || 0));
  setText("stat-symbols", fmt(Math.max(0, (summary.nodes || 0) - (summary.files || 0))));
  setText("stat-edges", fmt(summary.edges || 0));
  setText("stat-unresolved", fmt(summary.unresolved_refs || 0));
  document.getElementById("stat-unresolved").parentElement.title = `${fmt(summary.builtin_refs || 0)} builtin refs · ${fmt(summary.external_refs || 0)} external refs`;
  const cutoff = Date.now() - TINT_MS;
  state.changeTimes = state.changeTimes.filter((stamp) => stamp >= cutoff);
  setText("stat-changed", fmt(state.changeTimes.length));
  const failing = state.tests.failures.filter((failure) => failure.triage !== "flaky").length;
  setText("stat-problems", fmt(state.problems.length));
  setText("stat-failing", fmt(failing));
  const failingLabel = document.getElementById("stat-failing");
  if (failingLabel) failingLabel.classList.toggle("danger", failing > 0);
  setText("live-text", `live · watching ${fmt(summary.files || 0)} files`);
}

function setLive(connected) {
  const dot = document.getElementById("live-dot");
  dot.classList.toggle("offline", !connected);
}

function renderBoards() {
  const nav = document.getElementById("boards");
  nav.replaceChildren();
  const summary = state.summary || {};
  const boards = [
    { scope: "", label: "ALL", files: summary.files || 0, symbols: Math.max(0, (summary.nodes || 0) - (summary.files || 0)) },
    ...state.boards,
  ];
  for (const board of boards) {
    const button = document.createElement("button");
    button.type = "button";
    const active = state.level === "packages" && state.scope === board.scope;
    button.classList.toggle("on", active);
    button.append(element("b", "", String(board.label).toUpperCase()));
    button.append(element("span", "", `${fmt(board.files)} files · ${fmt(board.symbols)} symbols`));
    button.addEventListener("click", () => navigate("packages", board.scope, false));
    nav.append(button);
  }
}

function crumb(label, onClick, active) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  if (active) button.classList.add("on");
  button.addEventListener("click", onClick);
  return button;
}

function renderCrumbs() {
  const crumbs = document.getElementById("crumbs");
  crumbs.replaceChildren();
  const separator = () => {
    const span = element("span", "sep", "›");
    return span;
  };
  crumbs.append(crumb("Architecture", () => navigate("packages", "", false), state.level === "packages"));
  crumbs.append(separator());
  crumbs.append(
    crumb(
      "Files",
      () => navigate("files", state.scopeIsFile ? dirname(state.scope) : state.scope, false),
      state.level === "files",
    ),
  );
  crumbs.append(separator());
  const symbolsScope = state.scope;
  if (state.scopeIsFile || (state.level === "symbols" && state.scope)) {
    crumbs.append(crumb("Symbols", () => navigate("symbols", symbolsScope, true), state.level === "symbols"));
  } else {
    const disabled = document.createElement("button");
    disabled.type = "button";
    disabled.textContent = "Symbols";
    disabled.disabled = true;
    crumbs.append(disabled);
  }
  if (state.scope) crumbs.append(element("span", "scope", state.scope));
}

function signalCount() {
  if (!state.view) return 0;
  const cutoff = Date.now() - TINT_MS;
  let count = 0;
  for (const node of state.view.nodes) {
    const stamp = Math.max(state.changedAt.get(node.id) || 0, state.tint.get(node.id) || 0);
    if (stamp >= cutoff) count += 1;
  }
  return count;
}

function renderLegend() {
  let calls = 0;
  let references = 0;
  if (state.view) {
    for (const link of state.view.links) {
      calls += link.calls;
      references += link.references;
    }
  }
  setText("legend-calls", fmt(calls));
  setText("legend-references", fmt(references));
  setText("legend-signal", fmt(signalCount()));
  setText("legend-failures", fmt(state.tests.failures.length));
}

// ---------------------------------------------------------------------------
// navigation, search and hover
// ---------------------------------------------------------------------------

async function navigate(level, scope, scopeIsFile) {
  if (state.level === level && state.scope === scope) return;
  closeDetail();
  state.level = level;
  state.scope = scope;
  state.scopeIsFile = scopeIsFile;
  state.hover = null;
  state.searchMatches = new Set();
  searchInput.value = "";
  await loadView(false);
}

function goUp() {
  if (state.level === "symbols") {
    navigate("files", state.scopeIsFile ? dirname(state.scope) : state.scope, false);
  } else if (state.level === "files") {
    navigate("packages", parentScope(state.scope), false);
  } else if (state.scope) {
    navigate("packages", "", false);
  }
}

function activate(node) {
  if (!node) return;
  if (node.kind === "package") {
    navigate("files", node.id, false);
  } else if (node.kind === "file") {
    navigate("symbols", node.id, true);
  } else {
    openDetail(node.id);
  }
}

function applySearch(center) {
  const query = searchInput.value.trim().toLowerCase();
  state.searchMatches = new Set();
  if (query && state.view) {
    for (const node of state.view.nodes) {
      if (node.label.toLowerCase().includes(query) || node.id.toLowerCase().includes(query)) {
        state.searchMatches.add(node.id);
      }
    }
  }
  if (center) {
    const first = state.searchMatches.values().next().value;
    if (first) centerNode(first);
  }
  state.dirty = true;
}

function setHover(id) {
  if (state.hover === id) return;
  state.hover = id;
  updateCard();
  state.dirty = true;
}

function updateCard() {
  if (!state.hover || !state.view || !detail.classList.contains("hidden")) {
    card.classList.add("hidden");
    return;
  }
  const node = state.index.get(state.hover);
  if (!node) {
    card.classList.add("hidden");
    return;
  }
  let incoming = 0;
  let outgoing = 0;
  for (const link of state.view.links) {
    if (link.target === node.id) incoming += link.weight;
    if (link.source === node.id) outgoing += link.weight;
  }
  card.replaceChildren();
  card.append(element("b", "", node.kind === "package" ? node.id : node.label));
  card.append(element("div", "meta", `${node.kind} · size ${fmt(node.size)}`));
  card.append(element("div", "meta", `${fmt(incoming)} in · ${fmt(outgoing)} out`));
  const hint = node.kind === "package" || node.kind === "file" ? "CLICK TO OPEN" : "CLICK FOR DETAILS";
  card.append(element("div", "tag", hint));
  card.classList.remove("hidden");
}

// ---------------------------------------------------------------------------
// detail panel
// ---------------------------------------------------------------------------

function connectionList(title, edges, otherKey) {
  const fragment = document.createDocumentFragment();
  fragment.append(element("h3", "", `${title} (${edges.length})`));
  if (edges.length === 0) {
    fragment.append(element("div", "meta", "none"));
    return fragment;
  }
  const list = document.createElement("ul");
  for (const edge of edges) {
    const other = edge[otherKey];
    const item = document.createElement("li");
    const button = element("button", "edge");
    button.type = "button";
    button.append(element("span", "kind", edge.kind));
    button.append(document.createTextNode(other));
    button.addEventListener("click", () => openDetail(other));
    item.append(button);
    list.append(item);
  }
  fragment.append(list);
  return fragment;
}

function renderDetail(data) {
  detail.replaceChildren();
  const close = element("button", "close", "×");
  close.type = "button";
  close.setAttribute("aria-label", "Close details");
  close.addEventListener("click", closeDetail);
  detail.append(close);
  const node = data.node;
  detail.append(element("h2", "", node.id));
  detail.append(
    element(
      "div",
      "meta",
      `${node.kind} · ${node.lang} · ${node.path}:${node.start_line}-${node.end_line}`,
    ),
  );
  detail.append(connectionList("Incoming", data.incoming, "src"));
  detail.append(connectionList("Outgoing", data.outgoing, "dst"));
  detail.append(element("h3", "", "Snippet"));
  detail.append(element("pre", "", data.snippet || ""));
  detail.classList.remove("hidden");
  card.classList.add("hidden");
}

async function openDetail(id) {
  state.selected = id;
  if (window.syncExplorerSelection) window.syncExplorerSelection(id);
  detail.classList.remove("hidden");
  detail.replaceChildren(element("div", "meta", "loading…"));
  card.classList.add("hidden");
  state.dirty = true;
  try {
    const response = await fetch(`api/node/${encodeURIComponent(id)}`);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    renderDetail(await response.json());
  } catch (error) {
    detail.replaceChildren(element("div", "meta", `could not load ${id}: ${error.message}`));
  }
}

function closeDetail() {
  state.selected = null;
  if (window.syncExplorerSelection) window.syncExplorerSelection(null);
  detail.classList.add("hidden");
  card.classList.add("hidden");
  state.dirty = true;
}

// ---------------------------------------------------------------------------
// feed
// ---------------------------------------------------------------------------

function addFeedRow(seq, timestamp, change) {
  const key = `${seq}:${change.id}:${change.change}`;
  if (state.feedKeys.has(key)) return;
  const stamp = Date.parse(timestamp);
  state.feedKeys.add(key);
  state.feed.push({ seq, stamp: Number.isNaN(stamp) ? Date.now() : stamp, change });
  state.feed.sort((a, b) => b.seq - a.seq);
  if (state.feed.length > MAX_FEED) {
    const dropped = state.feed.splice(MAX_FEED);
    for (const row of dropped) state.feedKeys.delete(`${row.seq}:${row.change.id}:${row.change.change}`);
  }
  renderFeed();
}

function addNoticeRow(seq, timestamp, text, tone = "info", area = "tests") {
  const key = `${seq}:notice:${text}`;
  if (state.feedKeys.has(key)) return;
  const stamp = Date.parse(timestamp);
  state.feedKeys.add(key);
  state.feed.push({ seq, stamp: Number.isNaN(stamp) ? Date.now() : stamp, notice: text, tone, area });
  state.feed.sort((a, b) => b.seq - a.seq);
  if (state.feed.length > MAX_FEED) state.feed.splice(MAX_FEED);
  renderFeed();
}

function renderFeed() {
  feedBody.replaceChildren();
  if (state.feed.length === 0) {
    feedBody.append(element("div", "feed-empty", "Nothing has happened yet. Edits by you or your agents, test runs and checks appear here."));
  }
  for (const row of state.feed) {
    if (row.notice) {
      const notice = element("div", `feed-row notice tone-${row.tone || "info"}`);
      notice.append(element("span", "time", `${formatTime(row.stamp)} · `));
      notice.append(element("span", "what", row.area || "tests"));
      notice.append(document.createTextNode(` · ${row.notice}`));
      feedBody.append(notice);
      continue;
    }
    const entry = element("div", "feed-entry");
    const button = document.createElement("button");
    button.type = "button";
    button.className = `feed-row${row.change.change === "removed" ? " removed" : ""}`;
    button.title = `${row.change.change} · ${row.change.id}`;
    button.append(element("span", "time", `${formatTime(row.stamp)} · `));
    button.append(element("span", "what", row.change.change));
    button.append(document.createTextNode(` · ${row.change.id}`));
    button.addEventListener("click", () => openFromFeed(row.change));
    const diff = element("a", "feed-diff", "diff");
    diff.href = `api/changes/${row.seq}/diff?node_id=${encodeURIComponent(row.change.id)}`;
    diff.target = "_blank";
    diff.rel = "noopener";
    entry.append(button, diff);
    feedBody.append(entry);
  }
  setText("feed-count", state.feed.length);
}

async function openFromFeed(change) {
  state.pendingSelect = change.id;
  await navigate("symbols", change.path, true);
}

// ---------------------------------------------------------------------------
// tests: status pill, failures panel and actions
// ---------------------------------------------------------------------------

function firstLine(text) {
  if (!text) return "";
  const line = String(text).split("\n")[0].trim();
  return line;
}

function symbolName(id) {
  const parts = String(id || "").split("::");
  const tail = parts[parts.length - 1] || "";
  return tail.split(".").pop() || "";
}

function renderSuspects() {
  suspectsBody.replaceChildren();
  if (state.suspects.length === 0) {
    suspectsBody.append(element("div", "meta", "no suspects"));
  }
  for (const suspect of state.suspects) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "suspect-row";
    row.title = suspect.node_id;
    const score = Number(suspect.score) || 0;
    row.append(element("span", "score", score.toFixed(3)));
    row.append(element("span", "sym", symbolName(suspect.node_id) || suspect.node_id));
    if (Number(suspect.proximity) > 0) {
      row.append(element("span", "counts", "on failure path"));
    }
    const bar = element("span", "bar");
    bar.style.width = `${Math.max(3, Math.min(100, score * 100))}%`;
    row.append(bar);
    row.append(
      element(
        "span",
        "counts",
        `${fmt(suspect.failed || 0)} failed / ${fmt(suspect.passed || 0)} passed`,
      ),
    );
    row.addEventListener("click", () => {
      openSuspect(suspect.node_id);
    });
    suspectsBody.append(row);
  }
  setText("suspect-count", state.suspects.length);
  setText("legend-suspects", state.suspects.length);
}

async function loadSuspects() {
  try {
    const response = await fetch("api/suspects?limit=10");
    if (!response.ok) return;
    const suspects = await response.json();
    state.suspects = Array.isArray(suspects) ? suspects.slice(0, 10) : [];
    renderSuspects();
  } catch (error) {
    console.error("suspects request failed", error);
  }
}

async function openSuspect(nodeId) {
  const filePath = state.nodePaths.get(nodeId) || String(nodeId).split("::")[0];
  if (state.level === "symbols" && state.scope === filePath) {
    openDetail(nodeId);
    return;
  }
  state.pendingSelect = nodeId;
  await navigate("symbols", filePath, true);
}

function renderUntested() {
  const list = document.getElementById("untested-list");
  list.replaceChildren();
  if (!state.untested.length) list.append(element("div", "meta", "No untested changes"));
  for (const item of state.untested) {
    const button = element("button", "problem-link", item.id);
    button.type = "button";
    button.addEventListener("click", () => openSuspect(item.id));
    list.append(button);
  }
  state.dirty = true;
}

async function loadUntested() {
  try {
    const response = await fetch("api/untested");
    if (!response.ok) return;
    const nodes = await response.json();
    state.untested = Array.isArray(nodes) ? nodes : [];
    renderUntested();
  } catch (error) {
    console.error("untested changes request failed", error);
  }
}

function renderFailures() {
  failuresBody.replaceChildren();
  if (state.problems.length === 0) {
    failuresBody.append(element("div", "meta", "no problems"));
  }
  function testButton(failure) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = `failure-row${state.tests.selected === failure ? " on" : ""}`;
    row.title = failure.test_id || "";
    row.append(element("span", "name", failure.name || failure.test_id));
    row.append(element("div", "message", firstLine(failure.message) || failure.status));
    if (failure.triage) row.append(element("div", "where", failure.triage.replace("_", " ")));
    if (failure.triage === "flaky") {
      row.append(element("div", "where", (failure.flip_history || []).map((item) => item.status).join(" → ")));
    }
    const path = failure.failure_path || [];
    row.append(element("div", "where", path.length > 0 ? path[path.length - 1] : failure.test_id));
    row.addEventListener("click", () => {
      state.tests.selected = failure;
      renderFailures();
      renderTests();
    });
    row.addEventListener("dblclick", () => {
      openFailure(failure);
    });
    return row;
  }
  for (const problem of state.problems) {
    const panel = element("div", "problem-card");
    panel.dataset.problemId = problem.id;
    const badge = problem.test_suspect ? `${problem.kind} · test suspect` : problem.kind;
    panel.append(element("div", "problem-badge", `${badge.replace("_", " ")} · ${problem.tests.length} tests`));
    if (problem.diagnostic) panel.append(element("div", "message", problem.diagnostic.message));
    if (problem.runtime) panel.append(element("div", "message", `${problem.runtime.exception_type}: ${problem.runtime.message} · ${problem.occurrences} occurrences`));
    if (problem.root_node) {
      const focus = element("button", "problem-link", problem.root_node);
      focus.type = "button";
      focus.addEventListener("click", () => openSuspect(problem.root_node));
      panel.append(focus);
    }
    if (problem.culprit_change) {
      const change = problem.culprit_change;
      const link = element("a", "problem-link", `changed ${formatTime(Date.parse(change.ts))} — ${change.id}`);
      link.href = `api/changes/${change.seq}/diff?node_id=${encodeURIComponent(change.id)}`;
      link.target = "_blank";
      link.rel = "noopener";
      panel.append(link);
    }
    if (problem.proven_culprit) {
      panel.append(element("div", "problem-badge", "Proven culprit"));
      panel.append(element("pre", "", problem.proven_culprit.diff));
    }
    if (problem.kind === "regression") {
      const isolate = element("button", "problem-link", "Isolate");
      isolate.type = "button";
      isolate.addEventListener("click", async () => {
        const response = await fetch(`api/problems/${encodeURIComponent(problem.id)}/isolate`, {method: "POST"});
        isolate.textContent = response.ok ? "Isolating…" : "Could not start isolation";
      });
      panel.append(isolate);
    }
    const diagnose = element("button", "problem-link", "Diagnose this problem");
    diagnose.type = "button";
    diagnose.addEventListener("click", () => {
      window.selectedDiagnosisProblem = problem.id;
      document.getElementById("diagnose-open").click();
    });
    panel.append(diagnose);
    const details = document.createElement("details");
    details.append(element("summary", "", `${problem.tests.length} tests`));
    for (const failure of problem.tests) {
      const live = state.tests.failures.find((item) => item.test_id === failure.test_id) || failure;
      details.append(testButton(live));
    }
    panel.append(details);
    failuresBody.append(panel);
  }
  const flaky = state.tests.failures.filter((failure) => failure.triage === "flaky");
  if (flaky.length) {
    const group = document.createElement("details");
    group.append(element("summary", "problem-badge", `Flaky · ${flaky.length}`));
    for (const failure of flaky) group.append(testButton(failure));
    failuresBody.append(group);
  }
  const wanted = new URLSearchParams(location.search).get("problem");
  if (wanted) {
    const panel = Array.from(failuresBody.querySelectorAll("[data-problem-id]"))
      .find((item) => item.dataset.problemId === wanted);
    if (panel) {
      failuresBody.classList.remove("collapsed");
      panel.scrollIntoView({block: "center"});
      panel.focus();
      history.replaceState(null, "", location.pathname);
    }
  }
  setText("failure-count", state.problems.length);
  updateStats();
  renderLegend();
  state.dirty = true;
}

function renderTests() {
  const last = state.tests.lastRun;
  const failing = state.tests.failures.filter((failure) => failure.triage !== "flaky").length;
  let text = `${fmt(state.problems.length)} problems (${fmt(failing)} failing tests)`;
  let lastText = "No tests run yet";
  let className = "testpill";
  className += failing ? " fail" : state.problems.length ? " warn" : " pass";
  if (last) {
    const totals = last.totals || {};
    const failed = (totals.failed || 0) + (totals.errors || 0);
    const age = last.finished_at ? ` · ${duration(Date.now() - Date.parse(last.finished_at))} ago` : "";
    lastText = last.cancelled
      ? `Last run: cancelled after ${fmt(totals.tests || 0)} tests, ${fmt(failed)} failed${age}`
      : last.stopped === "time_limit"
        ? `Last run: stopped after ${fmt(totals.tests || 0)} tests, ${fmt(failed)} failed${age}`
        : `Last run: ${fmt(totals.tests || 0)} tests, ${fmt(failed)} failed${age}`;
  }
  const summary = document.getElementById("run-summary");
  if (state.tests.running) summary.hidden = true;
  else if (last && last.run_id !== window.dismissedRunSummary) {
    const totals = last.totals || {};
    const failed = (totals.failed || 0) + (totals.errors || 0);
    const title = ({manual: "Full suite", full: "Full suite", map: "Test map", failed: "Failed tests", affected: "Affected tests", auto: "Affected tests"})[last.trigger] || "Test run";
    const ran = totals.tests || 0;
    const stopped = last.stopped === "time_limit";
    const neverRan = Boolean(last.error) && !ran && !last.cancelled && !stopped;
    summary.className = `run-summary ${last.cancelled || stopped ? "cancelled" : neverRan ? "error" : failed ? "failed" : last.error ? "error" : "passed"}`;
    const limitText = last.limit_s ? (last.limit_s >= 60 ? `${Math.round(last.limit_s / 60)} min` : `${Math.round(last.limit_s)} s`) : duration(last.duration_ms);
    let text;
    if (last.cancelled) text = `Cancelled after ${fmt(ran)} tests · ${fmt(failed)} failed`;
    else if (stopped) text = `Stopped after ${limitText} (time limit) — ${fmt(ran)} tests ran, ${fmt(failed)} failed`;
    else if (neverRan) text = `Could not run: ${String(last.error).split("\n")[0]}`;
    else if (failed) text = `${title}: ${fmt(failed)} failed of ${fmt(ran)} — see Problems`;
    else if (last.error) text = `${title}: ${fmt(ran)} tests passed, but: ${String(last.error).split("\n")[0]}`;
    else text = `${title} passed — ${fmt(ran)} tests · 0 failed · ${duration(last.duration_ms)}`;
    setText("run-summary-text", text);
    document.getElementById("run-summary-again").hidden = !stopped;
    summary.hidden = false;
  }
  const progress = state.tests.progress || {};
  const count = progress.total != null ? `${fmt(progress.done || 0)} / ${fmt(progress.total)}` : `${fmt(progress.done || 0)} tests`;
  const names = {full: "full suite", manual: "full suite", map: "test map", failed: "failed tests", affected: "affected tests", auto: "affected tests"};
  const waiting = ["maven", "gradle", "dotnet", "ctest", "go"].includes(String(state.tests.adapter || "").toLowerCase()) && !progress.done;
  const runningText = waiting ? `Running ${names[state.tests.trigger] || "tests"} with ${state.tests.adapter}… ${duration(progress.elapsed_ms)} (results arrive when ${state.tests.adapter} finishes)` : `${count} · ${duration(progress.elapsed_ms)}`;
  if (state.tests.running) lastText = waiting ? runningText : `Running ${names[state.tests.trigger] || "tests"} — ${runningText}`;
  testPill.textContent = text;
  testPill.className = className;
  setText("test-last", lastText);
  testRun.disabled = state.tests.running;
  document.getElementById("run-progress").hidden = !state.tests.running;
  setText("run-progress-text", progress.cancelling ? "Cancelling…" : runningText);
  setText("run-current", progress.current || "");
  const progressBar = document.getElementById("run-progress-bar");
  if (progress.total != null && progress.total > 0) {
    progressBar.max = progress.total;
    progressBar.value = progress.done || 0;
  } else progressBar.removeAttribute("value");
  const full = state.tests.lastFull;
  setText("full-run-detail", `${fmt(state.tests.knownTests)} known tests${full ? ` · last full run ${duration(full.duration_ms)}` : ""}`);
  document.querySelector('[data-run="affected"]').classList.toggle("default", state.tests.recentChanges);
  testAuto.classList.toggle("on", state.tests.autoRun);
  testAuto.setAttribute("aria-pressed", String(state.tests.autoRun));
  coverageLabel.textContent = state.tests.coverageTests
    ? `Coverage: ${fmt(state.tests.coverageTests)} tests mapped`
    : "Coverage: not mapped yet (Run tests → Map tests)";
  updateStats();
}

async function loadFailures() {
  if (failuresInFlight) return failuresInFlight;
  failuresInFlight = loadFailuresOnce();
  try { await failuresInFlight; } finally { failuresInFlight = null; }
}
let failuresInFlight = null;
async function loadFailuresOnce() {
  try {
    const response = await fetch("api/tests/failures");
    if (!response.ok) return;
    const failures = await response.json();
    state.tests.failures = Array.isArray(failures) ? failures : [];
    const selectedId = state.tests.selected && state.tests.selected.test_id;
    state.tests.selected = state.tests.failures.find((failure) => failure.test_id === selectedId) || state.tests.failures[0] || null;
    await loadProblems();
    await loadTestRings();
    renderFailures();
    renderTests();
  } catch (error) {
    console.error("test failures request failed", error);
  }
}

async function loadProblems() {
  try {
    const response = await fetch("api/problems");
    if (!response.ok) return;
    const data = await response.json();
    state.problems = Array.isArray(data) ? data : [];
    renderFailures();
    renderTests();
  } catch (error) {
    console.error("problems request failed", error);
  }
}

async function loadDiagnostics() {
  try {
    const response = await fetch("api/diagnostics");
    if (!response.ok) return;
    state.diagnostics = await response.json();
    const body = document.getElementById("checks-body");
    body.replaceChildren();
    const reset = element("button", "", "Reset baseline");
    reset.type = "button";
    reset.addEventListener("click", async () => {
      const response = await fetch("api/checks/reset-baseline", { method: "POST" });
      if (response.ok) { await loadDiagnostics(); await loadProblems(); }
    });
    body.append(reset);
    const groups = new Map();
    for (const item of state.diagnostics) {
      const key = item.node_id || item.path;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    for (const [node, items] of groups) {
      const group = element("div", "problem-card");
      const button = element("button", "problem-link", node);
      button.type = "button";
      button.addEventListener("click", () => openSuspect(node));
      group.append(button);
      for (const item of items) {
        group.append(element("div", "message", `${item.severity} · ${item.checker}${item.baseline ? " · baseline" : ""} · ${item.line}: ${item.message}`));
      }
      body.append(group);
    }
    setText("checks-count", state.diagnostics.length);
    state.dirty = true;
  } catch (error) {
    console.error("diagnostics request failed", error);
  }
}

async function loadRuntime() {
  try {
    const response = await fetch("api/runtime");
    if (!response.ok) return;
    state.runtimeErrors = await response.json();
    state.dirty = true;
  } catch (error) {
    console.error("runtime request failed", error);
  }
}

async function loadRuns() {
  try {
    const response = await fetch("api/runs?limit=50");
    if (!response.ok) return;
    const data = await response.json();
    state.runs = Array.isArray(data) ? data : [];
    renderTimeline();
  } catch (error) {
    console.error("run history request failed", error);
  }
}

function renderTimeline() {
  const marks = document.getElementById("timeline-marks");
  marks.replaceChildren();
  for (const run of [...state.runs].reverse()) {
    if ((run.changes || []).length) {
      const tick = element("span", "timeline-tick", "│");
      tick.title = `${run.changes.length} preceding changes`;
      marks.append(tick);
    }
    const mark = element("button", `timeline-mark${run.problems_count === null ? " unknown" : run.problems_count ? " fail" : ""}`, "●");
    mark.type = "button";
    mark.title = `${run.finished_at || "run"} · ${run.problems_count ?? "unknown"} problems`;
    mark.addEventListener("click", () => showRun(run));
    marks.append(mark);
  }
}

function showRun(run) {
  const detail = document.getElementById("timeline-detail");
  detail.replaceChildren();
  const close = element("button", "btn", "Close");
  close.type = "button";
  close.addEventListener("click", () => { detail.hidden = true; });
  detail.append(close);
  detail.append(element("h3", "", `Run ${run.run_id} · ${run.finished_at || ""}`));
  detail.append(element("div", "", `${run.problems_count ?? "unknown"} problems · ${JSON.stringify(run.totals || {})}`));
  detail.append(element("h4", "", "Problems and failures"));
  for (const problem of run.problems || []) {
    detail.append(element("div", "", `${problem.kind} · ${problem.root_node || problem.id}`));
    for (const failure of problem.tests || []) detail.append(element("div", "", `  ${failure.test_id}`));
  }
  if (!(run.problems || []).length) detail.append(element("div", "", "none recorded"));
  detail.append(element("h4", "", "Preceding changes"));
  for (const change of run.changes || []) detail.append(element("div", "", `${change.change} · ${change.id}`));
  if (!(run.changes || []).length) detail.append(element("div", "", "none recorded"));
  detail.hidden = false;
}

function applyStatus(status) {
  const wasRunning = state.tests.running;
  const hadStatus = state.tests.adapter !== null;
  state.tests.running = Boolean(status.running);
  state.tests.adapter = status.adapter || null;
  state.tests.autoRun = Boolean(status.auto_run);
  state.tests.lastRun = status.last_run || null;
  state.tests.manualLimit = status.manual_limit_s || null;
  const limitSelect = document.getElementById("run-limit");
  if (limitSelect && document.activeElement !== limitSelect) limitSelect.value = state.tests.manualLimit ? String(Math.round(state.tests.manualLimit)) : "";
  state.tests.lastFull = status.last_full_run || null;
  state.tests.knownTests = Number(status.known_tests) || 0;
  state.tests.recentChanges = Boolean(status.recent_changes);
  for (const [kind, available, reason, normal] of [["affected", status.affected_available, "Nothing changed since the last run", "Run tests related to recent changes."], ["failed", status.failed_available, "No failing tests", "Run currently failing tests again."]]) {
    const option = document.querySelector(`[data-run="${kind}"]`);
    option.disabled = !available;
    option.querySelector("small").textContent = available ? normal : reason;
  }
  state.tests.progress = status.progress || null;
  state.tests.trigger = status.trigger || null;
  state.tests.selection = Array.isArray(status.selection) ? status.selection : null;
  state.tests.coverageTests = Number(status.coverage_tests) || 0;
  state.tests.coverageNodes = Number(status.coverage_nodes) || 0;
  renderTests();
  if (state.tests.running) scheduleTestPoll();
  if (!hadStatus || (wasRunning && !state.tests.running)) loadFailures();
}

let testPoll = null;
let statusInFlight = null;

function scheduleTestPoll() {
  if (testPoll !== null) return;
  testPoll = window.setInterval(async () => {
    await refreshStatus();
    if (!state.tests.running) {
      window.clearInterval(testPoll);
      testPoll = null;
    }
  }, 1000);
}

async function refreshStatus() {
  if (statusInFlight) return statusInFlight;
  statusInFlight = refreshStatusOnce();
  try { await statusInFlight; } finally { statusInFlight = null; }
}
async function refreshStatusOnce() {
  try {
    const response = await fetch("api/tests/status");
    if (!response.ok) return;
    applyStatus(await response.json());
  } catch (error) {
    console.error("test status request failed", error);
  }
}

async function loadTests() {
  await refreshStatus();
  await loadSuspects();
}

async function startRun(trigger) {
  if (state.tests.running) return;
  const query = `?trigger=${encodeURIComponent(trigger)}`;
  try {
    const response = await fetch(`api/tests/run${query}`, { method: "POST" });
    if (response.status === 202) {
      state.tests.running = true;
      state.tests.trigger = trigger;
      state.tests.progress = null;
      state.tests.selection = null;
      renderTests();
      scheduleTestPoll();
      return;
    }
    if (response.status === 400) {
      const body = await response.json();
      setText("run-feedback", body.detail || "Could not start tests.");
      return;
    }
    if (response.status === 409) {
      state.tests.running = true;
      renderTests();
      scheduleTestPoll();
    }
  } catch (error) {
    console.error("test run request failed", error);
  }
}

async function setRunLimit(value) {
  try {
    const response = await fetch("api/tests/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ manual_limit_s: value ? Number(value) : null }),
    });
    if (response.ok) applyStatus(await response.json());
  } catch (error) {
    console.error("test config request failed", error);
  }
}

async function toggleAuto() {
  const next = !state.tests.autoRun;
  try {
    const response = await fetch("api/tests/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ auto_run: next }),
    });
    if (response.ok) applyStatus(await response.json());
  } catch (error) {
    console.error("test config request failed", error);
  }
}

async function openFailure(failure) {
  const path = failure.failure_path || [];
  const target = path.length > 0 ? path[path.length - 1] : failure.test_id;
  const filePath = state.nodePaths.get(target) || String(target).split("::")[0];
  if (state.level === "symbols" && state.scope === filePath) {
    openDetail(target);
    return;
  }
  state.pendingSelect = target;
  await navigate("symbols", filePath, true);
}

// ---------------------------------------------------------------------------
// live signals
// ---------------------------------------------------------------------------

function memberForChange(change) {
  const view = state.view;
  if (!view) return null;
  if (state.level === "packages") return groupOf(change.path, view.depth || 1);
  if (state.level === "files") return change.path;
  return change.id;
}

const FEED_EVENTS = new Set(["test.run.finished", "checks.finished", "checks.baseline", "diagnosis.finished", "runtime.error", "culprit.isolated"]);

function handleEvent(event) {
  if (FEED_EVENTS.has(event.type)) refreshFeedSoon();
  if (event.type === "culprit.isolated") {
    loadProblems();
    return;
  }
  if (event.type === "untested.updated") {
    state.untested = Array.isArray(event.payload && event.payload.nodes) ? event.payload.nodes : [];
    renderUntested();
    return;
  }
  if (event.type === "runtime.error" || event.type === "runtime.error.repeat") {
    loadRuntime();
    loadProblems();
    return;
  }
  if (event.type === "checks.finished") {
    loadDiagnostics();
    loadProblems();
    return;
  }
  if (event.type.startsWith("diagnosis.") && window.onDiagnosisEvent) {
    window.onDiagnosisEvent(event);
  }
  if (event.type === "graph.indexed") {
    state.summary = event.payload || null;
    updateStats();
    const changed = event.payload && event.payload.changed_files;
    if (Array.isArray(changed) && changed.length > 0) loadView(true);
    loadFailures();
    loadSuspects();
    return;
  }
  if (event.type === "test.run.started") {
    state.tests.running = true;
    state.tests.trigger = event.payload.trigger || "manual";
    state.tests.adapter = event.payload.adapter || state.tests.adapter;
    renderTests();
    scheduleTestPoll();
    return;
  }
  if (event.type === "test.progress") {
    state.tests.progress = event.payload || null;
    renderTests();
    return;
  }
  if (event.type === "test.result") {
    return;
  }
  if (event.type === "problems.updated") {
    loadFailures();
    loadRuns();
    return;
  }
  if (event.type === "test.run.finished") {
    state.tests.running = false;
    state.tests.selection = null;
    state.tests.lastRun = {...event.payload, finished_at: event.ts};
    state.tests.progress = null;
    renderTests();
    loadFailures();
    loadUntested();
    return;
  }
  if (event.type === "suspicion.updated") {
    const ranked = event.payload && Array.isArray(event.payload.suspects)
      ? event.payload.suspects
      : [];
    if (ranked.some((suspect) => typeof suspect.proximity !== "number")) {
      loadSuspects();
      return;
    }
    state.suspects = ranked.slice(0, 10);
    renderSuspects();
    loadView(true);
    return;
  }
  if (event.type === "test.selection.skipped") {
    const payload = event.payload || {};
    addNoticeRow(
      event.seq,
      event.ts,
      `selection skipped · ${fmt(payload.count || 0)} tests (${payload.reason || payload.source || "none"})`,
    );
    return;
  }
  if (event.type !== "node.changed") return;
  const changes = Array.isArray(event.payload && event.payload.changes) ? event.payload.changes : [];
  const stamp = Date.parse(event.ts);
  const now = Number.isNaN(stamp) ? Date.now() : stamp;
  for (const change of changes) {
    state.changeTimes.push(now);
    addFeedRow(event.seq, event.ts, change);
    if (change.change === "removed") continue;
    state.tint.set(change.id, now);
    const member = memberForChange(change);
    if (member && state.index.has(member)) {
      state.tint.set(member, now);
      state.pulse.set(member, Date.now() + PULSE_MS);
    }
  }
  updateStats();
  renderLegend();
  state.dirty = true;
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  const base = location.pathname.replace(/[^/]*$/, "");
  let socket;
  try {
    socket = new WebSocket(`${scheme}//${location.host}${base}ws`);
  } catch (error) {
    console.error("websocket failed", error);
    scheduleReconnect();
    return;
  }
  state.ws = socket;
  socket.addEventListener("open", () => {
    state.retry = 0;
    setLive(true);
  });
  socket.addEventListener("message", (message) => {
    let parsed;
    try {
      parsed = JSON.parse(message.data);
    } catch (error) {
      return;
    }
    handleEvent(parsed);
  });
  socket.addEventListener("close", () => {
    setLive(false);
    scheduleReconnect();
  });
  socket.addEventListener("error", () => {
    try {
      socket.close();
    } catch (error) {
      console.error("websocket close failed", error);
    }
  });
}

function scheduleReconnect() {
  const delay = Math.min(5000, 500 * 2 ** state.retry);
  state.retry += 1;
  window.setTimeout(connect, delay);
}

function hasActivePulse(now) {
  let active = false;
  for (const [id, expiry] of state.pulse) {
    if (expiry > now) {
      active = true;
    } else {
      state.pulse.delete(id);
    }
  }
  return active;
}

function hasActiveTint(now) {
  const cutoff = now - TINT_MS;
  for (const value of state.tint.values()) {
    if (value >= cutoff) return true;
  }
  for (const value of state.changedAt.values()) {
    if (value >= cutoff) return true;
  }
  return false;
}

// ---------------------------------------------------------------------------
// interaction
// ---------------------------------------------------------------------------

canvas.addEventListener("pointerdown", (event) => {
  if (event.button !== 0) return;
  state.pointer = {
    x: event.clientX,
    y: event.clientY,
    moved: false,
    pan: { x: state.pan.x, y: state.pan.y },
  };
  canvas.setPointerCapture(event.pointerId);
  canvas.classList.add("dragging");
});

canvas.addEventListener("pointermove", (event) => {
  const rect = canvas.getBoundingClientRect();
  const px = event.clientX - rect.left;
  const py = event.clientY - rect.top;
  if (state.pointer) {
    const dx = event.clientX - state.pointer.x;
    const dy = event.clientY - state.pointer.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.pointer.moved = true;
    state.pan.x = state.pointer.pan.x + dx;
    state.pan.y = state.pointer.pan.y + dy;
    state.dirty = true;
    return;
  }
  const hit = hitTest(px, py);
  setHover(hit ? hit.id : null);
});

canvas.addEventListener("pointerup", (event) => {
  if (!state.pointer) return;
  const moved = state.pointer.moved;
  state.pointer = null;
  canvas.classList.remove("dragging");
  if (moved) return;
  const rect = canvas.getBoundingClientRect();
  const hit = hitTest(event.clientX - rect.left, event.clientY - rect.top);
  if (hit) {
    state.selected = hit.id;
    if (window.syncExplorerSelection) window.syncExplorerSelection(hit.id);
    state.dirty = true;
  } else {
    closeDetail();
  }
});

canvas.addEventListener("dblclick", (event) => {
  const rect = canvas.getBoundingClientRect();
  const hit = hitTest(event.clientX - rect.left, event.clientY - rect.top);
  if (hit) activate(hit);
});

canvas.addEventListener("pointerleave", () => {
  if (!state.pointer) setHover(null);
});

canvas.addEventListener(
  "wheel",
  (event) => {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const factor = Math.exp(-event.deltaY * 0.0015);
    zoomAround(event.clientX - rect.left, event.clientY - rect.top, factor);
  },
  { passive: false },
);

document.addEventListener("keydown", (event) => {
  if (event.key === "/" && document.activeElement !== searchInput) {
    event.preventDefault();
    if (window.showMapKey) window.showMapKey();
    searchInput.focus();
    return;
  }
  if (event.key === "Escape") {
    const menu = document.getElementById("test-menu");
    if (!menu.hidden) {
      menu.hidden = true;
      testRun.setAttribute("aria-expanded", "false");
      testRun.focus();
      return;
    }
    if (!detail.classList.contains("hidden")) {
      closeDetail();
      return;
    }
    if (searchInput.value) {
      searchInput.value = "";
      applySearch(false);
      return;
    }
    goUp();
  }
});

searchInput.addEventListener("input", () => applySearch(true));

searchInput.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  const first = state.searchMatches.values().next().value;
  if (first) activate(state.index.get(first));
});

document.getElementById("drawn").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  state.drawn = Number(button.dataset.q);
  document.getElementById("drawn-explanation").textContent = state.drawn === 1 ? "Shows every connection." : state.drawn === 0.5 ? "Shows half of the strongest connections." : "Shows the strongest connections.";
  for (const other of document.querySelectorAll("#drawn button")) {
    other.classList.toggle("on", other === button);
  }
  state.dirty = true;
});

document.getElementById("feed-toggle").addEventListener("click", () => {
  const collapsed = feedBody.classList.toggle("collapsed");
  document.getElementById("feed-toggle").setAttribute("aria-expanded", String(!collapsed));
});

document.getElementById("failures-toggle").addEventListener("click", () => {
  const collapsed = failuresBody.classList.toggle("collapsed");
  document.getElementById("failures-toggle").setAttribute("aria-expanded", String(!collapsed));
});
document.getElementById("checks-toggle").addEventListener("click", () => {
  const body = document.getElementById("checks-body");
  body.hidden = !body.hidden;
  document.getElementById("checks-toggle").setAttribute("aria-expanded", String(!body.hidden));
});

document.getElementById("runtime-open").addEventListener("click", async () => {
  const config = await (await fetch("api/runtime/config")).json();
  document.getElementById("runtime-logs").value = (config.logs || []).join("\n");
  document.getElementById("runtime-command").value = JSON.stringify(config.command || []);
  document.getElementById("runtime-dialog").showModal();
});
document.getElementById("runtime-close").addEventListener("click", () => document.getElementById("runtime-dialog").close());
document.getElementById("runtime-save").addEventListener("click", async () => {
  const status = document.getElementById("runtime-status");
  try {
    const command = JSON.parse(document.getElementById("runtime-command").value || "[]");
    const logs = document.getElementById("runtime-logs").value.split("\n").map((line) => line.trim()).filter(Boolean);
    const response = await fetch("api/runtime/config", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify({logs, command})});
    status.textContent = response.ok ? "Saved." : "Could not save runtime settings.";
  } catch (_error) { status.textContent = "Command must be a JSON argument array."; }
});
document.getElementById("runtime-start").addEventListener("click", async () => {
  const response = await fetch("api/runtime/start", {method: "POST"});
  document.getElementById("runtime-status").textContent = response.ok ? "Command started." : "Could not start command; save settings first.";
});

document.getElementById("suspects-toggle").addEventListener("click", () => {
  const collapsed = suspectsBody.classList.toggle("collapsed");
  document.getElementById("suspects-toggle").setAttribute("aria-expanded", String(!collapsed));
});

testRun.addEventListener("click", () => {
  const menu = document.getElementById("test-menu");
  menu.hidden = !menu.hidden;
  testRun.setAttribute("aria-expanded", String(!menu.hidden));
  if (!menu.hidden) menu.querySelector(state.tests.recentChanges ? '[data-run="affected"]' : '[data-run="full"]').focus();
  setText("run-feedback", "");
});

document.getElementById("test-menu").addEventListener("click", (event) => {
  const button = event.target.closest("[data-run]");
  if (!button) return;
  startRun(button.dataset.run).then(() => {
    if (state.tests.running) {
      document.getElementById("test-menu").hidden = true;
      testRun.setAttribute("aria-expanded", "false");
    }
  });
});

document.addEventListener("click", (event) => {
  const menu = document.getElementById("test-menu");
  if (!menu.hidden && !menu.contains(event.target) && event.target !== testRun) {
    menu.hidden = true;
    testRun.setAttribute("aria-expanded", "false");
  }
});

document.getElementById("test-cancel").addEventListener("click", async () => {
  const button = document.getElementById("test-cancel");
  button.disabled = true;
  setText("run-progress-text", "Cancelling…");
  try {
    const response = await fetch("api/tests/cancel", {method: "POST"});
    if (!response.ok) setText("run-progress-text", "Could not cancel the run.");
  } finally { button.disabled = false; }
});

document.getElementById("run-limit").addEventListener("change", (event) => { setRunLimit(event.target.value); });
document.getElementById("run-limit").addEventListener("click", (event) => { event.stopPropagation(); });
document.getElementById("run-summary-again").addEventListener("click", async () => {
  await setRunLimit("");
  startRun(state.tests.lastRun?.trigger === "map" ? "map" : "full");
});

testAuto.addEventListener("click", () => {
  toggleAuto();
});

document.getElementById("zoom-in").addEventListener("click", () => {
  zoomAround(width / 2, height / 2, 1.25);
});

document.getElementById("zoom-out").addEventListener("click", () => {
  zoomAround(width / 2, height / 2, 0.8);
});

document.getElementById("zoom-fit").addEventListener("click", () => {
  fitCamera();
});

window.addEventListener("resize", resize);

// ---------------------------------------------------------------------------
// render loop and start
// ---------------------------------------------------------------------------

function frame() {
  const now = Date.now();
  const pulsing = hasActivePulse(now);
  const tinting = hasActiveTint(now);
  const failing = state.tests.failures.length > 0;
  const failureFrame = failing && now - state.lastFailureDraw > 33;
  if (state.dirty || pulsing || failureFrame || (tinting && now - state.lastTintDraw > 400)) {
    state.dirty = false;
    if (failureFrame) state.lastFailureDraw = now;
    state.lastTintDraw = now;
    draw(now);
  }
  window.requestAnimationFrame(frame);
}

async function init() {
  resize();
  renderBoards();
  renderCrumbs();
  updateStats();
  window.requestAnimationFrame(frame);
  await loadGraph();
  await loadView(false);
  connect();
  await loadFeed();
  await loadTests();
  await loadDiagnostics();
  await loadUntested();
  await loadRuntime();
  await loadRuns();
  window.setInterval(() => {
    if (state.runtimeErrors.length) {
      loadRuntime();
      loadProblems();
    }
  }, 5000);
}

init();

document.getElementById("run-summary-dismiss").addEventListener("click", () => { window.dismissedRunSummary = state.tests.lastRun?.run_id; document.getElementById("run-summary").hidden = true; });

async function loadTestList() {
  const params = new URLSearchParams({status: document.getElementById("tests-filter").value, q: document.getElementById("tests-search").value});
  const response = await fetch(`api/tests/list?${params}`);
  if (!response.ok) return;
  const items = await response.json();
  const list = document.getElementById("tests-list");
  list.replaceChildren();
  for (const item of items) {
    const row = element("button", "failure-row test-row");
    const id = String(item.test_id);
    const split = id.lastIndexOf("::");
    const file = split >= 0 ? id.slice(0, split) : "";
    const name = split >= 0 ? id.slice(split + 2) : id;
    const finished = Date.parse(item.finished_at);
    const ago = Number.isNaN(finished) ? "" : `${duration(Math.max(0, Date.now() - finished))} ago`;
    const icon = element("span", "test-icon", item.status === "passed" ? "●" : item.status === "skipped" ? "○" : "✕");
    const main = element("span", "test-main");
    main.append(element("b", "test-name", name), element("small", "test-file", file));
    const meta = element("span", "test-meta", [item.duration_s == null ? "" : `${item.duration_s.toFixed(2)} s`, ago].filter(Boolean).join(" · "));
    row.append(icon, main, meta);
    row.type = "button";
    row.classList.add(`test-status-${item.status}`);
    row.title = item.test_id;
    row.addEventListener("click", () => {
      const node = explorerNodes.get(item.test_id);
      openExplorerNode(String(item.test_id).split("::")[0], node || null);
    });
    list.append(row);
  }
}
document.getElementById("tests-filter").addEventListener("change", loadTestList);
document.getElementById("tests-search").addEventListener("input", loadTestList);
document.querySelector('[data-panel="tests-panel"]').addEventListener("click", loadTestList);

document.getElementById("tests-show-log").addEventListener("click", async () => {
  const response = await fetch("api/tests/log");
  if (!response.ok) return;
  const log = document.getElementById("tests-log");
  log.textContent = (await response.json()).text || "No log available.";
  log.hidden = false;
});

document.getElementById("summary-show-log").addEventListener("click", () => {
  document.querySelector('[data-panel="tests-panel"]').click();
  document.getElementById("tests-show-log").click();
});

async function loadTestRings() {
  try {
    const response = await fetch("api/tests/list");
    if (!response.ok) return;
    state.testRingResults = await response.json();
    state.dirty = true;
  } catch (error) { console.error("test status request failed", error); }
}
