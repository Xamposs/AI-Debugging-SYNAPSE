# SYNAPSE

Live code graph with test, failure and suspiciousness signals for any repository.

## Install and start

Install once from a terminal on the owner's Windows machine:

```powershell
uv tool install --editable "C:\Users\xampos\Desktop\AI Debugging tool\Encomm-Synapse"
synapse grammars fetch
synapse shortcut install --autostart
```

Then double-click **SYNAPSE** on the Desktop. The hub opens in an app window;
choose a project folder to index. Autostart starts the hub in the background at
logon. The Desktop icon opens its window. `synapse app` does the same from a
terminal; `synapse app --no-window` starts only the background hub. Use
`synapse status` to see its address and `synapse stop` to stop it.

To update, run `git pull` in this checkout. The editable installation picks up
the changes; restart the hub with `synapse stop`, then double-click the icon.
To uninstall:

```powershell
synapse shortcut remove
uv tool uninstall encomm-synapse
```

Plain `synapse` still opens the existing projects hub in a browser. Other commands
include `synapse hub --no-browser`, `synapse add PATH`, and
`synapse grammars fetch`.

The observed repository is read-only: SYNAPSE writes only to its own state directory
under `%LOCALAPPDATA%\synapse` (or `$XDG_STATE_HOME/synapse` on other platforms).

## Use with coding agents

SYNAPSE provides a local MCP server. Give it a project path, or use `synapse mcp
--project <id>` for a project registered in the hub. It indexes before starting the
stdio server.

OpenCode (`opencode.json`):

```json
{ "mcp": { "servers": { "synapse": {
    "type": "local",
    "command": ["synapse", "mcp", "C:\\path\\to\\project"] } } } }
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.synapse]
command = "synapse"
args = ["mcp", "C:\\path\\to\\project"]
```

Claude Code:

```text
claude mcp add synapse -- synapse mcp C:\path\to\project
```

Add this workflow to a project's `AGENTS.md` if useful:

```markdown
Before editing a failing area, check `synapse_failures` and `synapse_suspects`,
then read relevant code with `synapse_node`. After editing, call
`synapse_affected_tests` for the changed node IDs and pass the resulting test IDs
to `synapse_run_tests`. Check `synapse_failures` again.
```

## Make your agent check its own work

Add this paragraph to a project's `AGENTS.md` or `CLAUDE.md`:

> Before you finish a task, call `synapse_check`. If it reports `broken`, fix the regressions it lists (or explain why the test is wrong) and call it again.

The equivalent command is `synapse check PATH --json`. It returns exit code 0 for clean,
1 for broken, and 2 when the result is unknown.

## Benchmark

`synapse bench PATH` seeds small Python mutations in a temporary copy and measures whether
covering tests detect them and where SYNAPSE ranks the changed function. Top-1 and top-5
are the proportions of detected mutants whose function ranks within the first one or five
positions, using pessimistic ranks for ties. By default, only sites covered by baseline-passing
tests are sampled; use `--include-uncovered` to include all sites. The report also shows survivors, uncovered
mutants, errors, failure-path hits and a combined score-and-proximity ranking. JSON and
Markdown reports are kept in the state directory; the temporary copy is removed.

For a large project, limit both the mutated area and baseline test run:

```powershell
synapse bench C:\path\to\project --scope kalhas/domain_packs/conformance_stockflow --tests tests/test_conformance_stockflow_domain_pack.py --max-mutants 30 --seed 1
```

See `docs/decisions/ADR-001-synapse-architecture.md` for the architecture.

## LLM diagnosis

Configure providers in the hub's **LLM settings**, or in the user-level `llm.json`
under `%LOCALAPPDATA%/synapse` on Windows or `$XDG_STATE_HOME/synapse` elsewhere.
Keep API keys in environment variables; the settings file stores their variable names.
Diagnosis sends source and failure context to the endpoints you configure, so choose
providers appropriate for that source. It runs two models independently, checks proposed
patches in project copies, asks for reviews if needed, and can consult an arbiter.
Tests are the evidence for a verified fix. SYNAPSE shows and saves patches; it never
applies them to the observed repository.

```json
{
  "providers": {
    "openai": {"kind": "openai", "base_url": "https://api.openai.com/v1", "model": "YOUR_MODEL", "api_key_env": "OPENAI_API_KEY"},
    "anthropic": {"kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "YOUR_MODEL", "api_key_env": "ANTHROPIC_API_KEY"},
    "gemini": {"kind": "openai", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "YOUR_MODEL", "api_key_env": "GEMINI_API_KEY"},
    "deepseek": {"kind": "openai", "base_url": "https://api.deepseek.com/v1", "model": "YOUR_MODEL", "api_key_env": "DEEPSEEK_API_KEY"},
    "openrouter": {"kind": "openai", "base_url": "https://openrouter.ai/api/v1", "model": "YOUR_MODEL", "api_key_env": "OPENROUTER_API_KEY"},
    "ollama": {"kind": "openai", "base_url": "http://127.0.0.1:11434/v1", "model": "YOUR_MODEL"},
    "lmstudio": {"kind": "openai", "base_url": "http://127.0.0.1:1234/v1", "model": "YOUR_MODEL"}
  },
  "roles": {"a": "openai", "b": "anthropic", "arbiter": "ollama"},
  "max_rounds": 2,
  "timeout_s": 180,
  "max_context_chars": 60000,
  "auto_diagnose": false
}
```

Choose installed or accessible model names and configure only the providers you intend
to use. Run `synapse llm list`, `synapse llm test openai`, and
`synapse diagnose PATH` (add `--json` or `--keep-work` as needed). Diagnosis artifacts,
including the context actually sent, are stored outside the target in its state directory.
