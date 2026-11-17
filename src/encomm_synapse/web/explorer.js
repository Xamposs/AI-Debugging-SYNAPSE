"use strict";

const explorerTree = document.getElementById("explorer-tree");
const explorerFilter = document.getElementById("explorer-filter");
const sourcePanel = document.getElementById("source-panel");
const sourceLines = document.getElementById("source-lines");
let explorerRoot = {folders: new Map(), files: [], count: 0};
let explorerNodes = new Map();
let sourceCurrent = null;
let sourceToken = 0;

function fileBadges(path) {
  const labels = [];
  if (state.tests.failures.some((failure) => (failure.frames || []).some((frame) => frame.path === path) || (failure.failure_path || []).some((id) => String(id).split("::")[0] === path))) labels.push("failure");
  if (state.problems.some((problem) => String(problem.root_node || "").split("::")[0] === path)) labels.push("problem");
  if (state.diagnostics.some((item) => item.path === path)) labels.push("static");
  if (state.untested.some((item) => item.path === path || String(item.node_id || item.id || "").split("::")[0] === path)) labels.push("untested");
  if (state.changedAt.has(path) || [...state.changedAt.keys()].some((id) => String(id).startsWith(`${path}::`))) labels.push("changed");
  return labels;
}

function makeExplorerItem(label, path, node) {
  const button = document.createElement("button"); button.type = "button"; button.className = "explorer-item";
  button.append(document.createTextNode(label));
  const badges = fileBadges(path);
  if (badges.length) { const badge = document.createElement("span"); badge.className = "explorer-badge"; badge.textContent = ` · ${badges.join(" · ")}`; button.append(badge); }
  button.addEventListener("click", () => openExplorerNode(path, node));
  return button;
}

function matchingFile(file, query) {
  return !query || file.path.toLowerCase().includes(query) || file.nodes.some((node) => node.qualname.toLowerCase().includes(query));
}
function folderMatches(folder, query) {
  return folder.files.some((file) => matchingFile(file, query)) || [...folder.folders.values()].some((item) => folderMatches(item, query));
}
function folderBadges(folder) {
  const found = new Set();
  for (const file of folder.files) for (const badge of fileBadges(file.path)) found.add(badge);
  for (const child of folder.folders.values()) for (const badge of folderBadges(child)) found.add(badge);
  return [...found];
}

function renderExplorerFolder(parent, folder, query) {
  for (const [name, child] of [...folder.folders].sort((a, b) => a[0].localeCompare(b[0]))) {
    if (!folderMatches(child, query)) continue;
    const details = document.createElement("details");
    const summary = document.createElement("summary"); summary.textContent = `${name} (${child.count})`;
    const badges = folderBadges(child);
    if (badges.length) { const badge = document.createElement("span"); badge.className = "explorer-badge"; badge.textContent = ` · ${badges.join(" · ")}`; summary.append(badge); }
    summary.addEventListener("click", () => { if (child.path) navigate("files", child.path, false); });
    details.append(summary);
    let loaded = false;
    const load = () => { if (!loaded) { loaded = true; renderExplorerFolder(details, child, query); } };
    details.addEventListener("toggle", () => { if (details.open) load(); });
    if (query) { details.open = true; load(); }
    parent.append(details);
  }
  for (const file of folder.files) {
    if (!matchingFile(file, query)) continue;
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.append(makeExplorerItem(file.path.split("/").pop(), file.path, null));
    details.append(summary);
    let loaded = false;
    const load = () => {
      if (loaded) return; loaded = true;
      for (const node of file.nodes) {
        if (!query || file.path.toLowerCase().includes(query) || node.qualname.toLowerCase().includes(query)) details.append(makeExplorerItem(`${node.kind} ${node.qualname}`, file.path, node));
      }
    };
    details.addEventListener("toggle", () => { if (details.open) load(); });
    if (query) { details.open = true; load(); }
    parent.append(details);
  }
}
function renderExplorer() { explorerTree.replaceChildren(); renderExplorerFolder(explorerTree, explorerRoot, explorerFilter.value.trim().toLowerCase()); }
explorerFilter.addEventListener("input", renderExplorer);
document.getElementById("explorer-toggle").addEventListener("click", (event) => {
  const body = document.getElementById("explorer-body"); body.hidden = !body.hidden;
  document.getElementById("explorer-panel").classList.toggle("collapsed", body.hidden);
  event.currentTarget.textContent = body.hidden ? "Expand" : "Collapse";
  event.currentTarget.setAttribute("aria-expanded", String(!body.hidden));
});
document.getElementById("source-close").addEventListener("click", () => { sourcePanel.hidden = true; });

