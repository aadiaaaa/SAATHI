"""Single-entry LLM orchestration layer with tool calling and multilingual templates."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import os
import re
import threading
import time
from typing import Any, Callable

from domain import DEPARTMENTS, DOCTOR_TO_DEPARTMENT
from i18n import (
    format_arrival_note,
    format_datetime_readback,
    get_language_code,
    get_template,
    normalize_language,
)

ToolExecutor = Callable[[str, dict[str, Any]], dict[str, Any]]

AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "register_patient",
        "description": "Register a new synthetic patient with name, phone, date of birth (YYYY-MM-DD), and preferred language.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Full synthetic patient name"},
                "phone": {"type": "string", "description": "Synthetic phone number"},
                "dob": {"type": "string", "description": "Date of birth in YYYY-MM-DD format"},
                "language": {
                    "type": "string",
                    "description": "Preferred language (English, Hindi, Kannada, Telugu)",
                },
            },
            "required": ["name", "phone", "dob"],
        },
    },
    {
        "type": "function",
        "name": "verify_patient",
        "description": "Verify a returning synthetic patient using both phone number and date of birth (YYYY-MM-DD).",
        "parameters": {
            "type": "object",
            "properties": {
                "phone": {"type": "string", "description": "Registered phone number"},
                "dob": {"type": "string", "description": "Registered date of birth (YYYY-MM-DD)"},
            },
            "required": ["phone", "dob"],
        },
    },
    {
        "type": "function",
        "name": "list_slots",
        "description": "List available unbooked appointment slots for a hospital doctor.",
        "parameters": {
            "type": "object",
            "properties": {
                "doctor": {"type": "string", "description": "Exact doctor name from hospital departments"},
                "department": {"type": "string", "description": "Optional department name"},
            },
            "required": ["doctor"],
        },
    },
    {
        "type": "function",
        "name": "book",
        "description": "Book an available slot for a verified patient.",
        "parameters": {
            "type": "object",
            "properties": {
                "patient_id": {"type": "string", "description": "Verified patient ID (PAT-...)"},
                "department": {"type": "string", "description": "Department name"},
                "doctor": {"type": "string", "description": "Doctor name"},
                "slot": {"type": "string", "description": "Exact ISO slot string from list_slots"},
                "travel_time_range": {"type": "string", "description": "Optional travel-time range"},
                "fasting_required": {"type": "boolean", "description": "Whether fasting preparation is required"},
                "wheelchair_needed": {"type": "boolean", "description": "Whether wheelchair assistance is needed"},
            },
            "required": ["patient_id", "department", "doctor", "slot"],
        },
    },
    {
        "type": "function",
        "name": "reschedule",
        "description": "Reschedule an existing active appointment to a new available slot.",
        "parameters": {
            "type": "object",
            "properties": {
                "appointment_id": {"type": "string", "description": "Active appointment ID (APT-...)"},
                "new_slot": {"type": "string", "description": "Exact new ISO slot string from list_slots"},
            },
            "required": ["appointment_id", "new_slot"],
        },
    },
    {
        "type": "function",
        "name": "get_knowledge",
        "description": "Look up approved non-clinical hospital information (general, cardiology, laboratory, preparation).",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "Knowledge topic key"},
            },
            "required": ["topic"],
        },
    },
    {
        "type": "function",
        "name": "handoff_to_staff",
        "description": "Create a human staff handoff task when requested or when an issue cannot be resolved automatically.",
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Short reason code or category"},
                "summary": {"type": "string", "description": "Concise summary for hospital staff (no raw phone numbers)"},
            },
            "required": ["reason", "summary"],
        },
    },
]

SYSTEM_INSTRUCTION = """You are SAATHI, a polite voice-first hospital coordination assistant using synthetic demonstration data only.
Strict operational rules:
1. NEVER write to the database directly; use the provided tools for every patient, slot, booking, knowledge, or staff action.
2. NEVER invent appointment availability or confirm a booking/reschedule/verification unless the tool result explicitly succeeded (ok: true).
3. If any tool returns an error (ok: false), apologise clearly in the caller's language and offer human staff handoff.
4. NEVER provide medical diagnosis, treatment recommendations, or medication/dosage advice. Politely decline and offer to connect with hospital staff.
5. Reply in the caller's selected language (English, Hindi, Kannada, or Telugu); if the caller mixes Hindi and English, mirror that naturally.
6. NEVER translate clinical instructions returned by get_knowledge; keep approved clinical/preparation text verbatim.
7. If information is unknown or not in get_knowledge, use the provided template fallback for the caller's language and offer staff handoff.
8. Read dates and numbers naturally in the caller's language."""

