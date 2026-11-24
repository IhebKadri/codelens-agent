"""Deterministic tree-sitter analysis of a Python repository.

The builder produces a :class:`networkx.DiGraph` whose nodes describe files,
modules, classes and functions.  Source text is never stored in node
attributes; callers can read symbols on demand through ``GraphStore``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any, Iterable, Iterator

import networkx as nx
import tree_sitter as ts
import tree_sitter_python as tsp

EXCLUDED_DIRS = frozenset(
    {".git", ".venv", "__pycache__", "build", "dist", "tests", "test", "docs"}
)
CONTAINS = "CONTAINS"
IMPORTS = "IMPORTS"
CALLS = "CALLS"
INHERITS = "INHERITS"

COMPOUND_WRAPPERS = frozenset(
    {
        "if_statement",
        "elif_clause",
        "else_clause",
        "try_statement",
        "except_clause",
        "except_group_clause",
        "finally_clause",
        "with_statement",
        "for_statement",
        "while_statement",
        "match_statement",
        "case_clause",
    }
)


def _text(node: ts.Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _identifier(node: ts.Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return _text(node, source).strip()


MAX_SOURCE_FILES = 2000
MAX_FILE_BYTES = 2 * 1024 * 1024


def _iter_files(repo_path: Path) -> list[tuple[str, Path]]:
    """Return a bounded, stable list of ``(relative_posix_path, path)`` pairs."""

    files: list[tuple[str, Path]] = []
    if not repo_path.is_dir():
        return files
    for path in repo_path.rglob("*.py"):
        if len(files) >= MAX_SOURCE_FILES:
            break
        try:
            rel_path = path.relative_to(repo_path)
        except ValueError:
            continue
        if any(part in EXCLUDED_DIRS for part in rel_path.parts[:-1]):
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue
        files.append((rel_path.as_posix(), path))
    files.sort(key=lambda item: item[0])
    return files


def _error_nodes(node: ts.Node) -> list[ts.Node]:
    errors: list[ts.Node] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "ERROR" or current.is_missing:
            errors.append(current)
        stack.extend(reversed(current.children))
    return errors


def _walk(node: ts.Node) -> Iterator[ts.Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.named_children))


def _header(node: ts.Node, source: bytes) -> str:
    """Return a one-line ``def``/``class`` header without its body."""
    raw = _text(node, source)
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(raw):
        char = raw[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == ":" and depth == 0:
            return " ".join(raw[: index + 1].split())
        index += 1
    return " ".join(raw.split(maxsplit=1)[:1])


def _docstring(node: ts.Node, source: bytes) -> str:
    body = node.child_by_field_name("body")
    if body is None:
        return ""
    first = next((child for child in body.named_children), None)
    if first is None or first.type != "expression_statement":
        return ""
    literal = next((child for child in first.named_children), None)
    if literal is None or "string" not in literal.type:
        return ""
    raw = _text(literal, source)
    try:
        value = ast.literal_eval(raw)
    except (SyntaxError, ValueError):
        value = raw
    return str(value).strip() if isinstance(value, str) else ""


def _is_stub(node: ts.Node, source: bytes) -> bool:
    body = node.child_by_field_name("body")
    if body is None:
        return True
    children = [child for child in body.named_children]
    if not children:
        return True
    return all(
        child.type == "expression_statement"
        and all(_text(grand, source).strip() == "..." for grand in child.named_children)
        for child in children
    )


def _iter_definitions(
    node: ts.Node, source: bytes, owner: str
) -> Iterator[tuple[ts.Node, list[str], str]]:
    """Yield definitions reachable without entering a function body."""
    for child in node.named_children:
        decorators: list[str] = []
        definition = child
        if child.type == "decorated_definition":
            definition = child.child_by_field_name("definition")
            if definition is None:
                definition = next(
                    (
                        part
                        for part in child.named_children
                        if part.type in ("function_definition", "class_definition")
                    ),
                    None,
                )
            if definition is None:
                continue
            decorators = [
                _text(part, source)
                for part in child.named_children
                if part.type == "decorator"
            ]
        if definition.type == "function_definition":
            yield definition, decorators, owner
        elif definition.type == "class_definition":
            name = _identifier(definition.child_by_field_name("name"), source)
            qual = f"{owner}.{name}" if owner else name
            yield definition, decorators, owner
            body = definition.child_by_field_name("body")
            if body is not None:
                yield from _iter_definitions(body, source, qual)
        elif child.type in COMPOUND_WRAPPERS:
            yield from _iter_definitions(child, source, owner)


def _module_dotted_names(rel: str) -> list[str]:
    stem = rel[:-3] if rel.endswith(".py") else rel
    parts = stem.split("/")
    names = [part for part in parts if part != "__init__"]
    dotted = ".".join(names)
    result = [dotted]
    if dotted.startswith("src."):
        result.append(dotted[4:])
    if parts and parts[-1] == "__init__":
        pkg = ".".join(parts[:-1])
        result.append(pkg)
        if pkg.startswith("src."):
            result.append(pkg[4:])
    if len(parts) > 1:
        result.append(parts[-1].removesuffix(".py"))
    return list(dict.fromkeys(name for name in result if name))


def _build_module_index(rels: Iterable[str]) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for rel in rels:
        for name in _module_dotted_names(rel):
            index.setdefault(name, set()).add(rel)
    return index


def _resolve_dotted(dotted: str, module_index: dict[str, set[str]]) -> set[str]:
    dotted = dotted.strip().strip(".")
    if not dotted:
        return set()
    if dotted in module_index:
        return set(module_index[dotted])
    matches: set[str] = set()
    for key, rels in module_index.items():
        if key.endswith("." + dotted):
            matches.update(rels)
    return matches


def _relative_base(rel: str, level: int) -> list[str]:
    parts = rel.split("/")
    base = parts[:-1]
    for _ in range(max(0, level - 1)):
        if base:
            base = base[:-1]
    return base


def _import_targets(
    node: ts.Node, rel: str, source: bytes, module_index: dict[str, set[str]]
) -> set[str]:
    targets: set[str] = set()
    for current in _walk(node):
        targets.update(_single_import_target(current, rel, source, module_index))
    return targets


def _single_import_target(
    node: ts.Node, rel: str, source: bytes, module_index: dict[str, set[str]]
) -> set[str]:
    targets: set[str] = set()
    if node.type == "import_statement":
        for part in node.named_children:
            target_node = part.child_by_field_name("name") if part.type == "aliased_import" else part
            target = _identifier(target_node, source)
            if target:
                targets.update(_resolve_dotted(target, module_index))
        return targets

    if node.type != "import_from_statement":
        return targets
    children = list(node.named_children)
    if not children:
        return targets
    module_node = children[0]
    imported_nodes = children[1:]
    imported_names = []
    for part in imported_nodes:
        if part.type == "aliased_import":
            part = part.child_by_field_name("name")
        if part is not None:
            imported_names.append(_identifier(part, source).strip("."))

    if module_node.type == "relative_import":
        raw = _text(module_node, source).strip()
        level = len(raw) - len(raw.lstrip("."))
        module_part = raw.lstrip(".")
        base = _relative_base(rel, level)
        if module_part:
            targets.update(_resolve_dotted(".".join(base + module_part.split(".")), module_index))
        for name in imported_names:
            if name and name != "*":
                targets.update(_resolve_dotted(".".join(base + name.split(".")), module_index))
        if not targets and not module_part and base:
            targets.update(_resolve_dotted(".".join(base), module_index))
    else:
        dotted = _identifier(module_node, source)
        targets.update(_resolve_dotted(dotted, module_index))
        for name in imported_names:
            if name and name != "*":
                targets.update(_resolve_dotted(f"{dotted}.{name}", module_index))
    return targets


def _iter_module_assignments(node: ts.Node) -> Iterator[ts.Node]:
    for child in node.named_children:
        if child.type in ("function_definition", "class_definition"):
            continue
        if child.type == "assignment":
            yield child
        yield from _iter_module_assignments(child)


def _base_names(node: ts.Node, source: bytes) -> list[str]:
    superclasses = node.child_by_field_name("superclasses")
    if superclasses is None:
        return []
    names = []
    for part in superclasses.named_children:
        text = _text(part, source).strip()
        if text:
            names.append(text.split(".")[-1].split("[")[0])
    return names


def _call_name(call: ts.Node, source: bytes) -> tuple[str, str]:
    function_node = call.child_by_field_name("function")
    if function_node is None:
        return "", ""
    if function_node.type == "attribute":
        name = _identifier(function_node.child_by_field_name("attribute"), source)
        prefix = _text(function_node.child_by_field_name("object"), source)
        return name, prefix
    return _identifier(function_node, source), ""


def _walk_calls(node: ts.Node) -> Iterator[ts.Node]:
    for child in node.named_children:
        if child.type in ("function_definition", "class_definition"):
            continue
        if child.type == "call":
            yield child
        yield from _walk_calls(child)


def _add_edge(graph: nx.DiGraph, u: str, v: str, kind: str) -> None:
    if u in graph and v in graph:
        graph.add_edge(u, v, kind=kind)


def build_graph(repo_path: str | Path, config: Any = None) -> nx.DiGraph:
    """Build and return a deterministic code graph for ``repo_path``."""
    root = Path(repo_path)
    repo_name = root.name
    graph = nx.DiGraph()
    graph.graph.update(
        {
            "repo": repo_name,
            "repo_path": str(root),
            "parse_errors": [],
            "parse_error_count": 0,
        }
    )

    language = ts.Language(tsp.language())
    parser = ts.Parser(language)
    parsed: list[tuple[str, bytes, ts.Node]] = []
    parse_errors: list[dict[str, Any]] = []
    for rel, path in _iter_files(root):
        try:
            source = path.read_bytes()
        except OSError as exc:  # pragma: no cover - filesystem dependent
            parse_errors.append({"file": rel, "error": str(exc), "count": 1})
            continue
        try:
            tree = parser.parse(source)
        except Exception as exc:  # pragma: no cover - defensive
            parse_errors.append({"file": rel, "error": str(exc), "count": 1})
            continue
        errors = _error_nodes(tree.root_node)
        if errors:
            details = sorted({_text(err, source)[:80] or err.type for err in errors})
            parse_errors.append(
                {
                    "file": rel,
                    "error": "; ".join(details[:5]),
                    "count": len(errors),
                }
            )
        parsed.append((rel, source, tree.root_node))

    graph.graph["parse_errors"] = parse_errors
    graph.graph["parse_error_count"] = len(parse_errors)
    module_index = _build_module_index(rel for rel, _, _ in parsed)

    # Indexes used for node creation and later edge resolution.
    functions_by_name: dict[str, list[str]] = {}
    functions_by_relname: dict[tuple[str, str], list[str]] = {}
    functions_by_owner: dict[tuple[str, str], list[str]] = {}
    classes_by_name: dict[str, list[str]] = {}
    classes_by_relname: dict[tuple[str, str], list[str]] = {}
    owner_of_function: dict[str, str] = {}
    bases_of_class: dict[str, list[str]] = {}
    imports_by_rel: dict[str, set[str]] = {}
    node_definitions: dict[str, tuple[str, ts.Node, bytes]] = {}
    class_ids_by_qual: dict[tuple[str, str], str] = {}
    import_edges: list[tuple[str, str]] = []
    used_ids: set[str] = set()

    def unique_id(prefix: str, rel: str, qualname: str) -> str:
        base = f"{prefix}:{rel}:{qualname}" if qualname else f"{prefix}:{rel}"
        candidate = base
        counter = 2
        while candidate in used_ids:
            candidate = f"{base}#{counter}"
            counter += 1
        used_ids.add(candidate)
        return candidate

    def base_attrs(
        node_id: str, kind: str, name: str, qualname: str, rel: str, node: ts.Node | None, source: bytes
    ) -> dict[str, Any]:
        start = node.start_point.row + 1 if node is not None else 1
        end = node.end_point.row + 1 if node is not None else 1
        return {
            "id": node_id,
            "kind": kind,
            "name": name,
            "qualname": qualname,
            "file": rel,
            "start_line": start,
            "end_line": max(start, end),
            "signature": _header(node, source) if node is not None else "",
            "docstring": _docstring(node, source) if node is not None else "",
            "repo": repo_name,
        }

    for rel, source, root_node in parsed:
        line_count = max(1, source.count(b"\n") + 1)
        file_id = f"file:{rel}"
        module_id = f"module:{rel}"
        dotted_names = _module_dotted_names(rel)
        module_name = next(
            (name for name in dotted_names if not name.startswith("src.")),
            dotted_names[0] if dotted_names else Path(rel).stem,
        )
        used_ids.update({file_id, module_id})

        graph.add_node(
            file_id,
            **base_attrs(file_id, "file", Path(rel).name, rel, rel, None, source),
        )
        graph.nodes[file_id]["end_line"] = line_count
        module_attrs = base_attrs(module_id, "module", module_name, rel, rel, None, source)
        module_attrs["end_line"] = line_count
        module_attrs["docstring"] = _docstring(root_node, source)
        module_attrs["assignments"] = []
        graph.add_node(module_id, **module_attrs)
        _add_edge(graph, file_id, module_id, CONTAINS)

        # Module-level assignments are recorded on the module node only.
        assignments: list[str] = []
        for assignment in _iter_module_assignments(root_node):
            left = assignment.child_by_field_name("left")
            if left is None:
                continue
            name = _identifier(left, source).split(".")[-1]
            if name and name not in assignments:
                assignments.append(name)
        graph.nodes[module_id]["assignments"] = assignments

        imports_by_rel[rel] = _import_targets(root_node, rel, source, module_index)
        for imported_rel in imports_by_rel[rel]:
            if imported_rel != rel:
                import_edges.append((module_id, f"module:{imported_rel}"))

        for definition, decorators, owner in _iter_definitions(root_node, source, ""):
            name = _identifier(definition.child_by_field_name("name"), source)
            if not name:
                continue
            qual = f"{owner}.{name}" if owner else name
            is_class = definition.type == "class_definition"
            kind = "class" if is_class else "function"
            node_id = unique_id(kind, rel, qual)
            attrs = base_attrs(node_id, kind, name, qual, rel, definition, source)
            attrs["decorators"] = decorators
            attrs["is_property"] = any("property" in dec for dec in decorators)
            if is_class:
                attrs["bases"] = _base_names(definition, source)
                bases_of_class[node_id] = attrs["bases"]
                classes_by_name.setdefault(name, []).append(node_id)
                classes_by_relname.setdefault((rel, name), []).append(node_id)
                class_ids_by_qual.setdefault((rel, qual), node_id)
                graph.add_node(node_id, **attrs)
                parent = class_ids_by_qual.get((rel, owner), module_id) if owner else module_id
                if parent is not None:
                    _add_edge(graph, parent, node_id, CONTAINS)
            else:
                attrs["is_stub"] = _is_stub(definition, source)
                attrs["unresolved_calls"] = []
                functions_by_name.setdefault(name, []).append(node_id)
                functions_by_relname.setdefault((rel, name), []).append(node_id)
                functions_by_owner.setdefault((rel, owner), []).append(node_id)
                owner_of_function[node_id] = owner
                node_definitions[node_id] = (rel, definition, source)
                graph.add_node(node_id, **attrs)
                parent = class_ids_by_qual.get((rel, owner), module_id) if owner else module_id
                if parent is not None:
                    _add_edge(graph, parent, node_id, CONTAINS)

    # Import edges are added once every module node exists.
    for module_id, imported_id in import_edges:
        _add_edge(graph, module_id, imported_id, IMPORTS)

    # Class inheritance.
    for class_id, bases in bases_of_class.items():
        attrs = graph.nodes[class_id]
        rel = attrs["file"]
        for base_name in bases:
            candidates: list[str] = []
            local = [
                cid
                for cid in classes_by_relname.get((rel, base_name), [])
                if cid != class_id
            ]
            if len(local) == 1:
                candidates = local
            else:
                imported = [
                    cid
                    for imported_rel in imports_by_rel.get(rel, set())
                    for cid in classes_by_relname.get((imported_rel, base_name), [])
                    if cid != class_id
                ]
                if len(imported) == 1:
                    candidates = imported
                elif len(imported) == 0 and len(classes_by_name.get(base_name, [])) == 1:
                    candidates = [
                        cid for cid in classes_by_name[base_name] if cid != class_id
                    ]
            if len(candidates) == 1:
                _add_edge(graph, class_id, candidates[0], INHERITS)

    # Function calls.
    def pick(candidates: list[str]) -> tuple[str | None, bool]:
        preferred = [cid for cid in candidates if not graph.nodes[cid].get("is_stub")]
        pool = preferred or candidates
        if len(pool) == 1:
            return pool[0], False
        return None, len(pool) > 1

    for function_id, (rel, definition, source) in node_definitions.items():
        attrs = graph.nodes[function_id]
        owner = owner_of_function[function_id]
        unresolved: set[str] = set()
        for call in _walk_calls(definition):
            name, prefix = _call_name(call, source)
            if not name:
                continue
            target, ambiguous = _resolve_call(
                name,
                rel,
                owner,
                prefix,
                graph,
                functions_by_name,
                functions_by_relname,
                functions_by_owner,
                bases_of_class,
                imports_by_rel,
                pick,
            )
            if target is not None:
                _add_edge(graph, function_id, target, CALLS)
            elif ambiguous:
                unresolved.add(name)
        attrs["unresolved_calls"] = sorted(unresolved)

    return graph


def _resolve_call(
    name: str,
    rel: str,
    owner: str,
    prefix: str,
    graph: nx.DiGraph,
    functions_by_name: dict[str, list[str]],
    functions_by_relname: dict[tuple[str, str], list[str]],
    functions_by_owner: dict[tuple[str, str], list[str]],
    bases_of_class: dict[str, list[str]],
    imports_by_rel: dict[str, set[str]],
    pick: Any,
) -> tuple[str | None, bool]:
    """Resolve one call using the documented priority order."""
    if prefix.strip().startswith("super"):
        owners: list[str] = []
        class_ids = [
            cid
            for cid, attrs in graph.nodes(data=True)
            if attrs.get("kind") == "class" and attrs.get("file") == rel and attrs.get("qualname") == owner
        ]
        for class_id in class_ids:
            for base_name in bases_of_class.get(class_id, []):
                owners.extend(
                    cid_attrs["qualname"]
                    for cid_attrs in (
                        graph.nodes[cid]
                        for cid in functions_by_owner.get((rel, base_name), [])
                    )
                    if cid_attrs.get("kind") == "function"
                )
        if owners:
            pool: list[str] = []
            for base_owner in owners:
                pool.extend(functions_by_owner.get((rel, base_owner), []))
            target, ambiguous = pick([cid for cid in pool if graph.nodes[cid].get("name") == name])
            if target is not None or ambiguous:
                return target, ambiguous

    if owner:
        target, ambiguous = pick(
            [
                cid
                for cid in functions_by_owner.get((rel, owner), [])
                if graph.nodes[cid].get("name") == name
            ]
        )
        if target is not None or ambiguous:
            return target, ambiguous

    target, ambiguous = pick(functions_by_relname.get((rel, name), []))
    if target is not None or ambiguous:
        return target, ambiguous

    imported_pool = [
        cid
        for imported_rel in imports_by_rel.get(rel, set())
        for cid in functions_by_relname.get((imported_rel, name), [])
    ]
    target, ambiguous = pick(imported_pool)
    if target is not None or ambiguous:
        return target, ambiguous

    return pick(functions_by_name.get(name, []))
