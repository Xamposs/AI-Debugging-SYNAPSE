# SYNAPSE

Live code graph with test, failure and suspiciousness signals for any repository.

## Quick start

Install once from any terminal:

```powershell
uv tool install --editable "C:\Users\xampos\Desktop\AI Debugging tool\Encomm-Synapse"
```

Then run:

```powershell
synapse
```

A browser opens on the **Projects** page. Pick any folder on the computer (browse or
paste a path); SYNAPSE indexes it in the background and opens its live map at
`/p/<id>/`. Several projects can stay registered and watched at the same time.

```powershell
synapse hub --no-browser   # serve the projects page without opening a browser
synapse add PATH           # register a folder without starting a server
synapse grammars fetch     # download grammars for new languages
```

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
