# S08 — import-aware Python call resolution

You are the single implementer of exactly ONE bounded slice in the SYNAPSE repository. The
working directory is the repository root. An independent reviewer re-verifies everything you
deliver, so report facts, not intentions.

Read first: `AGENTS.md`, `docs/decisions/ADR-001-synapse-architecture.md` (D3) and the indexer
(`graph/indexer.py`, `graph/languages.py`, `store.py`).

**Why this slice exists:** the static call graph resolves a name only by "same file" or "unique in
the whole repository". On the real repository 31 000 references stay unresolved, and some
resolved edges are wrong guesses (a `.get()` on a dict resolved to the only function named `get`).
Python code says exactly where a name comes from: its imports. Use them.

**In scope:** Python-only: import bindings, receiver-aware resolution (`self.x()`, `module.x()`),
builtin/external classification, new summary counters, schema bump, tests, a small UI change.

**Out of scope, do not start:** other languages (they keep the S01 rules unchanged), type
inference, inheritance resolution, mutation benchmarks.

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s0*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report).
- No new dependencies. No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S07: MCP server, current failure state, run lock; S08 inputs`.
2. `git status --short` → empty.
3. The reviewer **changed `tests/test_acceptance_s01.py` on purpose**: two Python call edges now
   have confidence `0.95` (they go through imports) and `unresolved_refs` is `1` (`max`, `list`,
   `sum` are builtins). Before your work, `uv run pytest tests/test_acceptance_s01.py` fails only
   in `test_python_graph_is_exact`, and `uv run pytest tests/test_acceptance_s08.py` fails
   (missing `builtin_refs` and the new edges). Both must pass at the end.

## §1 What to extract (Python files only)

### Import bindings, per file
Use this tree-sitter query (verified by the reviewer with the locked grammar):

```scheme
(import_statement name: (dotted_name) @import.module)
(import_statement name: (aliased_import name: (dotted_name) @import.module alias: (identifier) @import.alias))
(import_from_statement module_name: (_) @from.module name: (dotted_name) @from.name)
(import_from_statement module_name: (_) @from.module name: (aliased_import name: (dotted_name) @from.name alias: (identifier) @from.alias))
```

- `import a.b` binds `a` to module `a`; `import a.b as m` binds `m` to module `a.b`.
- `from M import n` / `from M import n as m` binds `m` (or `n`): if `M.n` resolves to a **module
  file** of the repository, the binding is a **module** binding to that file; otherwise it is a
  **symbol** binding `(module file of M or None, n)`. `M` may be relative (`.util`, `..pkg`); for
  `from . import x` the combined name is `.x`.
- Store bindings per file (a new table, e.g. `imports(path, alias, kind, module_file, name)`),
  replaced when the file is re-parsed.

### Module index (rebuilt on every resolution pass)
For every indexed `.py` file, its parts are the path without `.py` split on `/`, without a final
`__init__`. Every suffix of the parts is a dotted name of that file (`src/app/x.py` →
`src.app.x`, `app.x`, `x`).
- **Absolute** `a.b`: the files indexed under that dotted name; if several, take the one with the
  fewest path components; a tie means unresolved (`None`).
- **Relative** with `k` leading dots: start from the importing file's directory, go up `k - 1`
  directories, append the rest as a path; it is `<path>.py` or `<path>/__init__.py` if either is
  an indexed file, otherwise `None`.

### Receivers
For every `reference.call` capture, look at the captured call node:
`call.child_by_field_name("function")`; if its type is `attribute`, the receiver is its `object`
field: its text if the object is an `identifier`, otherwise the marker `"<expr>"`. A plain
identifier call has no receiver. Store the receiver with the reference (`refs` gains a nullable
`receiver` column). Schema version 5; rebuild on mismatch as before.

## §2 Resolution (Python references; normative)

Candidates are nodes of kind `function`, `method`, `class`. "Top-level in F" means its parent is
the file node of F.

**No receiver (`name(...)`):**
1. exactly one candidate named `name` in the same file → edge, **0.9**; two or more → unresolved;
2. `name` has a **symbol** binding in this file: module file `None` → **external**; otherwise the
   unique top-level `function`/`class` named after the binding's original name in that file →
   edge, **0.95**; none → unresolved;
3. `name` is a Python builtin (`name in dir(builtins)`) → **builtin**;
4. exactly one `function` or `class` (not `method`) named `name` in the whole graph → edge,
   **0.6**; otherwise unresolved.

**With a receiver (`recv.name(...)`):**
1. `recv` is `self` or `cls` and the reference sits inside a class (walk up the parents of its
   source node): a method `<that class's qualname>.<name>` in that file → edge, **0.9**; else
   continue;
2. `recv` has a **module** binding: module file `None` → **external**; otherwise the unique
   top-level `function`/`class` `name` in that file → edge, **0.95**; none → unresolved;
3. exactly one `method` named `name` in the whole graph → edge, **0.6**; otherwise unresolved.

`reference.class` captures in Python follow the "no receiver" rules. **Non-Python files keep the
S01 rules exactly** (`tests/test_acceptance_s08.py` checks `ts_small`).

## §3 Counters and UI

- `IndexSummary` gains `builtin_refs` and `external_refs`; `unresolved_refs` now counts only
  references that are neither resolved, builtin nor external. All three are in the
  `graph.indexed` payload.
- The stats row keeps `N unresolved refs` and adds a tooltip with the builtin and external counts.

## §4 Tests

- `tests/test_acceptance_s08.py` and the updated `tests/test_acceptance_s01.py` (both supplied)
  must pass unchanged, together with every other acceptance test.
- `tests/test_python_resolve.py`: relative imports with two dots; `import a.b as m` then
  `m.f()`; an ambiguous dotted name (two files with the same name at equal depth) stays
  unresolved; `cls.f()` inside a classmethod; a `from M import *` is ignored; an import inside a
  function body still binds for that file.

## §5 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §6 Manual check on the real repository (read-only)

Index `C:\Users\xampos\Desktop\Encomm-Kalhas` with your change (for "before", use the earlier
reports: about 31 000 unresolved references). Report
`edges`, `unresolved_refs`, `builtin_refs`, `external_refs`, the number of edges per confidence
(`0.6`, `0.9`, `0.95`), and the indexing time. Confirm with `git -C ... status --short` before
and after that the target is unchanged.

## §7 Report

Write `handoffs/S08/S08_REPORT.md` and print the same text:

1. `STATUS: COMPLETE | PARTIAL | BLOCKED | FAILED`
2. Preflight results.
3. Files created or changed.
4. Gate outputs: the last line of each of the four commands.
5. The manual check (§6).
6. Choices you made where this prompt was silent or ambiguous.
7. Anything that did not work and why.
