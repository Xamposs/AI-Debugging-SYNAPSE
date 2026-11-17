"use strict";

// ---------------------------------------------------------------------------
// state and DOM
// ---------------------------------------------------------------------------

const state = {
  projects: [],
  roots: [],
  browser: { path: "", parent: null, dirs: [] },
  pending: null,
  pollTimer: null,
  refreshTimer: null,
  setupVisible: null,
  setupProjectId: null,
  loaded: false,
};

const grid = document.getElementById("projects");
const hubMain = document.querySelector(".hub-main");
const modelsPage = document.getElementById("llm-dialog");
hubMain.insertBefore(modelsPage, grid);
const projectContainer = document.getElementById("project-frame-container");
const projectFrame = document.getElementById("project-frame");
const errorBox = document.getElementById("hub-error");
const dialog = document.getElementById("add-dialog");
const pathInput = document.getElementById("path-input");
const folderList = document.getElementById("folders");
const crumbsBox = document.getElementById("browser-crumbs");
const rootsBox = document.getElementById("roots");
const statusLine = document.getElementById("dialog-status");
const upButton = document.getElementById("browser-up");
const addAnyway = document.getElementById("add-anyway");
let confirmationPath = null;

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

function fmt(value) {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function midTruncate(path, limit = 56) {
  if (path.length <= limit) return path;
  const tail = 26;
  return `${path.slice(0, limit - tail - 1)}…${path.slice(-tail)}`;
}

async function api(url, options) {
  const response = await fetch(url, options);
  let body = {};
  try {
    body = await response.json();
  } catch (error) {
    body = {};
  }
  if (!response.ok) {
    const detail = body && body.detail ? String(body.detail) : `HTTP ${response.status}`;
    const error = new Error(detail); error.confirmable = Boolean(body.confirmable);
    throw error;
  }
  return body;
}

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = !message;
}

function setStatus(message, isError) {
  statusLine.textContent = message;
  statusLine.classList.toggle("error", Boolean(isError));
}

// ---------------------------------------------------------------------------
// project cards
// ---------------------------------------------------------------------------

function pillFor(project) {
  if (!project.exists) return { label: "folder missing", className: "missing" };
  if (project.status === "error") return { label: "error", className: "error" };
  if (project.status === "indexing") return { label: "indexing…", className: "indexing" };
  if (project.watching) return { label: "watching", className: "watching" };
  return { label: "idle", className: "idle" };
}

function projectCard(project) {
  const card = element("article", "project");
  card.append(element("h3", "", project.name));

  const path = element("div", "path", midTruncate(project.path));
  path.title = project.path;
  card.append(path);

  const counts = element("div", "counts");
  counts.append(element("b", "", fmt(project.files)), document.createTextNode("files · "));
  counts.append(element("b", "", fmt(project.symbols)), document.createTextNode("symbols"));
  card.append(counts);

  const changeRow = element("div", "counts");
  changeRow.append(
    element("b", "", fmt(project.changed_last_hour)),
    document.createTextNode("changed · 1 h"),
  );
  card.append(changeRow);

  const pillInfo = pillFor(project);
  const row = element("div", "row");
  const pill = element("span", `pill ${pillInfo.className}`, pillInfo.label);
  if (project.error) pill.title = project.error;
  row.append(pill);
  card.append(row);
  if (project.status === "error" && project.error) card.append(element("p", "project-error", project.error));

  const actions = element("div", "actions");
  const open = element("a", "btn primary", "Open");
  open.href = `#/p/${encodeURIComponent(project.id)}`;
  actions.append(open);
  if (project.status === "error") {
    const retry = element("button", "btn", "Retry"); retry.type = "button";
    retry.addEventListener("click", async () => {
      try { await api(`api/projects/${encodeURIComponent(project.id)}/retry`, {method: "POST"}); await refreshProjects(); }
      catch (error) { showError(`Could not retry ${project.name}: ${error.message}`); }
    });
    actions.append(retry);
  }
  const remove = element("button", "btn danger", "Remove");
  remove.type = "button";
  remove.addEventListener("click", () => removeProject(project));
  actions.append(remove);
  card.append(actions);

  return card;
}