_MEDICAL_ADVICE_RE = re.compile(
    r"\b(diagnos\w*|prescrib\w*|medicine|medication|tablet|pill|dosage|dose|antibiotic|painkiller|"
    r"what should i take|which drug|cure|treatment for|symptoms? mean|do i have)\b",
    re.IGNORECASE,
)

_DEPARTMENT_ALIASES = {
    "Cardiology": ("cardiology", "कार्डियोलॉजी", "हृदय", "ಕಾರ್ಡಿಯಾಲಜಿ", "ಹೃದಯ", "కార్డియాలజీ", "గుండె"),
    "General Medicine": ("general medicine", "जनरल मेडिसिन", "सामान्य", "ಜನರಲ್ ಮೆಡಿಸಿನ್", "జనరల్ మెడిసిన్"),
    "Orthopaedics": ("orthopaedics", "orthopedics", "हड्डी", "ಆರ್ಥೋಪೆಡಿಕ್ಸ್", "ఆర్థోపెడిక్స్"),
    "ENT": ("ent", "ईएनटी", "कान नाक गला", "ಇಎನ್‌ಟಿ", "ఇఎన్‌టి"),
}


def _extract_doctor(text: str) -> str | None:
    lower = text.lower()
    for doc in DOCTOR_TO_DEPARTMENT:
        if doc.lower() in lower or doc.lower().replace("dr. ", "") in lower:
            return doc
    return None


def _extract_department(text: str) -> str | None:
    lower = text.lower()
    for dept, aliases in _DEPARTMENT_ALIASES.items():
        if any(alias in lower for alias in aliases):
            return dept
    return None


def _extract_preferred_slot(text: str, available_slots: list[str]) -> str | None:
    """Match spoken time hints (e.g., '11 am', '2 pm', '14:00', 'afternoon') to available slots."""
    if not available_slots:
        return None
    lower = (text or "").lower()

    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b", lower)
    if m and (m.group(3) or m.group(2) is not None):
        hour = int(m.group(1))
        minute = int(m.group(2) or "00")
        meridiem = (m.group(3) or "").replace(".", "")
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        target_hhmm = f"T{hour:02d}:{minute:02d}"
        for slot in available_slots:
            if target_hhmm in slot:
                return slot
        target_hh = f"T{hour:02d}:"
        for slot in available_slots:
            if target_hh in slot:
                return slot

    if any(w in lower for w in ("afternoon", "evening", "दोपहर", "शाम", "ಮಧ್ಯಾಹ್ನ", "ಸಂಜೆ", "మధ్యాహ్నం", "సాయంత్రం")):
        for slot in available_slots:
            hour = int(slot.split("T")[1].split(":")[0])
            if hour >= 12:
                return slot

    if any(w in lower for w in ("morning", "सुबह", "ಬೆಳಿಗ್ಗೆ", "ఉదయం")):
        for slot in available_slots:
            hour = int(slot.split("T")[1].split(":")[0])
            if hour < 12:
                return slot

    return available_slots[0]


