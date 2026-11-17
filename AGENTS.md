# AGENTS.md

Durable rules for anyone (human or agent) working in this repository.

## What this is

SYNAPSE is a local, general-purpose developer tool: a live code graph of any repository with
change, test, failure and suspiciousness signals. Architecture: `docs/decisions/ADR-001-synapse-architecture.md`.

## Hard rules

1. **The target repository is read-only.** SYNAPSE never creates, modifies or deletes a file
   inside the repository it observes. All state goes to the per-target state directory
   (ADR-001 D1). Test runs it starts must redirect their artifacts there as well. Toolchains
   that write build output into the source tree (Maven, Gradle, CMake, ...) run in a shadow
   copy or an out-of-source build directory under the state directory. Patches proposed by
   LLMs are applied and verified only in such copies; SYNAPSE never applies them to the target.
2. **No network at runtime, with one exception.** `synapse grammars fetch` may download
   grammars. LLM requests may go only to endpoints the user configured (or, for "Find local
   models", to `127.0.0.1`), and only when a diagnosis is requested, auto-diagnosis is switched
   on, or the user explicitly presses an action that needs it (Test, list models, find local
   models). Nothing contacts a model in the background on its own. The user may also ask
   SYNAPSE to install a provider's **official** command-line tool (`@openai/codex`,
   `@anthropic-ai/claude-code`, `@google/gemini-cli`, `@qwen-code/qwen-code`) with npm: only after
   an explicit confirmation that shows the exact command, never automatically, and never any
   other package. Signing in is done by that tool, which owns the tokens. API keys never enter a repository,
   a log, an event or a report. The server binds to `127.0.0.1` only. The UI loads no CDN.
3. **Windows is first-class.** Use `pathlib`. Node identities always use POSIX relative
   paths. `subprocess` with argument lists, never `shell=True`. No POSIX-only APIs.
4. **Events are append-only.** Never update or delete a row in `events`. The UI state is a
   function of the graph plus the event log.
5. **Dependencies are fixed by `pyproject.toml`.** Do not add a dependency unless the slice
   prompt explicitly allows it. Allowed licenses: MIT, Apache-2.0, BSD.
6. **Vendored files are byte-exact.** Never edit files under `src/encomm_synapse/web/vendor/`.
7. **Tests accompany behavior changes.** No `skip`, `xfail`, `noqa` or `type: ignore`.
8. **Stay in scope.** Implement only the slice you are given; do not start later slices.

## Layout

```text
src/encomm_synapse/   package (cli, model, store, graph/, server/, web/)
tests/                pytest suite; tests/fixtures/ holds small sample repositories
docs/decisions/       ADRs
handoffs/             slice prompts and reports (agents never edit files here, except
                      writing their own report when the prompt says so)
```

## Gates (all must pass before you finish)

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
```
