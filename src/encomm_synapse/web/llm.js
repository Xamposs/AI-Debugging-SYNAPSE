"use strict";

const llmStatus = document.getElementById("llm-status");
const llmField = (name) => document.getElementById(`llm-${name}`);
const presets = {
  "OpenAI": ["openai", "https://api.openai.com/v1", "gpt-4o-mini"],
  "Anthropic": ["anthropic", "https://api.anthropic.com", "claude-sonnet-4-5"],
  "Google Gemini": ["openai", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"],
  "DeepSeek": ["openai", "https://api.deepseek.com/v1", "deepseek-chat"],
  "OpenRouter": ["openai", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini"],
  "Groq": ["openai", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"],
  "Mistral": ["openai", "https://api.mistral.ai/v1", "mistral-small-latest"],
  "xAI": ["openai", "https://api.x.ai/v1", "grok-3-mini"],
  "Z.AI GLM Coding Plan": ["openai", "https://api.z.ai/api/coding/paas/v4", "glm-5"],
  "ChatGPT / Codex subscription": ["cli", "", "gpt-6-astra", "codex"],
  "Claude subscription": ["cli", "", "sonnet", "claude"],
  "Gemini subscription": ["cli", "", "gemini-3.5-flash", "gemini"],
  "Qwen subscription": ["cli", "", "qwen3-coder-plus", "qwen"],
  "Local (Ollama / LM Studio)": ["openai", "http://127.0.0.1:11434/v1", ""],
};
const localName = "Local (Ollama / LM Studio)";
let llmConfig = null;
let selectedProvider = "";
let editingName = "";
let localChoices = [];
let accountPoll = null;
let accountCopy = "";

async function llmRequest(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Request failed.");
  return data;
}

function providerDraft() {
  let headers;
  try { headers = JSON.parse(llmField("headers").value || "{}"); }
  catch (error) { throw new Error("Extra headers must be a JSON object."); }
  if (!headers || Array.isArray(headers) || typeof headers !== "object") throw new Error("Extra headers must be a JSON object.");
  return {
    kind: llmField("kind").value, base_url: llmField("url").value,
    cli: llmField("kind").value === "cli" ? presets[selectedProvider][3] : null,
    model: llmField("model").value.trim() || "discovery",
    api_key: llmField("key").value || null, api_key_env: llmField("key-env").value || null,
    headers, max_tokens: llmField("max-tokens").value ? Number(llmField("max-tokens").value) : null,
  };
}

function draftBody() { return JSON.stringify({saved_name: editingName || null, provider: providerDraft()}); }
const postJson = (body) => ({method: "POST", headers: {"Content-Type": "application/json"}, body});

function setChoices(models, preferred) {
  const select = llmField("model-select");
  select.replaceChildren();
  for (const model of models) select.add(new Option(model, model));
  select.add(new Option("Add custom model…", "__custom_model__"));
  if (preferred && models.includes(preferred)) select.value = preferred;
  else if (models.length) select.selectedIndex = 0;
  else select.value = "__custom_model__";
  llmField("model").value = select.value === "__custom_model__" ? "" : select.value;
}
llmField("model-select").addEventListener("change", () => {
  if (llmField("model-select").value === "__custom_model__") {
    llmField("model").value = "";
    llmField("model").focus();
    return;
  }
  llmField("model").value = llmField("model-select").value;
  const choice = localChoices.find((item) => item.model === llmField("model-select").value);
  if (choice) llmField("url").value = choice.url;
});

async function chooseProvider(name, savedName = "") {
  selectedProvider = name;
  editingName = savedName;
  localChoices = [];
  const preset = presets[name] || presets.OpenAI;
  const saved = savedName ? llmConfig.providers[savedName] : null;
  if (accountPoll) clearTimeout(accountPoll);
  accountPoll = null;
  llmField("editor").hidden = false;
  llmField("provider-title").textContent = savedName ? `Edit ${savedName}` : name;
  llmField("key-label").hidden = name === localName || preset[0] === "cli";
  llmField("account").hidden = preset[0] !== "cli";
  llmField("account-status").textContent = "";
  llmField("account-open").hidden = true;
  llmField("account-copy").hidden = true;
  llmField("models-load").textContent = name === localName ? "Find local models" : "List models";
  llmField("kind").value = saved?.kind || preset[0];
  llmField("url").value = saved?.base_url || preset[1];
  llmField("key").value = saved?.api_key || "";
  llmField("key-env").value = saved?.api_key_env || "";
  llmField("headers").value = JSON.stringify(saved?.headers || {}, null, 2);
  llmField("max-tokens").value = saved?.max_tokens || "";
  llmField("model").value = saved?.model || preset[2];
  setChoices(llmField("model").value ? [llmField("model").value] : [], llmField("model").value);
  llmStatus.textContent = "";
  if (preset[0] === "cli") setChoices([preset[2]], preset[2]);
  // The Local card itself explicitly says Find local models; opening this page does not probe.
  if (name === localName && !savedName) await findModels();
}

async function accountStatus() {
  const preset = presets[selectedProvider]?.[3];
  if (!preset) return null;
  const result = await llmRequest(`api/llm/cli/${preset}`);
  llmField("account-status").textContent = !result.installed ? `Install ${preset}: ${result.install}` : result.connected === true ? (result.identity ? `Connected as ${result.identity}` : "Connected") : result.connected === false ? "Not signed in" : result.message;
  if (result.connected === true && llmConfig) {
    llmConfig = await llmRequest("api/llm");
    llmRender();
  }
  accountCopy = result.code || (!result.installed ? result.install : "");
  llmField("account-copy").hidden = !accountCopy;
  if (result.code) llmField("account-status").textContent += ` · Code: ${result.code}`;
  const open = llmField("account-open"); open.hidden = !result.url;
  if (result.url) open.href = result.url;
  return result;
}
llmField("account-copy").addEventListener("click", () => navigator.clipboard.writeText(accountCopy));
llmField("connect").addEventListener("click", async () => {
  try {
    let current = await accountStatus();
    if (!current || !current.installed) return;
    const preset = presets[selectedProvider][3];
    current = await llmRequest(`api/llm/cli/${preset}/login`, {method: "POST"});
    if (!current.started) { llmField("account-status").textContent = current.message; return; }
    const until = Date.now() + 600000;
    if (accountPoll) clearTimeout(accountPoll);
    const poll = async () => {
      try {
        if (presets[selectedProvider]?.[3] !== preset) return;
        const latest = await accountStatus();
        if (!latest || latest.connected || !latest.running || Date.now() >= until) { accountPoll = null; return; }
        accountPoll = setTimeout(poll, 3000);
      } catch (error) { accountPoll = null; llmField("account-status").textContent = error.message; }
    };
    accountPoll = setTimeout(poll, 3000);
    await accountStatus();
  } catch (error) { llmField("account-status").textContent = error.message; }
});

async function findModels() {
  llmStatus.textContent = selectedProvider === localName ? "Finding local models…" : "Listing models…";
  try {
    if (selectedProvider === localName) {
      const servers = await llmRequest("api/llm/local");
      localChoices = servers.flatMap((server) => server.models.map((model) => ({model, url: server.base_url})));
      setChoices(localChoices.map((item) => item.model), llmField("model").value);
      if (localChoices.length) llmField("url").value = localChoices[0].url;
      llmStatus.textContent = localChoices.length ? "Local models found." : "No local models found; enter a model name.";
    } else {
      const preset = presets[selectedProvider];
      const result = preset[0] === "cli"
        ? await llmRequest(`api/llm/cli/${preset[3]}/models`)
        : await llmRequest("api/llm/models", postJson(draftBody()));
      setChoices(result.models, llmField("model").value);
      llmStatus.textContent = result.models.length ? "Choose a model or enter a name." : "No models returned; enter a model name.";
    }
  } catch (error) { llmStatus.textContent = `${error.message} Enter a model name.`; }
}
llmField("models-load").addEventListener("click", findModels);
llmField("test").addEventListener("click", async () => {
  try {
    llmStatus.textContent = "Testing…";
    const result = await llmRequest("api/llm/test", postJson(draftBody()));
    llmStatus.textContent = result.ok ? `Connected in ${result.latency_ms} ms.` : result.error;
  } catch (error) { llmStatus.textContent = error.message; }
});

function assignRoles() {
  const names = Object.keys(llmConfig.providers);
  const roles = llmConfig.roles;
  if (!roles.a && names.length) roles.a = names[0];
  if (!roles.b && names.length > 1) roles.b = names.find((name) => name !== roles.a && llmConfig.providers[name].base_url !== llmConfig.providers[roles.a].base_url) || names.find((name) => name !== roles.a);
  if (!roles.arbiter && names.length > 2) roles.arbiter = names.find((name) => name !== roles.a && name !== roles.b);
}

async function llmSave() {
  llmConfig = await llmRequest("api/llm", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(llmConfig)});
  llmRender();
  llmStatus.textContent = "Settings saved.";
}

const modeText = {
  single: "One model investigates the failure.",
  pair: "Two models check each other.",
  pair_arbiter: "Two models check each other; a third decides if they disagree.",
  panel: "Three models investigate and review the failure.",
};
function explainMode() { llmField("mode-explanation").textContent = modeText[llmField("mode").value]; }
llmField("mode").addEventListener("change", explainMode);

function providerGroup(provider) {
  if (provider.cli) return {
    codex: "ChatGPT / Codex subscription",
    claude: "Claude subscription",
    gemini: "Gemini subscription",
    qwen: "Qwen subscription",
  }[provider.cli] || provider.cli;
  const preset = Object.keys(presets).find((key) => presets[key][1] && presets[key][1] === provider.base_url);
  if (preset) return preset;
  try { return new URL(provider.base_url).host || provider.kind; } catch (error) { return provider.kind; }
}

function llmRender() {
  const list = llmField("providers");
  list.replaceChildren();
  const query = llmField("search").value.trim().toLowerCase();
  const grouped = new Map();
  for (const [name, provider] of Object.entries(llmConfig.providers)) {
    if (query && !`${name} ${provider.model}`.toLowerCase().includes(query)) continue;
    const group = providerGroup(provider);
    if (!grouped.has(group)) grouped.set(group, []);
    grouped.get(group).push([name, provider]);
  }
  for (const [group, providers] of grouped) {
    const heading = document.createElement("h4"); heading.textContent = group; list.append(heading);
    for (const [name, provider] of providers) {
    const row = document.createElement("p");
    row.append(document.createTextNode(`${name} `));
    for (const [label, action] of [
      [llmConfig.favorites.includes(name) ? "★" : "☆", async () => {
        llmConfig.favorites = llmConfig.favorites.includes(name) ? llmConfig.favorites.filter((item) => item !== name) : [...llmConfig.favorites, name];
        await llmSave();
      }],
      ["Test", async () => {
        llmStatus.textContent = `Testing ${name}…`;
        const result = await llmRequest(`api/llm/test/${encodeURIComponent(name)}`, {method: "POST"});
        llmStatus.textContent = result.ok ? `Connected in ${result.latency_ms} ms.` : result.error;
      }],
      ["Edit", () => chooseProvider(Object.keys(presets).find((key) => provider.kind === "cli" ? presets[key][3] === provider.cli : presets[key][1] === provider.base_url) || (provider.base_url.startsWith("http://127.0.0.1:") ? localName : "OpenAI"), name)],
      ["Remove", async () => {
        delete llmConfig.providers[name];
        llmConfig.favorites = llmConfig.favorites.filter((item) => item !== name);
        for (const role of ["a", "b", "arbiter"]) if (llmConfig.roles[role] === name) llmConfig.roles[role] = null;
        if (!llmConfig.roles.a) { llmConfig.roles.b = null; llmConfig.roles.arbiter = null; }
        if (!llmConfig.roles.b) llmConfig.roles.arbiter = null;
        assignRoles(); await llmSave();
      }],
    ]) {
      const button = document.createElement("button"); button.type = "button"; button.className = "btn"; button.textContent = label;
      button.addEventListener("click", () => Promise.resolve(action()).catch((error) => { llmStatus.textContent = error.message; }));
      row.append(button);
    }
    list.append(row);
    }
  }
  for (const role of ["a", "b", "arbiter"]) {
    const select = llmField(`role-${role}`); select.replaceChildren(new Option("None", ""));
    const groups = new Map();
    for (const [name, provider] of Object.entries(llmConfig.providers)) {
      const group = providerGroup(provider);
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(name);
    }
    for (const [label, names] of groups) {
      const group = document.createElement("optgroup"); group.label = label;
      for (const name of names) {
        const model = llmConfig.providers[name] && llmConfig.providers[name].model;
        group.append(new Option(model && name.endsWith(` · ${model}`) ? model : name, name));
      }
      select.append(group);
    }
    select.value = llmConfig.roles[role] || "";
  }
  llmField("mode").value = llmConfig.default_mode || (llmConfig.roles.arbiter ? "pair_arbiter" : llmConfig.roles.b ? "pair" : "single");
  explainMode();
  llmField("rules").value = llmConfig.rules;
  llmField("rounds").value = llmConfig.max_rounds;
  llmField("auto").checked = llmConfig.auto_diagnose;
}
llmField("search").addEventListener("input", () => { if (llmConfig) llmRender(); });

const subscriptionNames = Object.keys(presets).filter((name) => presets[name][0] === "cli");
const accountRows = new Map();
for (const name of subscriptionNames) {
  const preset = presets[name][3];
  const row = document.createElement("div"); row.className = "account-row";
  const title = document.createElement("strong"); title.textContent = name;
  if (preset === "gemini") {
    title.title = "Restricted: partial. Gemini runs in an empty directory with an answer-only instruction; its headless mode cannot guarantee tools are disabled.";
    title.textContent += " · restricted: partial";
  }
  const status = document.createElement("span"); status.className = "account-state"; status.textContent = "Checking…"; status.setAttribute("aria-live", "polite");
  const connect = document.createElement("button"); connect.type = "button"; connect.className = "btn primary"; connect.textContent = "Connect"; connect.disabled = true;
  connect.addEventListener("click", async () => {
    try {
      const current = await llmRequest(`api/llm/cli/${preset}`);
      if (!current.installed) { await installAccount(preset); return; }
      await chooseProvider(name); llmField("connect").click();
    } catch (error) { status.textContent = error.message; }
  });
  const cancel = document.createElement("button"); cancel.type = "button"; cancel.className = "btn"; cancel.textContent = "Cancel"; cancel.hidden = true;
  cancel.addEventListener("click", () => llmRequest(`api/llm/cli/${preset}/install/cancel`, {method: "POST"}));
  const nodeLink = document.createElement("a"); nodeLink.href = "https://nodejs.org/"; nodeLink.target = "_blank"; nodeLink.rel = "noopener noreferrer"; nodeLink.textContent = "Open"; nodeLink.hidden = true;
  const remove = document.createElement("button"); remove.type = "button"; remove.className = "btn"; remove.textContent = "Remove";
  const instructions = document.createElement("span"); instructions.hidden = true;
  const copy = document.createElement("button"); copy.type = "button"; copy.className = "btn"; copy.textContent = "Copy"; copy.hidden = true;
  const commands = {codex: "codex logout", claude: "claude auth logout", qwen: "/logout"};
  remove.addEventListener("click", () => {
    const command = commands[preset];
    instructions.textContent = command ? (preset === "qwen" ? `In Qwen Code: ${command}` : command) : "Use the Gemini CLI's sign-out command; see its help.";
    instructions.hidden = false; copy.hidden = !command;
  });
  copy.addEventListener("click", () => navigator.clipboard.writeText(commands[preset]));
  const refresh = document.createElement("button"); refresh.type = "button"; refresh.className = "btn"; refresh.textContent = "Refresh models"; refresh.hidden = true;
  const updates = document.createElement("button"); updates.type = "button"; updates.className = "btn"; updates.textContent = "Check for updates"; updates.hidden = true;
  const updateNote = document.createElement("span"); updateNote.className = "account-update"; updateNote.hidden = true;
  const updateNow = document.createElement("button"); updateNow.type = "button"; updateNow.className = "btn primary"; updateNow.hidden = true;
  let pendingUpdate = null;
  const showVersion = (info) => {
    pendingUpdate = null; updateNow.hidden = true; updateNote.hidden = false;
    if (!info) { updateNote.textContent = "Version unknown"; return; }
    if (!info.update_available) { updateNote.textContent = info.installed ? `CLI ${info.installed} · up to date` : "Version unknown"; return; }
    const tool = {codex: "Codex CLI", claude: "Claude Code", gemini: "Gemini CLI", qwen: "Qwen Code"}[preset] || preset;
    updateNote.textContent = info.managed
      ? `Update available (${info.installed} → ${info.latest}). Newer models need the newer version.`
      : `Update available (${info.installed} → ${info.latest}). Newer models need the newer version. ${info.hint}`;
    if (info.command) { pendingUpdate = info; updateNow.textContent = `Install ${tool} ${info.latest}`; updateNow.hidden = false; }
  };
  refresh.addEventListener("click", async () => {
    refresh.disabled = true; status.textContent = "Loading models…";
    try {
      const result = await llmRequest(`api/llm/cli/${preset}/refresh`, {method: "POST"});
      status.textContent = `Connected ✓ · ${result.models.length} models`;
      showVersion(result.version);
      llmConfig = await llmRequest("api/llm"); llmRender();
    } catch (error) { status.textContent = error.message; }
    refresh.disabled = false;
  });
  updates.addEventListener("click", async () => {
    updates.disabled = true; updateNote.hidden = false; updateNote.textContent = "Checking…";
    try { showVersion(await llmRequest(`api/llm/cli/${preset}/version`, {method: "POST"})); }
    catch (error) { updateNote.textContent = error.message; }
    updates.disabled = false;
  });
  updateNow.addEventListener("click", async () => {
    const info = pendingUpdate; if (!info) return;
    if (!window.confirm(`SYNAPSE will run: ${info.command} — Continue?`)) return;
    updateNow.disabled = true;
    try {
      let progress = await llmRequest(`api/llm/cli/${preset}/install`, postJson(JSON.stringify({confirmed_command: info.command, user_prefix: true})));
      if (!progress.started) { updateNote.textContent = progress.message || "Could not start the update"; return; }
      while (progress.running) {
        updateNote.textContent = `Installing ${info.latest}… ${progress.output_lines || 0} progress lines`;
        await new Promise((resolve) => setTimeout(resolve, 1000));
        progress = await llmRequest(`api/llm/cli/${preset}/install`);
      }
      if (progress.phase !== "installed") { updateNote.textContent = `Update ${progress.phase || "failed"}`; return; }
      updateNow.hidden = true; updateNote.textContent = "Installed. Loading the new models…";
      await refreshAccounts();
      if (!refresh.hidden) refresh.click();
    } catch (error) { updateNote.textContent = error.message; }
    finally { updateNow.disabled = false; }
  });
  row.append(title, status, connect, refresh, updates, cancel, nodeLink, remove, instructions, copy, updateNote, updateNow); llmField("accounts").append(row);
  accountRows.set(preset, {status, connect, cancel, nodeLink, refresh, updates});
}
async function installAccount(preset) {
  const row = accountRows.get(preset);
  let info = await llmRequest(`api/llm/cli/${preset}/install`);
  if (!info.npm_available) { row.status.textContent = "Install Node.js LTS from nodejs.org"; row.nodeLink.hidden = false; return; }
  let command = info.command; let userPrefix = Boolean(info.user_prefix);
  while (true) {
    if (!window.confirm(`SYNAPSE will run: ${command} — Continue?`)) return;
    info = await llmRequest(`api/llm/cli/${preset}/install`, postJson(JSON.stringify({confirmed_command: command, user_prefix: userPrefix})));
    if (!info.started) { row.status.textContent = info.message || "Could not start installation"; return; }
    row.connect.disabled = true; row.cancel.hidden = false;
    do {
      row.status.textContent = `Installing… ${info.output_lines || 0} progress lines`;
      await new Promise((resolve) => setTimeout(resolve, 1000));
      info = await llmRequest(`api/llm/cli/${preset}/install`);
    } while (info.running);
    row.connect.disabled = false; row.cancel.hidden = true;
    if (info.phase === "permission" && info.retry_command) { command = info.retry_command; userPrefix = true; continue; }
    if (info.phase !== "installed") { row.status.textContent = `Installation ${info.phase || "failed"}`; return; }
    await refreshAccounts();
    const name = subscriptionNames.find((item) => presets[item][3] === preset);
    if (name) { await chooseProvider(name); llmField("connect").click(); }
    return;
  }
}
async function refreshAccounts() {
  await Promise.all(subscriptionNames.map(async (name) => {
    const preset = presets[name][3]; const row = accountRows.get(preset);
    row.status.textContent = "Checking…"; row.connect.disabled = true;
    try {
      const result = await llmRequest(`api/llm/cli/${preset}`);
      row.status.textContent = !result.installed ? "Not installed" : result.connected === true ? `Connected ✓${result.identity ? ` ${result.identity}` : ""}` : result.connected === false ? "Not signed in" : "Sign-in status unavailable";
      row.connect.textContent = !result.installed ? "Install and connect" : result.connected === true ? "Reconnect" : "Connect";
      row.connect.disabled = false;
      row.refresh.hidden = result.connected !== true;
      row.updates.hidden = !result.installed;
      if (preset === "gemini" && result.unsupported) {
        row.status.textContent = "Google no longer allows this CLI for personal Google accounts.";
        if (!row.apiKey) {
          row.apiKey = document.createElement("button"); row.apiKey.type = "button"; row.apiKey.className = "btn"; row.apiKey.textContent = "Use a Gemini API key";
          row.apiKey.addEventListener("click", () => { document.getElementById("llm-api-options").open = true; chooseProvider("Google Gemini"); });
          row.status.after(row.apiKey);
        }
      }
    } catch (error) { row.status.textContent = "Could not check account"; }
  }));
  if (llmConfig) {
    try { llmConfig = await llmRequest("api/llm"); llmRender(); }
    catch (error) { llmStatus.textContent = error.message; }
  }
}
llmField("zai").addEventListener("click", () => chooseProvider("Z.AI GLM Coding Plan"));
for (const name of Object.keys(presets).filter((item) => presets[item][0] !== "cli" && item !== "Z.AI GLM Coding Plan")) {
  const button = document.createElement("button"); button.type = "button"; button.className = "model-card";
  button.textContent = name === localName ? `${name} · Find local models` : name;
  button.addEventListener("click", () => chooseProvider(name));
  llmField("cards").append(button);
}
window.openModels = async () => {
  try { llmConfig = await llmRequest("api/llm"); llmRender(); await refreshAccounts(); }
  catch (error) { llmStatus.textContent = "Could not load settings."; }
};
llmField("close").addEventListener("click", () => { location.hash = "#/"; });
llmField("provider-save").addEventListener("click", async () => {
  try {
    const provider = providerDraft();
    if (provider.model === "discovery") throw new Error("Enter a model name.");
    const name = editingName || `${selectedProvider} · ${provider.model}`;
    llmConfig.providers[name] = provider; assignRoles(); await llmSave();
  } catch (error) { llmStatus.textContent = error.message; }
});
llmField("options-save").addEventListener("click", async () => {
  for (const role of ["a", "b", "arbiter"]) llmConfig.roles[role] = llmField(`role-${role}`).value || null;
  llmConfig.default_mode = llmField("mode").value;
  llmConfig.rules = llmField("rules").value;
  llmConfig.max_rounds = Number(llmField("rounds").value);
  llmConfig.auto_diagnose = llmField("auto").checked;
  try { await llmSave(); } catch (error) { llmStatus.textContent = error.message; }
});
