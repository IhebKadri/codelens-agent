"""Shared data structures for the CodeLens pipeline.

These classes are intentionally small and dependency-free: every stage
(analysis, exploration, verification, evaluation and UI) exchanges these
objects, so the JSON schemas in :mod:`codelens.schemas` are the only wire
format.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Citation:
    """A verifiable pointer into the analysed repository."""

    file: str
    start_line: int
    end_line: int
    symbol: str = ""

    def key(self) -> str:
        return f"{self.file}:{self.start_line}-{self.end_line}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Citation":
        return cls(
            file=str(data.get("file", "")),
            start_line=int(data.get("start_line", 0)),
            end_line=int(data.get("end_line", 0)),
            symbol=str(data.get("symbol", "")),
        )


@dataclass
class Claim:
    """One atomic, citable statement about the code."""

    id: str
    text: str
    citations: list[Citation] = field(default_factory=list)
    kind: str = "purpose"
    supported: bool | None = None
    supported_before: bool | None = None
    verdict_reason: str = ""
    rewritten_text: str = ""

    @property
    def final_text(self) -> str:
        return self.rewritten_text or self.text

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["citations"] = [c.to_dict() for c in self.citations]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Claim":
        return cls(
            id=str(data.get("id", "")),
            text=str(data.get("text", "")),
            citations=[Citation.from_dict(c) for c in data.get("citations", [])],
            kind=str(data.get("kind", "purpose")),
            supported=data.get("supported"),
            supported_before=data.get("supported_before"),
            verdict_reason=str(data.get("verdict_reason", "")),
            rewritten_text=str(data.get("rewritten_text", "")),
        )


@dataclass
class DocUnit:
    """Documentation produced for one graph node (function, module, ...)."""

    id: str
    kind: str
    repo: str
    name: str
    summary: str = ""
    claims: list[Claim] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    text: str = ""
    config: str = "full"
    tool_calls: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["claims"] = [c.to_dict() for c in self.claims]
        data["citations"] = [c.to_dict() for c in self.citations]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocUnit":
        return cls(
            id=str(data.get("id", "")),
            kind=str(data.get("kind", "")),
            repo=str(data.get("repo", "")),
            name=str(data.get("name", "")),
            summary=str(data.get("summary", "")),
            claims=[Claim.from_dict(c) for c in data.get("claims", [])],
            citations=[Citation.from_dict(c) for c in data.get("citations", [])],
            text=str(data.get("text", "")),
            config=str(data.get("config", "full")),
            tool_calls=list(data.get("tool_calls", [])),
        )

    def all_claims(self) -> list[Claim]:
        return self.claims


@dataclass
class QAAnswer:
    """Answer produced by the graph-grounded QA interface."""

    question_id: str
    question: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    config: str = "full"
    correct: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RepoSpec:
    """Pinned, reproducible open-source repository used by the evaluation."""

    name: str
    url: str
    ref: str
    commit: str
    primary: bool = False