async function loadExplorer() {
  try {
    const response = await fetch("api/explorer"); if (!response.ok) throw new Error("Could not load files.");
    const data = await response.json();
    const dataTypes = new Set(["css", "csv", "diff", "html", "json", "md", "markdown", "toml", "vimdoc", "yaml", "yml", "xml"]);
    const presentTypes = [...new Set(data.files.map((path) => path.split(".").pop().toLowerCase()).filter((ext) => dataTypes.has(ext)))].sort();
    document.getElementById("unmapped-data").textContent = presentTypes.length ? `Data and markup (listed in Explorer, not mapped as code): ${presentTypes.join(", ")}.` : "Data and markup files are listed in Explorer; they are not mapped as code.";
    explorerNodes = new Map(data.nodes.map((node) => [node.id, node]));
    const grouped = new Map();
    for (const node of data.nodes) { if (!grouped.has(node.path)) grouped.set(node.path, []); grouped.get(node.path).push(node); }
    explorerRoot = {folders: new Map(), files: [], count: 0, path: ""};
    for (const path of data.files) {
      const parts = path.split("/"); let folder = explorerRoot; folder.count += 1;
      for (const part of parts.slice(0, -1)) {
        if (!folder.folders.has(part)) folder.folders.set(part, {folders: new Map(), files: [], count: 0, path: folder.path ? `${folder.path}/${part}` : part});
        folder = folder.folders.get(part); folder.count += 1;
      }
      folder.files.push({path, nodes: grouped.get(path) || []});
    }
    renderExplorer();
  } catch (error) { explorerTree.textContent = error.message; }
}

async function openExplorerNode(path, node) {
  if (node) { await navigate("symbols", path, true); state.selected = node.id; centerNode(node.id); }
  else { await navigate("symbols", path, true); }
  state.dirty = true;
  sourcePanel.hidden = false;
  document.getElementById("source-title").textContent = node ? `${path} · ${node.qualname}` : path;
  sourceCurrent = {path, node, first: Math.max(1, Math.floor(((node?.start_line || 1) - 1) / 200) * 200 + 1), last: 0, total: 0};
  sourceLines.replaceChildren(); document.getElementById("source-links").replaceChildren();
  const token = ++sourceToken;
  await sourceChunk(sourceCurrent.first, false, token);
  if (node) {
    const target = document.getElementById(`source-line-${node.start_line}`); if (target) target.scrollIntoView({block: "center"});
    try {
      const response = await fetch(`api/node/${encodeURIComponent(node.id)}`); if (!response.ok || token !== sourceToken) return;
      const detail = await response.json();
      for (const [label, edges, key] of [["Caller", detail.incoming, "src"], ["Callee", detail.outgoing, "dst"]]) {
        for (const edge of edges.filter((item) => ["calls", "references", "http"].includes(item.kind))) {
          const targetNode = explorerNodes.get(edge[key]);
          const chip = document.createElement("button"); chip.type = "button"; chip.className = "btn source-link";
          chip.textContent = `${edge.kind === "http" ? "HTTP" : label}: ${targetNode?.qualname || edge[key]}`;
          if (targetNode) chip.addEventListener("click", () => openExplorerNode(targetNode.path, targetNode)); else chip.disabled = true;
          document.getElementById("source-links").append(chip);
        }
      }
    } catch (error) { document.getElementById("source-status").textContent = "Could not load links."; }
  }
}

async function sourceChunk(start, prepend, token) {
  const current = sourceCurrent;
  if (!current) return;
  try {
    const params = new URLSearchParams({path: current.path, start: String(start), end: String(start + 199)});
    const response = await fetch(`api/source?${params}`); const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Could not read source.");
    if (token !== sourceToken) return;
    current.first = Math.min(current.first, start); current.last = Math.max(current.last, data.end); current.total = data.total;
    const fragment = document.createDocumentFragment();
    const failed = new Set(state.tests.failures.flatMap((failure) => (failure.frames || []).filter((frame) => frame.path === current.path).map((frame) => frame.line)));
    for (let index = 0; index < data.lines.length; index += 1) {
      const number = start + index; const row = document.createElement("div"); row.id = `source-line-${number}`; row.className = "source-line";
      if (data.changed.includes(number)) row.classList.add("changed");
      if (failed.has(number)) row.classList.add("failure");
      const diagnostics = state.diagnostics.filter((item) => item.path === current.path && item.line === number);
      if (diagnostics.length) { row.classList.add("diagnostic"); row.title = diagnostics.map((item) => item.message).join("\n"); }
      const lineNumber = document.createElement("span"); lineNumber.className = "source-number"; lineNumber.textContent = String(number);
      row.append(lineNumber, document.createTextNode(data.lines[index])); fragment.append(row);
    }
    if (prepend) sourceLines.prepend(fragment); else sourceLines.append(fragment);
    document.getElementById("source-previous").hidden = current.first <= 1;
    document.getElementById("source-more").hidden = current.last >= current.total;
    document.getElementById("source-status").textContent = `${current.total} lines · read only`;
  } catch (error) { document.getElementById("source-status").textContent = error.message; }
}
document.getElementById("source-previous").addEventListener("click", () => { if (sourceCurrent) sourceChunk(Math.max(1, sourceCurrent.first - 200), true, sourceToken); });
document.getElementById("source-more").addEventListener("click", () => { if (sourceCurrent) sourceChunk(sourceCurrent.last + 1, false, sourceToken); });
loadExplorer();
