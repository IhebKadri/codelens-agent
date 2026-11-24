"""Verification stage.

The verifier is a *separate* LLM call from documentation generation, and it
only sees a claim plus the exact code cited by that claim. This makes the
faithfulness metric meaningful: a claim is faithful if an independent check
finds support in the lines the author pointed at.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from codelens.agent.prompts import verify_prompt
from codelens.models import Citation, DocUnit
from codelens.paths import safe_read
from codelens.schemas import SCHEMAS


class Verifier:
    """Checks and rewrites the claims of every documentation unit."""

    def __init__(self, store: Any, llm: Any):
        self.store = store
        self.llm = llm
        self.repo_path = Path(store.repo_path)

    def _snippet(self, citation: Citation, max_lines: int = 24) -> str:
        if citation.symbol:
            try:
                return self.store.read_symbol(citation.symbol, max_lines=max_lines)
            except Exception:
                pass
        try:
            text = safe_read(self.repo_path, citation.file)
        except (OSError, ValueError):
            return ""
        lines = text.splitlines()
        start = max(int(citation.start_line or 1) - 1, 0)
        end = min(len(lines), max(int(citation.end_line or 1), start + 1))
        return "\n".join(
            f"{i + 1:4d}: {lines[i]}" for i in range(start, end)
        )[:2500]

    def verify_doc(self, doc: DocUnit) -> DocUnit:
        if not doc.claims:
            return doc
        claims = [c.to_dict() for c in doc.claims]
        snippets = {c.id: self._snippet(c.citations[0]) if c.citations else "" for c in doc.claims}
        response = self.llm.generate(
            verify_prompt(claims, snippets),
            schema=SCHEMAS["verify"],
            stage="verification",
            tag=doc.id,
        )
        results: dict[str, dict[str, Any]] = {}
        if isinstance(response, dict):
            for item in response.get("results", []):
                if isinstance(item, dict) and "id" in item:
                    results[str(item["id"])] = item

        for claim in doc.claims:
            verdict = results.get(claim.id, {})
            supported = bool(verdict.get("supported", False))
            reason = str(verdict.get("reason", "no verdict returned"))
            rewrite = str(verdict.get("rewrite", "")).strip()
            claim.supported_before = supported
            claim.verdict_reason = reason
            if supported:
                claim.supported = True
            elif rewrite and len(rewrite) > 12:
                # A grounded rewrite replaces the unsupported statement. Its
                # original verdict is preserved for the initial faithfulness.
                claim.rewritten_text = rewrite
                claim.supported = True
            else:
                claim.supported = False
        return doc

    def verify_all(
        self,
        docs: list[DocUnit],
        on_doc: Callable[[int, int, DocUnit], None] | None = None,
    ) -> list[DocUnit]:
        for index, doc in enumerate(docs, start=1):
            self.verify_doc(doc)
            if on_doc is not None:
                on_doc(index, len(docs), doc)
        return docs