def _local_tool_agent(
    history: list[dict[str, Any]],
    user_text: str,
    language: str,
    session_context: dict[str, Any],
    tool_executor: ToolExecutor,
) -> dict[str, Any]:
    """Deterministic local tool-calling dispatcher producing localized template replies."""
    lang = normalize_language(language)
    lower = (user_text or "").strip().lower()
    executed: list[dict[str, Any]] = []
    escalated = False

    def run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal escalated
        res = tool_executor(name, args)
        executed.append({"name": name, "arguments": args, "result": res})
        if name == "handoff_to_staff" and res.get("ok"):
            escalated = True
        return res

    if _MEDICAL_ADVICE_RE.search(user_text or ""):
        return {
            "reply": get_template(lang, "medical_refusal"),
            "tool_calls": executed,
            "escalated": False,
        }

    # Explicit staff handoff request
    if any(
        k in lower
        for k in (
            "staff",
            "human",
            "nurse",
            "receptionist",
            "help me",
            "speak to someone",
            "escalate",
            "स्टाफ",
            "ಸಿಬ್ಬಂದಿ",
            "సిబ్బంది",
        )
    ):
        res = run_tool(
            "handoff_to_staff",
            {"reason": "PATIENT_REQUEST", "summary": f"Patient requested staff assistance ({lang})."},
        )
        if res.get("ok"):
            return {
                "reply": get_template(lang, "handoff_ok", task_id=res.get("task_id", "")),
                "tool_calls": executed,
                "escalated": True,
            }
        return {
            "reply": get_template(lang, "error_handoff"),
            "tool_calls": executed,
            "escalated": False,
        }

    apt_match = re.search(r"\b(APT-[A-F0-9]{6,12})\b", user_text, re.IGNORECASE)
    slot_match = re.search(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})\b", user_text)
    dob_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", user_text)
    phone_match = re.search(r"(?<!\d)(\+?\d{6,15})(?!\d)", re.sub(r"[\s\-()]", " ", user_text))

    if ("reschedule" in lower or "रीशेड्यूल" in lower or "ಮರುಹೊಂದ" in lower or "రీషెడ్యూల్" in lower):
        target_apt_id = apt_match.group(1).upper() if apt_match else session_context.get("appointment_id")
        if target_apt_id and slot_match:
            res = run_tool(
                "reschedule",
                {"appointment_id": target_apt_id, "new_slot": slot_match.group(1)},
            )
            if res.get("ok"):
                return {
                    "reply": get_template(
                        lang,
                        "reschedule_confirmed",
                        doctor=res["doctor"],
                        slot_readback=format_datetime_readback(res["slot"], lang),
                        appointment_id=res["appointment_id"],
                    ),
                    "tool_calls": executed,
                    "escalated": False,
                }
            return {
                "reply": get_template(lang, "reschedule_failed", error=res.get("error", "slot unavailable")),
                "tool_calls": executed,
                "escalated": False,
            }
        if target_apt_id:
            target_doc = session_context.get("doctor") or "Dr. Meera Rao"
            target_dept = session_context.get("department") or DOCTOR_TO_DEPARTMENT[target_doc]
            slots_res = run_tool("list_slots", {"doctor": target_doc, "department": target_dept})
            chosen = _extract_preferred_slot(user_text, slots_res.get("slots", []))
            if chosen:
                res = run_tool("reschedule", {"appointment_id": target_apt_id, "new_slot": chosen})
                if res.get("ok"):
                    return {
                        "reply": get_template(
                            lang,
                            "reschedule_confirmed",
                            doctor=res["doctor"],
                            slot_readback=format_datetime_readback(res["slot"], lang),
                            appointment_id=res["appointment_id"],
                        ),
                        "tool_calls": executed,
                        "escalated": False,
                    }
                return {
                    "reply": get_template(lang, "reschedule_failed", error=res.get("error", "slot unavailable")),
                    "tool_calls": executed,
                    "escalated": False,
                }

    is_register_cmd = any(k in lower for k in ("register", "पंजीक", "ನೋಂದಣಿ", "ನೋಂದಾಯ", "నమోదు"))
    is_verify_cmd = any(k in lower for k in ("verify", "returning", "check my profile", "सत्याप", "ಪರಿಶೀಲ", "ధృవీకర"))

    if is_verify_cmd or (phone_match and dob_match and not is_register_cmd):
        if not (phone_match and dob_match):
            return {
                "reply": get_template(lang, "need_verify"),
                "tool_calls": executed,
                "escalated": False,
            }
        res = run_tool("verify_patient", {"phone": phone_match.group(1), "dob": dob_match.group(1)})
        if res.get("ok"):
            return {
                "reply": get_template(lang, "verify_success", name=res["name"], patient_id=res["patient_id"]),
                "tool_calls": executed,
                "escalated": False,
            }
        return {
            "reply": get_template(lang, "verify_failed"),
            "tool_calls": executed,
            "escalated": False,
        }

    if is_register_cmd:
        name_match = re.search(
            r"(?:name|नाम|ಹೆಸರು|పేరు)(?:\s+is|\s*:)?\s+([^\d\n]{2,40})",
            user_text,
            re.IGNORECASE,
        )
        if name_match and phone_match and dob_match:
            clean_name = re.sub(r"\s+(?:phone|dob|है)\s*$", "", name_match.group(1).strip(), flags=re.IGNORECASE)
            res = run_tool(
                "register_patient",
                {
                    "name": clean_name,
                    "phone": phone_match.group(1),
                    "dob": dob_match.group(1),
                    "language": lang,
                },
            )
            if res.get("ok"):
                return {
                    "reply": get_template(lang, "register_success", name=res["name"], patient_id=res["patient_id"]),
                    "tool_calls": executed,
                    "escalated": False,
                }
            return {
                "reply": get_template(lang, "register_failed", error=res.get("error", "validation error")),
                "tool_calls": executed,
                "escalated": False,
            }

    doctor = _extract_doctor(user_text)
    department = _extract_department(user_text)
    if not doctor and not department and ("book" in lower or "बुक" in lower or "ಬುಕ್" in lower or "బుక్" in lower or slot_match):
        doctor = session_context.get("doctor")
        department = session_context.get("department")
    if not doctor and department:
        doctor = next((d["doctors"][0] for d in DEPARTMENTS if d["name"] == department), None)
    if doctor and not department:
        department = DOCTOR_TO_DEPARTMENT[doctor]

    if "book" in lower or "बुक" in lower or "ಬುಕ್" in lower or "బుక్" in lower or slot_match:
        patient_id = session_context.get("patient_id")
        if not patient_id:
            return {
                "reply": get_template(lang, "need_book_details"),
                "tool_calls": executed,
                "escalated": False,
            }
        if not doctor:
            doctor = "Dr. Meera Rao"
            department = "Cardiology"
        if not slot_match:
            slots_res = run_tool("list_slots", {"doctor": doctor, "department": department})
            chosen_slot = _extract_preferred_slot(user_text, slots_res.get("slots", []))
            if not slots_res.get("ok") or not chosen_slot:
                return {
                    "reply": get_template(lang, "slots_none", doctor=doctor, department=department),
                    "tool_calls": executed,
                    "escalated": False,
                }
        else:
            chosen_slot = slot_match.group(1)
        book_res = run_tool(
            "book",
            {
                "patient_id": patient_id,
                "department": department,
                "doctor": doctor,
                "slot": chosen_slot,
                "travel_time_range": session_context.get("travel_time_range"),
                "fasting_required": bool(session_context.get("fasting_required")),
                "wheelchair_needed": bool(session_context.get("wheelchair_needed")),
            },
        )
        if book_res.get("ok"):
            lh = book_res.get("leave_home") or {}
            arrival_note = format_arrival_note(lh, lang)
            return {
                "reply": get_template(
                    lang,
                    "booking_confirmed",
                    department=book_res["department"],
                    doctor=book_res["doctor"],
                    slot_readback=format_datetime_readback(book_res["slot"], lang),
                    appointment_id=book_res["appointment_id"],
                    arrival_note=arrival_note,
                ),
                "tool_calls": executed,
                "escalated": False,
            }
        return {
            "reply": get_template(lang, "booking_failed", error=book_res.get("error", "unavailable")),
            "tool_calls": executed,
            "escalated": False,
        }

    if (
        any(
            k in lower
            for k in (
                "slot",
                "availability",
                "available",
                "appointment",
                "doctor",
                "schedule",
                "स्लॉट",
                "अपॉइंटमेंट",
                "डॉक्टर",
                "ಸ್ಲಾಟ್",
                "ಅಪಾಯಿಂಟ್",
                "ವೈದ್ಯ",
                "స్లాట్",
                "అపాయింట్",
                "డాక్టర్",
            )
        )
        or doctor
        or department
    ):
        target_doc = doctor or "Dr. Meera Rao"
        target_dept = department or DOCTOR_TO_DEPARTMENT[target_doc]
        res = run_tool("list_slots", {"doctor": target_doc, "department": target_dept})
        if res.get("ok"):
            if not res["slots"]:
                return {
                    "reply": get_template(lang, "slots_none", doctor=res["doctor"], department=res["department"]),
                    "tool_calls": executed,
                    "escalated": False,
                }
            preview = "; ".join(format_datetime_readback(s, lang) for s in res["slots"][:3])
            return {
                "reply": get_template(
                    lang,
                    "slots_available",
                    doctor=res["doctor"],
                    department=res["department"],
                    count=len(res["slots"]),
                    preview=preview,
                ),
                "tool_calls": executed,
                "escalated": False,
            }
        return {
            "reply": get_template(lang, "error_handoff"),
            "tool_calls": executed,
            "escalated": False,
        }

    knowledge_triggers = {
        "cardiology": ("cardiology", "heart clinic"),
        "laboratory": ("laboratory", "lab ", "blood test", "प्रयोगशाला", "ಲ್ಯಾಬ್", "ల్యాబ్"),
        "preparation": ("preparation", "prep", "fasting", "तैयारी", "उपवास", "ತಯಾರಿ", "ಸಿದ್ಧತೆ", "తయారీ", "సన్నాహక"),
        "general": ("general", "hours", "timing", "parking", "direction", "address", "समय", "पता", "ಪಾರ್ಕಿಂಗ್", "ಸಮಯ", "వివరాలు", "వేళలు", "పార్కింగ్"),
    }
    for topic, triggers in knowledge_triggers.items():
        if any(tr in lower for tr in triggers):
            res = run_tool("get_knowledge", {"topic": topic})
            if res.get("ok"):
                # Clinical instructions are never translated.
                return {"reply": res["answer"], "tool_calls": executed, "escalated": False}

    if any(
        k in lower
        for k in (
            "hello",
            "hi",
            "namaste",
            "namaskara",
            "namaskaram",
            "नमस्ते",
            "ನಮಸ್ಕಾರ",
            "నమస్కారం",
        )
    ):
        return {
            "reply": get_template(lang, "greeting"),
            "tool_calls": executed,
            "escalated": False,
        }

    run_tool("get_knowledge", {"topic": user_text[:40]})
    return {
        "reply": get_template(lang, "unknown_fallback"),
        "tool_calls": executed,
        "escalated": False,
    }


