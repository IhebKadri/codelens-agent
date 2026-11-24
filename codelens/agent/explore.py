"""Bottom-up exploration agent: functions -> modules -> subsystems -> architecture."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from codelens.agent.prompts import document_prompt, plan_prompt
from codelens.agent.tools import AgentTools
from codelens.models import Citation, Claim, DocUnit
from codelens.schemas import SCHEMAS

GRAPH_TOOLS = [
    "read_function",
    "find_references",
    "get_callers",
    "get_callees",
    "search_symbols",
    "trace_call_path",
]
FILE_TOOLS = ["search_files", "read_file", "search_symbols"]


class ExplorationAgent:
    """Writes citable documentation one graph node at a time."""

    def __init__(self, store: Any, llm: Any, config: Any = None):
        self.store = store
        self.llm = llm
        self.config = config
        self.tools = AgentTools(store)
        self.repo = getattr(store, "repo_name", None) or getattr(store, "repo", "repository")

    # -- node selection -------------------------------------------------
    def _incoming_calls(self, node_id: str) -> int:
        graph = getattr(self.store, "graph", None)
        if graph is None or not graph.has_node(node_id):
            return 0
        return sum(
            1 for _, _, data in graph.in_edges(node_id, data=True)
            if data.get("kind") == "CALLS"
        )

    def _function_nodes(self, limit: int) -> list[dict[str, Any]]:
        nodes = self.store.nodes(kind="function")
        def rank(node: dict[str, Any]) -> tuple[float, str]:
            name = str(node.get("name", ""))
            public = 0 if name.startswith("_") else 1
            size = min(int(node.get("end_line", 0)) - int(node.get("start_line", 0)), 80) / 40
            return -(self._incoming_calls(node["id"]) * 3 + public * 2 + size), node["id"]
        return sorted(nodes, key=rank)[:limit]

    def _module_nodes(self, limit: int) -> list[dict[str, Any]]:
        nodes = self.store.nodes(kind="module")
        def rank(node: dict[str, Any]) -> tuple[int, str]:
            graph = getattr(self.store, "graph", None)
            size = 0
            if graph is not None and graph.has_node(node["id"]):
                size = sum(
                    1 for _, _, d in graph.out_edges(node["id"], data=True)
                    if d.get("kind") == "CONTAINS"
                )
            name = PathLike.name(node.get("file", ""))
            return -size, ("" if name == "__init__.py" else name)
        return sorted(nodes, key=rank)[:limit]

    def _group_nodes(self, nodes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for node in nodes:
            try:
                key = self.store.subsystem_of(node["id"])
            except Exception:
                key = "repository"
            groups.setdefault(key or "repository", []).append(node)
        return groups

    def _synthetic_node(
        self, node_id: str, name: str, file: str, members: list[dict[str, Any]]
    ) -> dict[str, Any]:
        lines = [
            f"- {m.get('name', '')} ({m.get('kind', '')}) {m.get('file', '')}:{m.get('start_line', '')}"
            for m in members[:20]
        ]
        return {
            "id": node_id,
            "kind": "group",
            "name": name,
            "file": file,
            "qualname": name,
            "start_line": 1,
            "end_line": max(int(m.get("end_line", 1)) for m in members) if members else 1,
            "signature": name,
            "docstring": "",
            "repo": self.repo,
            "_source": "\n".join(lines),
        }

    # -- documentation of one node -------------------------------------
    def _citation(self, node: dict[str, Any]) -> dict[str, Any]:
        symbol = node["id"] if str(node["id"]).startswith(("function:", "class:")) else ""
        return {
            "file": node.get("file", ""),
            "start_line": int(node.get("start_line", 1)),
            "end_line": int(node.get("end_line", 1)),
            "symbol": symbol,
        }

    def _source_for(self, node: dict[str, Any], use_graph: bool = True) -> str:
        if node.get("_source"):
            return str(node["_source"])
        if not use_graph:
            # Graph-free ablation: read the same lines directly from the file.
            try:
                path = Path(self.store.repo_path) / str(node.get("file", ""))
                lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                start = max(int(node.get("start_line", 1)) - 1, 0)
                end = min(len(lines), int(node.get("end_line", start + 1)))
                return "\n".join(f"{i + 1:4d}: {lines[i]}" for i in range(start, end))[:4000]
            except Exception:
                return str(node.get("signature", ""))
        try:
            return self.store.read_symbol(node["id"], max_lines=70)
        except Exception:
            return str(node.get("signature", ""))

    def _related(self, node: dict[str, Any], use_graph: bool) -> list[dict[str, str]]:
        if not use_graph or node.get("kind") == "group":
            return []
        out: list[dict[str, str]] = []
        for relation, ids in (
            ("caller", self.store.callers(node["id"], limit=2)),
            ("callee", self.store.callees(node["id"], limit=2)),
        ):
            for other in ids:
                try:
                    snippet = self.store.read_symbol(other, max_lines=12)[:300]
                except Exception:
                    snippet = ""
                out.append({"relation": relation, "name": other, "source": snippet})
        return out

    def document_unit(
        self,
        node: dict[str, Any],
        kind: str,
        *,
        use_graph: bool = True,
        use_exploration: bool = True,
        config_name: str = "full",
    ) -> DocUnit:
        source = self._source_for(node, use_graph=use_graph)
        citation = self._citation(node)
        observations: list[str] = []
        tool_calls: list[str] = []

        if use_exploration:
            available = GRAPH_TOOLS if use_graph else FILE_TOOLS
            plan = self.llm.generate(
                plan_prompt(str(node.get("qualname", node.get("name", ""))), kind, source, available),
                schema=SCHEMAS["explore_plan"],
                stage="exploration",
                tag=str(node["id"]),
            )
            tools = plan.get("tools", []) if isinstance(plan, dict) else []
            for action in tools[:2]:
                if not isinstance(action, dict):
                    continue
                name = str(action.get("name", ""))
                argument = str(action.get("argument", "")) or str(node.get("name", ""))
                if name not in available:
                    continue
                result = self.tools.run(name, argument)
                tool_calls.append(f"{name}({argument})")
                observations.append(f"[{name}] {result}")

        if observations:
            source = source + "\n\nTOOL OBSERVATIONS:\n" + "\n".join(observations)

        prompt = document_prompt(
            str(node.get("qualname", node.get("name", ""))),
            kind,
            self.repo,
            source,
            citation,
            self._related(node, use_graph),
        )
        response = self.llm.generate(
            prompt,
            schema=SCHEMAS["write_doc"],
            stage="documentation",
            tag=str(node["id"]),
        )
        if not isinstance(response, dict):
            response = {"summary": str(response), "claims": []}

        max_claims = getattr(self.config, "max_claims_per_doc", 4) if self.config else 4
        claims: list[Claim] = []
        raw_claims = response.get("claims", [])
        for i, raw in enumerate(raw_claims[:max_claims]):
            if not isinstance(raw, dict):
                continue
            cites = [Citation.from_dict(c) for c in raw.get("citations", []) if isinstance(c, dict)]
            if not cites:
                cites = [Citation(**citation)]
            claims.append(
                Claim(
                    id=f"{node['id']}#c{i+1}",
                    text=str(raw.get("text", "")),
                    kind=str(raw.get("kind", "purpose")),
                    citations=cites,
                )
            )
        if not claims:
            claims = [
                Claim(
                    id=f"{node['id']}#c1",
                    text=str(response.get("summary", "")),
                    kind="purpose",
                    citations=[Citation(**citation)],
                )
            ]

        summary = str(response.get("summary", ""))
        text = "\n\n".join(
            [summary] + [f"- {c.text} [{' '.join(x.key() for x in c.citations)}]" for c in claims]
        )
        return DocUnit(
            id=str(node["id"]),
            kind=kind,
            repo=self.repo,
            name=str(node.get("qualname", node.get("name", ""))),
            summary=summary,
            claims=claims,
            citations=[Citation(**citation)],
            text=text,
            config=config_name,
            tool_calls=tool_calls,
        )

    def document_repo(
        self,
        max_functions: int | None = None,
        max_modules: int | None = None,
        max_subsystems: int | None = None,
        *,
        use_graph: bool = True,
        use_exploration: bool = True,
        config_name: str = "full",
        on_unit: Callable[[int, int, dict[str, Any]], None] | None = None,
    ) -> list[DocUnit]:
        cfg = self.config
        max_functions = max_functions if max_functions is not None else getattr(cfg, "max_functions", 16)
        max_modules = max_modules if max_modules is not None else getattr(cfg, "max_modules", 10)
        max_subsystems = max_subsystems if max_subsystems is not None else getattr(cfg, "max_subsystems", 3)

        docs: list[DocUnit] = []
        functions = self._function_nodes(int(max_functions))
        modules = self._module_nodes(int(max_modules))
        groups = self._group_nodes(modules)
        subsystems = list(groups.items())[: int(max_subsystems)]
        all_module_nodes = self.store.nodes(kind="module")
        total = len(functions) + len(modules) + len(subsystems) + 1

        def emit(node: dict[str, Any]) -> None:
            if on_unit is not None:
                on_unit(len(docs), total, node)

        for node in functions:
            docs.append(self.document_unit(node, "function", use_graph=use_graph,
                                           use_exploration=use_exploration, config_name=config_name))
            emit(node)
        for node in modules:
            docs.append(self.document_unit(node, "module", use_graph=use_graph,
                                           use_exploration=use_exploration, config_name=config_name))
            emit(node)

        for name, members in subsystems:
            synthetic = self._synthetic_node(f"subsystem:{name}", name.split("/")[-1],
                                             members[0].get("file", ""), members)
            docs.append(self.document_unit(synthetic, "subsystem", use_graph=False,
                                           use_exploration=use_exploration, config_name=config_name))
            emit(synthetic)

        arch = self._synthetic_node(
            f"architecture:{self.repo}", f"Architecture of {self.repo}",
            all_module_nodes[0].get("file", "") if all_module_nodes else "",
            all_module_nodes,
        )
        docs.append(self.document_unit(arch, "architecture", use_graph=False,
                                       use_exploration=use_exploration, config_name=config_name))
        emit(arch)
        return docs


class PathLike:
    """Tiny helper to avoid a pathlib dependency in ranking code."""

    @staticmethod
    def name(value: str) -> str:
        return str(value).replace("\\", "/").split("/")[-1]
