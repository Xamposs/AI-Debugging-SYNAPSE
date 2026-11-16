"""Extract JavaScript HTTP calls and parameter flows through small wrappers."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

import tree_sitter as ts
import tree_sitter_language_pack as languages

from encomm_synapse.model import Node
from encomm_synapse.store import RefRecord

_VARIABLE = re.compile(r"\$\{([\w$]+)(\.method)?\}")


def extract_js(
    path: str, data: bytes, nodes: list[Node], refs: list[RefRecord]
) -> list[dict[str, Any]]:
    """Store parser-backed calls and function parameters for project-wide resolution."""
    language = languages.detect_language_from_path(path)
    if language not in {"javascript", "typescript", "tsx"}:
        return []
    if language not in languages.downloaded_languages():
        return []
    try:
        tree = languages.get_parser(language).parse(data)
    except Exception:
        return []

    def text(node: ts.Node | None) -> str:
        return data[node.start_byte : node.end_byte].decode("utf-8", "replace") if node else ""

    def walk(node: ts.Node) -> list[ts.Node]:
        result = [node]
        for child in node.named_children:
            result.extend(walk(child))
        return result

    all_nodes = walk(tree.root_node)
    declarations = [n for n in all_nodes if n.type == "variable_declarator"]
    counts = Counter(text(n.child_by_field_name("name")) for n in declarations)
    constants: dict[str, str] = {}

    def expression(node: ts.Node | None) -> str | None:
        if node is None:
            return None
        value = text(node)
        if node.type == "string":
            return value[1:-1]
        if node.type in {"identifier", "property_identifier"}:
            return constants.get(value, "${" + value + "}")
        if node.type == "parenthesized_expression" and node.named_children:
            return expression(node.named_children[0])
        if node.type == "binary_expression":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if (
                left is None
                or right is None
                or data[left.end_byte : right.start_byte].strip() != b"+"
            ):
                return None
            a, b = expression(left), expression(right)
            return a + b if a is not None and b is not None else None
        if node.type == "template_string":
            result = ""
            for child in node.named_children:
                if child.type == "string_fragment":
                    result += text(child)
                elif child.type == "template_substitution" and child.named_children:
                    part = expression(child.named_children[0])
                    if part is None:
                        return None
                    result += part
                else:
                    return None
            return result
        return None

    for _ in range(len(declarations) + 1):
        before = dict(constants)
        for decl in declarations:
            name = text(decl.child_by_field_name("name"))
            value = expression(decl.child_by_field_name("value"))
            if name and counts[name] == 1 and value is not None and not _VARIABLE.search(value):
                constants[name] = value
        if constants == before:
            break

    def object_method(node: ts.Node | None) -> str | None:
        if node is None or node.type != "object":
            return None
        for child in node.named_children:
            if child.type == "pair":
                key = text(child.child_by_field_name("key"))
                if key.strip("'\"") in {"method", "type"}:
                    return expression(child.child_by_field_name("value"))
            elif child.type == "shorthand_property_identifier" and text(child) == "method":
                return "${method}"
        return "GET"

    def object_url(node: ts.Node | None) -> str | None:
        if node is None or node.type != "object":
            return None
        for child in node.named_children:
            if (
                child.type == "pair"
                and text(child.child_by_field_name("key")).strip("'\"") == "url"
            ):
                return expression(child.child_by_field_name("value"))
        return None

    objects: dict[str, str] = {}
    for decl in declarations:
        name = text(decl.child_by_field_name("name"))
        value = object_method(decl.child_by_field_name("value"))
        if name and counts[name] == 1 and value is not None:
            objects[name] = value

    def owner(line: int) -> Node | None:
        matches = [node for node in nodes if node.start_line <= line <= node.end_line]
        return max(
            matches, key=lambda n: (n.kind != "file", n.start_line, -n.end_line), default=None
        )

    facts: list[dict[str, Any]] = []
    for node in all_nodes:
        function: ts.Node | None
        if node.type in {"function_declaration", "generator_function_declaration"}:
            name = text(node.child_by_field_name("name"))
            function = node
        elif node.type == "variable_declarator":
            function = node.child_by_field_name("value")
            if function is None or function.type not in {"arrow_function", "function_expression"}:
                continue
            name = text(node.child_by_field_name("name"))
        else:
            continue
        if function is None:
            continue
        parameters = function.child_by_field_name("parameters")
        single_parameter = function.child_by_field_name("parameter")
        node_owner = owner(node.start_point.row + 1)
        if not name or node_owner is None or (parameters is None and single_parameter is None):
            continue
        params = []
        for param in parameters.named_children if parameters is not None else [single_parameter]:
            if param is None:
                continue
            pattern = param.child_by_field_name("pattern") or param
            params.append(text(pattern) if pattern.type == "identifier" else "")
        facts.append(
            {
                "kind": "js_function",
                "name": name,
                "params": params,
                "node_id": node_owner.id,
                "path": path,
            }
        )

    indexed = {(ref.start_byte, ref.name) for ref in refs if ref.edge_kind == "calls"}
    for node in all_nodes:
        if node.type != "call_expression":
            continue
        callee, arguments = (
            node.child_by_field_name("function"),
            node.child_by_field_name("arguments"),
        )
        if callee is None or arguments is None:
            continue
        name = text(callee)
        identifier = (
            callee.named_children[-1]
            if callee.type == "member_expression" and callee.named_children
            else callee
        )
        if (identifier.start_byte, text(identifier)) not in indexed:
            continue
        line = node.start_point.row + 1
        node_owner = owner(line)
        if node_owner is None:
            continue
        args: list[dict[str, str | None]] = []
        for arg in arguments.named_children:
            value = expression(arg) or object_url(arg)
            method = object_method(arg)
            if arg.type == "identifier":
                method = objects.get(text(arg), "${" + text(arg) + ".method}")
            args.append({"value": value, "method": method})
        facts.append(
            {
                "kind": "js_invocation",
                "callee": name,
                "args": args,
                "node_id": node_owner.id,
                "path": path,
                "line": line,
            }
        )
    return facts


def resolve_js(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Resolve up to three wrapper levels, preferring functions in the same file."""
    functions = [f for f in facts if f["kind"] == "js_function"]
    invocations = [f for f in facts if f["kind"] == "js_invocation"]
    wrappers: dict[str, dict[str, Any]] = {}

    def substitute(
        value: str | None, params: list[str], args: list[dict[str, str | None]]
    ) -> str | None:
        if value is None:
            return None
        mapping = {name: args[i] for i, name in enumerate(params) if name and i < len(args)}

        def replace(match: re.Match[str]) -> str:
            arg = mapping.get(match.group(1))
            if arg is None:
                return match.group(0)
            result = arg.get("method" if match.group(2) else "value")
            return result if result is not None else ("GET" if match.group(2) else match.group(0))

        return _VARIABLE.sub(replace, value)

    def target(call: dict[str, Any]) -> tuple[str | None, str | None]:
        name, args = call["callee"], call["args"]
        if name in {"fetch", "axios", "$.ajax"} or re.fullmatch(
            r"axios\.(get|post|put|patch|delete|head|options)", name, re.I
        ):
            if not args:
                return None, None
            url = args[0]["value"]
            if name.startswith("axios."):
                method = name.split(".")[-1].upper()
            else:
                method = (args[1]["method"] if len(args) > 1 else args[0]["method"]) or "GET"
            return url, method
        candidates = [f for f in functions if f["name"] == name and f["node_id"] in wrappers]
        local = [f for f in candidates if f["path"] == call["path"]]
        candidates = local or candidates
        if len(candidates) != 1:
            return None, None
        func = candidates[0]
        wrapper = wrappers[func["node_id"]]
        return substitute(wrapper["url"], func["params"], args), substitute(
            wrapper["method"], func["params"], args
        )

    for _ in range(3):
        for func in functions:
            if func["node_id"] in wrappers:
                continue
            for call in invocations:
                if call["node_id"] != func["node_id"]:
                    continue
                url, method = target(call)
                if url and any("${" + name + "}" in url for name in func["params"] if name):
                    wrappers[func["node_id"]] = {"url": url, "method": method}
                    break

    result: list[dict[str, Any]] = []
    for call in invocations:
        url, method = target(call)
        if not url or not (url.startswith("/") or url.startswith(("http://", "https://"))):
            continue
        url = _VARIABLE.sub(
            lambda m: "?{param}" if m.group(1).lower() == "query" else "{param}", url
        )
        if method and _VARIABLE.search(method):
            method = None
        result.append(
            {
                "kind": "call",
                "url": url,
                "method": method.upper() if method else None,
                "node_id": call["node_id"],
                "path": call["path"],
                "line": call["line"],
            }
        )
    return result
