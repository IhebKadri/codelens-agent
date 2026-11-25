"""LLM provider adapters and the offline deterministic mock provider.

Real providers raise :class:`RateLimitError`, :class:`ProviderError` (with a
``status_code`` attribute) or :class:`TimeoutError`; the client converts those
into retries and failover.  The mock provider never touches the network and
returns schema-shaped JSON derived solely from the prompt text.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import quote

import requests
from requests import exceptions as rex

from codelens.security import redact


class ProviderError(Exception):
    """A provider-side failure with an optional HTTP status code."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        provider: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.status_code = status_code
        self.provider = provider
        self.headers = dict(headers or {})


class RateLimitError(ProviderError):
    """HTTP 429/503 (or equivalent): switch to the next provider."""


class TimeoutError(ProviderError):
    """The provider did not respond within the requested timeout."""


class BaseProvider:
    """Common behaviour for all providers."""

    name = "base"
    env_keys: tuple[str, ...] = ()

    def __init__(self, config: Any = None) -> None:
        self.config = config
        self.last_status: int | None = None
        self.last_headers: dict[str, str] = {}
        self.cooldown_until: float = 0.0  # wall-clock deadline after a 429/503
        self._secret = ""

    def has_key(self) -> bool:
        """Whether this provider can be called (mock needs no credential)."""

        return True

    def in_cooldown(self) -> bool:
        """Whether the client has temporarily parked this provider."""

        return self.cooldown_until > time.time()

    def _key(self) -> str:
        for env_key in self.env_keys:
            value = os.environ.get(env_key, "").strip()
            if value:
                self._secret = value
                return value
        return ""

    def _redact(self, message: str) -> str:
        """Remove any credential from an error string before it is surfaced."""

        text = str(message)
        if self._secret:
            text = text.replace(self._secret, "***")
            text = text.replace(quote(self._secret, safe=""), "***")
        return text

    def _request(
        self,
        url: str,
        json_body: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
    ) -> dict[str, Any]:
        try:
            response = requests.post(
                url, json=json_body, headers=headers, timeout=timeout
            )
        except rex.Timeout as exc:
            raise TimeoutError(
                self._redact(f"{self.name} timed out after {timeout}s"),
                provider=self.name,
            ) from exc
        except rex.RequestException as exc:
            raise ProviderError(
                self._redact(f"{self.name} request failed: {exc}"),
                provider=self.name,
            ) from exc

        self.last_status = int(response.status_code)
        self.last_headers = {
            str(k): str(v)
            for k, v in response.headers.items()
            if "rate" in str(k).lower() or str(k).lower() == "retry-after"
        }
        status = self.last_status
        if status in (429, 503):
            detail = ""
            try:
                detail = str(response.text)[:500]
            except (AttributeError, TypeError, ValueError):
                pass
            raise RateLimitError(
                self._redact(f"{self.name} rate limited (HTTP {status}): {redact(detail)}"),
                status_code=status,
                provider=self.name,
                headers=self.last_headers,
            )
        if status >= 400:
            detail = ""
            try:
                detail = str(response.text)[:500]
            except (AttributeError, TypeError, ValueError):
                pass
            raise ProviderError(
                self._redact(f"{self.name} returned HTTP {status}: {redact(detail)}"),
                status_code=status,
                provider=self.name,
                headers=self.last_headers,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"{self.name} returned invalid JSON",
                status_code=status,
                provider=self.name,
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                f"{self.name} returned a non-object response",
                status_code=status,
                provider=self.name,
            )
        return data

    def generate(
        self,
        prompt: str,
        model: str,
        schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int = 1024,
        timeout: float = 45,
    ) -> str:
        raise NotImplementedError


def _strip_unsupported_schema_keys(value: Any) -> Any:
    """Return the schema subset accepted by Gemini's responseSchema."""

    unsupported = {"additionalProperties", "$schema", "$defs", "definitions"}
    if isinstance(value, dict):
        return {
            key: _strip_unsupported_schema_keys(item)
            for key, item in value.items()
            if key not in unsupported
        }
    if isinstance(value, list):
        return [_strip_unsupported_schema_keys(item) for item in value]
    return value


