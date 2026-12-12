"""Deterministic multilingual urgency gate checked before any LLM invocation."""

import re

from i18n import get_template, normalize_language

# Rule-based emergency/urgency phrases across English, Hindi, Kannada, and Telugu
# (both native scripts and common Romanized forms).
_URGENCY_KEYWORDS = (
    # English
    "chest pain",
    "chest tightness",
    "heart attack",
    "can't breathe",
    "cannot breathe",
    "difficulty breathing",
    "hard to breathe",
    "trouble breathing",
    "shortness of breath",
    "not breathing",
    "bleeding",
    "heavy bleeding",
    "blood loss",
    "unconscious",
    "fainted",
    "passed out",
    "unresponsive",
    "suicidal",
    "suicide",
    "kill myself",
    "end my life",
    "self harm",
    "self-harm",
    "overdose",
    "stroke",
    "seizure",
    "choking",
    "severe pain",
    "collapsed",
    "emergency",
    # Hindi (Devanagari + Romanized)
    "सीने में दर्द",
    "छाती में दर्द",
    "सांस नहीं",
    "साँस नहीं",
    "सांस लेने में",
    "साँस लेने में",
    "दम घुट",
    "खून बह",
    "ज्यादा खून",
    "बेहोश",
    "आत्महत्या",
    "खुद को नुकसान",
    "मरना चाहता",
    "मरना चाहती",
    "दिल का दौरा",
    "आपातकाल",
    "seene mein dard",
    "sine me dard",
    "chhati mein dard",
    "saans nahi",
    "sans nahi",
    "khoon beh",
    "khun bah",
    "behosh",
    # Kannada (Kannada script + Romanized)
    "ಎದೆ ನೋವು",
    "ಉಸಿರಾಡಲು ಆಗುತ್ತಿಲ್ಲ",
    "ಉಸಿರಾಡಲು ಕಷ್ಟ",
    "ಉಸಿರು ಕಟ್ಟುತ್ತಿದೆ",
    "ರಕ್ತಸ್ರಾವ",
    "ರಕ್ತ ಬರುತ್ತಿದೆ",
    "ಪ್ರಜ್ಞೆ ತಪ್ಪಿ",
    "ಪ್ರಜ್ಞೆ ಇಲ್ಲ",
    "ಆತ್ಮಹತ್ಯೆ",
    "ತುರ್ತು",
    "ede novu",
    "usiradalu",
    "raktasrava",
    "prajne tappi",
    # Telugu (Telugu script + Romanized)
    "ఛాతీ నొప్పి",
    "గుండె నొప్పి",
    "శ్వాస తీసుకోలేక",
    "ఊపిరి ఆడడం లేదు",
    "ఊపిరి ఆడటం లేదు",
    "రక్తస్రావం",
    "రక్తం కారుతోంది",
    "స్పృహ తప్పి",
    "స్పృహ లేదు",
    "ఆత్మహత్య",
    "అత్యవసర",
    "chati noppi",
    "gunde noppi",
    "shvasa",
    "oopiri",
    "raktasravam",
    "spruha tappi",
)


def check_urgency(text: str, language: str = "English") -> dict:
    """Return urgency detection result without invoking any LLM or verification."""
    lang = normalize_language(language)
    normalized = re.sub(r"\s+", " ", (text or "").strip().lower())
    for kw in _URGENCY_KEYWORDS:
        kw_lower = kw.lower()
        if kw_lower.isascii() and " " not in kw_lower and "-" not in kw_lower:
            matched = bool(re.search(rf"\b{re.escape(kw_lower)}\b", normalized))
        else:
            matched = kw_lower in normalized
        if matched:
            return {
                "urgent": True,
                "matched": kw,
                "reply": get_template(lang, "urgent_handoff"),
            }
    return {"urgent": False, "matched": None, "reply": ""}
