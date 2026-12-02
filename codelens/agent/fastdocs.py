"""Batched documentation for fast interactive Full runs.

The frozen evaluation keeps the one-unit-per-call agent in :mod:`explore`.
This module produces the *same* 30 documentation units, with the same graph
tools and the same claim/citation structure, but groups the LLM work into
eight calls instead of about ninety:

    1 call  - one exploration plan for every unit
    3 calls - documentation, 10 units per call
    3 calls - verification, 10 units per call (see :mod:`codelens.verify`)
    1 call  - the optional question

At the default 5 RPM that is roughly 90 seconds instead of 18 minutes.
"""

from __future__ import annotations

from typing import Any, Callable

from codelens.agent.explore import FILE_TOOLS, GRAPH_TOOLS, ExplorationAgent
from codelens.agent.prompts import batch_doc_prompt, batch_plan_prompt
from codelens.llm.batching import generate_in_chunks
from codelens.models import Citation, Claim, DocUnit
from codelens.schemas import SCHEMAS

# Free tiers cap tokens per request (Groq's default is 8,000). These budgets
# keep a ten-unit batch inside that ceiling; generate_in_chunks splits further
# if a provider still rejects a request.
_SOURCE_CHARS = 900
_DOC_BATCH = 10
_TOOL_CHARS = 250
_DOC_MAX_TOKENS = 2048
_PLAN_MAX_TOKENS = 1024


