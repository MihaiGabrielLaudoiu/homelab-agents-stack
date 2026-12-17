from __future__ import annotations

import random
import time
from datetime import datetime, timezone
from typing import Iterator

from openai import APIStatusError, OpenAI

from agentcore import pricing
from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.base import AssistantTurn, ToolCall

RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}
# Only these justify giving up on a provider mid-request. Other retryable 5xx
# are retried in place first so a transient blip does not change the model.
FALLBACK_STATUS = {429, 500, 501, 502, 503, 504}
MAX_ATTEMPTS = 4
# Chat replies are meant to be short; reports opt into more.
MAX_CHAT_TOKENS = 450
MESSAGE_KEYS = {"role", "content", "name", "tool_calls", "tool_call_id"}
# Fallbacks serving a thinking request are reasoning models: these caps keep an
# answer from ballooning past what the primary would emit.
FALLBACK_MAX_TOKENS_THINKING = 32768
FALLBACK_MAX_TOKENS_PLAIN = 8192


class BudgetExceeded(RuntimeError):
    pass


def assistant_message(turn: AssistantTurn, *, with_tools: bool) -> dict:
    message: dict = {"role": "assistant", "content": turn.content}
    if turn.raw_tool_calls:
        message["tool_calls"] = turn.raw_tool_calls
    if with_tools and turn.reasoning is not None:
        message["reasoning_content"] = turn.reasoning
    return message


def assistant_dict(turn: AssistantTurn, *, with_tools: bool) -> dict:
    """Wire-safe assistant message for non-DeepSeek providers: drops
    reasoning_content and emits the provider's own reasoning field name."""
    message = {k: v for k, v in assistant_message(turn, with_tools=with_tools).items() if k in MESSAGE_KEYS}
    if with_tools and turn.reasoning is not None and turn.reasoning_key:
        message[turn.reasoning_key] = turn.reasoning
    return message


def scrub_for_provider(messages: list[dict]) -> list[dict]:
    """Strip DeepSeek-only fields so any OpenAI-compatible provider accepts the
    conversation; rebuild tool_calls from a whitelist of fields."""
    scrubbed = []
    for message in messages:
        clean = {k: v for k, v in message.items() if k in MESSAGE_KEYS}
        if clean.get("tool_calls"):
            clean["tool_calls"] = [
                {"id": call.get("id", ""), "type": "function",
                 "function": {"name": call.get("function", {}).get("name", ""),
                              "arguments": call.get("function", {}).get("arguments", "{}")}}
                for call in clean["tool_calls"]
            ]
        scrubbed.append(clean)
    return scrubbed


def _status_of(exc: Exception) -> int:
    return exc.status_code if isinstance(exc, APIStatusError) else 0


