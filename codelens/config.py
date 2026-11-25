"""Environment-driven configuration for the CodeLens pipeline.

The whole LLM failover chain is expressed by one environment line, for example::

    CODELENS_LLM=gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b

The order of the entries is the failover order used by
:class:`codelens.llm.client.LLMClient`.  An optional ``.env`` file in the current
working directory is parsed with a tiny ``KEY=VALUE`` reader so that no extra
dependency is required.  Values already present in ``os.environ`` always win.

No secret value is ever printed by this module; only the fact that a key is
present or absent is reported by the probe script.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

DEFAULT_LLM = "gemini/gemini-3.5-flash-lite,groq/openai/gpt-oss-120b"

# Environment variable names read by from_env(), with their documented defaults.
_INTEGRAL: dict[str, int] = {
    "CODELENS_MAX_RETRIES": 3,
    "CODELENS_RPM": 5,
    "CODELENS_TIMEOUT": 45,
    "CODELENS_COOLDOWN_WAIT": 240,
    "CODELENS_MAX_FUNCTIONS": 16,
    "CODELENS_MAX_MODULES": 10,
    "CODELENS_MAX_SUBSYSTEMS": 3,
    "CODELENS_SEED": 13,
    "CODELENS_MAX_CLAIMS_PER_DOC": 4,
    "CODELENS_MAX_AGENT_TOOL_TURNS": 2,
    "CODELENS_MAX_QA_CHUNKS": 5,
    "CODELENS_MAX_TOTAL_CALLS": 1000,
}
# Hard bounds stop a bad .env from turning into a cost or resource incident.
_BOUNDS: dict[str, tuple[int, int]] = {
    "CODELENS_MAX_RETRIES": (1, 5),
    "CODELENS_RPM": (1, 60),
    "CODELENS_TIMEOUT": (5, 120),
    "CODELENS_COOLDOWN_WAIT": (0, 300),
    "CODELENS_MAX_FUNCTIONS": (0, 50),
    "CODELENS_MAX_MODULES": (0, 100),
    "CODELENS_MAX_SUBSYSTEMS": (0, 20),
    "CODELENS_SEED": (0, 2_147_483_647),
    "CODELENS_MAX_CLAIMS_PER_DOC": (1, 8),
    "CODELENS_MAX_AGENT_TOOL_TURNS": (0, 5),
    "CODELENS_MAX_QA_CHUNKS": (1, 20),
    "CODELENS_MAX_TOTAL_CALLS": (1, 100_000),
}
_TEXT: dict[str, str] = {
    "CODELENS_CACHE_DIR": ".codelens/cache",
    "CODELENS_RUNS_DIR": "runs",
    "CODELENS_DATA_DIR": "data",
}
_DOTENV_KEYS = set(_INTEGRAL) | set(_TEXT) | {
    "CODELENS_LLM",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
}


def read_dotenv(path: str | Path = ".env") -> dict[str, str]:
    """Return the KEY=VALUE pairs of a simple dotenv file.

    Comments, blank lines, optional ``export`` prefixes and matching quotes are
    supported.  A missing or unreadable file simply yields an empty mapping.
    """

    file = Path(path)
    if not file.is_file():
        return {}
    try:
        lines = file.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return {}

    values: dict[str, str] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def parse_llm_line(value: str | None) -> list[tuple[str, str]]:
    """Parse ``provider/model,provider/model`` into a failover-ordered list."""

    entries: list[tuple[str, str]] = []
    for item in (value or "").split(","):
        item = item.strip()
        if not item or "/" not in item:
            continue
        provider, model = item.split("/", 1)
        provider, model = provider.strip().lower(), model.strip()
        if provider and model:
            entries.append((provider, model))
    # An empty/malformed setting must never disable the offline fallback.
    return entries or [("mock", "mock-v1")]


@dataclass
class Config:
    """Runtime configuration shared by every pipeline stage."""

    llm: list[tuple[str, str]] = field(default_factory=lambda: [("mock", "mock-v1")])
    cache_dir: str = ".codelens/cache"
    runs_dir: str = "runs"
    data_dir: str = "data"
    max_retries: int = 3
    rpm: int = 10
    timeout: int = 45
    cooldown_wait: int = 120
    max_functions: int = 16
    max_modules: int = 10
    max_subsystems: int = 3
    seed: int = 13
    max_claims_per_doc: int = 4
    max_agent_tool_turns: int = 2
    max_qa_chunks: int = 5
    max_total_calls: int = 1000

    @property
    def providers(self) -> list[tuple[str, str]]:
        """Alias used by callers that prefer the ``providers`` name."""

        return self.llm

    def quick(self) -> "Config":
        """Return a small copy for fast local smoke runs.

        Four documentation units (2 functions, 1 module, 1 architecture page)
        mean roughly 12 LLM calls instead of about 90 for the default run.
        Evaluation and reporting never use this mode.
        """

        return replace(
            self,
            max_functions=2,
            max_modules=1,
            max_subsystems=0,
            max_claims_per_doc=2,
        )

    def instant(self) -> "Config":
        """Return the fastest useful copy: graph plus one architecture page.

        Combined with ``use_exploration=False`` and ``use_verifier=False`` this
        costs about one LLM call (plus one per question), while interactive QA
        still reads live symbols from the deterministic graph. Evaluation and
        reporting never use this mode.
        """

        return replace(
            self,
            max_functions=0,
            max_modules=0,
            max_subsystems=0,
            max_claims_per_doc=1,
        )

    @classmethod
    def from_env(cls, dotenv: str | Path = ".env") -> "Config":
        """Build a Config from ``os.environ`` plus an optional dotenv file."""

        file_values = read_dotenv(dotenv)
        # Publish only known dotenv keys without overwriting real environment
        # variables. A cloned repository must not be able to set PYTHONPATH or
        # arbitrary provider settings just by shipping a .env file.
        for key, value in file_values.items():
            if key in _DOTENV_KEYS:
                os.environ.setdefault(key, value)

        def text(key: str, default: str) -> str:
            value = os.environ.get(key)
            return default if value is None or value == "" else value

        def number(key: str, default: int) -> int:
            raw = os.environ.get(key)
            if raw is None or raw == "":
                return default
            try:
                value = int(raw)
            except ValueError:
                return default
            lower, upper = _BOUNDS.get(key, (1, 100_000))
            return max(lower, min(upper, value))

        values: dict[str, Any] = {
            "llm": parse_llm_line(text("CODELENS_LLM", DEFAULT_LLM)),
        }
        for key, default in _TEXT.items():
            values[key[len("CODELENS_") :].lower()] = text(key, default)
        for key, default in _INTEGRAL.items():
            values[key[len("CODELENS_") :].lower()] = number(key, default)
        return cls(**values)