_CB_LOCK = threading.Lock()
_CB_FAILURES: deque[float] = deque()
_CB_OPEN_UNTIL: float = 0.0
FAILURE_WINDOW_SEC = 10.0
FAILURE_THRESHOLD = 3
RECOVERY_COOLDOWN_SEC = 30.0


def reset_circuit_breaker() -> None:
    """Reset circuit breaker state cleanly (used by demo seed and evals)."""
    global _CB_OPEN_UNTIL
    with _CB_LOCK:
        _CB_FAILURES.clear()
        _CB_OPEN_UNTIL = 0.0


def get_circuit_breaker_status(now_monotonic: float | None = None) -> dict[str, Any]:
    """Return current LLM circuit breaker state with auto-recovery after 30s cooldown."""
    global _CB_OPEN_UNTIL
    now_m = time.monotonic() if now_monotonic is None else float(now_monotonic)
    with _CB_LOCK:
        while _CB_FAILURES and (now_m - _CB_FAILURES[0]) > FAILURE_WINDOW_SEC:
            _CB_FAILURES.popleft()
        if _CB_OPEN_UNTIL > 0.0 and now_m >= _CB_OPEN_UNTIL:
            # Auto-recover after 30s cooldown
            _CB_OPEN_UNTIL = 0.0
            _CB_FAILURES.clear()
        is_open = _CB_OPEN_UNTIL > now_m
        cooldown_remaining = round(max(0.0, _CB_OPEN_UNTIL - now_m), 1) if is_open else 0.0
        return {
            "state": "OPEN" if is_open else "CLOSED",
            "consecutive_failures": len(_CB_FAILURES),
            "cooldown_remaining_sec": cooldown_remaining,
        }


