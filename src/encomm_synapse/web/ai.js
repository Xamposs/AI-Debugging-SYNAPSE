"use strict";

const aiDialog = document.getElementById("ai-dialog");
let aiData = null;
let aiReturnToDiagnosis = false;
const aiNames = {single: "1 model", pair: "2 models", pair_arbiter: "2 models + referee", panel: "3 models"};
const aiExplanations = {
  single: "One model investigates and reviews the failure.",
  pair: "Two models investigate and review each other's answers.",
  pair_arbiter: "Two models investigate; a referee resolves disagreements.",
  panel: "Three models investigate and review the failure.",
};
const accountPresets = ["codex", "claude", "gemini", "qwen"];

function aiSummary(data) {
  if (!data.mode || !data.roles.a) return "Add a model first";
  const required = data.mode === "single" ? ["a"] : data.mode === "pair" ? ["a", "b"] : ["a", "b", "arbiter"];
  const names = required.map((role) => data.models.find((item) => item.id === data.roles[role]))
    .filter(Boolean).map((item) => `${item.model} (${item.provider})`);
  return `${aiNames[data.mode]} · ${names.join(" · ")}${data.using_default ? " · using default" : ""}`;
}

function renderAiChoices() {
  if (!aiData) return;
  const query = document.getElementById("ai-search").value.trim().toLowerCase();
  for (const role of ["a", "b", "arbiter"]) {
    const select = document.getElementById(`ai-role-${role}`);
    const selected = select.dataset.initialized ? select.value : (aiData.roles[role] || "");
    select.replaceChildren(new Option("None", ""));
    const groups = new Map();
    for (const model of aiData.models) {
      if (query && !`${model.id} ${model.model} ${model.provider}`.toLowerCase().includes(query) && model.id !== selected) continue;
      if (!groups.has(model.provider)) groups.set(model.provider, []);
      groups.get(model.provider).push(model);
    }
    for (const [name, models] of groups) {
      const group = document.createElement("optgroup"); group.label = name;
      for (const model of models) group.append(new Option(`${aiData.favorites.includes(model.id) ? "★ " : ""}${model.id.endsWith(` · ${model.model}`) ? model.model : `${model.model} · ${model.id}`}`, model.id));
      select.append(group);
    }
    select.value = selected;
    select.dataset.initialized = "1";
  }
  const mode = document.getElementById("ai-mode").value;
  document.getElementById("ai-explanation").textContent = `${aiExplanations[mode]} Up to ${aiData.modes[mode].max_calls} model calls.`;
}

window.refreshProjectAi = async () => {
  await Promise.all(accountPresets.map((preset) => fetch(`/api/llm/cli/${preset}`).catch(() => null)));
  const response = await fetch("api/ai");
  if (!response.ok) throw new Error("Could not load project AI settings.");
  aiData = await response.json();
  const summary = aiSummary(aiData);
  document.getElementById("ai-open").textContent = `AI: ${summary}`;
  document.getElementById("ai-open").title = `AI: ${summary}`;
  document.getElementById("diagnosis-choice").textContent = summary;
  document.getElementById("diagnosis-no-model").hidden = Boolean(aiData.mode && aiData.roles.a);
  document.getElementById("diagnosis-start").disabled = !(aiData.mode && aiData.roles.a);
  document.getElementById("ai-default").textContent = aiData.error || (aiData.using_default ? "Using the central default." : "Using this project's choice.");
  document.getElementById("ai-mode").value = aiData.mode || "single";
  for (const role of ["a", "b", "arbiter"]) {
    const select = document.getElementById(`ai-role-${role}`);
    select.replaceChildren();
    delete select.dataset.initialized;
  }
  renderAiChoices();
  return aiData;
};

window.openProjectAi = async (returnToDiagnosis = false) => {
  try {
    aiReturnToDiagnosis = returnToDiagnosis;
    await window.refreshProjectAi();
    if (!aiDialog.open) aiDialog.showModal();
  } catch (error) { document.getElementById("ai-open").textContent = error.message; }
};

async function saveAi(body) {
  const response = await fetch("api/ai", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Could not save project AI settings.");
  await window.refreshProjectAi();
  aiDialog.close();
  if (aiReturnToDiagnosis) document.getElementById("diagnose-open").click();
}

document.getElementById("ai-open").addEventListener("click", () => window.openProjectAi());
document.getElementById("ai-close").addEventListener("click", () => aiDialog.close());
document.getElementById("ai-mode").addEventListener("change", renderAiChoices);
document.getElementById("ai-search").addEventListener("input", renderAiChoices);
document.getElementById("ai-save").addEventListener("click", () => {
  const roles = Object.fromEntries(["a", "b", "arbiter"].map((role) => [role, document.getElementById(`ai-role-${role}`).value || null]));
  saveAi({mode: document.getElementById("ai-mode").value, roles}).catch((error) => { document.getElementById("ai-status").textContent = error.message; });
});
document.getElementById("ai-use-default").addEventListener("click", () => {
  saveAi({use_default: true}).catch((error) => { document.getElementById("ai-status").textContent = error.message; });
});
window.refreshProjectAi().then(() => {
  if (new URLSearchParams(location.search).get("ai") === "1") window.openProjectAi();
}).catch(() => { document.getElementById("ai-open").textContent = "AI: unavailable"; });
