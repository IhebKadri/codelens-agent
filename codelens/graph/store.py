"""Persistent, query-friendly wrapper around the code graph."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from typing import Any, Iterable

import networkx as nx

from .build import build_graph

GRAPH_FILENAME = "graph.json"
MAX_DEPENDENTS = 200
MAX_TRACE_PATHS = 20


def _sort_key(attrs: dict[str, Any]) -> tuple[Any, ...]:
    return (
        str(attrs.get("file", "")),
        int(attrs.get("start_line", 0) or 0),
        str(attrs.get("name", "")),
        str(attrs.get("id", "")),
    )


def _id_sort_key(node_id: str, graph: nx.DiGraph) -> tuple[Any, ...]:
    return _sort_key(dict(graph.nodes[node_id])) if node_id in graph else (node_id, 0, "", "")


class GraphStore:
    """A graph plus the repository location needed to read source on demand."""

    def __init__(
        self,
        graph: nx.DiGraph,
        repo_path: str | Path,
        config: Any = None,
    ) -> None:
        self._graph = graph if isinstance(graph, nx.DiGraph) else nx.DiGraph(graph)
        self.repo_path = str(repo_path)
        self.config = config
        self.repo_name = str(
            self._graph.graph.get("repo") or Path(self.repo_path).name or ""
        )
        self.parse_errors: list[dict[str, Any]] = list(
            self._graph.graph.get("parse_errors", [])
        )

    @classmethod
    def build(cls, repo_path: str | Path, config: Any = None) -> "GraphStore":
        graph = build_graph(repo_path, config)
        return cls(graph, repo_path, config)

    @classmethod
    def load(cls, path: str | Path) -> "GraphStore":
        target = Path(path)
        if target.is_dir():
            target = target / GRAPH_FILENAME
        with target.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        graph = nx.DiGraph()
        for item in data.get("nodes", []):
            attrs = dict(item)
            node_id = str(attrs.get("id", ""))
            if node_id:
                attrs["id"] = node_id
                graph.add_node(node_id, **attrs)
        for item in data.get("edges", []):
            u = str(item.get("u", ""))
            v = str(item.get("v", ""))
            kind = str(item.get("kind", ""))
            if u in graph and v in graph:
                graph.add_edge(u, v, kind=kind)
        for key in ("repo", "repo_path", "parse_errors", "parse_error_count"):
            if key in data:
                graph.graph[key] = data[key]
        repo_path = str(
            data.get("repo_path")
            or graph.graph.get("repo_path")
            or target.parent
        )
        return cls(graph, repo_path, None)

    def save(self, path: str | Path) -> None:
        target = Path(path)
        if target.is_dir() or not target.suffix:
            target = target / GRAPH_FILENAME
        target.parent.mkdir(parents=True, exist_ok=True)
        nodes = [dict(attrs) for _, attrs in self._graph.nodes(data=True)]
        nodes.sort(key=_sort_key)
        edges = [
            {"u": u, "v": v, "kind": str(attrs.get("kind", ""))}
            for u, v, attrs in self._graph.edges(data=True)
        ]
        edges.sort(key=lambda edge: (edge["u"], edge["v"], edge["kind"]))
        payload = {
            "repo": self.repo_name,
            "repo_path": self.repo_path,
            "parse_errors": self.parse_errors,
            "parse_error_count": len(self.parse_errors),
            "nodes": nodes,
            "edges": edges,
        }
        with target.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True, ensure_ascii=False)
            handle.write("\n")

    @property
    def graph(self) -> nx.DiGraph:
        return self._graph

    def node(self, node_id: str) -> dict[str, Any]:
        attrs = self._graph.nodes.get(str(node_id))
        return dict(attrs) if attrs is not None else {}

    def nodes(self, kind: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        attrs_list = [
            dict(attrs)
            for _, attrs in self._graph.nodes(data=True)
            if kind is None or attrs.get("kind") == kind
        ]
        attrs_list.sort(key=_sort_key)
        if limit is not None:
            attrs_list = attrs_list[: max(0, int(limit))]
        return attrs_list

    def read_symbol(self, node_id: str, max_lines: int = 120) -> str:
        attrs = self.node(node_id)
        if not attrs:
            return ""
        rel = str(attrs.get("file", ""))
        if not rel:
            return ""
        source = Path(self.repo_path) / rel
        try:
            lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        start = max(1, int(attrs.get("start_line", 1) or 1))
        end = min(
            len(lines),
            int(attrs.get("end_line", start) or start),
            start + max(0, int(max_lines)) - 1,
        )
        if end < start:
            return ""
        return "\n".join(f"{number:4d}: {lines[number - 1]}" for number in range(start, end + 1))

    def _neighbours(self, node_id: str, direction: str, limit: int) -> list[str]:
        node_id = str(node_id)
        if node_id not in self._graph:
            return []
        if direction == "in":
            neighbours = [
                other
                for other in self._graph.predecessors(node_id)
                if self._graph.edges[other, node_id].get("kind") == "CALLS"
            ]
        else:
            neighbours = [
                other
                for other in self._graph.successors(node_id)
                if self._graph.edges[node_id, other].get("kind") == "CALLS"
            ]
        result = [other for other in neighbours if other in self._graph]
        result.sort(key=lambda other: _id_sort_key(other, self._graph))
        return result[: max(0, int(limit))]

    def callers(self, node_id: str, limit: int = 20) -> list[str]:
        return self._neighbours(node_id, "in", limit)

    def callees(self, node_id: str, limit: int = 20) -> list[str]:
        return self._neighbours(node_id, "out", limit)

    def find_references(self, name: str, limit: int = 20) -> list[str]:
        definitions = [
            str(attrs.get("id", ""))
            for attrs in self.nodes()
            if attrs.get("name") == name or attrs.get("qualname") == name
        ]
        refs: set[str] = set()
        for node_id in definitions:
            for other in self._graph.predecessors(node_id):
                if self._graph.edges[other, node_id].get("kind") in ("CALLS", "INHERITS", "IMPORTS"):
                    refs.add(other)
        ordered = list(dict.fromkeys(definitions))
        ordered.extend(
            sorted(refs - set(ordered), key=lambda nid: _id_sort_key(nid, self._graph))
        )
        return ordered[: max(0, int(limit))]

    def search_symbols(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        needle = str(query).strip().lower()
        if not needle:
            return []
        matches: list[tuple[tuple[int, tuple[Any, ...]], dict[str, Any]]] = []
        for attrs in self.nodes():
            name = str(attrs.get("name", "")).lower()
            qualname = str(attrs.get("qualname", "")).lower()
            haystack = f"{name} {qualname} {str(attrs.get('file', '')).lower()} {str(attrs.get('id', '')).lower()}"
            if needle not in haystack:
                continue
            score = 0 if name == needle else 1 if name.startswith(needle) else 2
            matches.append(((score, _sort_key(attrs)), attrs))
        matches.sort(key=lambda item: item[0])
        return [attrs for _, attrs in matches[: max(0, int(limit))]]

    def trace_path(self, src: str, dst: str, max_depth: int = 6) -> list[list[str]]:
        src, dst = str(src), str(dst)
        if src not in self._graph or dst not in self._graph:
            return []
        try:
            generator = nx.all_simple_paths(
                self._graph, source=src, target=dst, cutoff=max(0, int(max_depth))
            )
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return []
        paths: list[list[str]] = []
        for path in generator:
            paths.append(path)
            if len(paths) >= MAX_TRACE_PATHS:
                break
        paths.sort(key=lambda path: (len(path), path))
        return paths

    def module_of(self, node_id: str) -> str:
        node_id = str(node_id)
        attrs = self.node(node_id)
        if not attrs:
            return ""
        kind = attrs.get("kind")
        if kind == "module":
            return node_id
        if kind == "file":
            rel = str(attrs.get("file") or node_id[len("file:") :])
        else:
            rel = str(attrs.get("file", ""))
        module_id = f"module:{rel}"
        return module_id if module_id in self._graph else ""

    def subsystem_of(self, node_id: str) -> str:
        attrs = self.node(node_id)
        if not attrs:
            return ""
        rel = str(attrs.get("file", "")).replace("\\", "/").strip("/")
        parts = [part for part in rel.split("/") if part]
        if len(parts) >= 2 and parts[0] == "src":
            return "/".join(parts[:2])
        if len(parts) > 1:
            return "/".join(parts[:-1])
        return self.repo_name

    def dependents(self, node_ids: str | Iterable[str]) -> list[str]:
        if isinstance(node_ids, str):
            seeds: Iterable[str] = [node_ids]
        else:
            seeds = list(node_ids)
        queue: deque[str] = deque(str(node_id) for node_id in seeds)
        seen: set[str] = set()
        while queue and len(seen) < MAX_DEPENDENTS:
            node_id = queue.popleft()
            if node_id in seen or node_id not in self._graph:
                continue
            seen.add(node_id)
            for predecessor in self._graph.predecessors(node_id):
                if predecessor not in seen:
                    queue.append(predecessor)
        return sorted(seen, key=lambda nid: _id_sort_key(nid, self._graph))

    def changed_nodes(self, changed_paths: Iterable[str]) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {}
        for raw_path in changed_paths:
            raw = str(raw_path).replace("\\", "/")
            if raw.startswith("./"):
                raw = raw[2:]
            candidate = Path(raw)
            if candidate.is_absolute():
                try:
                    raw = candidate.relative_to(self.repo_path).as_posix()
                except ValueError:
                    raw = raw.lstrip("/")
            rel = raw.strip("/")
            module_ids: list[str] = []
            direct = f"module:{rel}"
            if direct in self._graph:
                module_ids.append(direct)
            else:
                module_ids.extend(
                    str(attrs.get("id", ""))
                    for attrs in self.nodes("module")
                    if str(attrs.get("file", "")).startswith(rel.rstrip("/") + "/")
                )
            contained: list[str] = []
            for module_id in module_ids:
                pending = [
                    child
                    for child in self._graph.successors(module_id)
                    if self._graph.edges[module_id, child].get("kind") == "CONTAINS"
                ]
                visited: set[str] = {module_id}
                while pending:
                    current = pending.pop(0)
                    if current in visited or current not in self._graph:
                        continue
                    visited.add(current)
                    attrs = self._graph.nodes[current]
                    if attrs.get("kind") in ("class", "function"):
                        contained.append(current)
                    pending.extend(
                        child
                        for child in self._graph.successors(current)
                        if self._graph.edges[current, child].get("kind") == "CONTAINS"
                    )
            ids = list(dict.fromkeys(module_ids + contained))
            if ids:
                result[rel] = ids
        return result
