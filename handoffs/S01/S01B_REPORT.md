# S01B report — CLI, server and the static graph UI

## 1. STATUS

`STATUS: COMPLETE`

## 2. Preflight results (§0)

1. `uv run pytest` → `11 passed in 1.99s` (S01A in place; run with `TEMP`/`TMP` pointing at
   `C:\Users\xampos\AppData\Local\Temp\opencode`, see §7).
2. `sha256(src/encomm_synapse/web/vendor/force-graph.min.js)` =
   `f59db59ba92ff5a76ed93d7a4d77a703b176260e5d9cd29f4f8eb4f6c369a629` — matches.
3. `sha256(tests/test_acceptance_s01.py)` =
   `bf75a3e3a7bd19e3a1f474ee54e478e3c3e662b8d305e28a5b9c6c3da1156096` — matches.

§0A was done first and all four gates were green before §1 work started (`12 passed`, ruff clean,
format clean, mypy clean).

## 3. Files created or changed

Changed:

```text
src/encomm_synapse/graph/languages.py      §0A.1 size check before the plan cache; DEFINITION_KINDS
                                           is now a dict[str, NodeKind] plus DEFINITION_PRIORITY
src/encomm_synapse/graph/indexer.py        §0A.2 kinds typed through the capture→kind dict,
                                           no cast/Any
src/encomm_synapse/model.py                §0A.2 TYPE_CHECKING widening removed; plain Literal
                                           aliases again
src/encomm_synapse/store.py                additive latest_event(type) -> Event | None
tests/test_indexer_discovery.py            §0A.1 regression test with zzz_big.py
```

Created:

```text
src/encomm_synapse/cli.py
src/encomm_synapse/__main__.py
src/encomm_synapse/server/__init__.py
src/encomm_synapse/server/app.py
src/encomm_synapse/web/index.html
src/encomm_synapse/web/styles.css
src/encomm_synapse/web/app.js
tests/test_cli.py
tests/test_server.py
handoffs/S01/S01B_REPORT.md   (this report)
```

No forbidden file was modified; `tests/test_acceptance_s01.py` still passes unchanged, and
`src/encomm_synapse/web/vendor/**` is byte-exact.

## 4. Gate outputs (§5, last line of each)

| Command | Last line | Result |
| --- | --- | --- |
| `uv run pytest` | `21 passed in 3.62s` | PASS |
| `uv run ruff check .` | `All checks passed!` | PASS |
| `uv run ruff format --check .` | `19 files already formatted` | PASS |
| `uv run mypy src tests` | `Success: no issues found in 16 source files` | PASS |

`pytest` was invoked with `TEMP`/`TMP` set to the writable
`C:\Users\xampos\AppData\Local\Temp\opencode` because this sandbox's default pytest temp root is
unreadable (`PermissionError: [WinError 5]` on `...\Temp\pytest-of-xampos`); see §7.1.

## 5. Smoke run JSON (§6)

`uv run synapse index "C:\Users\xampos\Desktop\Encomm-Kalhas"` (stdout):

```json
{"files":463,"nodes":11510,"edges":32613,"languages":{"javascript":3,"python":460},"reparsed_files":13,"removed_files":0,"skipped_files":295,"missing_grammars":[],"unresolved_refs":30141,"duration_ms":1898}
```

stderr: `state: C:\Users\xampos\AppData\Local\synapse\718ad7ddcda619f7`

Exit code 0. No server was started, so none is left running.

## 6. Choices where the prompt was silent or ambiguous

1. **Repository name in the UI.** `IndexSummary` has no repository name and `/api/graph`'s
   `summary` is the `graph.indexed` payload, so the browser cannot know the root folder. The
   graph response therefore carries one additive field, `"root": root.name`; the UI prefers it
   and falls back to `"repository"` if absent. `nodes`, `links` and `summary` keep exactly the
   specified shapes.
2. **`grammars fetch` output.** Success prints nothing and returns 0; with no names it uses the
   default list from §1. `synapse --help`/no subcommand is left to argparse, which exits 2.
3. **`serve` exit code.** `uvicorn.run` is blocking; after it returns (Ctrl+C) the command
   returns 0. It does not print the state dir; the host is hard-coded to `127.0.0.1`.
4. **Snippet failures.** A node whose file disappeared after indexing yields `snippet: ""`
   instead of an error; the file is opened read-only and never written.
5. **Degree.** `degree` counts `calls` and `references` edges only, both directions, as specified;
   `contains` does not contribute.
6. **Files-only aggregation.** Done in the browser from the raw (pre-simulation) link list before
   force-graph mutates `source`/`target` into node objects. `contains` links and pairs inside the
   same file are dropped; every unordered file pair gets one undirected link.
7. **Highlight precedence.** Hover wins over search, which wins over the selected node; the
   highlighted set is the node plus its neighbours, everything else is dimmed. Search matches only
   the currently displayed node set (so it follows the Files-only toggle), centres the first match
   and zooms to 3; Escape clears and zooms back to 1.2.
8. **Labels.** Drawn only above zoom 2.5 or for the hovered/selected node, using
   `nodeCanvasObjectMode(() => "after")`; text size is divided by the current scale so labels stay
   readable. Labels are off by default, which keeps ~10 000 nodes usable together with
   `cooldownTicks(300)`.
9. **Static files.** The `web/` directory is resolved from the installed package location
   (`Path(__file__).parent.parent / "web"`), not from the process working directory, so `serve`
   works from anywhere. `/` returns `index.html` via `FileResponse`; `/static` is a
   `StaticFiles` mount of the same directory.
10. **Node detail edges.** `incoming`/`outgoing` contain every stored edge (including `contains`),
    as `src`/`dst`/`kind`/`confidence`; the panel renders each one as a button that selects the
    other endpoint.
11. **Help text and option defaults.** Added `--state-dir`, `--port 8765`, `--no-index` exactly as
    named; paths are printed as given/derived, no extra normalisation.

## 7. What did not work and why

1. **pytest temp root in this sandbox.** As in S01A, `uv run pytest` fails during fixture setup
   with `PermissionError: [WinError 5] Access is denied:
   'C:\Users\xampos\AppData\Local\Temp\pytest-of-xampos'` — the directory is not readable by this
   account. All gate runs used `TEMP`/`TMP` set to the pre-created, writable
   `C:\Users\xampos\AppData\Local\Temp\opencode`; no repository file depends on it. The reviewer's
   environment may not have this condition.
2. **No browser available.** The UI could not be clicked through here. What was verified instead:
   `/` is served with the expected HTML, `app.js` passes `node --check` (syntax), the vendored
   bundle is unchanged, and the browser-only aggregation was reasoned against the actual
   `/api/graph` payload. A manual `/api/node/pkg%2Fstore.py%3A%3AStore.put` request (the exact
   form `encodeURIComponent` produces) returns 200 with the right node, so the panel's URL shape
   works with Starlette's `{node_id:path}` route.
3. **`new ForceGraph(element)`.** The vendored bundle is the standard 1.52.0 UMD build; its
   exported Kapsule function returns the chainable object when invoked with `new`, which is the
   form the prompt requires, so this is used throughout `app.js`.
