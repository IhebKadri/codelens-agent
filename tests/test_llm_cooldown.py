"""Quota cooldowns should trigger a bounded wait and retry, not a crash."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codelens.config import Config
from codelens.llm.providers import RateLimitError


class _FakeProvider:
    def __init__(self, name: str, fail_times: int) -> None:
        self.name = name
        self.fail_times = fail_times
        self.calls = 0
        self.cooldown_until = 0.0

    def has_key(self) -> bool:
        return True

    def generate(self, *args: Any, **kwargs: Any) -> str:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RateLimitError("rate limited", status_code=429, provider=self.name)
        return '{"ok": true}'


def test_client_waits_for_cooldown_then_retries(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from codelens.llm.client import LLMClient

    primary = _FakeProvider("gemini", fail_times=1)
    secondary = _FakeProvider("groq", fail_times=99)
    providers = {"gemini": primary, "groq": secondary}

    monkeypatch.setattr(
        "codelens.llm.client.build_provider",
        lambda name, config: providers[name],
    )

    config = Config(
        llm=[("gemini", "g"), ("groq", "g")],
        cache_dir=str(tmp_path / "cache"),
        runs_dir=str(tmp_path / "runs"),
        rpm=1000,
        cooldown_wait=120,
    )
    client = LLMClient(config, stage="test")

    sleeps: list[float] = []

    def instant_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        primary.cooldown_until = 0.0
        secondary.cooldown_until = 0.0
        client.rate_limiter.clear_cooldowns()

    monkeypatch.setattr("codelens.llm.client.time.sleep", instant_sleep)

    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    result = client.generate("prompt", schema=schema)
    assert result == {"ok": True}
    assert sleeps and sleeps[0] >= 59.0