function addCard() {
  const card = element("button", "add-card");
  card.type = "button";
  card.append(element("span", "", "+"), document.createTextNode("Add project"));
  card.addEventListener("click", openDialog);
  return card;
}

function renderProjects() {
  grid.replaceChildren();
  document.getElementById("hub-count").textContent = `${state.projects.length} projects`;
  if (state.setupVisible === null) state.setupVisible = state.projects.length === 0;
  document.getElementById("setup-panel").hidden = !state.setupVisible;
  if (state.setupVisible) renderSetup();
  if (state.projects.length === 0 && state.setupVisible) return;
  if (state.projects.length === 0) {
    const empty = element("div", "empty");
    empty.append(
      element("p", "", "No projects yet. Point SYNAPSE at any folder on this computer."),
    );
    empty.append(addCard());
    grid.append(empty);
    return;
  }
  for (const project of state.projects) grid.append(projectCard(project));
  grid.append(addCard());
}

async function refreshProjects() {
  try {
    const projects = await api("api/projects");
    state.projects = Array.isArray(projects) ? projects : [];
    state.loaded = true;
    showError("");
    document.getElementById("projects-retry").hidden = true;
    renderRoute();
  } catch (error) {
    showError(`Could not load projects: ${error.message}`);
    document.getElementById("projects-retry").hidden = false;
    if (!state.projects.length) grid.replaceChildren();
  }
}

let previousRoute = null;
function renderRoute() {
  const route = location.hash || "#/";
  const match = /^#\/p\/([^/]+)$/.exec(route);
  let projectId = null;
  try { projectId = match ? decodeURIComponent(match[1]) : null; } catch (error) { projectId = null; }
  hubMain.hidden = Boolean(projectId);
  projectContainer.hidden = !projectId;
  const current = document.getElementById("current-project");
  current.hidden = !projectId;
  if (projectId) {
    current.textContent = state.projects.find((project) => project.id === projectId)?.name || "Project";
    if (projectFrame.dataset.projectId !== projectId) {
      projectFrame.dataset.projectId = projectId;
      projectFrame.src = `/p/${encodeURIComponent(projectId)}/`;
    }
  } else {
    state.setupVisible = route === "#/setup" || (state.projects.length === 0 && route !== "#/models");
    modelsPage.hidden = route !== "#/models";
    if (state.loaded) renderProjects();
    if (route === "#/models" && previousRoute !== route && window.openModels) window.openModels();
  }
  previousRoute = route;
}
window.addEventListener("hashchange", renderRoute);
window.addEventListener("DOMContentLoaded", renderRoute);
document.getElementById("projects-retry").addEventListener("click", refreshProjects);

async function removeProject(project) {
  const ok = window.confirm(
    `Remove "${project.name}" from SYNAPSE?\n\nThis only removes it from the list; the folder and its files are not touched.`,
  );
  if (!ok) return;
  try {
    await api(`api/projects/${encodeURIComponent(project.id)}`, { method: "DELETE" });
    state.projects = state.projects.filter((item) => item.id !== project.id);
    renderProjects();
    await refreshProjects();
  } catch (error) {
    showError(`Could not remove ${project.name}: ${error.message}`);
  }
}

// ---------------------------------------------------------------------------
// folder browser
// ---------------------------------------------------------------------------

function renderRoots() {
  rootsBox.replaceChildren();
  for (const root of state.roots) {
    const chip = element("button", "", root.label);
    chip.type = "button";
    chip.title = root.path;
    chip.addEventListener("click", () => browse(root.path));
    rootsBox.append(chip);
  }
}

function pathSegments(path) {
  const sep = path.includes("\\") ? "\\" : "/";
  const parts = path.split(/[\\/]+/).filter(Boolean);
  const items = [];
  let current = "";
  for (const part of parts) {
    if (current === "") {
      current = /^[A-Za-z]:$/.test(part) ? `${part}\\` : sep === "\\" ? part : `/${part}`;
    } else if (current.endsWith(sep)) {
      current = `${current}${part}`;
    } else {
      current = `${current}${sep}${part}`;
    }
    items.push({ label: part, path: current });
  }
  return items;
}

