"""Sarvam Text-to-Speech and Speech-to-Text client wrappers."""

import base64
import os
import httpx

from i18n import get_language_code

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"


class TTSUnavailableError(Exception):
    """Raised when Sarvam TTS is unconfigured or fails so frontend falls back cleanly."""


class STTUnavailableError(Exception):
    """Raised when Sarvam STT is unconfigured or fails so frontend falls back cleanly."""


def synthesize_speech(text: str, language: str = "English", calm_pace: bool = False) -> dict:
    """Call Sarvam AI Text-to-Speech API and return base64 WAV audio + language_code."""
    clean_text = (text or "").strip()
    if not clean_text:
        raise TTSUnavailableError("Empty text cannot be synthesized.")

    lang_code = get_language_code(language)
    api_key = os.getenv("SARVAM_API_KEY")
    if not api_key:
        raise TTSUnavailableError("SARVAM_API_KEY is not configured.")

    model = os.getenv("SAATHI_SARVAM_TTS_MODEL", "bulbul:v3")
    pace = 0.8 if calm_pace else 1.0
    payload = {
        "text": clean_text[:2500],
        "target_language_code": lang_code,
        "language_code": lang_code,
        "model": model,
        "pace": pace,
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
            "pace": pace,
            "calm_pace": bool(calm_pace),
        }
    except TTSUnavailableError:
        raise
    except Exception as exc:
        raise TTSUnavailableError(f"Sarvam TTS request failed: {exc}") from exc


def transcribe_speech(
    audio_base64: str,
    language: str = "English",
    mime_type: str = "audio/webm",
) -> dict:
    """Call Sarvam AI Speech-to-Text API (saarika:v2.5) with graceful unavailability error."""
    raw_b64 = (audio_base64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    if not raw_b64:
        raise STTUnavailableError("Audio payload cannot be empty.")

    api_key = os.getenv("SARVAM_API_KEY")
    if not api_key:
        raise STTUnavailableError("SARVAM_API_KEY is not configured.")

    try:
        audio_bytes = base64.b64decode(raw_b64)
    except Exception as exc:
        raise STTUnavailableError("Invalid base64 audio payload.") from exc

    lang_code = get_language_code(language)
    model = os.getenv("SAATHI_SARVAM_STT_MODEL", "saarika:v2.5")
    ext = "wav" if "wav" in mime_type else ("mp3" if "mpeg" in mime_type else "webm")

    try:
        resp = httpx.post(
            SARVAM_STT_URL,
            headers={"api-subscription-key": api_key},
            files={"file": (f"recording.{ext}", audio_bytes, mime_type or "audio/webm")},
            data={"model": model, "language_code": lang_code},
            timeout=10.0,
        )
        resp.raise_for_status()
        data = resp.json()
        transcript = (data.get("transcript") or data.get("text") or "").strip()
        if not transcript:
            raise STTUnavailableError("Sarvam STT returned an empty transcript.")
        return {
            "transcript": transcript,
            "language_code": lang_code,
            "provider": "sarvam",
            "model": model,
        }
    except STTUnavailableError:
        raise
    except Exception as exc:
        raise STTUnavailableError(f"Sarvam STT request failed: {exc}") from exc
