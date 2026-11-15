# P2A — every language: test runners, failure paths, test identity, selection

You are the single implementer of ONE large, bounded work package in the SYNAPSE repository.
The working directory is the repository root. An independent reviewer re-verifies everything,
so report facts, not intentions.

Read first: `AGENTS.md` (rules 1 and 2 were updated by the reviewer: shadow copies and LLM
network access), `docs/decisions/ADR-001-synapse-architecture.md`, and the runner code
(`runner/adapters.py`, `runner/run.py`, `runner/frames.py`, `runner/junit.py`, `analysis.py`,
`server/tests.py`, `bench.py`).

**Goal.** Today SYNAPSE indexes and maps every language, but only `pytest` and `vitest` are run
automatically. After this package, opening a Java, Go, Rust, C/C++, Ruby, JavaScript/TypeScript or
.NET project gives the same experience as Python: tests run automatically, failures show their red
path on the map, failing tests are identified as graph nodes, and only the affected tests re-run
where the toolchain allows it. (Per-test coverage for these languages is a later package; Ochiai
heat stays Python-only for now, but the red path, the current failures and the proximity part of
the ranking work for every language.)

## Rules

- No git writes of any kind.
- Do not edit: `AGENTS.md`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`,
  `.gitattributes`, `docs/**`, `tests/test_acceptance_s*.py`, `tests/fixtures/**`,
  `src/encomm_synapse/web/vendor/**`, `src/encomm_synapse/runner/synapse_trace.py`, `handoffs/**`
  (except your report). New test data goes under `tests/data/` (create it) or into `tmp_path`.
- No new dependencies. `subprocess` with argument lists only, never `shell=True`.
- **The target stays read-only** (AGENTS rule 1): every adapter below states where its build
  output goes. A test proves the target snapshot is unchanged for every adapter.
- **The toolchains may not be installed** on the machine that runs the suite. Every external tool
  is found through one function, `resolve_tool(name) -> list[str] | None` (it uses `shutil.which`,
  accepts Windows `.cmd`/`.bat`/`.exe` shims, and returns the argv prefix). Your tests monkeypatch
  it to point at small **fake tools** (Python scripts run with `sys.executable`) that print the
  real formats (JUnit XML, `go test -json`, libtest text, TRX) described in §2. The real suite must
  pass without any of these toolchains.
- No `skip`, `xfail`, `noqa`, `type: ignore`. LF line endings. All existing tests keep passing.
- **Do not stop for ambiguity.** Take the reading closest to this prompt, carry on, and list the
  choice in your report.

## §0 Preflight (read-only)

1. `git log -1 --format=%s` → `S10: combined suspect ranking; P2A and P2B inputs`.
2. `git status --short` → empty.
3. `uv run pytest` passes.

## §1 Adapter model (`runner/adapters.py`, refactor)

An adapter is detected from the target and describes:
`name`, `steps: list[list[str]]` (commands run in order; the last one runs the tests),
`mode: "in_place" | "shadow" | "out_of_source"`, `env: dict[str, str]`,
`report: "junit" | "go_json" | "libtest" | "trx"`, `report_glob: str | None` (where JUnit files
appear when the tool cannot be told a file name), and `supports_selection: bool`.
Placeholders: `{python}`, `{root}`, `{junit}`, `{state}`, `{shadow}`, `{trx}`.

**All detected adapters run**, in the table's order, and their results are merged into one run
(totals summed, cases concatenated). A configured `command` in `tests.json` still replaces
detection (adapter `custom`, JUnit). Adapter detection is shown in `GET /api/tests/status` as a
list `adapters: [{name, mode, available}]`, where `available` is false when its tool is missing
(the run then reports `error: "<tool> not found"` for that adapter and continues with the others).

| # | Adapter | Detected when | Mode | Steps (last = tests) | Report |
|---|---|---|---|---|---|
| 1 | `pytest` | as today | in_place | as today | junit |
| 2 | `vitest` | as today | in_place | as today | junit |
| 3 | `jest` | `package.json` lists `jest` **and** `jest-junit` | in_place | `[npx, jest, --ci, --reporters=default, --reporters=jest-junit]`, env `JEST_JUNIT_OUTPUT_FILE={junit}` | junit |
| 4 | `maven` | `pom.xml` | shadow | `[mvn, -B, -q, test, -Dmaven.test.failure.ignore=true]` in the shadow | junit, glob `**/target/surefire-reports/TEST-*.xml` |
| 5 | `gradle` | `build.gradle` or `build.gradle.kts` | shadow | `gradlew`/`gradlew.bat` of the project if present, else `gradle`: `[..., test, --continue]` | junit, glob `**/build/test-results/test/*.xml` |
| 6 | `go` | `go.mod` | in_place | `[go, test, -json, ./...]` | go_json |
| 7 | `cargo` | `Cargo.toml` | in_place, env `CARGO_TARGET_DIR={state}/cargo-target` | `[cargo, test, --no-fail-fast]` | libtest |
| 8 | `ctest` | `CMakeLists.txt` | out_of_source | `[cmake, -S, {root}, -B, {state}/cmake-build]`, `[cmake, --build, {state}/cmake-build]`, `[ctest, --test-dir, {state}/cmake-build, --output-junit, {junit}]` | junit |
| 9 | `rspec` | `Gemfile.lock` contains `rspec_junit_formatter` | in_place | `[bundle, exec, rspec, --format, RspecJunitFormatter, --out, {junit}]` | junit |
| 10 | `dotnet` | a `*.sln` or `*.csproj` at the root | in_place, `--artifacts-path {state}/dotnet` | `[dotnet, test, --artifacts-path, {state}/dotnet, --logger, trx;LogFileName={trx}, --results-directory, {state}/trx]` | trx |

A failing non-test step (configure, build) ends that adapter with `error` and the step's log tail;
its output is kept in the run log in the state directory.

### Shadow copies (`runner/shadow.py`)
`sync_shadow(root, state_dir) -> Path` keeps `state_dir/shadow` equal to the target's source
files: the file list is the indexer's discovery list **plus** every non-ignored file under it
(build files, resources), via `git ls-files --cached --others --exclude-standard` when the target
is a git repository, otherwise a walk that skips `SKIP_DIRS`. Copy new/changed files (size or
mtime differ), delete files that disappeared, and **keep** build output that exists only in the
shadow (incremental builds stay fast). Shadow-mode adapters run with `cwd` = the shadow and their
report paths are mapped back to target-relative paths.

## §2 Report parsers (into `CaseResult`)

- `go_json`: one JSON object per line. Use events with a `Test` field: `Action` `pass`/`fail`/
  `skip` gives the status, `Package` the classname, `Test` the name, and the concatenated
  `Output` of that test is the `text`; the message is the first output line containing
  `_test.go:`. Ignore package-level events without `Test`.
- `libtest` (cargo): `test <path> ... ok|FAILED|ignored` lines give cases (classname = the
  module path before the last `::`, name = the last segment); the text of a failure is the block
  after `---- <path> stdout ----` up to the next `----` line or `failures:`; the message is the
  `panicked at` line plus the next line.
- `trx`: XML namespace `http://microsoft.com/schemas/VisualStudio/TeamTest/2010`;
  `UnitTestResult` gives `testName` and `outcome` (`Passed`, `Failed`, `NotExecuted` → skipped,
  anything else → error); `Output/ErrorInfo/Message` and `StackTrace` form message and text; the
  classname is the `className` of the matching `UnitTest/TestMethod` (join on `testId`).

## §3 Frames and identity for every language

- `extract_frames` keeps its current behaviour (the S05 acceptance tests pin it) and adds
  **Java/Kotlin** frames `at a.b.C.m(C.java:42)` → `Frame("a/b/C.java", 42)` (package path +
  file name; inner classes `C$Inner` use `C`).
- Frame-to-file resolution, in the failure-path mapping: strip a leading `./`, `\` → `/`; exact
  relative path; otherwise the **unique** indexed file whose path ends with `"/" + path`;
  otherwise drop the frame.
- `is_test_node` extends to: Java/Kotlin files under `src/test/` or named `*Test.java`,
  `*Tests.java`, `*Test.kt`; Go `*_test.go` with names starting `Test`; Rust files under `tests/`
  or functions named `test_*`; JS/TS `*.test.*`, `*.spec.*` or under `__tests__/`; Ruby
  `*_spec.rb`, `test_*.rb`, `*_test.rb`; C/C++ files under `test/` or `tests/`; C# files named
  `*Tests.cs` or under `tests/`.
- Test identity from a case: try `classname` as a path; then `classname` with `.` → `/` plus each
  known extension (suffix match, unique); for `go_json` the package's directory (suffix match)
  and a `func <name>` node in one of its `*_test.go` files. Then `<file>::<name>` or
  `<file>::<Class>.<name>`; otherwise `<classname>::<name>` as today.
- Suspects without coverage: when the target has **no coverage data at all** (no `covers` edges,
  i.e. no Python tracing), `suspects()` returns the non-test, non-file nodes on the current
  failure paths with `score = 0.0`, sorted by the same key `(-score, -proximity, node_id)`. With
  coverage data the S10 behaviour is unchanged (the S06, S07 and S10 acceptance tests pin it).

## §4 Selection for other languages

`select_tests` is unchanged; turning selected test ids into arguments becomes per adapter:
`pytest` as today; `jest`/`vitest` → the distinct test files; `go` → per package
`-run ^(TestA|TestB)$`; `maven` → `-Dtest=Class#method+method2,...`; `gradle` →
`--tests Class.method` per test; `cargo` → the single common filter if there is one, otherwise
full run; all others → full run. Auto-run uses this; when an adapter cannot select, it runs its
full suite only if the 300-test cap is not exceeded by the known test count, otherwise
`test.selection.skipped`.

## §5 Benchmark

`synapse bench` stays Python-only (its mutation operators are Python `ast`); for a non-Python
target it exits with a clear message. No other change.

## §6 Tests

- One test module per parser with captured real-format samples (go JSON lines, libtest output
  with a panic, a TRX file with one pass, one failure, one not-executed).
- One end-to-end test per adapter through fake tools: detection, the exact argv, the env, the
  mode (shadow/out-of-source: the target snapshot is unchanged and output exists under the state
  directory), report parsing, totals, a failure path mapped to graph nodes (use tiny sample sources
  in the language so the indexer finds the functions), and test identity.
- Shadow sync: added, changed and deleted files; build output kept.
- Selection argument building for every adapter.
- `GET /api/tests/status.adapters` with one available and one missing tool.

## §7 Gates

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```

## §8 Manual check

Check which real toolchains exist on the machine (`where mvn gradle go cargo cmake ctest bundle
dotnet npx`). For each one that exists, create a minimal sample project **in a temporary
directory** (two functions, two tests, one failing on purpose), run SYNAPSE's runner on it and
report adapter, totals, the failure path and the test identity. List the toolchains that were not
available.

## §9 Report

Write `handoffs/P2A/P2A_REPORT.md` and print the same text: status, preflight, files, the last
line of each gate, the manual check, choices where the prompt was silent, and what did not work.