function renderCrumbs() {
  crumbsBox.replaceChildren();
  if (!state.browser.path) return;
  const items = pathSegments(state.browser.path);
  items.forEach((item, index) => {
    if (index > 0) crumbsBox.append(element("span", "sep", "›"));
    const button = element("button", "", item.label);
    button.type = "button";
    button.addEventListener("click", () => browse(item.path));
    crumbsBox.append(button);
  });
}

function renderFolders() {
  folderList.replaceChildren();
  if (!state.browser.dirs || state.browser.dirs.length === 0) {
    folderList.append(element("div", "folder-empty", "No sub-folders here."));
    return;
  }
  for (const dir of state.browser.dirs) {
    const row = element("button", "folder");
    row.type = "button";
    row.title = dir.path;
    row.append(element("span", "folder-icon", "▸"));
    row.append(element("span", "name", dir.name));
    if (dir.is_project) { const marker = element("span", "git-badge", "◆ project"); marker.title = "Looks like a project"; row.append(marker); }
    if (dir.is_git) row.append(element("span", "git-badge", "git"));
    row.addEventListener("dblclick", () => browse(dir.path));
    folderList.append(row);
  }
}

async function browse(path) {
  confirmationPath = null; addAnyway.hidden = true;
  setStatus("Reading folder…");
  try {
    const listing = await api(`api/fs/list?path=${encodeURIComponent(path)}`);
    state.browser = listing;
    try { localStorage.setItem("synapse-last-folder", listing.path); } catch (error) { /* optional */ }
    pathInput.value = listing.path;
    renderCrumbs();
    renderFolders();
    upButton.disabled = !listing.parent;
    setStatus(`${listing.dirs.length} folders`);
  } catch (error) {
    setStatus(error.message, true);
  }
}

async function loadRoots() {
  if (state.roots.length > 0) {
    renderRoots();
    return;
  }
  try {
    const roots = await api("api/fs/roots");
    state.roots = Array.isArray(roots) ? roots : [];
    renderRoots();
  } catch (error) {
    setStatus(`Could not list drives: ${error.message}`, true);
  }
}

async function openDialog(initialPath) {
  state.pending = null;
  confirmationPath = null; addAnyway.hidden = true;
  pathInput.value = "";
  setStatus("Browse or paste a path");
  dialog.showModal();
  await loadRoots();
  let last = "";
  try { last = localStorage.getItem("synapse-last-folder") || ""; } catch (error) { /* optional */ }
  const preferred = state.roots.find((root) => root.label === "Desktop") || state.roots.find((root) => root.label === "Documents") || state.roots[0];
  const start = typeof initialPath === "string" ? initialPath : (last || preferred?.path);
  if (start) await browse(start);
}

// ---------------------------------------------------------------------------
// adding and indexing
// ---------------------------------------------------------------------------

async function addProject(path, confirmed = false) {
  const target = (path || "").trim();
  if (!target) {
    setStatus("Paste a folder path or pick one below", true);
    return;
  }
  confirmationPath = null; addAnyway.hidden = true;
  setStatus("Adding…");
  try {
    const result = await api("api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: target, confirmed }),
    });
    state.pending = result.id;
    await refreshProjects();
    pollPending();
  } catch (error) {
    setStatus(error.message, true);
    confirmationPath = error.confirmable ? target : null;
    addAnyway.hidden = !confirmationPath;
  }
}

addAnyway.addEventListener("click", () => { if (confirmationPath) addProject(confirmationPath, true); });
pathInput.addEventListener("input", () => { confirmationPath = null; addAnyway.hidden = true; });

