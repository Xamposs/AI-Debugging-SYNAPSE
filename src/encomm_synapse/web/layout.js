"use strict";

const viewerLeft = document.getElementById("viewer-left");
const sidebarExplorer = document.getElementById("sidebar-explorer");
const sidebarKey = document.getElementById("sidebar-key");
const sidebarCollapse = document.getElementById("sidebar-collapse");
const sidebarResize = document.getElementById("sidebar-resize");
const sidebarStorageKey = `synapse-sidebar-width:${location.pathname}`;
let sidebarWidth = 280;
try {
  const saved = Number(localStorage.getItem(sidebarStorageKey));
  if (Number.isFinite(saved) && saved >= 180 && saved <= 500) sidebarWidth = saved;
} catch (error) { /* Storage is optional. */ }

function applySidebarWidth(width, remember = false) {
  sidebarWidth = Math.max(180, Math.min(500, Math.round(width)));
  viewerLeft.style.flexBasis = `${sidebarWidth}px`;
  sidebarResize.setAttribute("aria-valuenow", String(sidebarWidth));
  if (remember) {
    try { localStorage.setItem(sidebarStorageKey, String(sidebarWidth)); } catch (error) { /* optional */ }
  }
}

function collapseSidebar(collapsed) {
  viewerLeft.classList.toggle("collapsed", collapsed);
  sidebarCollapse.setAttribute("aria-expanded", String(!collapsed));
  sidebarCollapse.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
  sidebarCollapse.textContent = collapsed ? "»" : "«";
}

function chooseSidebar(which) {
  collapseSidebar(false);
  document.getElementById("explorer-panel").hidden = which !== "explorer";
  document.getElementById("map-key").hidden = which !== "key";
  sidebarExplorer.classList.toggle("active", which === "explorer");
  sidebarKey.classList.toggle("active", which === "key");
  sidebarExplorer.setAttribute("aria-pressed", String(which === "explorer"));
  sidebarKey.setAttribute("aria-pressed", String(which === "key"));
}
window.showMapKey = () => chooseSidebar("key");

sidebarExplorer.addEventListener("click", () => chooseSidebar("explorer"));
sidebarKey.addEventListener("click", () => chooseSidebar("key"));
sidebarCollapse.addEventListener("click", () => collapseSidebar(!viewerLeft.classList.contains("collapsed")));
sidebarResize.addEventListener("pointerdown", (event) => {
  const startX = event.clientX;
  const startWidth = sidebarWidth;
  sidebarResize.setPointerCapture(event.pointerId);
  const move = (next) => applySidebarWidth(startWidth + next.clientX - startX);
  const done = () => {
    sidebarResize.removeEventListener("pointermove", move);
    sidebarResize.removeEventListener("pointerup", done);
    sidebarResize.removeEventListener("pointercancel", done);
    applySidebarWidth(sidebarWidth, true);
  };
  sidebarResize.addEventListener("pointermove", move);
  sidebarResize.addEventListener("pointerup", done);
  sidebarResize.addEventListener("pointercancel", done);
});
sidebarResize.addEventListener("keydown", (event) => {
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    applySidebarWidth(sidebarWidth + (event.key === "ArrowRight" ? 10 : -10), true);
  }
});
applySidebarWidth(sidebarWidth);

for (const button of document.querySelectorAll(".signal-tabs [data-panel]")) {
  button.addEventListener("click", () => {
    const selected = button.dataset.panel;
    for (const item of document.querySelectorAll(".signal-tabs [data-panel]")) {
      const active = item === button;
      item.classList.toggle("active", active);
      item.setAttribute("aria-pressed", String(active));
      document.getElementById(item.dataset.panel).hidden = !active;
    }
    if (selected === "checks") {
      document.getElementById("checks-body").hidden = false;
      document.getElementById("checks-toggle").setAttribute("aria-expanded", "true");
    }
  });
}

if (typeof ResizeObserver !== "undefined") {
  const observer = new ResizeObserver(() => resize());
  observer.observe(document.getElementById("map-stage"));
}