class GeminiProvider(BaseProvider):
    """Generative Language API (Gemini) adapter."""

    name = "gemini"
    env_keys = ("GEMINI_API_KEY", "GOOGLE_API_KEY")

    def has_key(self) -> bool:
        return bool(self._key())

    def generate(
        self,
        prompt: str,
        model: str,
        schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int = 1024,
        timeout: float = 45,
    ) -> str:
        key = self._key()
        if not key:
            raise ProviderError("GEMINI_API_KEY/GOOGLE_API_KEY is not set", provider=self.name)
        generation_config: dict[str, Any] = {
            "temperature": 0.0 if temperature is None else float(temperature),
            "maxOutputTokens": int(max_tokens),
            "responseMimeType": "application/json",
        }
        if schema is not None:
            generation_config["responseSchema"] = _strip_unsupported_schema_keys(schema)
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": generation_config,
        }
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{quote(model, safe='')}:generateContent?key={quote(key, safe='')}"
        )
        data = self._request(url, body, {"Content-Type": "application/json"}, timeout)
        error = data.get("error")
        if error:
            message = error.get("message", "Gemini returned an error") if isinstance(error, dict) else str(error)
            raise ProviderError(
                self._redact(str(message)),
                status_code=self.last_status,
                provider=self.name,
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise ProviderError(
                "Gemini returned no candidates",
                status_code=self.last_status,
                provider=self.name,
            )
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict) and "text" in part
        ).strip()
        if not text:
            raise ProviderError(
                "Gemini returned an empty response",
                status_code=self.last_status,
                provider=self.name,
            )
        return text


