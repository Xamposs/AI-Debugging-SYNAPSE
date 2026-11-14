# S04 — projects hub: open any folder, many projects, one command

## STATUS: COMPLETE

## 1. Preflight

- `git log -1 --format=%s` → `S03: layered map and live canvas UI; S04 inputs`
- `git status --short` → empty working tree.
- `uv run pytest tests/test_acceptance_s04.py` before the change failed only with
  `ModuleNotFoundError: No module named 'encomm_synapse.projects'` (collection error).
- Read `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, `server/app.py`,
  `web/app.js`, `cli.py`, `live/watcher.py`, `paths.py`, the S03 mockups and the S04 prompt.

## 2. Files created or changed

Created:

- `src/encomm_synapse/projects.py` — frozen `Project` model and `ProjectRegistry`
  (`projects.json`, atomic temp-file + `os.replace` writes, insertion order, idempotent `add`,
  `remove`, `get`, `list`).
- `src/encomm_synapse/server/hub.py` — `create_hub_app`: trusted hosts, Origin guard,
  background indexing, per-project `LiveIndexer`, dynamic `/p/<id>` mounts, projects API,
  folder browser, hub page.
- `src/encomm_synapse/web/hub.html`, `web/hub.js` — projects page: cards, status pills,
  Add-project dialog with paste-path, root chips, breadcrumb, Up, directory-only browser with
  git badges, 1 s status polling and automatic map open on ready, 10 s list refresh, empty
  state.
- `tests/test_projects.py` — atomic write leaves no temp file, corrupted registry is reported,
  missing folder rejected, `default_config_dir` is the parent of `default_state_dir`.
- `tests/test_hub.py` — two projects at once with independent maps and stores, folder browser
  400 / unknown DELETE 404, hub page and assets served, watcher isolation between two projects.

Changed:

- `src/encomm_synapse/paths.py` — new `default_config_dir()`; `default_state_dir()` now uses it,
  so a hub project's `config_dir / project.id` is exactly the single-project state directory.
- `src/encomm_synapse/cli.py` — `synapse` with no subcommand and `synapse hub
  [--port] [--no-browser]`; `synapse add PATH`; browser opens unless `--no-browser`; the CLI
  always binds `127.0.0.1`; existing commands unchanged.
- `src/encomm_synapse/web/index.html`, `web/styles.css`, `web/app.js` — relative asset URLs and
  `fetch("api/...")`, path-derived WebSocket URL, `← Projects` link on `/p/` paths, legend dots,
  camera fit on load/navigation/resize, layer labels inside the node area, shorter search
  placeholder, and layer bands drawn in the same transform as the nodes so they stay aligned.
- `README.md` — Quick start with `uv tool install --editable ...`, `synapse`, `synapse hub`,
  `synapse add`, `synapse grammars fetch`.
- `tests/test_cli.py` — `add` prints the project JSON and writes the registry; missing folder
  exits 2; `hub --no-browser` builds the app, binds 127.0.0.1 and does not open a browser;
  `hub` without the flag does.
- `tests/test_server.py` — the map page now references relative `static/app.js`.

## 3. Gates (last line of each command)

```text
uv run pytest                      69 passed in 18.20s
uv run ruff check .                All checks passed!
uv run ruff format --check .       34 files already formatted
uv run mypy src tests              Success: no issues found in 31 source files
```

`node --check` passes for both `web/app.js` and `web/hub.js`.

## 4. Manual check

Started `uv run synapse hub --no-browser --port 8799` (real config dir
`%LOCALAPPDATA%\synapse`), then:

```text
POST http://127.0.0.1:8799/api/projects  {"path": "C:\\Users\\xampos\\Desktop\\Encomm-Kalhas"}
202 {"id": "718ad7ddcda619f7", "status": "indexing"}
```

Time from the POST until `GET /api/projects/718ad7ddcda619f7/status` returned `ready`:
**1.42 s**. That state directory already existed from earlier slices, so this was the
incremental re-index the hub performs on startup/registration. The resulting entry:

```json
{
  "id": "718ad7ddcda619f7",
  "name": "Encomm-Kalhas",
  "path": "C:\\Users\\xampos\\Desktop\\Encomm-Kalhas",
  "exists": true,
  "files": 475,
  "symbols": 11208,
  "status": "ready",
  "error": null,
  "indexed_at": "2026-11-14T05:32:05.481508+02:00",
  "changed_last_hour": 0,
  "watching": true
}
```

The server was stopped afterwards (`taskkill /PID <pid> /T /F`); port 8799 has no listener and
the hub log shows normal startup plus the status polls. No file inside the target repository was
created or modified.

## 5. Choices where the prompt was silent or ambiguous

- **Corrupted `projects.json`**: `ProjectRegistry.list()` raises `ValueError` naming the file and
  the JSON error. A broken registry therefore fails the hub at startup instead of silently
  resetting the list (no data loss, clear message); tested in `tests/test_projects.py`.
- **`changed_last_hour`**: distinct node ids named by `node.changed` events in the last hour,
  scanning at most the newest 5 000 events (bounded work on large logs).
- **Symbols count**: `count_nodes() - count_files()`, i.e. non-file nodes, matching the S03 view
  definition (`py_small` → 4 files, 8 symbols).
- **Project status vs. pill**: the hub stores `idle | indexing | ready | error`; the page shows
  `folder missing` when `exists` is false and `watching` when the watcher is running, otherwise
  `idle` for a ready project in a `watch=False` hub.
- **Re-adding**: `POST` of an already-registered folder while it is indexing returns 202; when
  its runtime is ready it returns 200 `{"id", "status": "ready"}` without re-indexing.
- **Removal**: only the registry entry and the watcher go away. The state directory stays, and
  the `/p/<id>` mount stays (explicitly allowed by the prompt).
- **Folder browser**: `path` is required; names starting with `.` are excluded; `parent` is
  `null` at a filesystem root; `is_git` is true when `.git` exists (file or directory, so git
  worktrees work); unreadable entries are skipped, an unreadable directory is 403 and a
  non-directory is 400.
- **Root chips**: Windows drive labels are the drive letter without the trailing slash
  (`C:`), plus `Home` and `Desktop`; duplicates are dropped. Non-Windows uses `/`, `Home`.
- **Origin guard**: only the `Origin` hostname is compared with `allowed_hosts`; a `null`
  origin is refused. The default list is `["127.0.0.1", "localhost"]`. `TrustedHostMiddleware`
  handles every request, including GET.
- **Camera fit**: the fit uses the node-area box with 24 px padding, never zooms above 1, and is
  applied after every load that is not a `graph.indexed` refresh (and on window resize). Bands
  moved into the same canvas transform as the nodes so pan/zoom keeps labels and bands aligned;
  layer labels are drawn at `node area left + 8 px`, just right of the 340 px panel margin.
- **Map assets**: `index.html` also references `static/styles.css` / `static/app.js` relatively,
  so the map is self-contained under `/p/<id>/`; the hub serves `/static` too.
- **Hub map auto-open**: the dialog closes and navigates to `p/<id>/` on the first `ready` status
  poll, including the case where `POST` already answered `ready`.
- **CLI**: `synapse add` prints the project's JSON and exits 2 on a non-directory; the hub always
  binds `127.0.0.1` and opens the browser only when `--no-browser` is absent.

## 6. Anything that did not work

Nothing functional failed. The first run of the supplied acceptance test failed only on the
expected relative-URL assertion until `web/app.js` was converted; the S03 server test needed its
asset assertion updated from `/static/app.js` to `static/app.js`. `styles.css` gained CRLF
endings from a PowerShell append and was normalised back to LF (verified with a byte check and
`git diff --check`).
