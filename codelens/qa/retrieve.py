"""Small pure-Python BM25 retriever over generated documentation chunks."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from codelens.models import Citation, DocUnit
from codelens.paths import safe_read

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_K1 = 1.5
_B = 0.75
_SNIPPET_LINES = 25
_CODE_SNIPPET_LINES = 60
_STOPWORDS = {
    "what", "which", "where", "when", "who", "why", "how", "does", "do",
    "did", "the", "and", "for", "with", "from", "that", "this", "about",
    "explain", "describe", "show", "give", "tell", "code", "function",
    "class", "module", "method", "returns", "return", "used", "use",
}


def _tokens(text: str) -> list[str]:
    """Lowercase lexical tokens, keeping underscores and hyphens."""
    return [match.group(0).lower() for match in _TOKEN_RE.finditer(text or "")]


def _as_doc(value: Any) -> Any:
    return DocUnit.from_dict(value) if isinstance(value, dict) else value


def _as_citation(value: Any) -> Citation | None:
    if isinstance(value, Citation):
        return value
    if isinstance(value, dict):
        try:
            return Citation.from_dict(value)
        except (TypeError, ValueError):
            return None
    return None


def _citations_of(doc: Any) -> list[Citation]:
    """Unique doc-level and claim-level citations, in stable order."""
    raw: list[Any] = list(getattr(doc, "citations", None) or [])
    for claim in getattr(doc, "claims", None) or []:
        raw.extend(getattr(claim, "citations", None) or [])
    result: list[Citation] = []
    seen: set[tuple[str, int, int, str]] = set()
    for item in raw:
        citation = _as_citation(item)
        if citation is None:
            continue
        key = (citation.file, citation.start_line, citation.end_line, citation.symbol)
        if key not in seen:
            seen.add(key)
            result.append(citation)
    return result


def _snippet(citation: Citation, store: Any) -> list[str]:
    """Read up to 25 source lines, preferring the symbol-node reader."""
    symbol = str(citation.symbol or "").strip()
    if symbol:
        reader = getattr(store, "read_symbol", None)
        if callable(reader):
            try:
                text = reader(symbol, max_lines=_SNIPPET_LINES)
                if isinstance(text, str):
                    lines = [
                        line.rstrip() for line in text.replace("\r\n", "\n").split("\n")
                        if line.strip()
                    ]
                    if lines:
                        return lines[:_SNIPPET_LINES]
            except Exception:
                pass

    root = getattr(store, "repo_path", None)
    if root is None or not citation.file:
        return []
    try:
        source = safe_read(root, str(citation.file)).splitlines()
    except (OSError, ValueError, TypeError):
        return []
    start = max(int(citation.start_line or 1) - 1, 0)
    end = max(int(citation.end_line or start + 1), start + 1)
    return source[start:end][:_SNIPPET_LINES]


def _chunk_for(doc: Any, store: Any) -> dict[str, Any] | None:
    """Build one searchable chunk; return ``None`` when it is empty."""
    doc_id = str(getattr(doc, "id", "") or "")
    name = str(getattr(doc, "name", "") or "")
    summary = str(getattr(doc, "summary", "") or "").strip()
    claims = list(getattr(doc, "claims", None) or [])
    citations = _citations_of(doc)

    parts: list[str] = []
    if summary:
        parts.append(f"Summary: {summary}")
    claim_texts = []
    for claim in claims:
        text = str(getattr(claim, "final_text", "") or getattr(claim, "text", "") or "").strip()
        if text:
            claim_texts.append(text)
    if claim_texts:
        parts.append("Claims: " + " ".join(claim_texts))

    if citations:
        first = citations[0]
        source = _snippet(first, store)
        if source:
            parts.append(
                f"Source ({first.file}:{first.start_line}-{first.end_line}, "
                f"symbol={first.symbol or 'none'}):\n" + "\n".join(source)
            )
    if name or doc_id:
        parts.append(f"Symbol: {name} ({doc_id})".strip())

    if not parts:
        return None
    return {
        "doc_id": doc_id or name,
        "text": "\n".join(parts),
        "citations": [
            {
                "file": str(c.file or ""),
                "start_line": int(c.start_line or 0),
                "end_line": int(c.end_line or 0),
                "symbol": str(c.symbol or ""),
            }
            for c in citations
        ],
        "score": 0.0,
    }


def retrieve_chunks(
    docs: Iterable[Any], store: Any, question: str, limit: int = 5
) -> list[dict[str, Any]]:
    """Return the ``limit`` most relevant documentation chunks for ``question``.

    Relevance is standard BM25 (k1=1.5, b=0.75) over the summary, claim texts
    and a short verbatim source snippet for each documentation unit.
    """
    if limit <= 0:
        return []
    chunks = [chunk for doc in docs if (chunk := _chunk_for(_as_doc(doc), store))]
    if not chunks:
        return []

    tokenized = [_tokens(chunk["text"]) for chunk in chunks]
    doc_count = len(chunks)
    doc_freq: dict[str, int] = defaultdict(int)
    for terms in tokenized:
        for term in set(terms):
            doc_freq[term] += 1
    avg_length = sum(len(terms) for terms in tokenized) / doc_count or 1.0
    query_terms = set(_tokens(question or ""))

    scored: list[tuple[float, int]] = []
    for index, terms in enumerate(tokenized):
        if not terms:
            continue
        term_freq = Counter(terms)
        length = len(terms)
        score = 0.0
        for term in query_terms:
            frequency = term_freq.get(term, 0)
            if not frequency or term not in doc_freq:
                continue
            idf = math.log(1.0 + (doc_count - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
            score += idf * (frequency * (_K1 + 1.0)) / (
                frequency + _K1 * (1.0 - _B + _B * length / avg_length)
            )
        scored.append((score, index))

    # Prefer genuinely matching chunks; if nothing matches lexically, still
    # hand the answer stage some context rather than an empty prompt.
    relevant = [item for item in scored if item[0] > 0.0]
    selected = relevant or scored
    selected.sort(key=lambda item: (-item[0], item[1]))
    return [
        {**chunks[index], "score": score}
        for score, index in selected[:limit]
    ]


def retrieve_code_chunks(
    store: Any, question: str, limit: int = 3
) -> list[dict[str, Any]]:
    """Find live graph symbols mentioned in a question and read their source.

    This complements :func:`retrieve_chunks`: documentation may cover only a
    subset of a repository, while the graph still knows every indexed symbol.
    Evaluation calls do not use this function; the interactive UI does.
    """

    if limit <= 0:
        return []
    searcher = getattr(store, "search_symbols", None)
    if not callable(searcher):
        return []

    terms = [
        token for token in _tokens(question)
        if len(token) > 2 and token not in _STOPWORDS
    ][:6]
    if not terms:
        return []

    chunks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for term in terms:
        try:
            matches = searcher(term, limit=3)
        except Exception:
            continue
        for attrs in matches or []:
            if not isinstance(attrs, dict):
                continue
            node_id = str(attrs.get("id", "") or "")
            if not node_id or node_id in seen:
                continue
            seen.add(node_id)
            file_name = str(attrs.get("file", "") or "")
            start = max(1, int(attrs.get("start_line", 1) or 1))
            end = max(start, int(attrs.get("end_line", start) or start))
            symbol = str(attrs.get("qualname") or attrs.get("name") or node_id)
            reader = getattr(store, "read_symbol", None)
            source = ""
            if callable(reader):
                try:
                    source = str(reader(node_id, max_lines=_CODE_SNIPPET_LINES) or "")
                except Exception:
                    source = ""
            if not source and file_name:
                root = getattr(store, "repo_path", None)
                if root is not None:
                    try:
                        lines = safe_read(root, file_name).splitlines()
                        source = "\n".join(
                            f"{number:4d}: {line}"
                            for number, line in enumerate(
                                lines[start - 1:end], start=start
                            )
                        )
                    except (OSError, ValueError, TypeError):
                        source = ""
            if not source:
                continue
            chunks.append({
                "doc_id": node_id,
                "text": (
                    f"Symbol: {symbol}\nKind: {attrs.get('kind', 'symbol')}\n"
                    f"Source ({file_name}:{start}-{end}):\n{source}"
                ),
                "citations": [{
                    "file": file_name,
                    "start_line": start,
                    "end_line": end,
                    "symbol": symbol,
                }],
                "score": 0.0,
            })
            if len(chunks) >= limit:
                return chunks
    return chunks
