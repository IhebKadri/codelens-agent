"""Security, cost and resource guards."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from codelens.config import Config
from codelens.paths import safe_read
from codelens.security import redact


def test_safe_read_rejects_traversal_and_large_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP SECRET", encoding="utf-8")

    assert safe_read(repo, "ok.py", require_py=True) == "x = 1\n"
    with pytest.raises(ValueError):
        safe_read(repo, "../secret.txt")
    with pytest.raises(ValueError):
        safe_read(repo, str(tmp_path / "secret.txt"))
    with pytest.raises(ValueError):
        safe_read(repo, "secret.txt", require_py=True)


def test_config_clamps_numeric_environment(monkeypatch: Any) -> None:
    monkeypatch.setenv("CODELENS_RPM", "9999")
    monkeypatch.setenv("CODELENS_MAX_RETRIES", "99")
    monkeypatch.setenv("CODELENS_TIMEOUT", "0")
    config = Config.from_env(".env.missing")
    assert config.rpm == 60
    assert config.max_retries == 5
    assert config.timeout == 5


def test_dotenv_allowlist_ignores_unrelated_keys(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("CODELENS_SEED", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text("PYTHONPATH=evil\nCODELENS_SEED=7\n", encoding="utf-8")
    Config.from_env(dotenv)
    assert "PYTHONPATH" not in __import__("os").environ
    assert __import__("os").environ["CODELENS_SEED"] == "7"


def test_redact_hides_known_secrets(monkeypatch: Any) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-value")
    assert "super-secret-value" not in redact("key=super-secret-value")
    assert "[REDACTED]" in redact("key=super-secret-value")


class _OkProvider:
    name = "fake"

    def __init__(self) -> None:
        self.calls = 0
        self.cooldown_until = 0.0

    def has_key(self) -> bool:
        return True

    def generate(self, *args: Any, **kwargs: Any) -> str:
        self.calls += 1
        return '{"ok": true}'


def _fake_client(tmp_path: Path, monkeypatch: Any, max_calls: int = 10) -> Any:
    from codelens.llm.client import LLMClient

    monkeypatch.setattr(
        "codelens.llm.client.build_provider", lambda name, config: _OkProvider()
    )
    config = Config(
        llm=[("fake", "fake-v1")],
        cache_dir=str(tmp_path / "cache"),
        runs_dir=str(tmp_path / "runs"),
        max_retries=1,
        max_total_calls=max_calls,
    )
    client = LLMClient(config, stage="test")
    client.reset_call_counter()
    return client


def test_poisoned_cache_entry_is_revalidated(tmp_path: Path, monkeypatch: Any) -> None:
    client = _fake_client(tmp_path, monkeypatch)
    from codelens.llm.cache import make_cache_key

    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    key = make_cache_key("fake", "fake-v1", "prompt", schema, 0.0, 1024)
    client.cache.put(key, {"ok": "not-a-boolean"})

    result = client.generate("prompt", schema=schema)
    assert result == {"ok": True}
    assert client.calls_used() == 1


def test_process_wide_call_budget_is_enforced(tmp_path: Path, monkeypatch: Any) -> None:
    from codelens.llm.client import BudgetExceeded

    client = _fake_client(tmp_path, monkeypatch, max_calls=1)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    assert client.generate("first", schema=schema) == {"ok": True}
    with pytest.raises(BudgetExceeded):
        client.generate("second", schema=schema)


def test_agent_file_tool_cannot_leave_the_repository(tmp_path: Path) -> None:
    from codelens.agent.tools import AgentTools

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "good.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("DO NOT READ", encoding="utf-8")

    class _Store:
        repo_path = str(repo)

        def search_symbols(self, *args: Any, **kwargs: Any) -> list[str]:
            return []

    tools = AgentTools(_Store())
    result = tools.run("read_file", "../secret.txt")
    assert "DO NOT READ" not in result
    assert "not available" in result.lower()


def test_groq_json_validation_error_falls_back_without_response_format(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from codelens.config import Config
    from codelens.llm.client import LLMClient
    from codelens.llm.providers import ProviderError

    class _StrictJsonProvider:
        name = "fake"
        cooldown_until = 0.0

        def __init__(self) -> None:
            self.schemas: list[Any] = []

        def has_key(self) -> bool:
            return True

        def generate(self, *args: Any, **kwargs: Any) -> str:
            self.schemas.append(args[2])
            if args[2] is not None:
                raise ProviderError(
                    "json_validate_failed: empty generation",
                    status_code=400,
                    provider="fake",
                )
            return '{"ok": true}'

    provider = _StrictJsonProvider()
    monkeypatch.setattr(
        "codelens.llm.client.build_provider", lambda name, config: provider
    )
    config = Config(
        llm=[("fake", "fake-v1")],
        cache_dir=str(tmp_path / "cache"),
        runs_dir=str(tmp_path / "runs"),
        max_retries=1,
        max_total_calls=10,
    )
    client = LLMClient(config, stage="test")
    client.reset_call_counter()
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }

    assert client.generate("prompt", schema=schema) == {"ok": True}
    assert provider.schemas == [schema, None]
    assert client.calls_used() == 2
