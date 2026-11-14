"""Command line interface: ``synapse index``, ``synapse serve`` and ``synapse grammars``."""

from __future__ import annotations

import argparse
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

    add_parser = commands.add_parser("add", help="register a project without serving")
    add_parser.add_argument("path", help="repository root to register")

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

    watch_parser = commands.add_parser("watch", help="index and stream node changes")
    watch_parser.add_argument("path", help="repository root to observe")
    watch_parser.add_argument("--state-dir", default=None, help="override the state directory")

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


def _hub(port: int, open_browser: bool) -> int:
    app = create_hub_app(paths.default_config_dir())
    if open_browser:
        webbrowser.open(f"http://127.0.0.1:{port}/")
    uvicorn.run(app, host="127.0.0.1", port=port)
    return 0


def _add(path: Path) -> int:
    registry = ProjectRegistry(paths.default_config_dir())
    try:
        project = registry.add(path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(project.model_dump_json())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        return _hub(8765, True)

    if args.command == "hub":
        return _hub(args.port, not args.no_browser)

    if args.command == "add":
        return _add(Path(args.path))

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

    if args.command == "watch":
        root = _require_directory(args.path)
        if root is None:
            return 2
        return _watch(root, _state_dir(root, args.state_dir))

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
