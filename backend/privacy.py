"""Privacy helpers for masking phone numbers in logs, turns, and dashboard payloads."""

import re
from typing import Any

# Matches standalone phone-like digit sequences (>= 6 digits, optional leading +, spaces, hyphens).
# Explicitly avoids ISO dates (YYYY-MM-DD) and timestamps via negative lookahead/validation.
_PHONE_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9-])(\+?\d[\d\s\-]{4,18}\d)(?![A-Za-z0-9-])")
_ISO_DATE_LIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def normalize_phone(phone: str) -> str:
    """Normalize a phone string by stripping whitespace and common punctuation."""
    cleaned = re.sub(r"[\s\-()]", "", (phone or "").strip())
    return cleaned


def mask_phone(phone: str | None) -> str:
    """Mask all but the last 3 digits of a phone number."""
    if not phone:
        return ""
    digits = re.sub(r"\D", "", str(phone))
    if not digits:
        return "***"
    if len(digits) <= 3:
        return "*" * len(digits)
    return "*" * (len(digits) - 3) + digits[-3:]


def mask_phones_in_text(text: str) -> str:
    """Mask phone-like numeric sequences in free text, preserving only the last 3 digits."""
    if not text:
        return text

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        if _ISO_DATE_LIKE_RE.match(raw):
            return raw
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 6:
            return raw
        return mask_phone(digits)

    return _PHONE_CANDIDATE_RE.sub(_replace, text)


def mask_sensitive_data(value: Any) -> Any:
    """Recursively mask phone fields and phone numbers in dicts/lists for safe logging."""
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for k, v in value.items():
            if k.lower() in {"phone", "patient_phone", "phone_number"} and isinstance(v, str):
                masked[k] = mask_phone(v)
            else:
                masked[k] = mask_sensitive_data(v)
        return masked
    if isinstance(value, list):
        return [mask_sensitive_data(item) for item in value]
    if isinstance(value, str):
        return mask_phones_in_text(value)
    return value