class FastExplorationAgent(ExplorationAgent):
    """Exploration with identical units but batched planner and writer calls."""

    def _selected_units(
        self,
        max_functions: int,
        max_modules: int,
        max_subsystems: int,
        use_graph: bool,
    ) -> list[tuple[dict[str, Any], str, bool]]:
        functions = self._function_nodes(max_functions)
        modules = self._module_nodes(max_modules)
        groups = self._group_nodes(modules)
        subsystems = list(groups.items())[:max_subsystems]
        all_module_nodes = self.store.nodes(kind="module")

        units: list[tuple[dict[str, Any], str, bool]] = []
        for node in functions:
            units.append((node, "function", use_graph))
        for node in modules:
            units.append((node, "module", use_graph))
        for name, members in subsystems:
            units.append(
                (
                    self._synthetic_node(
                        f"subsystem:{name}", name.split("/")[-1],
                        members[0].get("file", ""), members,
                    ),
                    "subsystem", False,
                )
            )
        units.append(
            (
                self._synthetic_node(
                    f"architecture:{self.repo}", f"Architecture of {self.repo}",
                    all_module_nodes[0].get("file", "") if all_module_nodes else "",
                    all_module_nodes,
                ),
                "architecture", False,
            )
        )
        return units

    def document_repo_fast(
        self,
        max_functions: int = 16,
        max_modules: int = 10,
        max_subsystems: int = 3,
        *,
        use_graph: bool = True,
        use_exploration: bool = True,
        config_name: str = "fast",
        doc_batch: int = _DOC_BATCH,
        on_unit: Callable[[int, int, dict[str, Any]], None] | None = None,
    ) -> list[DocUnit]:
        """Write all selected units using at most one plan and three doc calls."""

        cfg = self.config
        max_functions = max_functions if max_functions is not None else getattr(cfg, "max_functions", 16)
        max_modules = max_modules if max_modules is not None else getattr(cfg, "max_modules", 10)
        max_subsystems = max_subsystems if max_subsystems is not None else getattr(cfg, "max_subsystems", 3)

        selected = self._selected_units(
            int(max_functions), int(max_modules), int(max_subsystems), use_graph
        )
        available = GRAPH_TOOLS if use_graph else FILE_TOOLS
        prepared: list[dict[str, Any]] = []
        for node, kind, graph_source in selected:
            source = self._source_for(node, use_graph=graph_source)[:_SOURCE_CHARS]
            prepared.append(
                {
                    "id": str(node["id"]),
                    "name": str(node.get("qualname") or node.get("name", "")),
                    "kind": kind,
                    "source": source,
                    "citation": self._citation(node),
                    "available_tools": available,
                    "tool_observations": "",
                    "node": node,
                }
            )

        if use_exploration:
            plan_responses = generate_in_chunks(
                self.llm,
                prepared,
                lambda group: batch_plan_prompt(
                    [
                        {
                            "id": unit["id"],
                            "name": unit["name"],
                            "kind": unit["kind"],
                            "source": unit["source"],
                            "available_tools": unit["available_tools"],
                        }
                        for unit in group
                    ],
                    self.repo,
                ),
                schema=SCHEMAS["batch_explore_plan"],
                stage="exploration",
                tag="fast-plan",
                max_tokens=_PLAN_MAX_TOKENS,
                start_size=len(prepared),
            )
            plans: dict[str, list[dict[str, Any]]] = {}
            for _group, response in plan_responses:
                if not isinstance(response, dict):
                    continue
                for plan in response.get("plans", []):
                    if isinstance(plan, dict):
                        plans[str(plan.get("id", ""))] = plan.get("tools", [])
            for unit in prepared:
                observations: list[str] = []
                for action in plans.get(unit["id"], [])[:2]:
                    if not isinstance(action, dict):
                        continue
                    name = str(action.get("name", ""))
                    if name not in available:
                        continue
                    argument = str(action.get("argument", "")) or unit["name"]
                    try:
                        result = self.tools.run(name, argument)
                    except Exception as exc:
                        result = f"tool failed: {exc}"
                    observations.append(f"[{name}] {str(result)[:_TOOL_CHARS]}")
                unit["tool_observations"] = "\n".join(observations)

        docs: list[DocUnit] = []
        total = len(prepared)
        size = max(1, int(doc_batch))
        max_claims = int(getattr(self.config, "max_claims_per_doc", 4) or 4)
        for group, response in generate_in_chunks(
            self.llm,
            prepared,
            lambda g: batch_doc_prompt(g, self.repo),
            schema=SCHEMAS["batch_write_doc"],
            stage="documentation",
            tag="fast-docs",
            max_tokens=_DOC_MAX_TOKENS,
            start_size=size,
        ):
            written: dict[str, dict[str, Any]] = {}
            if isinstance(response, dict):
                for index, item in enumerate(response.get("docs", [])):
                    if isinstance(item, dict):
                        key = str(item.get("id", "")) or str(group[min(index, len(group) - 1)]["id"])
                        written.setdefault(key, item)
            for unit in group:
                docs.append(
                    self._make_doc(
                        unit,
                        written.get(unit["id"], {}),
                        config_name,
                        max_claims,
                    )
                )
                if on_unit is not None:
                    on_unit(len(docs), total, unit["node"])
        return docs

    def _make_doc(
        self,
        unit: dict[str, Any],
        response: dict[str, Any],
        config_name: str,
        max_claims: int,
    ) -> DocUnit:
        citation = unit["citation"]
        base = Citation(**citation)
        summary = str(response.get("summary", "")) or f"{unit['name']} {unit['kind']}."
        claims: list[Claim] = []
        raw_claims = response.get("claims", [])
        for index, raw in enumerate(raw_claims[:max_claims]):
            if not isinstance(raw, dict):
                continue
            cites = [
                Citation.from_dict(item)
                for item in raw.get("citations", [])
                if isinstance(item, dict)
            ] or [base]
            claims.append(
                Claim(
                    id=f"{unit['id']}#c{index + 1}",
                    text=str(raw.get("text", "")),
                    kind=str(raw.get("kind", "purpose")),
                    citations=cites,
                )
            )
        if not claims:
            claims = [Claim(id=f"{unit['id']}#c1", text=summary, kind="purpose", citations=[base])]
        text = "\n\n".join(
            [summary]
            + [f"- {c.text} [{' '.join(x.key() for x in c.citations)}]" for c in claims]
        )
        return DocUnit(
            id=unit["id"],
            kind=unit["kind"],
            repo=self.repo,
            name=unit["name"],
            summary=summary,
            claims=claims,
            citations=[base],
            text=text,
            config=config_name,
            tool_calls=[line.split("]")[0] + "]" for line in unit["tool_observations"].splitlines() if "]" in line],
        )
