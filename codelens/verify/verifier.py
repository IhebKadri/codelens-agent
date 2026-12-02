"""Verification stage.

The verifier is a *separate* LLM call from documentation generation, and it
only sees a claim plus the exact code cited by that claim. This makes the
faithfulness metric meaningful: a claim is faithful if an independent check
finds support in the lines the author pointed at.

Claims from several documentation units can be checked in one batched call
(``verify_all(..., batch_size=N)``). Each claim keeps its own id, snippet and
verdict, so the semantics are unchanged; only the number of requests drops.
The frozen evaluation always uses ``batch_size=1``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from codelens.agent.prompts import verify_prompt
from codelens.llm.batching import generate_in_chunks
from codelens.models import Citation, DocUnit
from codelens.paths import safe_read
from codelens.schemas import SCHEMAS


class Verifier:
    """Checks and rewrites the claims of every documentation unit."""

    def __init__(self, store: Any, llm: Any, snippet_chars: int = 2500):
        self.store = store
        self.llm = llm
        self.repo_path = Path(store.repo_path)
        self.snippet_chars = max(200, int(snippet_chars))

    def _snippet(self, citation: Citation, max_lines: int = 24) -> str:
        if citation.symbol:
            try:
                return str(
                    self.store.read_symbol(citation.symbol, max_lines=max_lines)
                )[: self.snippet_chars]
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
        )[: self.snippet_chars]

    @staticmethod
    def _results(response: Any) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        if isinstance(response, dict):
            for item in response.get("results", []):
                if isinstance(item, dict) and "id" in item:
                    found[str(item["id"])] = item
        return found

    @staticmethod
    def _apply(doc: DocUnit, results: dict[str, dict[str, Any]]) -> DocUnit:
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

    def verify_doc(self, doc: DocUnit) -> DocUnit:
        if not doc.claims:
            return doc
        claims = [c.to_dict() for c in doc.claims]
        snippets = {
            c.id: self._snippet(c.citations[0]) if c.citations else ""
            for c in doc.claims
        }
        response = self.llm.generate(
            verify_prompt(claims, snippets),
            schema=SCHEMAS["verify"],
            stage="verification",
            tag=doc.id,
        )
        return self._apply(doc, self._results(response))

    def verify_batch(
        self,
        docs: list[DocUnit],
        max_tokens: int = 2048,
    ) -> list[DocUnit]:
        """Check claims in one request, splitting if a provider rejects its size."""

        def prompt_for(group: list[DocUnit]) -> str:
            claims: list[dict[str, Any]] = []
            snippets: dict[str, str] = {}
            for doc in group:
                for claim in doc.claims:
                    claims.append(claim.to_dict())
                    snippets[claim.id] = (
                        self._snippet(claim.citations[0]) if claim.citations else ""
                    )
            return verify_prompt(claims, snippets)

        for group, response in generate_in_chunks(
            self.llm,
            docs,
            prompt_for,
            schema=SCHEMAS["verify"],
            stage="verification",
            tag="batch:" + ",".join(doc.id for doc in docs[:2]),
            max_tokens=max_tokens,
            start_size=len(docs),
        ):
            results = self._results(response)
            for doc in group:
                self._apply(doc, results)
        return docs

    def verify_all(
        self,
        docs: list[DocUnit],
        on_doc: Callable[[int, int, DocUnit], None] | None = None,
        batch_size: int = 1,
        max_tokens: int = 1024,
    ) -> list[DocUnit]:
        """Verify ``docs`` in order, optionally grouping them into fewer calls."""

        size = max(1, int(batch_size))
        if size == 1:
            for index, doc in enumerate(docs, start=1):
                self.verify_doc(doc)
                if on_doc is not None:
                    on_doc(index, len(docs), doc)
            return docs

        for start in range(0, len(docs), size):
            group = docs[start : start + size]
            self.verify_batch(group, max_tokens=max_tokens)
            if on_doc is not None:
                for offset, doc in enumerate(group, start=1):
                    on_doc(start + offset, len(docs), doc)
        return docs
