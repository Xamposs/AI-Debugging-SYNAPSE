"use strict";

const diagnosisDialog = document.getElementById("diagnosis-dialog");
const diagnosisStatus = document.getElementById("diagnosis-status");
const diagnosisEvents = document.getElementById("diagnosis-events");
const diagnosisResult = document.getElementById("diagnosis-result");
let diagnosisId = null;

function diagnosisText(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

async function showDiagnosis(result) {
  diagnosisResult.replaceChildren();
  const messages = {
    agreed_verified: "Both models agree and the patch makes the failing tests pass.",
    verified: "A patch makes the failing tests pass.",
    agreed_unverified: "Both models agree; no patch was verified.",
    arbitrated: `Models disagreed; the arbiter chose ${result.winner}.`,
    disagreed: "The models disagreed and no patch was verified.",
    unverified: "The diagnosis was not verified by tests.",
  };
  diagnosisStatus.textContent = messages[result.status] || result.status;
  if (result.root_cause_node) {
    const focus = diagnosisText("button", result.root_cause_node);
    focus.className = "btn";
    focus.addEventListener("click", () => {
      state.diagnosisNode = result.root_cause_node;
      state.dirty = true;
      diagnosisDialog.close();
      openSuspect(result.root_cause_node);
    });
    diagnosisResult.append(focus);
  }
  const table = document.createElement("table");
  for (const answer of result.answers || []) {
    const row = document.createElement("tr");
    for (const value of [answer.round, answer.role, answer.provider, answer.model, answer.verdict]) {
      row.append(diagnosisText("td", String(value ?? "")));
    }
    table.append(row);
    diagnosisResult.append(diagnosisText("p", `${answer.role}: ${answer.explanation || answer.error || ""}`));
  }
  diagnosisResult.append(table);
  if (result.patch_path) {
    const response = await fetch(`api/diagnoses/${encodeURIComponent(result.id)}/patch`);
    if (response.ok) {
      const patch = await response.text();
      const pre = diagnosisText("pre", patch);
      const copy = diagnosisText("button", "Copy patch");
      copy.className = "btn";
      copy.addEventListener("click", () => navigator.clipboard.writeText(patch));
      const download = diagnosisText("a", "Download .patch");
      download.className = "btn";
      download.href = `api/diagnoses/${encodeURIComponent(result.id)}/patch`;
      download.download = "synapse.patch";
      diagnosisResult.append(pre, copy, download);
    }
  }
}

window.onDiagnosisEvent = (event) => {
  const payload = event.payload || {};
  if (event.type === "diagnosis.started") {
    diagnosisId = payload.id;
    diagnosisEvents.replaceChildren();
    for (const [role, provider] of Object.entries(payload.roles || {})) {
      diagnosisEvents.append(diagnosisText("p", `${role}: ${provider.provider} · ${provider.model}`));
    }
  } else if (diagnosisId && payload.id !== diagnosisId) {
    return;
  } else if (event.type === "diagnosis.answer") {
    diagnosisEvents.append(diagnosisText("p", `Round ${payload.round} · ${payload.role}: ${payload.verdict}`));
  } else if (event.type === "diagnosis.finished") {
    fetch(`api/diagnoses/${encodeURIComponent(payload.id)}`)
      .then((response) => response.json()).then(showDiagnosis).catch(() => {});
  }
};

document.getElementById("diagnose-open").addEventListener("click", async () => {
  diagnosisDialog.showModal();
  fetch("api/diagnoses/rules").then((response) => response.json()).then((data) => {
    document.getElementById("diagnosis-rules").textContent = data.rules;
  }).catch(() => {});
  const response = await fetch("api/diagnoses");
  if (response.ok) {
    const list = await response.json();
    if (list.length) showDiagnosis(list[0]);
  }
});
document.getElementById("diagnosis-close").addEventListener("click", () => diagnosisDialog.close());
document.getElementById("diagnosis-start").addEventListener("click", async () => {
  diagnosisId = null;
  diagnosisEvents.replaceChildren();
  diagnosisResult.replaceChildren();
  diagnosisStatus.textContent = "Starting diagnosis…";
  const response = await fetch("api/diagnose", { method: "POST" });
  const body = await response.json();
  if (!response.ok) {
    diagnosisStatus.textContent = body.detail || "Could not start diagnosis.";
    return;
  }
  diagnosisId = body.id;
  diagnosisStatus.textContent = "Diagnosis running…";
});