class GroqProvider(BaseProvider):
    """Groq OpenAI-compatible chat completions adapter."""

    name = "groq"
    env_keys = ("GROQ_API_KEY",)

    def has_key(self) -> bool:
        return bool(self._key())

    def generate(
        self,
        prompt: str,
        model: str,
        schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int = 1024,
        timeout: float = 45,
    ) -> str:
        key = self._key()
        if not key:
            raise ProviderError("GROQ_API_KEY is not set", provider=self.name)
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0 if temperature is None else float(temperature),
            "max_tokens": int(max_tokens),
        }
        if schema is not None:
            body["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        data = self._request(
            "https://api.groq.com/openai/v1/chat/completions",
            body,
            headers,
            timeout,
        )
        error = data.get("error")
        if error:
            message = error.get("message", "Groq returned an error") if isinstance(error, dict) else str(error)
            raise ProviderError(
                self._redact(str(message)),
                status_code=self.last_status,
                provider=self.name,
            )
        choices = data.get("choices") or []
        if not choices:
            raise ProviderError(
                "Groq returned no choices",
                status_code=self.last_status,
                provider=self.name,
            )
        content = (choices[0].get("message") or {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise ProviderError(
                "Groq returned an empty message",
                status_code=self.last_status,
                provider=self.name,
            )
        return content.strip()


# Prompt shapes documented in codelens/agent/prompts.py.
TASK_RE = re.compile(r"TASK:\s*(\w+)")
CONTEXT_RE = re.compile(
    r"CONTEXT \(JSON\):\s*(\{.*\})\s*\n\nOUTPUT SCHEMA:", re.DOTALL
)

_CODE_STOPWORDS = {
    "def", "return", "self", "import", "from", "type", "bytes", "str", "int",
    "none", "class", "if", "else", "elif", "for", "while", "in", "not", "and",
    "or", "is", "as", "with", "try", "except", "raise", "pass", "yield",
    "lambda", "true", "false", "async", "await", "global", "nonlocal", "del",
    "assert", "break", "continue", "print", "len", "new", "old", "get", "set",
}
_TEXT_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with",
    "from", "by", "this", "that", "these", "those", "is", "are", "was", "were",
    "be", "been", "it", "its", "their", "them", "then", "than", "but", "you",
    "your", "has", "have", "had", "can", "will", "would", "should", "could",
    "about", "using", "used", "use", "value", "values", "function", "method",
    "code", "given", "based", "only", "also", "must", "may", "one", "two",
    "all", "any", "out", "via", "per", "each", "other", "more", "most", "some",
    "such", "there", "here", "where", "when", "which", "what", "does", "how",
    "why", "both", "same", "make", "makes", "made", "first", "last", "next",
    "into", "part", "parts", "implementation", "implementations", "source",
    "cited", "appear", "appears", "grounded", "purpose", "logic", "design",
}
STOPWORDS = _CODE_STOPWORDS | _TEXT_STOPWORDS


def _citation_from(context: dict[str, Any]) -> dict[str, Any]:
    raw = context.get("citation")
    if not isinstance(raw, dict):
        raw = {}
    citation: dict[str, Any] = {
        "file": str(raw.get("file", "")),
        "start_line": int(raw.get("start_line", 0) or 0),
        "end_line": int(raw.get("end_line", 0) or 0),
    }
    if raw.get("symbol"):
        citation["symbol"] = str(raw["symbol"])
    return citation


def _source_tokens(source: str, name: str) -> list[str]:
    """Pick 4-6 informative, verbatim tokens from the cited source code."""

    candidates: list[tuple[str, int]] = []
    seen: set[str] = set()

    def add(token: str, position: int) -> None:
        token = token.strip()
        lowered = token.lower()
        if (
            len(token) < 3
            or lowered in STOPWORDS
            or lowered == name.lower()
            or token in seen
        ):
            return
        seen.add(token)
        candidates.append((token, position))

    # Dotted attribute chains (hmac.compare_digest, hashlib.sha1, ...).
    for match in re.finditer(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b", source):
        add(match.group(0), match.start())

    # String literals, kept verbatim (django-concat, ".", "utf-8", ...).
    for match in re.finditer(r"(?:[rubfRUBF]{0,2})(['\"])(?:\\.|(?!\1).)*?\1", source):
        quote_char = match.group(1)
        inner = match.group(0)
        inner = inner[inner.index(quote_char) + 1 : inner.rindex(quote_char)]
        if re.fullmatch(r"[A-Za-z0-9_.+\-]{3,}", inner):
            add(inner, match.start())
        for sub in re.finditer(r"\b[A-Za-z][A-Za-z0-9_-]*[A-Za-z0-9]\b", inner):
            add(sub.group(0), match.start())

    # Plain Python identifiers (rsplit, HMACAlgorithm, _multicall, ...).
    for match in re.finditer(r"\b[A-Za-z_]\w*\b", source):
        add(match.group(0), match.start())

    ranked = sorted(candidates, key=lambda item: (-len(item[0]), item[1]))
    return [token for token, _position in ranked[:6]]


def _terms(text: str) -> list[str]:
    """Lowercase lexical terms used for overlap scoring."""

    return [
        token
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_-]*", str(text).lower())
        if token not in STOPWORDS and len(token) > 1
    ]


def _parse_mock_context(prompt: str) -> tuple[str, dict[str, Any]]:
    task_match = TASK_RE.search(prompt)
    task = task_match.group(1) if task_match else ""
    context: dict[str, Any] = {}
    context_match = CONTEXT_RE.search(prompt)
    if context_match:
        try:
            parsed = json.loads(context_match.group(1))
            if isinstance(parsed, dict):
                context = parsed
        except ValueError:
            context = {}
    return task, context


def _write_doc(context: dict[str, Any]) -> dict[str, Any]:
    name = str(context.get("name", ""))
    kind = str(context.get("kind", ""))
    source = str(context.get("source", ""))
    citation = _citation_from(context)
    place = citation.get("file") or str(context.get("file", ""))
    summary = f"{name} {kind} in {place}."

    docstring_match = re.search(r"(\"\"\"|''')(.*?)\1", source, re.DOTALL)
    if docstring_match:
        first_line = docstring_match.group(2).strip().splitlines()
        if first_line:
            summary += " " + first_line[0].strip()[:160]

    # Extractive claims: quote real source lines instead of inventing prose.
    # The offline provider deliberately behaves like a conservative extractor,
    # so every claim it writes is directly checkable against the citation.
    lines: list[str] = []
    for raw in source.splitlines():
        line = re.sub(r"^\s*\d+:\s*", "", raw).strip().strip('"\'')
        if 8 <= len(line) <= 140 and not line.startswith(("#", "from ", "import ")):
            if line not in lines:
                lines.append(line)
    tokens = _source_tokens(source, name)
    claims: list[dict[str, Any]] = []
    for i, claim_kind in enumerate(("purpose", "logic", "design")):
        detail = lines[i] if i < len(lines) else (name + " " + " ".join(tokens[:3]))
        claims.append(
            {
                "text": f"{name} {claim_kind}: {detail}",
                "kind": claim_kind,
                "citations": [dict(citation)],
            }
        )
    return {"summary": summary, "claims": claims}


def _verify(context: dict[str, Any]) -> dict[str, Any]:
    claims = context.get("claims") or []
    snippets = context.get("snippets") or {}
    results: list[dict[str, Any]] = []
    for claim in claims if isinstance(claims, list) else []:
        if not isinstance(claim, dict):
            continue
        claim_id = str(claim.get("id", ""))
        snippet = snippets.get(claim_id, "") if isinstance(snippets, dict) else ""
        snippet_text = str(snippet)
        claim_terms = set(_terms(claim.get("text", "")))
        snippet_terms = set(_terms(snippet_text))
        overlap = claim_terms & snippet_terms
        supported = bool(snippet_text.strip()) and len(overlap) >= 1
        if supported:
            shared = ", ".join(sorted(overlap)[:3])
            reason = f"claim terms occur in cited code: {shared}"
        else:
            reason = "no claim terms found in the cited code"
        results.append(
            {
                "id": claim_id,
                "supported": supported,
                "reason": reason,
                "rewrite": "",
            }
        )
    return {"results": results}


def _answer(context: dict[str, Any]) -> dict[str, Any]:
    question = str(context.get("question", ""))
    chunks = context.get("chunks") or []
    question_terms = _terms(question)

    usable_chunks = [c for c in chunks if isinstance(c, dict)] if isinstance(chunks, list) else []
    texts = [str(c.get("text", "")).lower() for c in usable_chunks]
    # Inverse chunk frequency: a term present in every chunk carries no signal.
    weights: dict[str, float] = {}
    for term in set(question_terms):
        df = sum(1 for text in texts if term in text)
        weights[term] = 1.0 / (1.0 + df)

    best_score = 0.0
    best_chunk: dict[str, Any] | None = None
    for chunk, text in zip(usable_chunks, texts):
        score = sum(weights.get(term, 0.0) for term in set(question_terms) if term in text)
        if score > best_score:
            best_score = score
            best_chunk = chunk

    if best_chunk is None or best_score <= 0:
        return {"answer": "Not found in the repository documentation.", "citations": []}

    chunk_text = str(best_chunk.get("text", ""))
    raw_sentences = [
        part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", chunk_text) if part.strip()
    ]
    sentences = raw_sentences or [chunk_text]

    def sentence_score(sentence: str) -> float:
        low = sentence.lower()
        score = sum(weights.get(term, 0.0) for term in set(question_terms) if term in low)
        if re.search(r"\b\w+\s*=|def |class |return |->|rsplit|compare_digest", low):
            score += 0.25  # prefer a concrete code line over wrapper prose
        if low.startswith(("summary:", "claims:")):
            score -= 0.4
        return score

    best_sentence = max(sentences, key=sentence_score)
    best_sentence = re.sub(r"^\s*\d+:\s*", "", best_sentence).strip()
    citations = best_chunk.get("citations") or []
    return {
        "answer": best_sentence[:240],
        "citations": [c for c in citations[:2] if isinstance(c, dict)],
    }


class MockProvider(BaseProvider):
    """Deterministic, fully offline provider used for tests and smoke runs."""

    name = "mock"

    def generate(
        self,
        prompt: str,
        model: str = "mock-v1",
        schema: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int = 1024,
        timeout: float = 45,
    ) -> str:
        task, context = _parse_mock_context(prompt)
        if task == "explore_plan":
            result: dict[str, Any] = {
                "tools": [
                    {"name": "read_function", "argument": str(context.get("symbol", ""))}
                ],
                "rationale": "inspect target source",
            }
        elif task == "write_doc":
            result = _write_doc(context)
        elif task == "batch_explore_plan":
            result = {
                "plans": [
                    {
                        "id": str(item.get("id", "")),
                        "tools": [
                            {
                                "name": "read_function",
                                "argument": str(item.get("name", "")),
                            }
                        ],
                    }
                    for item in context.get("units", [])
                    if isinstance(item, dict)
                ]
            }
        elif task == "batch_write_doc":
            docs = []
            for item in context.get("units", []):
                if not isinstance(item, dict):
                    continue
                doc = _write_doc(item)
                doc["id"] = str(item.get("id", ""))
                docs.append(doc)
            result = {"docs": docs}
        elif task == "verify":
            result = _verify(context)
        elif task == "answer":
            result = _answer(context)
        elif task == "baseline_summary":
            result = {"summary": str(context.get("text", ""))[:220]}
        else:
            result = {"ok": True}
        return json.dumps(result, ensure_ascii=False)


PROVIDERS: dict[str, type[BaseProvider]] = {
    "gemini": GeminiProvider,
    "groq": GroqProvider,
    "mock": MockProvider,
}


def build_provider(name: str, config: Any = None) -> BaseProvider:
    """Instantiate a provider by its short config name."""

    provider_class = PROVIDERS.get(str(name).strip().lower())
    if provider_class is None:
        raise ValueError(f"Unknown LLM provider: {name}")
    return provider_class(config)
