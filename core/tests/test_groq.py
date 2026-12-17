from __future__ import annotations

from unittest import mock

import httpx

from agentcore.config import Settings
from agentcore.llm.groq import GroqSpeech


def make_settings(**overrides) -> Settings:
    base = dict(
        deepseek_api_key="x",
        deepseek_base_url="http://localhost:1",
        model_main="m",
        model_deep="m",
        daily_budget_usd=1.0,
        groq_api_key="groq-key",
        groq_base_url="http://groq.test",
        stt_model="whisper",
        telegram_token_secretary="",
        telegram_token_finance="",
        telegram_token_sysadmin="",
        allowed_user_ids=frozenset(),
        firefly_url="",
        firefly_token="",
        data_dir="/tmp",
        tz="Europe/Madrid",
    )
    base.update(overrides)
    return Settings(**base)


def test_synthesize_requests_wav_from_groq_and_converts_to_ogg_opus_for_telegram():
    """Telegram's sendVoice requires an .ogg file encoded with OPUS; Groq's TTS
    only documents WAV output. synthesize() must bridge the two via ffmpeg."""
    settings = make_settings(tts_model="playai-tts", tts_voice="Fritz-PlayAI")
    speech = GroqSpeech(settings)
    wav_response = httpx.Response(
        200, content=b"RIFF....WAVEfakewav", request=httpx.Request("POST", "http://groq.test/audio/speech")
    )
    ffmpeg_proc = mock.Mock(returncode=0, stdout=b"OggSfakeopusaudio", stderr=b"")

    with mock.patch.object(httpx.Client, "post", return_value=wav_response) as post, mock.patch(
        "agentcore.llm.groq.subprocess.run", return_value=ffmpeg_proc
    ) as run:
        audio = speech.synthesize("Anotado: 3,20 en cafe.")

    # Groq request unchanged: still asks for wav (the only documented format).
    kwargs = post.call_args.kwargs
    assert post.call_args.args[0] == "http://groq.test/audio/speech"
    assert kwargs["headers"]["Authorization"] == "Bearer groq-key"
    assert kwargs["json"] == {
        "model": "playai-tts",
        "voice": "Fritz-PlayAI",
        "input": "Anotado: 3,20 en cafe.",
        "response_format": "wav",
    }

    # The wav bytes get piped through ffmpeg into ogg/opus.
    ffmpeg_args = run.call_args.args[0]
    assert ffmpeg_args[0] == "ffmpeg"
    assert "-c:a" in ffmpeg_args and "libopus" in ffmpeg_args
    assert "-f" in ffmpeg_args and "ogg" in ffmpeg_args
    assert run.call_args.kwargs["input"] == b"RIFF....WAVEfakewav"
    assert audio == b"OggSfakeopusaudio"


def test_synthesize_raises_on_http_error():
    settings = make_settings()
    speech = GroqSpeech(settings)
    error_response = httpx.Response(500, request=httpx.Request("POST", "http://groq.test/audio/speech"))

    with mock.patch.object(httpx.Client, "post", return_value=error_response):
        try:
            speech.synthesize("hola")
        except httpx.HTTPStatusError:
            pass
        else:
            raise AssertionError("expected HTTPStatusError")


def test_synthesize_raises_if_ffmpeg_conversion_fails():
    settings = make_settings()
    speech = GroqSpeech(settings)
    wav_response = httpx.Response(
        200, content=b"not really a wav", request=httpx.Request("POST", "http://groq.test/audio/speech")
    )
    ffmpeg_proc = mock.Mock(returncode=1, stdout=b"", stderr=b"Invalid data found")

    with mock.patch.object(httpx.Client, "post", return_value=wav_response), mock.patch(
        "agentcore.llm.groq.subprocess.run", return_value=ffmpeg_proc
    ):
        try:
            speech.synthesize("hola")
        except RuntimeError as exc:
            assert "Invalid data found" in str(exc)
        else:
            raise AssertionError("expected RuntimeError on ffmpeg failure")