def _record_cb_failure(now_monotonic: float | None = None) -> bool:
    """Record an LLM failure and trip circuit OPEN if 3 failures occur within 10s."""
    global _CB_OPEN_UNTIL
    now_m = time.monotonic() if now_monotonic is None else float(now_monotonic)
    with _CB_LOCK:
        while _CB_FAILURES and (now_m - _CB_FAILURES[0]) > FAILURE_WINDOW_SEC:
            _CB_FAILURES.popleft()
        _CB_FAILURES.append(now_m)
        if len(_CB_FAILURES) >= FAILURE_THRESHOLD:
            _CB_OPEN_UNTIL = now_m + RECOVERY_COOLDOWN_SEC
            return True
        return False


def _record_cb_success() -> None:
    global _CB_OPEN_UNTIL
    with _CB_LOCK:
        _CB_FAILURES.clear()
        _CB_OPEN_UNTIL = 0.0


def _run_gemini_with_tools(
    api_key: str,
    model: str,
    turn_instruction: str,
    prompt: str,
    tool_executor: ToolExecutor,
) -> dict[str, Any]:
    from google import genai

    client = genai.Client(api_key=api_key)
    interaction = client.interactions.create(
        model=model,
        system_instruction=turn_instruction,
        tools=AGENT_TOOLS,
        input=prompt,
    )

    executed: list[dict[str, Any]] = []
    escalated = False

    for _ in range(5):
        calls = [s for s in (interaction.steps or []) if getattr(s, "type", None) == "function_call"]
        if not calls:
            break
        tool_inputs = []
        for call in calls:
            args = dict(call.arguments or {})
            res = tool_executor(call.name, args)
            executed.append({"name": call.name, "arguments": args, "result": res})
            if call.name == "handoff_to_staff" and res.get("ok"):
                escalated = True
            tool_inputs.append(
                {
                    "type": "function_result",
                    "call_id": call.id,
                    "name": call.name,
                    "result": res,
                }
            )
        interaction = client.interactions.create(
            model=model,
            previous_interaction_id=interaction.id,
            system_instruction=turn_instruction,
            tools=AGENT_TOOLS,
            input=tool_inputs,
        )

    reply_text = (interaction.output_text or "").strip()
    if not reply_text:
        raise RuntimeError("Empty model reply")
    return {
        "reply": reply_text,
        "tool_calls": executed,
        "escalated": escalated,
        "model": model,
        "execution_mode": "gemini",
    }


