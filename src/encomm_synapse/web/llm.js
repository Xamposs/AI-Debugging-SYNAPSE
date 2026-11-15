"use strict";

const llmDialog = document.getElementById("llm-dialog");
const llmStatus = document.getElementById("llm-status");
let llmConfig = null;
const llmField = (name) => document.getElementById(`llm-${name}`);

async function llmSave() {
  const response = await fetch("api/llm", {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(llmConfig),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Could not save settings");
  llmConfig = data;
  llmRender();
  llmStatus.textContent = "Settings saved.";
}

function llmRender() {
  const list = llmField("providers");
  list.replaceChildren();
  for (const [name, provider] of Object.entries(llmConfig.providers)) {
    const row = document.createElement("p");
    row.append(document.createTextNode(`${name}: ${provider.kind} · ${provider.model} `));
    for (const [label, action] of [
      ["Edit", () => {
        llmField("name").value = name;
        llmField("kind").value = provider.kind;
        llmField("url").value = provider.base_url;
        llmField("model").value = provider.model;
        llmField("key").value = provider.api_key || "";
        llmField("key-env").value = provider.api_key_env || "";
      }],
      ["Delete", async () => {
        delete llmConfig.providers[name];
        for (const role of ["a", "b", "arbiter"]) if (llmConfig.roles[role] === name) llmConfig.roles[role] = null;
        if (!llmConfig.roles.a) llmConfig.roles.b = null;
        if (!llmConfig.roles.b) llmConfig.roles.arbiter = null;
        await llmSave();
      }],
      ["Test", async () => {
        llmStatus.textContent = `Testing ${name}…`;
        const response = await fetch(`api/llm/test/${encodeURIComponent(name)}`, { method: "POST" });
        const result = await response.json();
        llmStatus.textContent = result.ok ? `Connected in ${result.latency_ms} ms.` : (result.error || result.detail);
      }],
    ]) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = label;
      button.addEventListener("click", () => Promise.resolve(action()).catch((error) => { llmStatus.textContent = error.message; }));
      row.append(button);
    }
    list.append(row);
  }
  for (const role of ["a", "b", "arbiter"]) {
    const select = llmField(`role-${role}`);
    select.replaceChildren(new Option("None", ""));
    for (const name of Object.keys(llmConfig.providers)) select.add(new Option(name, name));
    select.value = llmConfig.roles[role] || "";
  }
  llmField("rounds").value = llmConfig.max_rounds;
  llmField("auto").checked = llmConfig.auto_diagnose;
}

llmField("open").addEventListener("click", async () => {
  llmDialog.showModal();
  const response = await fetch("api/llm");
  if (!response.ok) { llmStatus.textContent = "Could not load settings."; return; }
  llmConfig = await response.json();
  llmRender();
});
llmField("close").addEventListener("click", () => llmDialog.close());
llmField("provider-save").addEventListener("click", async () => {
  const name = llmField("name").value.trim();
  if (!name) { llmStatus.textContent = "Enter a provider name."; return; }
  llmConfig.providers[name] = {
    ...(llmConfig.providers[name] || {}), kind: llmField("kind").value,
    base_url: llmField("url").value, model: llmField("model").value,
    api_key: llmField("key").value || null, api_key_env: llmField("key-env").value || null,
  };
  try { await llmSave(); } catch (error) { llmStatus.textContent = error.message; }
});
llmField("options-save").addEventListener("click", async () => {
  for (const role of ["a", "b", "arbiter"]) llmConfig.roles[role] = llmField(`role-${role}`).value || null;
  llmConfig.max_rounds = Number(llmField("rounds").value);
  llmConfig.auto_diagnose = llmField("auto").checked;
  try { await llmSave(); } catch (error) { llmStatus.textContent = error.message; }
});
