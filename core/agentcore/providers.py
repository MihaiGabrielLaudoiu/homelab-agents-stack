"""Provider registry: which AI APIs work, what they can do, and who serves a request.

Live state lives in ``<data_dir>/providers.json`` (written by ``probe_all``) and is
refreshed in-band by ``DeepSeekClient`` whenever a real call succeeds or a fallback
provider starts carrying traffic. Code defaults below are only the starting point.

Key lookup order: process env, then ``<project>/.env``, then ``/opt/docker/.env``.
Values are never logged.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from openai import APIStatusError, OpenAI

from agentcore import pricing
from agentcore.config import Settings
from agentcore.ledger import Ledger

CHAT = "chat"
TOOLS = "tools"
VISION = "vision"
STT = "stt"
EMBEDDINGS = "embeddings"

PROBE_TIMEOUT = 25.0
FALLBACK_TIMEOUT = 60.0
FILE_TTL_S = 3600.0  # a live "ok" older than this is never reused for probing
FAILED_REPROBE_S = 1800.0  # reuse a failed result for 30 min instead of hammering dead keys

# Providers that are already paid for / free-tier and in use. Anything else is only
# probed when the operator opts in (PROBE_UNVERIFIED=1).
DEFAULT_PROBED = ("deepseek", "groq", "nvidia", "openrouter")

PROBE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get the current weather for a city",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    }
]
TOOL_PROMPT = "What is the weather in Vitoria? You must call get_weather."
PROBE_IMAGE = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@dataclass
class ProbeResult:
    ok: bool
    http_status: int | None = None
    message: str = ""
    latency_ms: int | None = None
    cost_usd: float = 0.0


@dataclass
class Provider:
    id: str
    base_url: str
    api_key_env: str
    models: list[str]
    free: bool
    pricing: dict[str, tuple[float, float, float]] = field(default_factory=dict)  # USD / 1M: hit, miss, out
    aliases: tuple[str, ...] = ()  # alternate env names (loose names live in /opt/docker/.env)
    claims: dict[str, bool] = field(default_factory=dict)  # chat/tools/vision/stt/embeddings
    verify_vision: bool = False
    extra_body: dict = field(default_factory=dict)
    # live state (persisted in providers.json)
    status: str = "unknown"  # ok | partial | failed | unknown
    caps: dict[str, bool] = field(default_factory=dict)
    model_ok: str | None = None  # model chosen for routing/tools/vision
    chat_model: str | None = None  # model that passed the probe chat check (may differ)
    probed_at: float = 0.0
    latency_ms: int | None = None
    http_status: int | None = None
    detail: str = ""
    checks: dict[str, str] = field(default_factory=dict)
    probe_cost_usd: float = 0.0
    calls: int = 0
    last_used_at: float = 0.0
    last_used_model: str | None = None
    failures: int = 0
    last_failure: str = ""

    def candidate_models(self) -> list[str]:
        """Working model first, then the rest in declared order."""
        rest = [m for m in self.models if m != self.model_ok]
        return ([self.model_ok] if self.model_ok else []) + rest

    def to_dict(self) -> dict:
        data = asdict(self)
        data["pricing"] = {k: list(v) for k, v in self.pricing.items()}
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Provider":
        data = dict(data)
        data["pricing"] = {k: tuple(v) for k, v in (data.get("pricing") or {}).items()}
        data["aliases"] = tuple(data.get("aliases") or ())
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


def _code_defaults(settings: Settings) -> list[Provider]:
    stt_model = settings.stt_model or "whisper-large-v3-turbo"
    return [
        Provider(
            "deepseek",
            settings.deepseek_base_url,
            "DEEPSEEK_API_KEY",
            [settings.model_main, settings.model_deep],
            free=False,
            pricing={
                "deepseek-flash": (0.006, 0.30, 1.20),
                "deepseek-v4-pro": (0.022, 0.66, 1.98),
            },
            aliases=("deepseek",),
            claims={CHAT: True, TOOLS: True, VISION: False, STT: False, EMBEDDINGS: False},
        ),
        Provider(
            "groq",
            settings.groq_base_url,
            "GROQ_API_KEY",
            ["openai/gpt-oss-120b", "openai/gpt-oss-20b"],
            free=True,
            aliases=("groq",),
            claims={CHAT: True, TOOLS: True, VISION: False, STT: False, EMBEDDINGS: False},
        ),
        Provider(
            "nvidia",
            "https://integrate.api.nvidia.com/v1",
            "NVIDIA_API_KEY",
            ["meta/llama-3.2-11b-vision-instruct"],
            free=True,
            claims={CHAT: True, TOOLS: True, VISION: True, STT: False, EMBEDDINGS: False},
            verify_vision=True,
        ),
        Provider(
            "openrouter",
            "https://openrouter.ai/api/v1",
            "OPENROUTER_API_KEY",
            [
                "nvidia/nemotron-3.5-super-vl:free",
                "minimax/minimax-m3.1-flash:free",
                "nvidia/nemotron-3.5-lightning:free",
            ],
            free=True,
            aliases=("openrouter",),
            claims={CHAT: True, TOOLS: True, VISION: True, STT: False, EMBEDDINGS: False},
            verify_vision=True,
            extra_body={"reasoning": {"effort": "none"}},
        ),
        Provider(
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "GEMINI_API_KEY",
            ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite"],
            free=True,
            aliases=("googleaistudio", "GOOGLE_API_KEY"),
            claims={CHAT: True, TOOLS: True, VISION: True, STT: False, EMBEDDINGS: False},
            verify_vision=True,
        ),
        Provider(
            "mistral",
            "https://api.mistral.ai/v1",
            "MISTRAL_API_KEY",
            ["ministral-8b-latest", "ministral-3b-latest"],
            free=True,
            aliases=("mistral",),
            claims={CHAT: True, TOOLS: True, VISION: False, STT: False, EMBEDDINGS: False},
        ),
        Provider(
            "cloudflare",
            "",  # needs the account id, filled from env at runtime
            "CLOUDFARE_AI",
            ["@cf/meta/llama-3.3-70b-instruct-fp8-fast"],
            free=True,
            aliases=("cloudfareai",),
            claims={CHAT: True, TOOLS: True, VISION: False, STT: False, EMBEDDINGS: False},
        ),
        Provider(
            "cerebras",
            "https://api.cerebras.ai/v1",
            "CEREBRAS",
            ["gpt-oss-120b"],
            free=True,
            aliases=("cerebras",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "chutes",
            "https://llm.chutes.ai/v1",
            "CHUTES",
            ["deepseek-ai/DeepSeek-V4-Flash-0731-TEE"],
            free=False,
            aliases=("chutes",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "deepinfra",
            "https://api.deepinfra.com/v1/openai",
            "DEEPINFRA",
            ["deepseek-ai/DeepSeek-V4-Flash"],
            free=False,
            aliases=("deepinfra",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "github",
            "https://models.github.ai/inference",
            "COPILOT_GITHUB_TOKEN",
            ["openai/gpt-4.1-mini"],
            free=False,
            aliases=("copilat_pat",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "arcee",
            "https://api.arcee.ai/api/v1",
            "ARCEEAI",
            ["trinity-mini", "trinity-large-thinking"],
            free=False,
            aliases=("ARCEEAI", "arceeai"),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "gmi",
            "https://api.gmi-serving.com/v1",
            "GMI_CLOUD",
            ["deepseek-ai/DeepSeek-V3.2"],
            free=False,
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "opencode",
            "https://opencode.ai/zen/v1",
            "OPENCODE_API_KEY",
            ["gpt-5-codex", "claude-sonnet-4-5"],
            free=False,
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "featherless",
            "https://api.featherless.ai/v1",
            "FEATHERLESS",
            ["meta-llama/Llama-3.3-70B-Instruct"],
            free=False,
            aliases=("featherless",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "ai21",
            "https://api.ai21.com/studio/v1",
            "AI21",
            ["jamba-large-1.7"],
            free=False,
            aliases=("AI21",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "clarifai",
            "https://api.clarifai.com/v2/ext/openai/v1",
            "CLARIFAI",
            ["gpt-4o-mini"],
            free=False,
            aliases=("clarifai",),
            claims={CHAT: True, TOOLS: True},
        ),
        Provider(
            "vercel",
            "https://ai-gateway.vercel.sh/v1",
            "VERCEL_AI_GATEWAY",
            [],
            free=False,
            aliases=("vercel",),
            claims={CHAT: True},
        ),
        Provider(
            "groq-stt",
            settings.groq_base_url,
            "GROQ_API_KEY",
            [stt_model],
            free=True,
            aliases=("groq",),
            claims={CHAT: False, TOOLS: False, VISION: False, STT: True, EMBEDDINGS: False},
        ),
    ]


# Fallback routing. DeepSeek is the default for everything; these only matter when
# DeepSeek fails or the daily budget is nearly spent.
FALLBACK_RANK = {
    "groq": 10,
    "nvidia": 20,
    "gemini": 30,
    "cloudflare": 40,
    "mistral": 50,
    "cerebras": 60,
    "openrouter": 70,
}


def _find_env_file() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / ".env"
        if (parent / "compose.yaml").exists() and candidate.exists():
            return candidate
    return None


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            values[name.strip()] = value
    return values


class KeyResolver:
    """Resolves env names to values; never logs or returns them via repr."""

    def get(self, names: tuple[str, ...]) -> str:
        for name in names:
            for candidate in (name, name.upper()):
                value = os.environ.get(candidate)
                if value:
                    return value
        sources = []
        env_file = _find_env_file()
        if env_file:
            sources.append(env_file)
        sources.append(Path("/opt/docker/.env"))
        for source in sources:
            values = _read_env_file(source)
            for name in names:
                for candidate in (name, name.upper(), name.lower()):
                    if values.get(candidate):
                        return values[candidate]
        return ""


class ProviderRegistry:
    def __init__(self, settings: Settings, ledger: Ledger | None = None, *, load: bool = True) -> None:
        self.settings = settings
        self.ledger = ledger
        self.keys = KeyResolver()
        self.data_dir = Path(settings.data_dir)
        self.audio_dir = self.data_dir
        self.providers: dict[str, Provider] = {p.id: p for p in _code_defaults(settings)}
        self.last_route: list[str] = []
        if load:
            self._load()
        self._resolve_account_urls()

    # ------------------------------------------------------------------ state

    @property
    def state_path(self) -> Path:
        return self.data_dir / "providers.json"

    def _load(self) -> None:
        try:
            raw = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return
        for pid, data in raw.get("providers", {}).items():
            incoming = Provider.from_dict(data)
            current = self.providers.get(pid)
            if current is None:
                self.providers[pid] = incoming
                continue
            # Code defaults own the definition; the file owns only live state.
            for name in ("status", "caps", "model_ok", "chat_model", "probed_at", "latency_ms",
                         "http_status", "detail", "checks", "probe_cost_usd",
                         "calls", "last_used_at", "last_used_model", "failures", "last_failure"):
                setattr(current, name, getattr(incoming, name))

    def _resolve_account_urls(self) -> None:
        account = self.keys.get(("CLOUDFAREID_ACCOUNT", "claudfareid_account", "CLOUDFARE_ACCOUNT"))
        if account:
            self.providers["cloudflare"].base_url = (
                f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1"
            )

    def save(self) -> None:
        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "providers": {pid: p.to_dict() for pid, p in self.providers.items()},
        }
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        os.replace(tmp, self.state_path)

    def api_key(self, provider_id: str) -> str:
        prov = self.providers[provider_id]
        return self.keys.get((prov.api_key_env, *prov.aliases))

    def record_success(self, provider_id: str, model: str, *, via_fallback: bool = False) -> None:
        prov = self.providers[provider_id]
        prov.calls += 1
        prov.last_used_at = time.time()
        prov.last_used_model = model
        prov.last_failure = ""
        if via_fallback:
            # Config fallbacks are not probed until used; a real answer is
            # evidence that chat works on this provider/model.
            prov.status = "ok"
            prov.caps[CHAT] = True
            if prov.model_ok != model:
                prov.model_ok = model
                prov.caps[TOOLS] = False  # tools unverified on the new model
            prov.probed_at = time.time()
        elif prov.status not in ("ok", "partial") or prov.model_ok != model:
            prov.status = "ok"
            prov.model_ok = model
        self.save()

    def record_failure(self, provider_id: str, reason: str) -> None:
        prov = self.providers[provider_id]
        prov.failures += 1
        prov.last_failure = reason
        self.save()

    # ------------------------------------------------------------------ probe

    def _client(self, prov: Provider, api_key: str, timeout: float) -> OpenAI:
        return OpenAI(
            api_key=api_key,
            base_url=prov.base_url,
            timeout=httpx.Timeout(timeout, connect=10.0),
            max_retries=0,
        )

    def _chat_ok(self, client: OpenAI, model: str, **kwargs) -> ProbeResult:
        start = time.monotonic()
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": "Reply with the single word: ok"}],
                max_tokens=16,
                **kwargs,
            )
            message = resp.choices[0].message
            usage = getattr(resp, "usage", None)
            hit = float(getattr(usage, "prompt_tokens_cached", 0) or 0)
            tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            cost = pricing.cost_usd(model, hit, tokens - hit, int(getattr(usage, "completion_tokens", 0) or 0))
            return ProbeResult(True, 200, (message.content or "").strip()[:40],
                               int((time.monotonic() - start) * 1000), cost)
        except APIStatusError as exc:
            return ProbeResult(False, exc.status_code, _error_text(exc), int((time.monotonic() - start) * 1000))
        except Exception as exc:  # timeout, connection, SDK validation
            return ProbeResult(False, None, f"{type(exc).__name__}: {str(exc)[:160]}",
                               int((time.monotonic() - start) * 1000))

    def _tools_ok(self, client: OpenAI, model: str, extra: dict, max_tokens: int) -> ProbeResult:
        # No tool_choice: DeepSeek thinking mode rejects it. Thinking models
        # spend output tokens on reasoning first, so the budget must be ample.
        start = time.monotonic()
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": TOOL_PROMPT}],
                tools=PROBE_TOOLS,
                max_tokens=max_tokens,
                **extra,
            )
            tool_calls = resp.choices[0].message.tool_calls or []
            ok = any(c.function.name == "get_weather" for c in tool_calls)
            return ProbeResult(ok, 200, "tool_call ok" if ok else "no tool_call in response",
                               int((time.monotonic() - start) * 1000))
        except APIStatusError as exc:
            return ProbeResult(False, exc.status_code, _error_text(exc), int((time.monotonic() - start) * 1000))
        except Exception as exc:
            return ProbeResult(False, None, f"{type(exc).__name__}: {str(exc)[:160]}",
                               int((time.monotonic() - start) * 1000))

    def _vision_ok(self, client: OpenAI, model: str, extra: dict) -> ProbeResult:
        start = time.monotonic()
        content = [
            {"type": "text", "text": "What color is this 1x1 image? One word."},
            {"type": "image_url", "image_url": {"url": PROBE_IMAGE}},
        ]
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": content}],
                max_tokens=32,
                **extra,
            )
            text = (resp.choices[0].message.content or "").strip()
            return ProbeResult(bool(text), 200, text[:40] or "empty answer",
                               int((time.monotonic() - start) * 1000))
        except APIStatusError as exc:
            return ProbeResult(False, exc.status_code, _error_text(exc), int((time.monotonic() - start) * 1000))
        except Exception as exc:
            return ProbeResult(False, None, f"{type(exc).__name__}: {str(exc)[:160]}",
                               int((time.monotonic() - start) * 1000))

    def probe(self, provider_id: str, *, deepseek_thinking: bool = True, force: bool = False) -> Provider:
        prov = self.providers[provider_id]
        now = time.time()
        if not force and prov.probed_at:
            age = now - prov.probed_at
            if prov.status in ("ok", "partial", "failed"):
                limit = FAILED_REPROBE_S if prov.status == "failed" else FILE_TTL_S
                if age < limit:
                    return prov
        api_key = self.api_key(provider_id)
        if not api_key:
            prov.status = "failed"
            prov.http_status = None
            prov.detail = "no API key found"
            prov.caps = {k: False for k in prov.claims}
            prov.probed_at = now
            return prov
        if not prov.base_url:
            prov.status = "failed"
            prov.detail = "no base URL configured"
            prov.probed_at = now
            return prov

        client = self._client(prov, api_key, PROBE_TIMEOUT)
        # extra_body carries fields the OpenAI SDK does not model (OpenRouter
        # "reasoning", DeepSeek "thinking"). Plain OpenAI-compatible endpoints
        # would 400 on DeepSeek's thinking flags, so those stay DeepSeek-only.
        extra: dict = {"extra_body": dict(prov.extra_body)} if prov.extra_body else {}
        thinking = provider_id == "deepseek" and deepseek_thinking
        if thinking:
            # Mirrors DeepSeekClient: no tool_choice, thinking enabled. At 16
            # output tokens replies can be reasoning-only, so the chat check
            # asserts HTTP 200 and the tools check is the real capability test.
            extra = {"extra_body": {"thinking": {"type": "enabled"}, "reasoning_effort": "low"}}
        checks: dict[str, str] = {}
        costs = 0.0
        total_ms = 0

        ok_models: list[str] = []
        first: ProbeResult | None = None
        for model in prov.candidate_models():
            res = self._chat_ok(client, model, **extra)
            status = f"HTTP {res.http_status}: {res.message}" if res.http_status and not res.ok else res.message
            checks[f"chat:{model}"] = "ok" if res.ok else status
            costs += res.cost_usd
            total_ms += res.latency_ms or 0
            first = first or res
            if res.ok:
                ok_models.append(model)
        prov.probe_cost_usd = round(costs, 6)
        prov.latency_ms = total_ms or None
        prov.http_status = first.http_status if first else None
        prov.checks = checks
        prov.probed_at = now
        if not ok_models:
            prov.status = "failed"
            prov.caps = {k: False for k in prov.claims}
            prov.detail = f"chat failed: {first.message if first else 'no model'}"
            return prov

        prov.model_ok = ok_models[0]
        caps = {k: False for k in prov.claims}
        caps[CHAT] = True
        if prov.claims.get(TOOLS) and first and first.ok:
            res = self._tools_ok(client, prov.model_ok, extra, 2048 if thinking else 256)
            caps[TOOLS] = res.ok
            checks["tools"] = "ok" if res.ok else (
                f"HTTP {res.http_status}: {res.message}" if res.http_status and not res.ok else res.message
            )
        if prov.claims.get(VISION) and prov.verify_vision:
            res = self._vision_ok(client, prov.model_ok, extra)
            caps[VISION] = res.ok
            checks["vision"] = "ok" if res.ok else (
                f"HTTP {res.http_status}: {res.message}" if res.http_status and not res.ok else res.message
            )
        if prov.claims.get(STT):
            # A chat probe cannot exercise transcription: defer to verify_stt().
            caps[STT] = bool(prov.caps.get(STT))
        prov.caps = caps
        prov.chat_model = ok_models[0]
        failed = [f"{k}={v}" for k, v in checks.items() if v != "ok"]
        prov.status = "partial" if failed else "ok"
        prov.detail = "working" if not failed else f"degraded: {failed[0]}"
        return prov

    def probe_all(
        self,
        *,
        only: list[str] | None = None,
        include_unverified: bool | None = None,
        deepseek_thinking: bool = True,
        force: bool = False,
    ) -> dict[str, Provider]:
        if include_unverified is None:
            include_unverified = os.environ.get("PROBE_UNVERIFIED", "") in ("1", "true", "yes")
        if only is None:
            ids = [p for p in self.providers if p in DEFAULT_PROBED or include_unverified]
        else:
            ids = [p for p in only if p in self.providers]
        # STT providers have no chat endpoint; verify_stt() covers them.
        ids = [pid for pid in ids if self.providers[pid].claims.get(CHAT)]
        if not ids:
            ids = [pid for pid in DEFAULT_PROBED if self.providers[pid].claims.get(CHAT)]
        for pid in ids:
            self.probe(pid, deepseek_thinking=deepseek_thinking, force=force)
            prov = self.providers[pid]
            print(f"{pid:<11} {prov.status:<7} {str(prov.model_ok or '-'):<42} "
                  f"chat={int(prov.caps.get(CHAT, False))} tools={int(prov.caps.get(TOOLS, False))} "
                  f"vision={int(prov.caps.get(VISION, False))} stt={int(prov.caps.get(STT, False))} "
                  f"{(prov.latency_ms or 0):>5}ms {prov.detail}")
        self.save()
        return {pid: self.providers[pid] for pid in ids}

    def verify_stt(self, audio_path: str | None = None) -> ProbeResult:
        """Transcribe a real audio file (audio_dir/tone.ogg by default). Groq is
        free tier, so this costs nothing; HTTP 200 from whisper is the verdict."""
        stt = self.providers["groq-stt"]
        path = Path(audio_path or self.audio_dir / "tone.ogg")
        res: ProbeResult
        if not path.exists():
            res = ProbeResult(False, None, f"no audio file at {path}")
        else:
            start = time.monotonic()
            try:
                with httpx.Client(timeout=PROBE_TIMEOUT) as http:
                    resp = http.post(
                        f"{stt.base_url}/audio/transcriptions",
                        headers={"Authorization": f"Bearer {self.api_key('groq-stt')}"},
                        data={"model": stt.models[0], "language": "es", "response_format": "json"},
                        files={"file": (path.name, path.read_bytes(), "audio/ogg")},
                    )
                latency = int((time.monotonic() - start) * 1000)
                if resp.status_code == 200:
                    res = ProbeResult(True, 200, f"whisper ok ({latency} ms)", latency)
                else:
                    res = ProbeResult(False, resp.status_code, resp.text[:160], latency)
            except Exception as exc:
                res = ProbeResult(False, None, f"{type(exc).__name__}: {str(exc)[:160]}",
                                  int((time.monotonic() - start) * 1000))
        stt.caps[STT] = res.ok
        stt.status = "ok" if res.ok else "failed"
        stt.http_status = res.http_status
        stt.detail = res.message
        stt.probed_at = time.time()
        stt.latency_ms = res.latency_ms
        stt.probe_cost_usd = 0.0  # Groq free tier
        return res

    # ------------------------------------------------------------------ route

    def _fallback_order(self, needs_tools: bool, needs_vision: bool) -> list[str]:
        if needs_vision:
            return ["nvidia", "gemini", "openrouter"]
        if needs_tools:
            return ["groq", "nvidia", "gemini", "cloudflare", "mistral"]
        order = list(FALLBACK_RANK)
        return sorted(order, key=lambda pid: (FALLBACK_RANK[pid], self.providers[pid].latency_ms or 10**6))

    def _usable(self, pid: str, needs_tools: bool, needs_vision: bool) -> bool:
        prov = self.providers[pid]
        if prov.status in ("failed", "unknown"):
            return False
        if needs_tools and not prov.caps.get(TOOLS):
            return False
        if needs_vision and not prov.caps.get(VISION):
            return False
        return bool(prov.base_url) and bool(self.api_key(pid))

    def budget_nearly_spent(self) -> bool:
        budget = self.settings.daily_budget_usd
        if budget <= 0:
            return False
        spent = self.ledger.spent_today() if self.ledger else 0.0
        return spent >= 0.8 * budget

    def route(
        self,
        task: str = "chat",
        needs_tools: bool = False,
        needs_vision: bool = False,
        deep: bool = False,
    ) -> list[dict[str, str]]:
        """Ordered candidates: [{"provider": id, "model": model}, ...].

        task: chat | code | analysis | security | report | vision | stt.
        "code"/"analysis"/"security" (or deep=True) pick deepseek-v4-pro first,
        then deepseek-flash, then the free fallbacks.
        """
        deep = deep or (task in {"code", "analysis", "security"} and not needs_vision)
        candidates: list[dict[str, str]] = []
        if task == "stt":
            stt = self.providers["groq-stt"]
            candidates.append({"provider": "groq-stt", "model": stt.models[0]})
        elif needs_vision or task == "vision":
            for pid in self._fallback_order(False, True):
                if self._usable(pid, needs_tools, True):
                    prov = self.providers[pid]
                    candidates.append({"provider": pid, "model": prov.model_ok or prov.models[0]})
        else:
            if self._usable("deepseek", needs_tools, False) and not self.budget_nearly_spent():
                if deep:
                    candidates.append({"provider": "deepseek", "model": self.settings.model_deep})
                candidates.append({"provider": "deepseek", "model": self.settings.model_main})
            for pid in self._fallback_order(needs_tools, False):
                if self._usable(pid, needs_tools, False):
                    prov = self.providers[pid]
                    candidates.append({"provider": pid, "model": prov.model_ok or prov.models[0]})
        self.last_route = [c["provider"] for c in candidates]
        return candidates


def _error_text(exc: APIStatusError) -> str:
    try:
        body = exc.response.text[:200].replace("\n", " ")
    except Exception:
        body = str(exc)
    return f"HTTP {exc.status_code}: {body}"


def probe_all(include_unverified: bool | None = None) -> dict[str, Any]:
    """One-off forced probe of every provider + STT; refreshes providers.json.

    Returns {provider: capability letters, "stt": "ok"/"FAIL ...", "_meta": {...}}.
    """
    settings = Settings.from_env()
    ledger = Ledger(f"{settings.data_dir}/ledger.jsonl")
    registry = ProviderRegistry(settings, ledger)
    # STT and the probe audio (.ogg) live on the /data mount.
    registry.audio_dir = Path(os.environ.get("AGENTS_DATA", "/data"))
    results = registry.probe_all(include_unverified=include_unverified, deepseek_thinking=True, force=True)
    stt = registry.verify_stt()
    registry.save()
    channels = {pid: "".join(k[0] for k, ok in p.caps.items() if ok) for pid, p in results.items()}
    stt_spend = registry.providers["groq-stt"].probe_cost_usd
    meta = {
        "estimated_spend_usd": round(sum(p.probe_cost_usd for p in results.values()) + stt_spend, 6),
        "state_file": str(registry.state_path),
    }
    return {**channels, "stt": "ok" if stt.ok else f"FAIL {stt.http_status or ''} {stt.message}".strip(), "_meta": meta}
