from __future__ import annotations

import os
from dataclasses import dataclass


def _user_ids(raw: str) -> frozenset[int]:
    return frozenset(int(part) for part in raw.replace(",", " ").split() if part.strip())


@dataclass(frozen=True)
class Settings:
    deepseek_api_key: str
    deepseek_base_url: str
    model_main: str
    model_deep: str
    daily_budget_usd: float
    groq_api_key: str
    groq_base_url: str
    stt_model: str
    telegram_token_secretary: str
    telegram_token_finance: str
    telegram_token_sysadmin: str
    allowed_user_ids: frozenset[int]
    firefly_url: str
    firefly_token: str
    data_dir: str
    tz: str
    # --- Provider registry (agentcore.providers) ---
    # Additive with defaults so existing ``Settings(...)`` calls keep working.
    # The registry also reads these names from the project's .env / /opt/docker/.env.
    nvidia_api_key: str = ""
    openrouter_api_key: str = ""
    gemini_api_key: str = ""
    mistral_api_key: str = ""
    cloudflare_ai_token: str = ""
    cloudflare_account_id: str = ""
    fallback_enabled: bool = True
    tts_model: str = "playai-tts"
    tts_voice: str = "Fritz-PlayAI"

    @property
    def telegram_token(self) -> str:
        return self.telegram_token_secretary

    def token_for(self, role: str) -> str:
        return {
            "secretary": self.telegram_token_secretary,
            "finance": self.telegram_token_finance,
            "sysadmin": self.telegram_token_sysadmin,
        }.get(role, self.telegram_token_secretary)

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(
            deepseek_api_key=env("DEEPSEEK_API_KEY", ""),
            deepseek_base_url=env("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
            model_main=env("DEEPSEEK_MODEL_MAIN", "deepseek-flash"),
            model_deep=env("DEEPSEEK_MODEL_DEEP", "deepseek-v4-pro"),
            daily_budget_usd=float(env("DAILY_BUDGET_USD", "1.00")),
            groq_api_key=env("GROQ_API_KEY", ""),
            groq_base_url=env("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
            stt_model=env("GROQ_STT_MODEL", "whisper-large-v3-turbo"),
            telegram_token_secretary=env(
                "TELEGRAM_BOT_TOKEN_SECRETARY", env("TELEGRAM_BOT_TOKEN", "")
            ),
            telegram_token_finance=env("TELEGRAM_BOT_TOKEN_FINANCE", ""),
            telegram_token_sysadmin=env("TELEGRAM_BOT_TOKEN_SYSADMIN", ""),
            allowed_user_ids=_user_ids(env("TELEGRAM_ALLOWED_USER_IDS", "")),
            firefly_url=env("FIREFLY_URL", "http://firefly:8080"),
            firefly_token=env("FIREFLY_TOKEN", ""),
            data_dir=env("AGENTS_DATA", "/data"),
            tz=env("TZ", "Europe/Madrid"),
            nvidia_api_key=env("NVIDIA_API_KEY", ""),
            openrouter_api_key=env("OPENROUTER_API_KEY", ""),
            gemini_api_key=env("GEMINI_API_KEY", ""),
            mistral_api_key=env("MISTRAL_API_KEY", ""),
            cloudflare_ai_token=env("CLOUDFARE_AI", ""),
            cloudflare_account_id=env("CLOUDFAREID_ACCOUNT", ""),
            fallback_enabled=env("FALLBACK_ENABLED", "1") not in ("0", "false", "no"),
            tts_model=env("GROQ_TTS_MODEL", "playai-tts"),
            tts_voice=env("GROQ_TTS_VOICE", "Fritz-PlayAI"),
        )
