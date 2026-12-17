from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
import pytest
from openai import APIStatusError

from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm import deepseek as deepseek_mod
from agentcore.llm.base import AssistantTurn
from agentcore.llm.deepseek import (
    BudgetExceeded,
    DeepSeekClient,
    assistant_dict,
    scrub_for_provider,
)
from agentcore import providers as providers_mod
from agentcore.providers import CHAT, TOOLS, VISION, Provider, ProviderRegistry


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        deepseek_api_key="test",
        deepseek_base_url="http://localhost:1",
        groq_base_url="http://localhost:2",
        model_main="deepseek-flash",
        model_deep="deepseek-v4-pro",
        daily_budget_usd=1.0,
        groq_api_key="",
        stt_model="",
        telegram_token_secretary="",
        telegram_token_finance="",
        telegram_token_sysadmin="",
        allowed_user_ids=frozenset(),
        firefly_url="",
        firefly_token="",
        data_dir=str(tmp_path),
        tz="Europe/Madrid",
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def registry(tmp_path, monkeypatch):
    monkeypatch.delenv("PROBE_UNVERIFIED", raising=False)
    return _offline_registry(tmp_path, make_settings(tmp_path), _probed(tmp_path), monkeypatch)


@pytest.fixture(autouse=True)
def _no_live_keys(monkeypatch):
    """Routing and probe tests must never see the real .env keys."""
    for name in ("DEEPSEEK_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY",
                 "GEMINI_API_KEY", "MISTRAL_API_KEY", "CLOUDFARE_AI"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTS_DATA", str(Path("/nonexistent-test-data")))


def _isolate(reg: ProviderRegistry, monkeypatch) -> None:
    """Never let the registry read real key files: point its Path at an inert
    stub so both the project .env lookup and /opt/docker/.env miss."""
    monkeypatch.setattr(providers_mod, "Path", _NoEnvPath)


class _NoEnvPath(type(Path())):
    def exists(self, *args, **kwargs):
        return False

    def read_text(self, *args, **kwargs):
        return ""


def _offline_registry(
    tmp_path,
    settings,
    loaded: dict[str, str] | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> ProviderRegistry:
    """Registry with deterministic keys and the given live status per provider:
    pid -> (status, caps, model)."""
    reg = ProviderRegistry(settings, Ledger(f"{tmp_path}/ledger.jsonl"), load=False)
    if monkeypatch is not None:
        _isolate(reg, monkeypatch)
        monkeypatch.setattr(ProviderRegistry, "api_key", lambda self, pid: f"key-{pid}")
    for pid, (status, caps, model) in (loaded or {}).items():
        reg.providers[pid].status = status
        reg.providers[pid].caps = dict(caps)
        reg.providers[pid].model_ok = model
    return reg


def _probed(tmp_path) -> dict:
    return {
        "deepseek": ("ok", {CHAT: True, TOOLS: True}, "deepseek-flash"),
        "groq": ("ok", {CHAT: True, TOOLS: True}, "openai/gpt-oss-120b"),
        "nvidia": ("ok", {CHAT: True, TOOLS: True, VISION: True},
                   "meta/llama-3.2-11b-vision-instruct"),
        "openrouter": ("ok", {CHAT: True, TOOLS: True, VISION: True},
                       "nvidia/nemotron-3.5-super-vl:free"),
        "gemini": ("failed", {}, None),
        "mistral": ("failed", {}, None),
        "cloudflare": ("failed", {}, None),
    }


# --- routing ---------------------------------------------------------------


def test_route_default_is_deepseek_flash_then_free(registry):
    route = registry.route("chat")
    assert route[0] == {"provider": "deepseek", "model": "deepseek-flash"}
    assert {"provider": "groq", "model": "openai/gpt-oss-120b"} in route
    assert all(c["provider"] != "openrouter" or "free" in c["model"] for c in route)


def test_route_deep_tasks_use_v4_pro(registry):
    for task in ("code", "analysis", "security"):
        route = registry.route(task)
        assert route[:2] == [
            {"provider": "deepseek", "model": "deepseek-v4-pro"},
            {"provider": "deepseek", "model": "deepseek-flash"},
        ], task


def test_route_skips_failed_providers(registry):
    registry.providers["groq"].status = "failed"
    registry.providers["nvidia"].status = "failed"
    providers = [c["provider"] for c in registry.route("chat")]
    assert "groq" not in providers and "nvidia" not in providers


def test_route_vision_prefers_verified_vision(registry):
    route = registry.route("chat", needs_vision=True)
    assert [c["provider"] for c in route] == ["nvidia", "openrouter"]
    registry.providers["nvidia"].status = "failed"
    registry.providers["openrouter"].status = "failed"
    assert registry.route("chat", needs_vision=True) == []


def test_route_budget_near_spent_drops_deepseek(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    reg = _offline_registry(tmp_path, make_settings(tmp_path), _probed(tmp_path), monkeypatch)
    now = datetime.now(timezone.utc).isoformat()
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"ts": now, "cost_usd": 0.9}) + "\n")
    route = reg.route("chat")
    assert route and route[0]["provider"] == "groq"