window.addEventListener("DOMContentLoaded", async () => {
  if (new URLSearchParams(location.search).get("picker") !== "home") return;
  await loadRoots();
  const home = state.roots.find((root) => root.label === "Home");
  if (!home) return;
  await openDialog(home.path);
  try {
    const check = await api(`api/fs/check?path=${encodeURIComponent(home.path)}`);
    setStatus(check.message, check.warning);
    if (check.confirmable) { confirmationPath = home.path; addAnyway.hidden = false; }
  } catch (error) { setStatus(error.message, true); }
});

function startPolling(projectId) {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
  state.pending = projectId;
  setStatus("Indexing…");
  const check = async () => {
    if (state.pending !== projectId) return;
    try {
      const status = await api(`api/projects/${encodeURIComponent(projectId)}/status`);
      if (status.status === "ready") {
        state.pending = null;
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        dialog.close();
        if (state.setupVisible) {
          state.setupProjectId = projectId;
          await refreshProjects();
        } else {
          location.hash = `#/p/${encodeURIComponent(projectId)}`;
        }
        return;
      }
      if (status.status === "error") {
        state.pending = null;
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        setStatus(status.error || "Indexing failed", true);
        await refreshProjects();
        return;
      }
      await refreshProjects();
    } catch (error) {
      setStatus(error.message, true);
    }
  };
  state.pollTimer = window.setInterval(check, 1000);
  check();
}

function pollPending() {
  if (state.pending) startPolling(state.pending);
}

async function renderSetup() {
  const select = document.getElementById("setup-project");
  const selected = state.projects.find((item) => item.id === state.setupProjectId) || state.projects[0];
  select.replaceChildren();
  for (const project of state.projects) select.append(new Option(project.name, project.id));
  const container = document.getElementById("setup-agent");
  if (!selected) {
    container.replaceChildren(element("p", "", "Add a project to see agent configuration."));
    return;
  }
  state.setupProjectId = selected.id;
  select.value = selected.id;
  try {
    const setup = await api(`api/projects/${encodeURIComponent(selected.id)}/setup`);
    if (state.setupProjectId !== selected.id) return;
    container.replaceChildren();
    for (const [label, value] of [...Object.entries(setup.mcp), ["AGENTS.md / CLAUDE.md", setup.instructions]]) {
      const heading = element("h4", "", label);
      const pre = element("pre", "", value);
      const copy = element("button", "btn", "Copy");
      copy.type = "button";
      copy.addEventListener("click", async () => {
        await navigator.clipboard.writeText(value);
        copy.textContent = "Copied";
      });
      container.append(heading, pre, copy);
    }
  } catch (error) { container.textContent = `Could not load setup: ${error.message}`; }
}

document.getElementById("setup-add").addEventListener("click", () => {
  location.hash = "#/setup";
  openDialog();
});
document.getElementById("setup-project").addEventListener("change", (event) => {
  state.setupProjectId = event.target.value;
  renderSetup();
});
document.getElementById("setup-model").addEventListener("click", () => {
  location.hash = "#/models";
});

// ---------------------------------------------------------------------------
// wiring
// ---------------------------------------------------------------------------

document.getElementById("dialog-close").addEventListener("click", () => dialog.close());

document.getElementById("path-add").addEventListener("click", () => addProject(pathInput.value));

pathInput.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  addProject(pathInput.value);
});

document.getElementById("select-folder").addEventListener("click", () => {
  addProject(state.browser.path || pathInput.value);
});

upButton.addEventListener("click", () => {
  if (state.browser.parent) browse(state.browser.parent);
});

dialog.addEventListener("close", () => {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
  state.pending = null;
});

async function init() {
  await refreshProjects();
  state.refreshTimer = window.setInterval(refreshProjects, 10000);
}

init();


document.getElementById("quit-synapse").addEventListener("click", async () => {
  if (!window.confirm("Quit SYNAPSE?")) return;
  const button = document.getElementById("quit-synapse");
  button.textContent = "Stopping…";
  button.disabled = true;
  try {
    await api("api/shutdown", {method: "POST"});
    document.body.textContent = "SYNAPSE is stopping. You can close this window.";
  } catch (error) { button.disabled = false; button.textContent = "Quit SYNAPSE"; showError(`Could not quit: ${error.message}`); }
});
