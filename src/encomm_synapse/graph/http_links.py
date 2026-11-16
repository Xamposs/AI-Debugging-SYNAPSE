"""Discover literal HTTP handlers and clients and connect them across languages."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from encomm_synapse.graph.js_http import extract_js, resolve_js
from encomm_synapse.model import Edge, Node
from encomm_synapse.store import RefRecord, Store

_LITERAL = r"""(?P<quote>["'`])(?P<url>.*?)(?P=quote)"""
_METHODS = "get|post|put|patch|delete|head|options"
EXTRACTOR_VERSION = "4"


def normalise(value: str) -> str:
    """Canonicalize host, query, parameters and trailing slash for route comparison."""
    value = re.sub(r"\$\{[^}]*\}", "{param}", value)
    value = re.sub(r"<[^>]+>|\{[^}]+\}|:[A-Za-z_][\w]*", "{param}", value)
    if re.match(r"^https?://", value, re.I):
        value = urlsplit(value).path
    value = value.split("?", 1)[0].split("#", 1)[0]
    return "/" + "/".join(part for part in value.split("/") if part)


def match(call: dict[str, Any], route: dict[str, Any]) -> float | None:
    cm, rm = call.get("method"), route.get("method")
    if cm and rm and cm.upper() != rm.upper():
        return None
    client, target = normalise(call["url"]), normalise(route["url"])
    cparts, rparts = client.strip("/").split("/"), target.strip("/").split("/")

    def same(left: list[str], right: list[str]) -> bool:
        return len(left) == len(right) and all(
            a == b or a == "{param}" or b == "{param}" for a, b in zip(left, right, strict=True)
        )

    if same(cparts, rparts):
        return 0.7 if "{param}" in cparts or "{param}" in rparts else 0.9
    if len(cparts) > len(rparts) and same(cparts[-len(rparts) :], rparts):
        return 0.4
    return None


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _owner(nodes: list[Node], line: int) -> Node | None:
    choices = [node for node in nodes if node.start_line <= line <= node.end_line]
    return max(
        choices,
        key=lambda node: (node.kind != "file", node.start_line, -node.end_line),
        default=None,
    )


def _following(nodes: list[Node], line: int) -> Node | None:
    choices = [
        node
        for node in nodes
        if node.kind in {"function", "method"} and line < node.start_line <= line + 8
    ]
    return min(choices, key=lambda node: node.start_line, default=None)


def extract(
    path: str, data: bytes, nodes: list[Node], refs: list[RefRecord]
) -> list[dict[str, Any]]:
    """Extract facts from indexed call-reference lines and framework annotations."""
    text = data.decode("utf-8", "replace")
    call_sites = {(ref.start_byte, ref.name) for ref in refs if ref.edge_kind == "calls"}

    def indexed(match: re.Match[str], group: str, name: str) -> bool:
        """Require the actual identifier captured by the indexer, not text on its line."""
        position = match.end(group) - len(name)
        byte_position = len(text[:position].encode("utf-8", "replace"))
        return (byte_position, name) in call_sites

    found: list[dict[str, Any]] = []

    def add(
        kind: str, url: str, method: str | None, node: Node | None, line: int, **extra: Any
    ) -> None:
        if node is not None:
            found.append(
                {
                    "kind": kind,
                    "url": url,
                    "method": method.upper() if method else None,
                    "node_id": node.id,
                    "path": path,
                    "line": line,
                    **extra,
                }
            )

    # Prefix definitions and includes are global facts so cross-file includes can be matched.
    for m in re.finditer(
        r"""(?m)\b(?P<name>\w+)\s*=\s*APIRouter\s*\([^\n)]*?prefix\s*=\s*["'](?P<prefix>[^"']*)["']""",
        text,
    ):
        found.append(
            {
                "kind": "router_prefix",
                "name": m.group("name"),
                "url": m.group("prefix"),
                "path": path,
            }
        )
    for m in re.finditer(
        r"""\.include_router\s*\(\s*(?P<name>\w+)\s*,\s*prefix\s*=\s*["'](?P<prefix>[^"']*)["']""",
        text,
    ):
        found.append(
            {"kind": "include", "name": m.group("name"), "url": m.group("prefix"), "path": path}
        )

    # Python decorators and JavaScript/Go named route handlers.
    route_re = re.compile(
        rf"""(?P<decorator>@)?(?P<receiver>[\w.]+)\.(?P<method>{_METHODS}|route|HandleFunc|MapGet|MapPost|GET|POST|PUT|DELETE)\s*\(\s*{_LITERAL}(?P<tail>[^)\n]*)""",
        re.I,
    )
    for m in route_re.finditer(text):
        line = _line(text, m.start())
        if not indexed(m, "method", m.group("method")):
            continue
        receiver, method, tail = m.group("receiver"), m.group("method"), m.group("tail")
        if receiver.lower() in {"axios", "requests", "httpx", "$"}:
            continue
        route_method: str | None = method.upper() if method.lower() in _METHODS.split("|") else None
        if method.lower().startswith("map"):
            route_method = method[3:].upper()
        methods = [route_method]
        if method.lower() == "route":
            known = re.search(r"""methods\s*=\s*\[([^]]+)\]""", tail, re.I)
            methods = re.findall(r"""["'](\w+)["']""", known.group(1)) if known else ["GET"]
        named = re.match(r"""\s*,\s*([A-Za-z_$][\w.$]*)""", tail)
        if m.group("decorator"):
            node = _following(nodes, line)
        elif named:
            name = named.group(1).split(".")[-1]
            node = next(
                (n for n in nodes if n.name == name and n.kind in {"function", "method"}), None
            )
        else:
            node = None
        for route_method in methods:
            if node is None and named:
                found.append(
                    {
                        "kind": "named_route",
                        "url": m.group("url"),
                        "method": route_method.upper() if route_method else None,
                        "handler": named.group(1).split(".")[-1],
                        "path": path,
                        "line": line,
                        "router": receiver,
                    }
                )
            else:
                add("route", m.group("url"), route_method, node, line, router=receiver)

    # Django path("...", view); named views are resolved after every file is extracted.
    for m in re.finditer(
        rf"""\b(?P<callee>path)\s*\(\s*{_LITERAL}\s*,\s*(?P<handler>[\w.]+)""", text
    ):
        line = _line(text, m.start())
        if indexed(m, "callee", "path"):
            found.append(
                {
                    "kind": "named_route",
                    "url": m.group("url"),
                    "method": None,
                    "handler": m.group("handler").split(".")[-1],
                    "path": path,
                    "line": line,
                }
            )

    # Spring and ASP.NET annotations attach to the indexed class or method they decorate.
    annotations = re.compile(
        r"""(?m)^[ \t]*(?:@(?P<java>GetMapping|PostMapping|PutMapping|DeleteMapping|"""
        r"""PatchMapping|RequestMapping)|\[(?P<dotnet>HttpGet|HttpPost|HttpPut|"""
        r"""HttpDelete|HttpPatch|Route))\b(?P<tail>[^\n]*)"""
    )
    class_prefix: dict[str, str] = {}
    methods_by_node: dict[str, dict[str, Any]] = {}
    annotation_matches = annotations.finditer(text) if Path(path).suffix in {".java", ".cs"} else []
    for m in annotation_matches:
        line = _line(text, m.start())
        url_match = re.search(r"""\(\s*(?:value\s*=\s*)?["']([^"']*)["']""", m.group("tail"))
        url = url_match.group(1) if url_match else ""
        near = [
            n
            for n in nodes
            if n.kind in {"class", "function", "method"} and line <= n.start_line <= line + 8
        ]
        containing = [n for n in nodes if n.kind == "method" and n.start_line <= line <= n.end_line]
        node = (
            max(containing, key=lambda n: n.start_line)
            if containing
            else min(near, key=lambda n: n.start_line, default=None)
        )
        if node is None:
            continue
        name = m.group("java") or m.group("dotnet")
        if node.kind == "class":
            class_prefix[node.id] = url
            continue
        method = re.sub(r"(?:Mapping|Http)", "", name, flags=re.I)
        if method.lower() in {"request", "route"}:
            method = None
            explicit = re.search(r"RequestMethod\.(\w+)", m.group("tail"), re.I)
            if explicit:
                method = explicit.group(1)
        entry = methods_by_node.setdefault(
            node.id, {"node": node, "url": "", "method": None, "line": line}
        )
        if url:
            entry["url"] = url
        if method:
            entry["method"] = method
    for entry in methods_by_node.values():
        node = entry["node"]
        parent = node.qualname.rpartition(".")[0]
        prefix = class_prefix.get(f"{path}::{parent}", "")
        add(
            "route",
            prefix.rstrip("/") + "/" + entry["url"].lstrip("/"),
            entry["method"],
            node,
            entry["line"],
            router="",
        )

    # Indexed call references limit client extraction to actual parser-discovered call sites.
    client_re = re.compile(
        rf"""(?P<callee>fetch|axios\.(?:{_METHODS})|requests\.(?:{_METHODS})|httpx\.(?:{_METHODS})|\$\.(?:ajax|get|post))\s*\(\s*{_LITERAL}(?P<tail>[^)\n]*)""",
        re.I,
    )
    for m in client_re.finditer(text):
        line = _line(text, m.start())
        callee = m.group("callee").lower()
        if not indexed(m, "callee", m.group("callee").rpartition(".")[2]):
            continue
        method = (
            callee.rpartition(".")[2].upper()
            if "." in callee and not callee.endswith(".ajax")
            else None
        )
        if callee == "fetch":
            method_match = re.search(r"""\bmethod\s*:\s*["'](\w+)["']""", m.group("tail"), re.I)
            method = method_match.group(1).upper() if method_match else "GET"
        url = m.group("url")
        if re.match(r"\s*\+", m.group("tail")):
            url = url.rstrip("/") + "/{param}"
        add("call", url, method, _owner(nodes, line), line)

    object_re = re.compile(
        r"""(?P<callee>\baxios|\$\.ajax)\s*\(\s*\{(?P<body>(?:\$\{[^}]*\}|[^}])*?)\}""",
        re.I | re.S,
    )
    for m in object_re.finditer(text):
        line = _line(text, m.start())
        if not indexed(m, "callee", m.group("callee").rpartition(".")[2]):
            continue
        url = re.search(r"""\burl\s*:\s*["'`]([^"'`]+)["'`]""", m.group("body"))
        method = re.search(r"""\b(?:method|type)\s*:\s*["'](\w+)["']""", m.group("body"), re.I)
        if url:
            add(
                "call",
                url.group(1),
                method.group(1) if method else "GET",
                _owner(nodes, line),
                line,
            )
    found.extend(extract_js(path, data, nodes, refs))
    return found


def rebuild(root: Path, store: Store, changed: set[str]) -> None:
    """Refresh facts for changed files, then rematch all current HTTP edges."""
    conn = store._db()
    files = {item.path for item in store.files()}
    version = conn.execute("SELECT value FROM meta WHERE key = 'http_extractor_version'").fetchone()
    if version is None or version[0] != EXTRACTOR_VERSION:
        conn.execute("DELETE FROM http_facts")
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('http_extractor_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (EXTRACTOR_VERSION,),
        )
    cached = {row[0] for row in conn.execute("SELECT path FROM http_facts")}
    nodes = store.nodes()
    by_path: dict[str, list[Node]] = defaultdict(list)
    refs: dict[str, list[RefRecord]] = defaultdict(list)
    for node in nodes:
        by_path[node.path].append(node)
    for ref in store.refs():
        refs[ref.path].append(ref)
    for path in sorted((changed | (files - cached)) & files):
        try:
            data = (root / path).read_bytes()
        except OSError:
            continue
        facts = extract(path, data, by_path[path], refs[path])
        conn.execute(
            "INSERT OR REPLACE INTO http_facts (path, payload) VALUES (?, ?)",
            (path, json.dumps(facts)),
        )
    for path in cached - files:
        conn.execute("DELETE FROM http_facts WHERE path = ?", (path,))
    facts = [
        item
        for row in conn.execute("SELECT payload FROM http_facts")
        for item in json.loads(row[0])
    ]
    prefixes = {(f["path"], f["name"]): f["url"] for f in facts if f["kind"] == "router_prefix"}
    includes: dict[str, list[str]] = defaultdict(list)
    for item in facts:
        if item["kind"] == "include":
            includes[item["name"]].append(item["url"])
    routes: list[dict[str, Any]] = []
    by_name: dict[str, list[Node]] = defaultdict(list)
    for node in nodes:
        if node.kind in {"function", "method"}:
            by_name[node.name].append(node)
    for fact in facts:
        if fact["kind"] == "named_route":
            for node in by_name.get(fact["handler"], []):
                router = fact.get("router", "")
                prefix = prefixes.get((fact["path"], router), "")
                for include in includes.get(router, [""]):
                    routes.append(
                        {
                            **fact,
                            "kind": "route",
                            "node_id": node.id,
                            "url": include.rstrip("/")
                            + "/"
                            + prefix.strip("/")
                            + "/"
                            + fact["url"].lstrip("/"),
                        }
                    )
        elif fact["kind"] == "route":
            router = fact.get("router", "")
            prefix = prefixes.get((fact["path"], router), "")
            for include in includes.get(router, [""]):
                routes.append(
                    {
                        **fact,
                        "url": include.rstrip("/")
                        + "/"
                        + prefix.strip("/")
                        + "/"
                        + fact["url"].lstrip("/"),
                    }
                )
    calls = [fact for fact in facts if fact["kind"] == "call"]
    for fact in resolve_js(facts):
        if not any(
            other["path"] == fact["path"]
            and other["line"] == fact["line"]
            and other["node_id"] == fact["node_id"]
            and normalise(other["url"]) == normalise(fact["url"])
            and other.get("method") == fact.get("method")
            for other in calls
        ):
            calls.append(fact)
    matched_routes: set[int] = set()
    matched_calls: set[int] = set()
    pairs: dict[tuple[str, str], float] = {}
    for i, call in enumerate(calls):
        choices = [
            (j, score)
            for j, route in enumerate(routes)
            if (score := match(call, route)) is not None
        ]
        for j, score in choices:
            matched_calls.add(i)
            matched_routes.add(j)
            key = (call["node_id"], routes[j]["node_id"])
            pairs[key] = max(pairs.get(key, 0.0), score / len(choices))
    conn.execute("DELETE FROM edges WHERE kind = 'http'")
    store.add_edges(
        Edge(src=src, dst=dst, kind="http", confidence=confidence)
        for (src, dst), confidence in pairs.items()
    )
    unmatched = {
        "routes": [r for i, r in enumerate(routes) if i not in matched_routes],
        "calls": [c for i, c in enumerate(calls) if i not in matched_calls],
    }
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('http_unmatched', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(unmatched),),
    )
    conn.commit()


def unmatched(store: Store) -> dict[str, Any]:
    row = store._db().execute("SELECT value FROM meta WHERE key = 'http_unmatched'").fetchone()
    return json.loads(row[0]) if row else {"routes": [], "calls": []}