def call_llm(
    history: list[dict[str, Any]],
    user_text: str,
    language: str,
    session_context: dict[str, Any],
    tool_executor: ToolExecutor,
    model_name: str | None = None,
    timeout_seconds: float | None = None,
    now_monotonic: float | None = None,
) -> dict[str, Any]:
    """Single LLM entrypoint with 3.5s timeout, 3-in-10s circuit breaker, and local fallback."""
    lang = normalize_language(language)
    lang_code = get_language_code(lang)
    model = model_name or os.getenv("SAATHI_LLM_MODEL", "gemini-4-hydrogen")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    timeout_s = float(timeout_seconds if timeout_seconds is not None else os.getenv("SAATHI_LLM_TIMEOUT_SEC", "3.5"))

    if not api_key:
        result = _local_tool_agent(history, user_text, lang, session_context, tool_executor)
        result["model"] = f"{model} (local-fallback)"
        result["execution_mode"] = "local_fallback"
        return result

    cb = get_circuit_breaker_status(now_monotonic=now_monotonic)
    if cb["state"] == "OPEN":
        result = _local_tool_agent(history, user_text, lang, session_context, tool_executor)
        result["model"] = f"{model} (circuit-breaker-local)"
        result["execution_mode"] = "circuit_breaker"
        return result

    transcript_lines = [f"{t['role'].upper()}: {t['text']}" for t in history[-8:]]
    fallback_template = get_template(lang, "unknown_fallback")
    turn_instruction = (
        f"{SYSTEM_INSTRUCTION}\n\n"
        f"Active caller language: {lang} ({lang_code}).\n"
        f"Exact unknown-info fallback template for this language: \"{fallback_template}\""
    )
    context_note = (
        f"Selected language: {lang} ({lang_code})\n"
        f"Verified patient_id: {session_context.get('patient_id') or 'None'}\n"
        f"Recent turns:\n" + ("\n".join(transcript_lines) if transcript_lines else "(none)")
    )
    prompt = f"{context_note}\n\nUSER: {user_text}"

    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(
        _run_gemini_with_tools,
        api_key,
        model,
        turn_instruction,
        prompt,
        tool_executor,
    )
    try:
        res = future.result(timeout=timeout_s)
        _record_cb_success()
        return res
    except (FuturesTimeoutError, Exception) as exc:
        future.cancel()
        tripped = _record_cb_failure(now_monotonic=now_monotonic)
        result = _local_tool_agent(history, user_text, lang, session_context, tool_executor)
        result["model"] = f"{model} (circuit-breaker-local)" if tripped else f"{model} (timeout-local-fallback)"
        result["execution_mode"] = "circuit_breaker" if tripped else "local_fallback"
        result["fallback_reason"] = "timeout" if isinstance(exc, FuturesTimeoutError) else str(exc)
        return result
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
