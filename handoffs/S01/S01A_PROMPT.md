# S01A — data model, SQLite store and multi-language indexer

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md` and `docs/decisions/ADR-001-synapse-architecture.md`. They are binding.

**Goal of this slice:** make `tests/test_acceptance_s01.py` pass, plus your own tests (§6),
with all four gates green.

**In scope:** `paths.py`, `model.py`, `store.py`, `graph/languages.py`, `graph/indexer.py`
and their tests.

**Out of scope, do not start:** CLI, server, web UI (that is S01B), file watching, test
runners, coverage, MCP.

## Rules

- No git writes of any kind (`add`, `commit`, `push`, `stash`, `reset`, `checkout`, `clean`,
  `restore`).
- Do not edit these files (byte-exact, supplied by the reviewer): `AGENTS.md`,
  `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `.gitattributes`, `docs/**`,
  `tests/test_acceptance_s01.py`, `tests/fixtures/**`, `src/encomm_synapse/web/**`,
  `handoffs/**` (except your report, §8).
- No new dependencies. No network. Never call `tree_sitter_language_pack.download`, and never
  call `get_parser` or `get_language` for a language that is not in `downloaded_languages()`.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings. Python 3.12 syntax.
- **Do not stop for ambiguity.** Take the reading closest to ADR-001 and this prompt, carry
  on, and list the choice in your report (§8 item 6). Report `BLOCKED` only if a preflight
  check fails or a gate still fails after you have tried to fix it within scope.
- If the acceptance test fails, fix **your code**, never the test. The expected values in it
  were produced by running exactly the rules of §3.

## §0 Preflight (read-only)

1. `uv run python -c "import tree_sitter_language_pack as t; print(sorted(t.downloaded_languages()))"`
   includes `javascript`, `python`, `tsx`, `typescript`.
2. `uv run pytest tests/test_acceptance_s01.py` fails **only** with
   `ModuleNotFoundError: No module named 'encomm_synapse.graph'`.

## §1 Files to create

```text
src/encomm_synapse/paths.py
src/encomm_synapse/model.py
src/encomm_synapse/store.py
src/encomm_synapse/graph/__init__.py
src/encomm_synapse/graph/languages.py
src/encomm_synapse/graph/indexer.py
tests/test_paths.py
tests/test_indexer_discovery.py
```

## §2 Public API (the acceptance test imports exactly these)

- `encomm_synapse.paths`
  - `target_id(root: Path) -> str`: first 16 hex chars of SHA-256 of
    `root.resolve().as_posix()` encoded as UTF-8.
  - `default_state_dir(root: Path) -> Path`: on Windows (`sys.platform == "win32"`)
    `Path(os.environ["LOCALAPPDATA"]) / "synapse" / target_id(root)`; otherwise
    `$XDG_STATE_HOME/synapse/<id>` if `XDG_STATE_HOME` is set, else
    `~/.local/state/synapse/<id>`.
  - `db_path(state_dir: Path) -> Path`: `state_dir / "synapse.db"`.
- `encomm_synapse.model` (pydantic v2, every model `model_config = ConfigDict(frozen=True)`):
  - `NodeKind = Literal["file", "class", "function", "method", "interface", "module", "type"]`
  - `EdgeKind = Literal["contains", "calls", "references"]`
  - `Node`: `id: str`, `kind: NodeKind`, `lang: str`, `path: str` (POSIX relpath),
    `name: str`, `qualname: str` (empty for files), `start_line: int`, `end_line: int`.
  - `Edge`: `src: str`, `dst: str`, `kind: EdgeKind`, `confidence: float`.
  - `Event`: `seq: int`, `ts: str` (ISO-8601 UTC, e.g. `datetime.now(UTC).isoformat()`),
    `type: str`, `payload: dict[str, Any]`.
  - `IndexSummary`: `files: int`, `nodes: int`, `edges: int`, `languages: dict[str, int]`,
    `reparsed_files: int`, `removed_files: int`, `skipped_files: int`,
    `missing_grammars: list[str]`, `unresolved_refs: int`, `duration_ms: int`.
