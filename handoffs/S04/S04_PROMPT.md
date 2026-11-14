# S04 — projects hub: open any folder, many projects, one command

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md`, and the existing code
(`server/app.py`, `web/app.js`, `cli.py`, `live/watcher.py`, `paths.py`).

**Goal of this slice:** the owner runs one command, `synapse`, a browser opens on a
**Projects** page, he picks any folder on his computer (by browsing or pasting a path), SYNAPSE
indexes it in the background and opens its live map. Several projects can be registered and
watched at the same time; each has its own map at `/p/<id>/`.

**In scope:** S03 polish (§0A), `projects.py`, `server/hub.py`, a hub page, relative URLs in the
map UI, a "← Projects" link, CLI (`synapse`, `synapse hub`, `synapse add`), README, tests.

**Out of scope, do not start:** running the target's tests, JUnit, failures, coverage,
suspiciousness, MCP.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `handoffs/**` (except your report).
- No new dependencies. No external JS library, no CDN. Plain JavaScript.
- **Never delete or modify anything inside a project folder.** Removing a project only removes it
  from the registry. The folder browser lists directory names only: never file names, never file
  contents.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S03: layered map and live canvas UI; S04 inputs`.
2. `git status --short` → empty.
3. `uv run pytest tests/test_acceptance_s04.py` fails only with
   `ModuleNotFoundError: No module named 'encomm_synapse.projects'`.

## §0A Polish from the S03 review (do these first)

1. Legend `WHAT IT IS`: each entry gets its coloured dot (package amber, file teal, class
   violet, function teal, recently changed blue), as in `handoffs/S03/reference/mockup_architecture.png`.
2. The camera **fits** the whole view, including the `UNCONNECTED` band, on first load and after
   every navigation (level, scope, board). Today the bottom band is cut off.
3. Layer labels (`1 LAYER` …) must not hide behind the left panel: draw them at the left edge of
   the node area (just right of the 340 px margin).
4. Search placeholder fits the box: `Search…  /`.

## §1 Project registry (`src/encomm_synapse/projects.py`)

- `Project` (pydantic, frozen): `id`, `name`, `path` (resolved absolute path as `str`), `added_at`
  (ISO UTC).
- `ProjectRegistry(config_dir: Path)` stored in `config_dir / "projects.json"` as
  `{"projects": [...]}`, written atomically (temp file + `os.replace`).
  - `add(path) -> Project`: resolves the path; raises `ValueError` if it is not a directory;
    `id = paths.target_id(path)`, `name` = folder name; adding the same folder again returns the
    existing entry.
  - `remove(id) -> bool`, `list() -> list[Project]` (insertion order), `get(id) -> Project | None`.
- `paths.default_config_dir() -> Path`: `%LOCALAPPDATA%\synapse` on Windows, otherwise
  `$XDG_STATE_HOME/synapse` or `~/.local/state/synapse`. It is exactly the parent of
  `default_state_dir(root)`; refactor `default_state_dir` to use it. A project's state
  directory in the hub is `config_dir / project.id`, which is therefore the same directory the
  single-project `synapse serve` already uses.

## §2 Hub server (`src/encomm_synapse/server/hub.py`)

`create_hub_app(config_dir: Path, *, watch: bool = True, allowed_hosts: list[str] | None = None) -> FastAPI`

- **Security** (the owner does security research; get this right):
  - `TrustedHostMiddleware` with `allowed_hosts` (default `["127.0.0.1", "localhost"]`): any other
    `Host` gets 400. This blocks DNS-rebinding pages from reaching the API.
  - Any `POST`/`PUT`/`PATCH`/`DELETE` that carries an `Origin` header whose host is not in
    `allowed_hosts` gets **403** before reaching a route (cross-site requests from other tabs).
  - The CLI binds to `127.0.0.1` only.
- **Projects API**
  - `GET /api/projects` → list of `{id, name, path, exists, files, symbols, status, error,
    indexed_at, changed_last_hour, watching}`. `files`/`symbols` come from the project's store
    (0 if not indexed yet); `indexed_at` = `ts` of the latest `graph.indexed` or `null`.
  - `POST /api/projects` with JSON `{"path": "..."}` → 400 if the path is not a directory;
    otherwise register it, mount its map (below), start indexing **in a background thread**
    and return **202** `{"id", "status": "indexing"}` (200 with the current status if it is
    already ready).
  - `GET /api/projects/{id}/status` → `{"status": "indexing" | "ready" | "error" | "idle",
    "error": str | null}`.
  - `DELETE /api/projects/{id}` → stop its watcher, unregister it, return 200 (404 if unknown).
    Never touch the folder or the state directory. The project disappears from
    `GET /api/projects` at once; its `/p/<id>/` map may stay mounted until the next restart.
- **Maps**: each project's existing single-project app, `create_app(root, config_dir / id)`
  (without `live`), is mounted once at `/p/<id>`; `GET /p/<id>` (no slash) redirects with 307
  to `/p/<id>/`. Dynamic mounting with `app.mount(...)` after startup works (the reviewer
  verified it, WebSocket included).
- **Watching**: when `watch=True`, the hub owns one `LiveIndexer` per project, started after
  its first index finishes, stopped on unregister and on shutdown (hub lifespan). On startup it
  mounts every registered project whose folder exists and re-indexes it in the background
  (incremental, fast when the state exists), then starts its watcher.
- **Folder browser API**
  - `GET /api/fs/roots` → `[{"path", "label"}]`: on Windows every drive from `os.listdrives()`
    plus `Home` and `Desktop` (if it exists); elsewhere `/` and `Home`.
  - `GET /api/fs/list?path=...` → `{"path", "parent", "dirs": [{"name", "path", "is_git"}]}`:
    directories only, names starting with `.` excluded, sorted case-insensitively, `is_git` when
    the directory contains `.git`. Not a directory → 400; permission error → 403.
- `GET /` → the hub page (§3).

## §3 UI

**Map UI (`web/app.js`)** — must work both at `/` (single project, `synapse serve`) and at
`/p/<id>/` (hub):
- Every request is **relative** to the page: `fetch("api/view?...")`, `fetch("api/node/...")`,
  `fetch("api/events?...")`; the WebSocket URL is built from `location` as
  `ws(s)://<host><pathname-up-to-last-slash>ws`. No string `fetch("/...` and no
  `location.host}/ws` may remain (the acceptance test checks this).
- When the path starts with `/p/`, show `← Projects` at the left of the header, linking to `/`.

**Hub page (`web/hub.html`, `web/hub.js`, reuse `styles.css`)** — same visual language as the map
(dark, amber accents, monospace stats):
- Header `// SYNAPSE  projects`.
- A grid of project cards: name, path (monospace, middle-truncated), `files · symbols`,
  `changed · 1 h`, a status pill (`indexing…` with a pulse, `watching`, `idle`, `error`,
  `folder missing`), buttons **Open** (goes to `/p/<id>/`) and **Remove** (confirm first; says it
  only removes it from the list).
- A large **+ Add project** card opens a dialog with:
  - a path field (paste a path, Enter adds it);
  - a folder browser: root chips (drives, Home, Desktop), a clickable breadcrumb of the current
    path, an **Up** button, the list of sub-folders (a small `git` badge on repositories),
    double-click enters a folder, **Select this folder** adds the current one;
  - after adding, the card appears with `indexing…`, the page polls its status every second, and
    when it is ready the dialog closes and the map opens automatically.
- Empty state (no projects yet): a short line and the **+ Add project** card in the middle.
- Refresh the project list every 10 s.

## §4 CLI and install

- `synapse` with no subcommand, and `synapse hub [--port 8765] [--no-browser]`: start the hub on
  `127.0.0.1`, open `http://127.0.0.1:<port>/` with `webbrowser.open` unless `--no-browser`.
- `synapse add PATH`: register without starting a server; print the project JSON.
- `synapse index`, `serve`, `watch`, `grammars` keep working as today.
- README: a short **Quick start** — install once with
  `uv tool install --editable "C:\Users\xampos\Desktop\AI Debugging tool\Encomm-Synapse"`, then
  run `synapse` from any terminal; plus `synapse grammars fetch` for new languages.

## §5 Tests

- `tests/test_acceptance_s04.py` (supplied) must pass unchanged.
- `tests/test_projects.py`: atomic write leaves no temp file; corrupted `projects.json` is
  reported clearly (your choice of behaviour, documented in the report); `default_config_dir`
  is the parent of `default_state_dir`.
- `tests/test_hub.py`: two projects at once (`py_small`, `ts_small`), each map serves its own
  view; `GET /api/fs/list` on a missing path → 400; `DELETE` of an unknown id → 404; with
  `watch=True`, editing a file of a registered project produces a `node.changed` in **its** store
  only (poll up to 15 s).
- `tests/test_cli.py`: `add` prints the project; `hub --no-browser` builds the app without
  serving (test the factory, not uvicorn).
- All earlier acceptance tests still pass.

## §6 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §7 Report

Write `handoffs/S04/S04_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. A short manual check: start `uv run synapse hub --no-browser`, add
   `C:\Users\xampos\Desktop\Encomm-Kalhas` through `POST /api/projects`, report the time until
   `ready` and the project entry JSON. Stop the server afterwards.
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
