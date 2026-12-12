"""Sarvam Text-to-Speech client wrapper for /tts endpoint."""

import os
import httpx

from i18n import get_language_code

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"


class TTSUnavailableError(Exception):
    """Raised when Sarvam TTS is unconfigured or fails so frontend falls back cleanly."""


def synthesize_speech(text: str, language: str = "English") -> dict:
    """Call Sarvam AI Text-to-Speech API and return base64 WAV audio + language_code."""
    clean_text = (text or "").strip()
    if not clean_text:
        raise TTSUnavailableError("Empty text cannot be synthesized.")

    lang_code = get_language_code(language)
    api_key = os.getenv("SARVAM_API_KEY")
    if not api_key:
        raise TTSUnavailableError("SARVAM_API_KEY is not configured.")

    model = os.getenv("SAATHI_SARVAM_TTS_MODEL", "bulbul:v3")
    payload = {
        "text": clean_text[:2500],
        "target_language_code": lang_code,
        "language_code": lang_code,
        "model": model,
        "enable_preprocessing": True,
    }
    speaker = os.getenv("SAATHI_SARVAM_TTS_SPEAKER")
    if speaker:
        payload["speaker"] = speaker

    try:
        resp = httpx.post(
            SARVAM_TTS_URL,
            headers={
                "api-subscription-key": api_key,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15.0,
        )
        resp.raise_for_status()
        data = resp.json()
        audio_b64 = None
        if isinstance(data.get("audios"), list) and data["audios"]:
            audio_b64 = data["audios"][0]
        elif isinstance(data.get("audio"), str):
            audio_b64 = data["audio"]
        if not audio_b64:
            raise TTSUnavailableError("Sarvam TTS response did not contain audio.")
        return {
            "audio_base64": audio_b64,
            "mime_type": "audio/wav",
            "language_code": lang_code,
            "provider": "sarvam",
            "model": model,
        }
    except TTSUnavailableError:
        raise
    except Exception as exc:
        raise TTSUnavailableError(f"Sarvam TTS request failed: {exc}") from exc
