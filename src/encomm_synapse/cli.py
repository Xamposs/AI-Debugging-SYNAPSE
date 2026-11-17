"""Command line interface: ``synapse index``, ``synapse serve`` and ``synapse grammars``."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path

import tree_sitter_language_pack as tslp
import uvicorn

from encomm_synapse import paths
from encomm_synapse.graph import languages
from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.model import NodeChange
from encomm_synapse.projects import ProjectRegistry
from encomm_synapse.server.app import create_app
from encomm_synapse.server.hub import create_hub_app

DEFAULT_GRAMMARS: tuple[str, ...] = (
    "python",
    "javascript",
    "typescript",
    "tsx",
    "go",
    "rust",
    "java",
    "csharp",
    "c",
    "cpp",
    "php",
    "ruby",
    "kotlin",
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="synapse",
        description="Live code graph with change, test and failure signals.",
    )
    commands = parser.add_subparsers(dest="command")

    hub_parser = commands.add_parser("hub", help="open the projects hub")
    hub_parser.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1")
    hub_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open a browser window",
    )

    app_parser = commands.add_parser("app", help="start or open the background application")
    app_parser.add_argument("--port", type=int, default=8765)
    app_parser.add_argument("--no-window", action="store_true")
    app_parser.add_argument("--browser", choices=("default", "edge", "chrome"), default="default")
    server_parser = commands.add_parser("_app-server", help=argparse.SUPPRESS)
    server_parser.add_argument("--port", type=int, default=8765)
    commands.add_parser("stop", help="stop the background hub")
    commands.add_parser("status", help="show background hub status")

    shortcut_parser = commands.add_parser("shortcut", help="manage desktop shortcuts")
    shortcut_commands = shortcut_parser.add_subparsers(dest="shortcut_command", required=True)
    shortcut_install = shortcut_commands.add_parser("install")
    shortcut_install.add_argument("--autostart", action="store_true")
    shortcut_commands.add_parser("remove")

    add_parser = commands.add_parser("add", help="register a project without serving")
    add_parser.add_argument("path", help="repository root to register")
    add_parser.add_argument("--add-anyway", action="store_true", help="confirm a folder warning")

    index_parser = commands.add_parser("index", help="index a repository into its state dir")
    index_parser.add_argument("path", help="repository root to observe")
    index_parser.add_argument("--state-dir", default=None, help="override the state directory")

    serve_parser = commands.add_parser("serve", help="index, then serve the graph UI")
    serve_parser.add_argument("path", help="repository root to observe")
    serve_parser.add_argument("--state-dir", default=None, help="override the state directory")
    serve_parser.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1")
    serve_parser.add_argument(
        "--no-index",
        action="store_true",
        help="serve the existing graph without indexing first",
    )
    serve_parser.add_argument(
        "--no-watch",
        action="store_true",
        help="do not watch the repository for changes",
    )

    isolate_parser = commands.add_parser("isolate", help="replay a regression in a work copy")
    isolate_parser.add_argument("path")
    isolate_parser.add_argument("problem_id")
    isolate_parser.add_argument("--state-dir", default=None)

    watch_parser = commands.add_parser("watch", help="index and stream node changes")
    watch_parser.add_argument("path", help="repository root to observe")
    watch_parser.add_argument("--state-dir", default=None, help="override the state directory")

    check_parser = commands.add_parser("check", help="check tests affected by recent changes")
    check_parser.add_argument("path", help="repository root to observe")
    check_parser.add_argument("--state-dir", default=None, help="override the state directory")
    check_parser.add_argument(
        "--since", type=int, default=None, help="start after an event sequence"
    )
    check_parser.add_argument("--json", dest="as_json", action="store_true")
    check_parser.add_argument("--timeout", type=float, default=120.0, metavar="S")

    run_parser = commands.add_parser("run", help="run an application and capture its output")
    run_parser.add_argument("--state-dir", default=None, help="override the state directory")
    run_parser.add_argument("path", help="repository root to observe")
    run_parser.add_argument("application", nargs=argparse.REMAINDER, help="command after --")

    mcp_parser = commands.add_parser("mcp", help="serve this project to a coding agent over MCP")
    mcp_parser.add_argument("path", nargs="?", default=None, help="repository root to observe")
    mcp_parser.add_argument(
        "--project",
        default=None,
        metavar="ID",
        help="use a project registered in the hub instead of a path",
    )
    mcp_parser.add_argument("--state-dir", default=None, help="override the state directory")

    bench_parser = commands.add_parser("bench", help="measure localization with seeded bugs")
    bench_parser.add_argument("path", help="repository root to observe")
    bench_parser.add_argument("--scope", default=None, help="POSIX path prefix to mutate")
    bench_parser.add_argument("--tests", nargs="+", default=[], help="pytest paths or node IDs")
    bench_parser.add_argument("--max-mutants", type=int, default=None)
    bench_parser.add_argument("--seed", type=int, default=0)
    bench_parser.add_argument(
        "--include-uncovered", action="store_true", help="sample uncovered sites too"
    )
    bench_parser.add_argument("--state-dir", default=None, help="override the state directory")
    bench_parser.add_argument("--diagnose", action="store_true", help="diagnose detected mutants")
    bench_parser.add_argument(
        "--diagnose-mode",
        choices=("single", "pair", "pair_arbiter", "panel", "compare", "consensus"),
        default="consensus",
    )
    bench_parser.add_argument("--yes", action="store_true", help="allow more than 20 model calls")

    doctor_parser = commands.add_parser("doctor", help="check local project prerequisites")
    doctor_parser.add_argument("path", nargs="?", default=".")
    doctor_parser.add_argument("--state-dir", default=None)
    doctor_parser.add_argument("--json", dest="as_json", action="store_true")
    doctor_parser.add_argument("--online", action="store_true")

    diagnose_parser = commands.add_parser(
        "diagnose", help="diagnose failing tests with configured models"
    )
    diagnose_parser.add_argument("path", help="repository root to observe")
    diagnose_parser.add_argument("--state-dir", default=None)
    diagnose_parser.add_argument("--json", action="store_true", dest="as_json")
    diagnose_parser.add_argument("--keep-work", action="store_true")
    diagnose_parser.add_argument("--mode", choices=("single", "pair", "pair_arbiter", "panel"))
    diagnose_parser.add_argument("--model-a", help="centrally configured model for role A")
    diagnose_parser.add_argument("--model-b", help="centrally configured model for role B")
    diagnose_parser.add_argument(
        "--model-arbiter",
        "--model-referee",
        dest="model_arbiter",
        help="centrally configured model for the referee or third role",
    )

    llm_parser = commands.add_parser("llm", help="inspect or test configured model providers")
    llm_commands = llm_parser.add_subparsers(dest="llm_command", required=True)
    llm_commands.add_parser("list", help="list providers without exposing keys")
    llm_test = llm_commands.add_parser("test", help="test one configured provider")
    llm_test.add_argument("provider")

    grammars_parser = commands.add_parser("grammars", help="manage tree-sitter grammars")
    grammars_commands = grammars_parser.add_subparsers(dest="grammars_command", required=True)
    grammars_commands.add_parser("list", help="list the grammars present locally")
    fetch_parser = grammars_commands.add_parser("fetch", help="download grammars once")
    fetch_parser.add_argument("languages", nargs="*", help="languages to download")

    return parser


def _state_dir(root: Path, override: str | None) -> Path:
    return Path(override) if override else paths.default_state_dir(root)


def _require_directory(value: str) -> Path | None:
    root = Path(value)
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return None
    return root


def _index(root: Path, state_dir: Path) -> int:
    summary = Indexer(root, state_dir).index()
    print(summary.model_dump_json())
    print(f"state: {state_dir}", file=sys.stderr)
    return 0


def _print_changes(changes: list[NodeChange]) -> None:
    """Print one JSON line per change, for ``synapse watch``."""
    for change in changes:
        print(change.model_dump_json(), flush=True)


def _serve(root: Path, state_dir: Path, port: int, index_first: bool, watch: bool) -> int:
    if index_first:
        Indexer(root, state_dir).index()
    live = LiveIndexer(root, state_dir, on_changes=_print_changes) if watch else None
    app = create_app(root, state_dir, live, allowed_hosts=["127.0.0.1", "localhost"])
    uvicorn.run(app, host="127.0.0.1", port=port)
    return 0


def _watch(root: Path, state_dir: Path) -> int:
    summary = Indexer(root, state_dir).index()
    print(summary.model_dump_json(), file=sys.stderr)
    live = LiveIndexer(root, state_dir, on_changes=_print_changes)
    idle = threading.Event()
    try:
        live.start()
        while not idle.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        live.stop()
    return 0


def _mcp(root: Path, state_dir: Path) -> int:
    """Index incrementally, then serve the MCP protocol on stdin/stdout; logs go to stderr."""
    from encomm_synapse.mcp_server import create_mcp_server

    summary = Indexer(root, state_dir).index()
    print(f"indexed {summary.files} files into {state_dir}", file=sys.stderr)
    create_mcp_server(root, state_dir, enable_gate=True).run("stdio")
    return 0


def _registered_root(project_id: str) -> Path | None:
    """Return the path of the registered project ``project_id``, or None."""
    try:
        project = ProjectRegistry(paths.default_config_dir()).get(project_id)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    if project is None:
        print(f"error: unknown project: {project_id}", file=sys.stderr)
        return None
    return Path(project.path)


def _hub(port: int, open_browser: bool) -> int:
    app = create_hub_app(
        paths.default_config_dir(), request_shutdown=lambda: setattr(server, "should_exit", True)
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port))
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    server.run()
    return 0


def _add(path: Path, *, confirmed: bool = False) -> int:
    from encomm_synapse.project_safety import inspect_folder

    registry = ProjectRegistry(paths.default_config_dir())
    try:
        resolved = path.expanduser().resolve()
        warning = inspect_folder(resolved, registry.config_dir)
        if warning is not None and (not warning.confirmable or not confirmed):
            print("error: " + warning.message, file=sys.stderr)
            return 2
        project = registry.add(resolved)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(project.model_dump_json())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        return _hub(8765, True)

    if args.command in ("app", "_app-server", "stop", "status"):
        from encomm_synapse import app_launcher

        if args.command == "app":
            return app_launcher.launch(args.port, args.no_window, args.browser)
        if args.command == "_app-server":
            return app_launcher.serve(args.port)
        if args.command == "stop":
            return app_launcher.stop()
        return app_launcher.status()

    if args.command == "shortcut":
        from encomm_synapse import shortcut

        return (
            shortcut.install(args.autostart)
            if args.shortcut_command == "install"
            else shortcut.remove()
        )

    if args.command == "hub":
        return _hub(args.port, not args.no_browser)

    if args.command == "add":
        return _add(Path(args.path), confirmed=args.add_anyway)

    if args.command == "index":
        root = _require_directory(args.path)
        if root is None:
            return 2
        return _index(root, _state_dir(root, args.state_dir))

    if args.command == "serve":
        root = _require_directory(args.path)
        if root is None:
            return 2
        return _serve(
            root,
            _state_dir(root, args.state_dir),
            args.port,
            not args.no_index,
            not args.no_watch,
        )

    if args.command == "isolate":
        from encomm_synapse.isolate import isolate
        from encomm_synapse.llm.config import load_config as load_llm_config
        from encomm_synapse.llm.config import redact, secrets
        from encomm_synapse.runner.run import RunBusyError

        root = _require_directory(args.path)
        if root is None:
            return 2
        try:
            result = isolate(root, _state_dir(root, args.state_dir), args.problem_id)
        except (OSError, RuntimeError, ValueError, RunBusyError) as exc:
            try:
                message = redact(str(exc), secrets(load_llm_config()))
            except (OSError, ValueError):
                message = "isolation could not complete"
            print(f"error: {message}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["proven"] else 1

    if args.command == "watch":
        root = _require_directory(args.path)
        if root is None:
            return 2
        return _watch(root, _state_dir(root, args.state_dir))

    if args.command == "run":
        from encomm_synapse.live.runtime import RuntimeService

        root = _require_directory(args.path)
        if root is None:
            return 2
        command = list(args.application)
        if command and command[0] == "--":
            command.pop(0)
        try:
            return RuntimeService(root, _state_dir(root, args.state_dir)).launch(command, echo=True)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.command == "check":
        from encomm_synapse.check import check

        root = _require_directory(args.path)
        if root is None:
            return 2
        result = check(root, _state_dir(root, args.state_dir), args.since, args.timeout)
        if args.as_json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result["verdict"])
            if result.get("reason"):
                print(result["reason"])
            for warning in result.get("warnings", []):
                print(f"warning: {warning['message']}: {warning['node_id']}")
            for runtime in result.get("runtime_errors", []):
                print(f"runtime: {runtime['exception_type']}: {runtime['message']}")
            for problem in result.get("problems", []):
                print(f"{problem['kind']}: {problem['root_node'] or problem['id']}")
                for failure in problem["tests"]:
                    print(f"  {failure['test_id']}")
                proven = problem.get("proven_culprit")
                if proven:
                    print("Proven culprit:")
                    print(proven.get("diff", ""))
                change = problem.get("culprit_change")
                if change:
                    print(f"  changed: {change['id']} (event {change['seq']})")
                    print(change.get("diff", ""))
        return {"clean": 0, "broken": 1, "unknown": 2}[result["verdict"]]

    if args.command == "mcp":
        if args.project is not None:
            root = _registered_root(args.project)
        elif args.path is not None:
            root = _require_directory(args.path)
        else:
            print("error: give a path or --project <id>", file=sys.stderr)
            return 2
        if root is None:
            return 2
        return _mcp(root, _state_dir(root, args.state_dir))

    if args.command == "bench":
        from encomm_synapse.bench import run_benchmark, summary_lines

        root = _require_directory(args.path)
        if root is None:
            return 2
        try:
            report = run_benchmark(
                root,
                _state_dir(root, args.state_dir),
                max_mutants=args.max_mutants,
                seed=args.seed,
                scope=args.scope,
                test_paths=args.tests,
                include_uncovered=args.include_uncovered,
                diagnose=args.diagnose,
                diagnose_mode=args.diagnose_mode,
                yes=args.yes,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for line in summary_lines(report.summary):
            print(line)
        print(f"sampling: {'including uncovered' if report.include_uncovered else 'covered only'}")
        print(f"uncovered sites dropped: {report.uncovered_dropped}")
        if report.diagnosis is not None:
            print("diagnosis: " + json.dumps(report.diagnosis["modes"], ensure_ascii=False))
            if report.diagnosis["comparison"]:
                print(
                    "comparison: " + json.dumps(report.diagnosis["comparison"], ensure_ascii=False)
                )
        print(f"report: {report.report_dir}")
        return 0

    if args.command == "doctor":
        from encomm_synapse.doctor import inspect, missing

        root = _require_directory(args.path)
        if root is None:
            return 1
        doctor_report = inspect(root, _state_dir(root, args.state_dir), online=args.online)
        if args.as_json:
            print(json.dumps(doctor_report, ensure_ascii=False))
        else:
            for key, value in doctor_report.items():
                if key == "mcp":
                    for agent, command in value.items():
                        print(f"\n{agent}:\n{command}")
                else:
                    print(f"{key}: {json.dumps(value, ensure_ascii=False)}")
        return int(missing(doctor_report))

    if args.command == "diagnose":
        from encomm_synapse.analysis import current_test_state
        from encomm_synapse.diagnosis.consensus import diagnose
        from encomm_synapse.llm.config import LlmConfig, load_config, redact, secrets, select_mode
        from encomm_synapse.llm.project_ai import resolve_project_ai
        from encomm_synapse.runner.run import TestRunner

        root = _require_directory(args.path)
        if root is None:
            return 2
        state = _state_dir(root, args.state_dir)
        resolved_root = root.resolve()
        if state.resolve().is_relative_to(resolved_root):
            print("error: diagnosis state directory must be outside the target", file=sys.stderr)
            return 1
        if paths.default_config_dir().resolve().is_relative_to(resolved_root):
            print("error: LLM configuration directory must be outside the target", file=sys.stderr)
            return 1
        try:
            config, _ = resolve_project_ai(load_config(), state)
            if any((args.model_a, args.model_b, args.model_arbiter)):
                values = config.model_dump()
                roles = dict(values["roles"])
                for role, name in (
                    ("a", args.model_a),
                    ("b", args.model_b),
                    ("arbiter", args.model_arbiter),
                ):
                    if name is not None:
                        roles[role] = name
                values["roles"] = roles
                config = LlmConfig.model_validate(values)
            select_mode(config, args.mode)
        except (OSError, ValueError):
            print("error: invalid LLM configuration", file=sys.stderr)
            return 1
        if not config.roles.a:
            print("error: roles.a must name a configured provider", file=sys.stderr)
            return 1
        try:
            Indexer(root, state).index()
            if not current_test_state(state).failures:
                TestRunner(root, state, excluded_env_values=secrets(config)).run(
                    trigger="diagnosis-baseline"
                )
            result = diagnose(root, state, config, keep_work=args.keep_work, mode=args.mode)
        except (OSError, RuntimeError, ValueError) as exc:
            print("error: " + redact(str(exc), secrets(config)), file=sys.stderr)
            return 1
        if args.as_json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(f"status: {result['status']}")
            print(f"root cause: {result['root_cause_node']}")
            print(f"explanation: {result['explanation']}")
            for answer in result["answers"]:
                print(f"round {answer['round']} {answer['role']}: {answer.get('verdict')}")
            print(f"patch: {result['patch_path'] or 'none'}")
        return 0

    if args.command == "llm":
        from encomm_synapse.llm.client import LlmError, complete
        from encomm_synapse.llm.config import load_config, public_config

        try:
            config = load_config()
        except (OSError, ValueError):
            print("error: invalid LLM configuration", file=sys.stderr)
            return 1
        if args.llm_command == "list":
            print(json.dumps(public_config(config), ensure_ascii=False))
            return 0
        provider = config.providers.get(args.provider)
        if provider is None:
            print("error: unknown provider", file=sys.stderr)
            return 1
        try:
            complete(provider, "Reply briefly.", "Say OK.", config.timeout_s)
        except LlmError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print("ok")
        return 0

    if args.command == "grammars":
        if args.grammars_command == "list":
            for lang in sorted(languages.downloaded_languages()):
                print(lang)
            return 0
        names = args.languages or list(DEFAULT_GRAMMARS)
        tslp.download(names)
        return 0

    parser.print_usage(sys.stderr)
    return 2