class DeepSeekClient:
    """DeepSeek client with registry-driven fallback.

    ``complete`` keeps its public signature; ``provider`` optionally forces a
    provider id from ``agentcore.providers``. When the primary raises 429 or
    500-504 after its own retries, or the daily budget is exhausted, the next
    candidate from ``ProviderRegistry.route`` answers instead.
    """

    def __init__(self, settings: Settings, ledger: Ledger) -> None:
        self.settings = settings
        self.ledger = ledger
        self.client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
        )
        self.last_usage: dict = {}
        self._fallback_clients: dict[str, OpenAI] = {}
        self._registry = None

    # ------------------------------------------------------------------ registry

    def registry(self):
        if self._registry is None:
            from agentcore.providers import ProviderRegistry

            self._registry = ProviderRegistry(self.settings, self.ledger)
        return self._registry

    def _client_for(self, provider: str) -> OpenAI:
        if provider == "deepseek":
            return self.client
        if provider not in self._fallback_clients:
            from agentcore.providers import FALLBACK_TIMEOUT

            self._fallback_clients[provider] = OpenAI(
                api_key=self.registry().api_key(provider),
                base_url=self.registry().providers[provider].base_url,
                timeout=FALLBACK_TIMEOUT,
                max_retries=0,
            )
        return self._fallback_clients[provider]

    def _has_key(self, provider: str) -> bool:
        return bool(self.registry().api_key(provider))

    def candidates(self, model: str | None = None, tools: list[dict] | None = None) -> list[tuple[str, str]]:
        """Ordered (provider, model) pairs for a request using ``model``."""
        model = model or self.settings.model_main
        route = self.registry().route("chat", needs_tools=bool(tools))
        deepseek = [c for c in route if c["provider"] == "deepseek"]
        others = [c for c in route if c["provider"] != "deepseek"]
        ordered = [{"provider": "deepseek", "model": model}]
        ordered += [c for c in deepseek if c["model"] != model]
        pairs: list[tuple[str, str]] = []
        for cand in ordered + others:
            pair = (cand["provider"], cand["model"])
            if pair not in pairs:
                pairs.append(pair)
        return pairs

    # ------------------------------------------------------------------ payloads

    def _build_kwargs(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        *,
        model: str,
        thinking: bool,
        effort: str,
        max_tokens: int | None,
    ) -> dict:
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens or (MAX_CHAT_TOKENS if not thinking else 65536),
        }
        if tools:
            kwargs["tools"] = tools
        extra: dict = {"thinking": {"type": "enabled" if thinking else "disabled"}}
        if thinking:
            extra["reasoning_effort"] = effort
        kwargs["extra_body"] = extra
        # DeepSeek rejects tool_choice in thinking mode; it must never be sent.
        return kwargs

    def _build_fallback_kwargs(
        self,
        provider: str,
        messages: list[dict],
        tools: list[dict] | None,
        *,
        model: str,
        thinking: bool,
        max_tokens: int | None,
    ) -> dict:
        cap = max_tokens or (FALLBACK_MAX_TOKENS_THINKING if thinking else FALLBACK_MAX_TOKENS_PLAIN)
        kwargs: dict = {"model": model, "messages": scrub_for_provider(messages), "max_tokens": cap}
        if tools:
            # Never send tool_choice: DeepSeek rejects it with thinking and the
            # free fallbacks are inconsistent about it.
            kwargs["tools"] = tools
        extra_body = self.registry().providers[provider].extra_body
        if extra_body:
            kwargs["extra_body"] = dict(extra_body)
        return kwargs

    # ------------------------------------------------------------------ execution

    def _request(self, client: OpenAI, kwargs: dict, *, primary: bool):
        response = None
        attempts = MAX_ATTEMPTS if primary else 1
        for attempt in range(attempts):
            try:
                response = client.chat.completions.create(**kwargs)
                break
            except APIStatusError as exc:
                if exc.status_code not in RETRYABLE_STATUS or attempt == attempts - 1:
                    raise
                time.sleep(1.5 * (2**attempt) + random.random())
        if response is None:
            raise RuntimeError("sin respuesta del proveedor")
        return response

    def _turn(self, data: dict, *, from_deepseek: bool) -> AssistantTurn:
        message = data["choices"][0]["message"]
        if from_deepseek:
            reasoning, reasoning_key = message.get("reasoning_content"), "reasoning_content"
        elif message.get("reasoning") is not None:
            reasoning, reasoning_key = message.get("reasoning"), "reasoning"
        else:
            reasoning, reasoning_key = message.get("reasoning_content"), "reasoning_content"
        return AssistantTurn(
            content=message.get("content") or "",
            reasoning=reasoning,
            reasoning_key=reasoning_key,
            raw_tool_calls=message.get("tool_calls") or [],
            tool_calls=[
                ToolCall(
                    id=call.get("id", ""),
                    name=call.get("function", {}).get("name", ""),
                    arguments=call.get("function", {}).get("arguments", "{}"),
                )
                for call in message.get("tool_calls") or []
            ],
        )

    def _record_usage(self, provider: str, model: str, data: dict) -> None:
        usage = data.get("usage") or {}
        hit = int(usage.get("prompt_cache_hit_tokens") or 0)
        miss = int(usage.get("prompt_cache_miss_tokens") or 0)
        if not hit and not miss:
            cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
            miss = int(usage.get("prompt_tokens") or 0) - cached
        output = int(usage.get("completion_tokens") or 0)
        if provider == "deepseek":
            cost = pricing.cost_usd(model, hit, miss, output)
        else:
            prov = self.registry().providers[provider]
            hit_price, miss_price, out_price = prov.pricing.get(model, (0.0, 0.0, 0.0))
            cost = 0.0 if prov.free else (hit_price * hit + miss_price * miss + out_price * output) / 1_000_000
        self.last_usage = {
            "model": model,
            "provider": provider,
            "cache_hit_tokens": hit,
            "cache_miss_tokens": miss,
            "completion_tokens": output,
            "cost_usd": round(cost, 6),
            "peak": pricing.is_peak() if provider == "deepseek" else False,
        }
        self.ledger.append({"ts": datetime.now(timezone.utc).isoformat(), **self.last_usage})

    def complete(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        *,
        model: str | None = None,
        thinking: bool = True,
        effort: str = "high",
        max_tokens: int | None = None,
        provider: str | None = None,
    ) -> AssistantTurn:
        model = model or self.settings.model_main
        pairs = self.candidates(model, tools)
        if provider:
            forced = [(p, model) for p in [provider]]
            if provider != "deepseek":
                forced = [(p, self.registry().providers[p].model_ok or model) for p in [provider]]
            pairs = forced + [pair for pair in pairs if pair[0] != provider]

        budget = self.settings.daily_budget_usd
        if budget > 0 and self.ledger.spent_today() >= budget:
            raise BudgetExceeded(f"tope diario de {budget} USD alcanzado")

        last_error: Exception | None = None
        for prov_id, prov_model in pairs:
            is_primary = prov_id == "deepseek"
            if is_primary:
                kwargs = self._build_kwargs(
                    messages, tools, model=prov_model, thinking=thinking, effort=effort, max_tokens=max_tokens
                )
            else:
                if not self._has_key(prov_id):
                    continue
                kwargs = self._build_fallback_kwargs(
                    prov_id, messages, tools, model=prov_model, thinking=thinking, max_tokens=max_tokens
                )
            try:
                response = self._request(self._client_for(prov_id), kwargs, primary=is_primary)
            except Exception as exc:
                last_error = exc
                self._on_failure(prov_id, exc, is_primary)
                continue
            data = response.model_dump()
            turn = self._turn(data, from_deepseek=is_primary)
            self._record_usage(prov_id, prov_model, data)
            self.registry().record_success(prov_id, prov_model, via_fallback=not is_primary)
            return turn
        if last_error is not None:
            raise last_error
        raise RuntimeError("sin proveedores disponibles")

    def _on_failure(self, provider: str, exc: Exception, is_primary: bool) -> None:
        """Record the failure and decide whether the next candidate may answer.
        Non-primary failures always move on; the primary moves on only for
        429/500-504 and network errors (status 0 without HTTP response)."""
        status = _status_of(exc)
        reason = f"HTTP {status}: {exc}" if status else f"{type(exc).__name__}: {exc}"
        if not is_primary:
            self.registry().record_failure(provider, reason[:200])
            return
        if status and status not in FALLBACK_STATUS:
            raise exc
