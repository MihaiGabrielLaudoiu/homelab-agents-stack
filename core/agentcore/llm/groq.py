from __future__ import annotations

import subprocess

import httpx

from agentcore.config import Settings


class GroqSpeech:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def transcribe(self, audio: bytes, filename: str = "audio.ogg", language: str = "es") -> str:
        headers = {"Authorization": f"Bearer {self.settings.groq_api_key}"}
        data = {"model": self.settings.stt_model, "language": language, "response_format": "json"}
        files = {"file": (filename, audio, "application/octet-stream")}
        with httpx.Client(timeout=120) as client:
            response = client.post(
                f"{self.settings.groq_base_url}/audio/transcriptions",
                headers=headers,
                data=data,
                files=files,
            )
            response.raise_for_status()
            return response.json().get("text", "").strip()

    def synthesize(self, text: str) -> bytes:
        headers = {"Authorization": f"Bearer {self.settings.groq_api_key}"}
        payload = {
            "model": self.settings.tts_model,
            "voice": self.settings.tts_voice,
            "input": text,
            "response_format": "wav",
        }
        with httpx.Client(timeout=120) as client:
            response = client.post(
                f"{self.settings.groq_base_url}/audio/speech",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
            wav_bytes = response.content
        return _wav_to_ogg_opus(wav_bytes)


def _wav_to_ogg_opus(wav_bytes: bytes) -> bytes:
    """Telegram's sendVoice requires an .ogg file encoded with OPUS; Groq's TTS
    only documents WAV output. Converts via ffmpeg (installed in the bot image)."""
    proc = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-c:a", "libopus", "-f", "ogg", "-"],
        input=wav_bytes,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg wav->ogg/opus falló: {proc.stderr.decode(errors='replace')[:500]}")
    return proc.stdout