- `encomm_synapse.store.Store(db: Path)`:
  - context manager: `__enter__` creates parent directories, opens `sqlite3`, enables WAL
    (`PRAGMA journal_mode=WAL`) and creates the schema if missing; `__exit__` **closes the
    connection** (Windows keeps files locked otherwise, and the tests delete temp dirs).
  - `nodes() -> list[Node]`, `edges() -> list[Edge]` (any order),
    `events_since(after_seq: int) -> list[Event]` (ascending by `seq`),
    `append_event(type: str, payload: dict[str, Any]) -> Event` (payload stored as JSON).
  - The `events` table uses `seq INTEGER PRIMARY KEY AUTOINCREMENT`. Never update or delete
    events.
  - Add whatever other tables and methods the indexer needs. Suggested tables:
    `files(path PK, lang, sha256, size, line_count)`,
    `nodes(id PK, kind, lang, path, name, qualname, start_line, end_line)`,
    `refs(path, src_id, name, edge_kind, start_byte)`,
    `edges(src, dst, kind, confidence, PRIMARY KEY (src, dst, kind))`.
- `encomm_synapse.graph.indexer.Indexer(root: Path, state_dir: Path)` with
  `index() -> IndexSummary`. Each `index()` call opens and closes its own `Store`.

## §3 Indexing rules (normative)

### 3.1 File discovery
- If `git -C <root> rev-parse --is-inside-work-tree` exits 0 and prints `true`, the candidates
  are the NUL-separated output of
  `git -C <root> ls-files -z --cached --others --exclude-standard`.
- Otherwise walk the tree, skipping directories named: `.git .hg .svn node_modules .venv venv
  __pycache__ .mypy_cache .pytest_cache .ruff_cache .tox dist build target .idea .vscode`.
- Use `subprocess.run([...], capture_output=True)` with argument lists, never `shell=True`.
  If `git` is missing or fails, fall back to the walk.
- Relpaths are POSIX (`Path.as_posix()`), relative to `root`. Sort candidates.

### 3.2 Languages (`graph/languages.py`)
- `lang = tree_sitter_language_pack.detect_language_from_path(str(path))`.
- `INHERITS = {"typescript": ["javascript"], "tsx": ["javascript"]}`.
  `SUPPLEMENTARY: dict[str, str] = {}`.
- Composed query text = `get_tags_query(p) or ""` for each parent in `INHERITS.get(lang, [])`,
  then `get_tags_query(lang) or ""`, then `SUPPLEMENTARY.get(lang, "")`, joined with `"\n"`.
- A file is **indexed** if: `lang` is not `None`; the composed query text is not blank;
  `lang in downloaded_languages()`; the query compiles; and the file size is at most
  1 000 000 bytes. Cache the compiled `Query` and the `Parser` per language.
- Otherwise the file is **skipped** (`skipped_files += 1`, no node). If the only failing
  condition is that the grammar is not downloaded, add `lang` to `missing_grammars` (sorted,
  unique). A query that fails to compile marks that language unsupported for the run; never
  crash on a language.

Verified usage (tree-sitter 0.26, tree-sitter-language-pack 1.25, passes `mypy --strict`):

```python
import tree_sitter as ts
import tree_sitter_language_pack as tslp

language = tslp.get_language(lang)
query = ts.Query(language, query_text)
tree = tslp.get_parser(lang).parse(data)  # data: bytes
for _pattern_index, captures in ts.QueryCursor(query).matches(tree.root_node):
    # captures: dict[str, list[ts.Node]]
    name_nodes = captures.get("name", [])
    text = (name_nodes[0].text or b"").decode("utf-8", "replace") if name_nodes else ""
```

### 3.3 Nodes
- Each indexed file is a `file` node: `id = relpath`, `name` = file name, `qualname = ""`,
  `start_line = 1`, `end_line = max(1, line_count)` with
  `line_count = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)`.
- For each match, every capture key `definition.<k>` with `k` in
  `class, interface, module, method, function, type` is a definition (ignore other `k` such as
  `constant` or `macro`). Its range is that captured node; its name is the `name` capture of
  the same match (skip the match if there is no `name`).
- Deduplicate definitions by `(start_byte, end_byte)`. On a collision keep the kind that comes
  first in `class, interface, module, method, function, type`.
- Process definitions sorted by `start_byte` ascending, then `end_byte` descending. The parent
  is the innermost already-processed definition whose range contains this one
  (`p.start <= d.start and d.end <= p.end`) and is not identical.
- A `function` whose parent is a `class` becomes a `method`.
- `qualname` = parent's `qualname + "." + name`, or `name` at top level.
  `id = f"{relpath}::{qualname}"`; if taken, append `#2`, `#3`, ... in processing order.
