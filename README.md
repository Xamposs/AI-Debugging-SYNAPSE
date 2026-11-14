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

See `docs/decisions/ADR-001-synapse-architecture.md` for the architecture.
