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
    agreed_verified: "Both models found the same cause and the patch makes the failing tests pass",
    verified: `A patch makes the failing tests pass (model ${result.winner})`,
    agreed_unverified: "Both models blame the same code, but no patch was proven",
    majority_unverified: "Two of three models blame the same code; no patch was proven",
    arbitrated: `The models disagreed; the arbiter chose ${result.winner}`,
    disagreed: "The models disagreed and there is no arbiter",
    unverified: "No patch could be proven",
  };
  const reproVerified = Boolean(result.repro_test) && (result.answers || []).some(
    (answer) => answer.role === result.winner && answer.verdict === "fixed_with_repro",
  );
  diagnosisStatus.textContent = result.root_cause_in_test
    ? `The model thinks the test itself is wrong (${result.root_cause_node}). SYNAPSE never changes tests — check the test.`
    : reproVerified
    ? "The reproduction fails before the patch and passes afterward"
    : (messages[result.status] || result.status);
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
  const header = document.createElement("tr");
  for (const label of ["Round", "Role", "Provider / model", "Root cause", "Confidence", "Verdict", "Applied with", "Time"]) {
    header.append(diagnosisText("th", label));
  }
  table.append(header);
  for (const answer of result.answers || []) {
    const row = document.createElement("tr");
    for (const value of [answer.round, answer.role, `${answer.provider || ""} / ${answer.model || ""}`, answer.root_cause_node, answer.confidence, answer.verdict, answer.apply_strategy, answer.duration_ms == null ? "" : `${answer.duration_ms} ms`]) {
      row.append(diagnosisText("td", String(value ?? "")));
    }
    const detail = document.createElement("tr");
    detail.hidden = true;
    const cell = document.createElement("td");
    cell.colSpan = 8;
    cell.append(diagnosisText("p", answer.explanation || answer.error || ""));
    cell.append(diagnosisText("pre", answer.test_output || answer.output || ""));
    detail.append(cell);
    row.addEventListener("click", () => { detail.hidden = !detail.hidden; });
    table.append(row, detail);
  }
  diagnosisResult.append(table);
  if (result.repro_test) {
    const repro = result.repro_test;
    diagnosisResult.append(diagnosisText("h3", `Reproduction test: ${repro.path}`));
    diagnosisResult.append(diagnosisText("pre", repro.content));
    const copyRepro = diagnosisText("button", "Copy test");
    copyRepro.className = "btn";
    copyRepro.addEventListener("click", () => navigator.clipboard.writeText(repro.content));
    diagnosisResult.append(copyRepro);
  }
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
      const agent = diagnosisText("button", "Copy for agent");
      agent.className = "btn";
      agent.addEventListener("click", () => {
        const tests = (result.failure_ids || []).join(", ");
        const repro = result.repro_test ? `\n\nAdd this test as well: ${result.repro_test.path}\n${result.repro_test.content}` : "";
        const proof = reproVerified
          ? "SYNAPSE verified in a copy that the reproduction fails before and passes after the patch. Apply the patch."
          : `SYNAPSE verified this patch in a copy: ${tests} pass. Apply it, then run ${tests}.`;
        const text = `Failing tests: ${tests || "none recorded"}\nRoot cause: ${result.root_cause_node} (${result.root_cause_location || "location unknown"})\n${result.explanation || ""}\n\n${patch}\n${proof}${repro}`;
        navigator.clipboard.writeText(text);
      });
      if ((result.answers || []).some((answer) => answer.role === result.winner && ["fixed", "fixed_with_repro"].includes(answer.verdict))) diagnosisResult.append(agent);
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
      const line = diagnosisText("p", `${role}: asking · ${provider.provider} / ${provider.model}`);
      line.dataset.role = role;
      diagnosisEvents.append(line);
    }
  } else if (diagnosisId && payload.id !== diagnosisId) {
    return;
  } else if (event.type === "diagnosis.progress" || event.type === "diagnosis.answer") {
    let line = Array.from(diagnosisEvents.children).find((item) => item.dataset.role === payload.role);
    if (!line) { line = diagnosisText("p", ""); line.dataset.role = payload.role; diagnosisEvents.append(line); }
    line.textContent = `${payload.role}: ${payload.status || payload.verdict}`;
  } else if (event.type === "diagnosis.finished") {
    fetch(`api/diagnoses/${encodeURIComponent(payload.id)}`)
      .then((response) => response.json()).then(showDiagnosis).catch(() => {});
  }
};

document.getElementById("diagnose-open").addEventListener("click", async () => {
  diagnosisDialog.showModal();
  if (window.refreshProjectAi) window.refreshProjectAi().catch(() => {});
  fetch("api/diagnoses/modes").then((response) => response.json()).then((data) => {
    const select = document.getElementById("diagnosis-mode");
    select.replaceChildren();
    for (const [name, info] of Object.entries(data.modes)) {
      const option = new Option(`${name} · up to ${info.max_calls} model calls${info.reason ? ` · ${info.reason}` : ""}`, name);
      option.disabled = !info.available;
      option.title = info.reason || "";
      select.add(option);
    }
    if (data.default) select.value = data.default;
  }).catch(() => {});
  fetch("api/diagnoses/rules").then((response) => response.json()).then((data) => {
    document.getElementById("diagnosis-rules").textContent = data.rules;
  }).catch(() => {});
  const response = await fetch("api/diagnoses");
  if (response.ok) {
    const list = await response.json();
    if (list.length) showDiagnosis(list[0]);
  }
});
document.getElementById("diagnosis-change").addEventListener("click", () => {
  diagnosisDialog.close();
  window.openProjectAi(true);
});
document.getElementById("diagnosis-close").addEventListener("click", () => diagnosisDialog.close());
document.getElementById("diagnosis-start").addEventListener("click", async () => {
  diagnosisId = null;
  diagnosisEvents.replaceChildren();
  diagnosisResult.replaceChildren();
  diagnosisStatus.textContent = "Starting diagnosis…";
  const problemId = window.selectedDiagnosisProblem;
  window.selectedDiagnosisProblem = null;
  const response = await fetch("api/diagnose", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: document.getElementById("diagnosis-mode").value, ...(problemId ? { problem_id: problemId } : {}) }),
  });
  const body = await response.json();
  if (!response.ok) {
    diagnosisStatus.textContent = body.detail || "Could not start diagnosis.";
    return;
  }
  diagnosisId = body.id;
  diagnosisStatus.textContent = "Diagnosis running…";
});