def test_route_stt_is_groq_whisper(registry):
    assert registry.route("stt") == [{"provider": "groq-stt", "model": "whisper-large-v3-turbo"}]


# --- probing ---------------------------------------------------------------


class _ToolCall:
    def __init__(self, name):
        self.function = type("F", (), {"name": name})()


class FakeCompletions:
    def __init__(self, respond):
        # Instance attribute, not a method: the responder must not be bound.
        def create(**kwargs):
            result = respond(kwargs)
            if isinstance(result, Exception):
                raise result
            return result

        # Instance attribute so it is not bound; accepts the positional
        # `model` the OpenAI SDK passes some calls.
        self.create = lambda *args, **kwargs: create(**kwargs)


class FakeResponse:
    def __init__(self, content="ok", tool_calls=None):
        message = type("M", (), {})()
        message.content = content
        message.reasoning_content = None
        message.tool_calls = tool_calls
        self.choices = [type("C", (), {"message": message})()]
        self.usage = type("U", (), {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_cached": 0})()


def api_error(status: int) -> APIStatusError:
    request = httpx.Request("POST", "http://x")
    return APIStatusError("boom", response=httpx.Response(status, request=request), body=None)


def test_probe_records_caps_and_rejects_tool_choice(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    reg = ProviderRegistry(settings, Ledger(str(tmp_path / "ledger.jsonl")), load=False)
    _isolate(reg, monkeypatch)
    monkeypatch.setattr(ProviderRegistry, "api_key", lambda self, pid: f"key-{pid}")
    reg.providers["probe-target"] = Provider(
        "probe-target", "http://localhost:3", "ANY_KEY", ["m1"], free=False,
        claims={CHAT: True, TOOLS: True, VISION: False},
    )
    calls: list[dict] = []

    class _Fn:
        def __init__(self, name):
            self.name = name

    class _Call:
        def __init__(self, name):
            self.function = _Fn(name)

    class _Message:
        content = "ok"
        reasoning_content = None

        def __init__(self, tool_calls=None):
            self.tool_calls = tool_calls

    class _Choice:
        def __init__(self, message):
            self.message = message

    class _Usage:
        prompt_tokens = 10
        completion_tokens = 2
        prompt_tokens_cached = 0

    class _Response:
        def __init__(self, tool_calls=None):
            self.choices = [_Choice(_Message(tool_calls))]
            self.usage = _Usage()

    def record(**kwargs):
        calls.append(dict(kwargs))
        return _Response([_Call("get_weather")] if "tools" in kwargs else None)

    class _Completions:
        def create(self, **kwargs):
            return record(**kwargs)

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    monkeypatch.setattr(reg, "_client", lambda prov, key, timeout: _Client())
    prov = reg.probe("probe-target", force=True)
    assert prov.status == "ok", prov.detail
    assert prov.caps[TOOLS] is True and prov.caps[VISION] is False
    assert calls, "el sondeo no llamó al modelo"
    assert all("tool_choice" not in call for call in calls)

def test_probe_failure_records_exact_http_status(tmp_path, monkeypatch):
    reg = _offline_registry(tmp_path, make_settings(tmp_path), monkeypatch=monkeypatch)
    monkeypatch.setattr(reg, "_client", lambda prov, key, timeout: type(
        "C", (), {"chat": type("Chat", (), {"completions": FakeCompletions(lambda kw: api_error(402))})()})())
    prov = reg.probe("openrouter", force=True)
    assert prov.status == "failed"
    assert prov.http_status == 402
    assert "HTTP 402" in prov.detail


# --- deepseek client fallback ---------------------------------------------


def _install_fake_clients(monkeypatch, client: DeepSeekClient, behaviour: dict):
    """behaviour maps provider -> callable(kwargs) -> FakeResponse | Exception."""
    calls: list[tuple[str, dict]] = []

    class Completions:
        def __init__(self, provider):
            self.provider = provider

        def create(self, **kwargs):
            calls.append((self.provider, kwargs))
            result = behaviour[self.provider](kwargs)
            if isinstance(result, Exception):
                raise result
            return result

    class Client:
        def __init__(self, provider):
            self.chat = type("Chat", (), {"completions": Completions(provider)})()

    monkeypatch.setattr(client, "_client_for", lambda pid: Client(pid))
    return calls


def _raw_response(provider: str, content: str = "hola"):
    """Minimal object with .model_dump() shaped like a chat completion."""
    message = {"role": "assistant", "content": content, "tool_calls": None}
    if provider not in ("deepseek", "groq"):
        message["reasoning"] = "razono"
    data = {
        "choices": [{"message": message}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3,
                  "prompt_tokens_details": {"cached_tokens": 0}},
    }
    return type("R", (), {"model_dump": lambda self: data})()


def _client(tmp_path, monkeypatch, **settings_overrides) -> DeepSeekClient:
    monkeypatch.delenv("PROBE_UNVERIFIED", raising=False)
    client = DeepSeekClient(make_settings(tmp_path, **settings_overrides), Ledger(str(tmp_path / "ledger.jsonl")))
    client._registry = _offline_registry(tmp_path, client.settings, _probed(tmp_path), monkeypatch)
    return client


def test_fallback_on_429_answers_from_groq(tmp_path, monkeypatch):
    monkeypatch.setattr(deepseek_mod.time, "sleep", lambda s: None)
    client = _client(tmp_path, monkeypatch)
    tools = [{"type": "function", "function": {"name": "f", "description": "", "parameters": {}}}]
    calls = _install_fake_clients(monkeypatch, client, {
        "deepseek": lambda kw: api_error(429),
        "groq": lambda kw: _raw_response("groq", "desde groq"),
    })
    turn = client.complete([{"role": "user", "content": "hola"}], tools=tools, thinking=True)
    assert turn.content == "desde groq"
    primaries = [c for c in calls if c[0] == "deepseek"]
    assert len(primaries) == deepseek_mod.MAX_ATTEMPTS  # one retry budget, then fallback
    groq_kwargs = next(c[1] for c in calls if c[0] == "groq")
    assert "tool_choice" not in groq_kwargs
    assert "extra_body" not in groq_kwargs  # no DeepSeek thinking flags
    assert client.last_usage["provider"] == "groq" and client.last_usage["cost_usd"] == 0.0
    assert client._registry.providers["groq"].calls == 1


def test_fallback_on_503_answers_from_next_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(deepseek_mod.time, "sleep", lambda s: None)
    client = _client(tmp_path, monkeypatch)
    calls = _install_fake_clients(monkeypatch, client, {
        "deepseek": lambda kw: api_error(503),
        "groq": lambda kw: api_error(429),
        "openrouter": lambda kw: _raw_response("openrouter"),
    })
    turn = client.complete([{"role": "user", "content": "hola"}], thinking=False)
    assert turn.content == "hola"
    assert client.last_usage["provider"] == "openrouter"
    assert client._registry.providers["groq"].failures == 1


def test_fallback_on_budget_exceeded_skips_deepseek(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    (tmp_path / "ledger.jsonl").write_text(
        json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "cost_usd": 5.0}) + "\n"
    )
    client = _client(tmp_path, monkeypatch)
    calls = _install_fake_clients(monkeypatch, client, {
        "deepseek": lambda kw: pytest.fail("DeepSeek called despite budget"),
        "groq": lambda kw: _raw_response("groq", "desde groq"),
    })
    # Budget is a global money cap: it must stop rather than spend on a fallback.
    with pytest.raises(BudgetExceeded):
        client.complete([{"role": "user", "content": "hola"}], thinking=True)
    assert calls == []


def test_no_fallback_when_disabled_raises_budget(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch, fallback_enabled=False)
    budget = client.settings.daily_budget_usd

    class LedgerStub:
        def spent_today(self, now=None):
            return budget + 1

        def append(self, record):
            pass

    client.ledger = LedgerStub()
    with pytest.raises(BudgetExceeded):
        client.complete([{"role": "user", "content": "hola"}], thinking=False)


def test_non_fallback_status_raises_without_fallback(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    calls = _install_fake_clients(monkeypatch, client, {
        "deepseek": lambda kw: api_error(400),
        "groq": lambda kw: pytest.fail("fallback must not be called on 400"),
    })
    with pytest.raises(APIStatusError):
        client.complete([{"role": "user", "content": "hola"}], thinking=False)
    assert [c[0] for c in calls] == ["deepseek"]


def test_provider_override_forces_that_provider(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    calls = _install_fake_clients(monkeypatch, client, {
        "deepseek": lambda kw: pytest.fail("DeepSeek must not be called"),
        "groq": lambda kw: _raw_response("groq", "desde groq"),
    })
    turn = client.complete([{"role": "user", "content": "hola"}], provider="groq")
    assert turn.content == "desde groq"
    assert [c[0] for c in calls] == ["groq"]


def test_payload_scrubbing_and_reasoning_key():
    messages = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "reasoning_content": "r",
         "tool_calls": [{"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}, "extra": 1}]},
        {"role": "tool", "tool_call_id": "1", "content": "out"},
    ]
    scrubbed = scrub_for_provider(messages)
    assert all("reasoning_content" not in m for m in scrubbed)
    assert "extra" not in scrubbed[1]["tool_calls"][0]
    turn = AssistantTurn(content="", reasoning="r", reasoning_key="reasoning")
    out = assistant_dict(turn, with_tools=True)
    assert out["reasoning"] == "r" and "reasoning_content" not in out
    deepseek_turn = AssistantTurn(content="", reasoning="r")
    assert "reasoning_content" in assistant_dict(deepseek_turn, with_tools=True)


def test_live_state_file_roundtrip(tmp_path, monkeypatch):
    reg = ProviderRegistry(make_settings(tmp_path), Ledger(str(tmp_path / "ledger.jsonl")))
    reg.providers["groq"].status = "ok"
    reg.providers["groq"].caps = {CHAT: True, TOOLS: True}
    reg.providers["groq"].model_ok = "openai/gpt-oss-120b"
    reg.providers["groq"].probed_at = time.time()
    reg.save()
    again = ProviderRegistry(make_settings(tmp_path), Ledger(str(tmp_path / "ledger.jsonl")))
    assert again.providers["groq"].status == "ok"
    assert again.providers["groq"].caps[TOOLS] is True
