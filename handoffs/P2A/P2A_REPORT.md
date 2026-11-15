# P2A report

Report file: [handoffs/P2A/P2A_REPORT.md](<C:/Users/xampos/Desktop/AI Debugging tool/Encomm-Synapse/handoffs/P2A/P2A_REPORT.md>)

## Status

**PARTIAL.** Multi-adapter execution, parsers, failure-path mapping, selection, shadow synchronization, status reporting, and tests are implemented. The hard read-only and offline guarantees are not fully enforced for the invoked toolchains; see “What did not work” below. A real npx/Jest check could not run without downloading missing packages.

## Preflight

- `git log -1 --format=%s`: `S10: combined suspect ranking; P2A and P2B inputs`.
- `git status --short`: empty.
- `uv run pytest`: `132 passed in 119.05s (0:01:59)`. `TEMP` and `TMP` were pointed at a writable directory outside the target because the default temporary directory was inaccessible.

## Files

- Modified `src/encomm_synapse/analysis.py`, `bench.py`, `runner/adapters.py`, `runner/frames.py`, `runner/junit.py`, `runner/run.py`, and `server/tests.py`.
- Added `src/encomm_synapse/runner/formats.py`, `multirun.py`, `selection.py`, and `shadow.py`.
- Added `tests/data/fake_tool.py`, `tests/test_go_json.py`, `test_junit.py`, `test_libtest.py`, `test_multirunner.py`, `test_runner_selection.py`, `test_shadow.py`, and `test_trx.py`.
- Added this report. No git writes were made.

## Gates

Last output line from each gate, with `TEMP` and `TMP` pointed at the writable external temporary directory for pytest:

- `uv run pytest`: `156 passed in 121.43s (0:02:01)`
- `uv run ruff check .`: `All checks passed!`
- `uv run ruff format --check .`: `70 files already formatted`
- `uv run mypy src tests`: `Success: no issues found in 67 source files`

The focused new test modules also passed: `24 passed in 7.99s`. After strengthening the fake-tool assertions, `tests/test_multirunner.py` passed separately: `16 passed in 7.90s`.

## Manual checks

`where` found Maven, Cargo, CMake, CTest, .NET, and npx. Gradle, Go, and Bundler were not found. Temporary samples and their state were kept separately under `C:\Users\xampos\synapse-p2a-manual`; the sample snapshots were unchanged after every run.

- **Maven:** 2 tests, 1 passed, 1 error. The intentional exception was attributed to `src/test/java/sample/CoreTest.java::CoreTest.testBad`; failure path: that test → `src/main/java/sample/Core.java::Core.broken`.
- **Cargo:** 2 tests, 1 passed, 1 failed. Test identity: `src/lib.rs::tests.test_bad`; failure path: that test → `src/lib.rs::broken`.
- **CMake/CTest:** 2 tests, 1 passed, 1 failed. Test identity: `tests/test_core.c::test_bad`; failure path: that test → `src/core.c::broken`.
- **.NET:** 2 tests, 1 passed, 1 failed. Test identity: `DemoTests.cs::DemoTests.TestBad`; failure path: that test → `Core.cs::Core.Broken`.
- **npx/Jest:** 0 tests; no JUnit report. The offline npm cache did not contain Jest (`ENOTCACHED`), so no failure path or test identity could be obtained. The fake-tool integration covers the Jest adapter, but does not replace a real Jest run.

## Choices

- Added offline or artifact-location controls: Maven `-o`; Gradle `--offline`; Go's offline proxy, checksum, cache and toolchain settings; Cargo `--locked` and offline target-directory settings; Jest's state-directory cache; npm offline/cache settings; Bundler frozen configuration; .NET `--no-restore`; and CMake's disconnected FetchContent setting. These can require dependencies or lockfiles to be prepared in advance.
- Selected `Debug` explicitly for CMake builds and CTest runs because the installed Windows multi-configuration generator otherwise reported both tests skipped.
- CTest failure text falls back to testcase `system-out`/`system-err` when its failure element is empty. Rust graph qualifiers are translated to libtest's `::` separator for selection.
- Legacy single-adapter Python/custom execution remains in place; other and mixed runs merge into one run. State directories inside the target are rejected before the runner writes them.

## What did not work

- **Read-only guarantee:** fake-tool snapshots and the real successful samples remained unchanged, but in-place processes are not sandboxed. In particular, Vite's default config loader may write `node_modules/.vite-temp` and its default dependency cache is `node_modules/.vite`, despite the Vitest cache controls. See [Vite config loading](https://vite.dev/config/) and [Vite cache configuration](https://github.com/vitejs/vite/blob/main/docs/config/shared-options.md). Project-controlled test and build code can also write files.
- **Offline guarantee:** a Gradle wrapper may download its distribution before running Gradle, even though the Gradle command receives `--offline`. See the [Gradle wrapper documentation](https://docs.gradle.org/current/userguide/gradle_wrapper.html). Project-controlled test and build code is not network-sandboxed. These cases must be addressed before claiming the hard invariants are enforced.
- The existing Python end-to-end acceptance tests use a real Python/pytest installation; the newly added fake-tool integration covers the nine non-Python adapters rather than adding a fake pytest executable.
- Real Gradle, Go, Bundler, Vitest, and Jest results were not obtained on this machine. Maven, Cargo, CTest, and .NET were checked with locally available dependencies; .NET's sample was restored from an empty local feed using already-installed packages.
