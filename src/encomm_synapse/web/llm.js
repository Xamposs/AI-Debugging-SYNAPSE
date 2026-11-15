"use strict";

const llmDialog = document.getElementById("llm-dialog");
const llmStatus = document.getElementById("llm-status");
let llmConfig = null;
const llmField = (name) => document.getElementById(`llm-${name}`);

const presets = {
  "OpenAI": ["openai", "https://api.openai.com/v1"],
  "Anthropic": ["anthropic", "https://api.anthropic.com"],
  "Google Gemini": ["openai", "https://generativelanguage.googleapis.com/v1beta/openai"],
  "DeepSeek": ["openai", "https://api.deepseek.com/v1"],
  "OpenRouter": ["openai", "https://openrouter.ai/api/v1"],
  "Groq": ["openai", "https://api.groq.com/openai/v1"],
  "Mistral": ["openai", "https://api.mistral.ai/v1"],
  "xAI": ["openai", "https://api.x.ai/v1"],
  "Ollama": ["openai", "http://127.0.0.1:11434/v1"],
  "LM Studio": ["openai", "http://127.0.0.1:1234/v1"],
  "llama.cpp": ["openai", "http://127.0.0.1:8080/v1"],
  "vLLM": ["openai", "http://127.0.0.1:8000/v1"],
};
llmField("preset").add(new Option("Custom", ""));
for (const name of Object.keys(presets)) llmField("preset").add(new Option(name, name));
llmField("preset").addEventListener("change", () => {
  const preset = presets[llmField("preset").value];
  if (preset) [llmField("kind").value, llmField("url").value] = preset;
});
llmField("local").addEventListener("click", async () => {
  llmStatus.textContent = "Finding local models…";
  try {
    const response = await fetch("api/llm/local");
    if (!response.ok) throw new Error("Local discovery failed");
    const servers = await response.json();
    const list = llmField("local-results"); list.replaceChildren();
    for (const server of servers) for (const model of server.models) {
      const button = document.createElement("button"); button.type = "button"; button.className = "btn";
      button.textContent = `Add ${model} (${server.base_url})`;
      button.addEventListener("click", async () => {
        const name = `${model} @ ${server.base_url}`;
        llmConfig.providers[name] = {kind: "openai", base_url: server.base_url, model};
        try { await llmSave(); } catch (error) { llmStatus.textContent = error.message; }
      });
      list.append(button);
    }
    llmStatus.textContent = servers.length ? "Local servers found." : "No local servers found.";
  } catch (error) { llmStatus.textContent = error.message; }
});
llmField("models-load").addEventListener("click", async () => {
  try {
    const name = llmField("name").value;
    const response = await fetch(`api/llm/models/${encodeURIComponent(name)}`);
    if (!response.ok) throw new Error("Could not list models; enter a model name.");
    const body = await response.json();
    llmField("models").replaceChildren(...body.models.map((model) => new Option(model, model)));
    llmStatus.textContent = "Choose a model or enter one.";
  } catch (error) { llmStatus.textContent = error.message; }
});
function llmWarnSame() {
  const a = llmConfig.providers[llmField("role-a").value];
  const b = llmConfig.providers[llmField("role-b").value];
  llmField("same-warning").hidden = !(a && b && a.base_url === b.base_url && a.model === b.model);
}
for (const role of ["a", "b"]) llmField(`role-${role}`).addEventListener("change", llmWarnSame);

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
  llmWarnSame();
  llmField("rules").value = llmConfig.rules;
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
  llmConfig.rules = llmField("rules").value;
  llmConfig.max_rounds = Number(llmField("rounds").value);
  llmConfig.auto_diagnose = llmField("auto").checked;
  try { await llmSave(); } catch (error) { llmStatus.textContent = error.message; }
});