- `start_line = start_point.row + 1`, `end_line = end_point.row + 1` of the definition node.

### 3.4 Edges
- `contains`: parent definition, or the file node for a top-level definition, → definition,
  with `confidence = 1.0`.
- Reference captures: `reference.call` and `reference.send` → edge kind `calls`;
  `reference.class` → `references`. Ignore all other reference kinds. The reference name is
  the `name` capture. Deduplicate per file by `(name node start_byte, name, edge kind)`.
- The reference's source is the innermost definition with
  `start_byte <= name.start_byte < end_byte`, otherwise the file node.
- Resolution runs **globally after every index run** over all stored references (all files,
  not just re-parsed ones). Candidates are nodes of kind `function`, `method` or `class` whose
  `name` equals the reference name:
  1. exactly one candidate in the same file → edge, `confidence = 0.9`;
  2. two or more candidates in the same file → unresolved;
  3. none in the same file and exactly one in the whole graph → edge, `confidence = 0.6`;
  4. otherwise unresolved.
- `unresolved_refs` = number of unresolved references in the whole graph after the run.
- Edges are unique by `(src, dst, kind)`. Simplest correct approach: after updating files,
  delete all `calls` and `references` edges and recompute them from `refs`.

### 3.5 Incremental behavior and events
- Store the SHA-256 of each indexed file. Unchanged hash → do not re-parse. A stored file that
  is no longer a candidate, or is now skipped, is removed together with its nodes, its
  `contains` edges and its refs.
- `reparsed_files` and `removed_files` count this run only. `files`, `nodes`, `edges`,
  `languages` (indexed files per language) and `unresolved_refs` describe the whole stored
  graph after the run.
- Each `index()` appends exactly one `graph.indexed` event. Its payload is
  `summary.model_dump()` plus `"changed_files"`: the sorted relpaths re-parsed or removed in
  this run.

## §4 Suggested order of work

1. `paths.py`, `model.py`, `tests/test_paths.py`; run the gates.
2. `store.py` (schema, context manager, events).
3. `graph/languages.py`.
4. `graph/indexer.py`: discovery → per-file parse → nodes and `contains` → refs → global
   resolution → summary and event.
5. Run `uv run pytest tests/test_acceptance_s01.py -x` until it passes, then your own tests,
   then all gates.

## §5 Common pitfalls

- Forgetting to close the SQLite connection → `PermissionError` on Windows temp cleanup.
- Writing files with `Path.write_text` on Windows turns `\n` into `\r\n`; use `write_bytes`
  in tests when exact bytes matter.
- `git ls-files` paths are relative to `root` and use `/`; normalize anyway.
- Resolving references only for re-parsed files: wrong. Resolution is global (§3.4).

## §6 Your own tests

- `tests/test_paths.py`: `target_id` is 16 lowercase hex chars and stable for the same path;
  different paths give different ids; `db_path` layout; `default_state_dir` ends with
  `synapse/<id>` (check with `monkeypatch` for `LOCALAPPDATA` or `XDG_STATE_HOME` according to
  the platform).
- `tests/test_indexer_discovery.py`:
  - Git discovery: copy `tests/fixtures/py_small` to `tmp_path`, run `git init -q`, write
    `.gitignore` containing `ignored/\n`, create `ignored/x.py` with
    `def hidden() -> int:\n    return 1\n`; index → no node id starts with `ignored/`, and
    `pkg/store.py::Store` exists.
  - Skipping: in a copy of `py_small` add `notes.unknownext` (any bytes) and `big.py`
    (`b"x = 1\n" * 200_000`, more than 1 000 000 bytes); index → `skipped_files == 2` and no
    node for either path.
  - Missing grammar is never downloaded: monkeypatch the function your code uses to read the
    downloaded languages so that it excludes `"python"`; index a copy of `py_small` →
    `missing_grammars == ["python"]` and `files == 0`.

## §7 Gates and smoke run

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

Read-only smoke run on a real repository (writes only to the state directory):

```text
uv run python -c "from pathlib import Path; from encomm_synapse.graph.indexer import Indexer; from encomm_synapse.paths import default_state_dir; r = Path(r'C:\Users\xampos\Desktop\Encomm-Kalhas'); print(Indexer(r, default_state_dir(r)).index().model_dump_json())"
```

If that path is not readable from your environment, say so and skip only this step.

## §8 Report

Write `handoffs/S01/S01A_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results (§0).
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. Smoke run JSON (or why it was skipped).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
