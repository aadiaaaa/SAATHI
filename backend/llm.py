"""Single-entry LLM orchestration layer with tool calling and multilingual templates."""

import os
import re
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

    if ("reschedule" in lower or "रीशेड्यूल" in lower or "ಮರುಹೊಂದ" in lower or "రీషెడ్యూల్" in lower) and apt_match and slot_match:
        res = run_tool(
            "reschedule",
            {"appointment_id": apt_match.group(1).upper(), "new_slot": slot_match.group(1)},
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
            if not slots_res.get("ok") or not slots_res.get("slots"):
                return {
                    "reply": get_template(lang, "slots_none", doctor=doctor, department=department),
                    "tool_calls": executed,
                    "escalated": False,
                }
            chosen_slot = slots_res["slots"][0]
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

    for topic in ("cardiology", "laboratory", "preparation", "general"):
        if topic in lower or (topic == "preparation" and "fasting" in lower) or (topic == "laboratory" and "lab" in lower):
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


def call_llm(
    history: list[dict[str, Any]],
    user_text: str,
    language: str,
    session_context: dict[str, Any],
    tool_executor: ToolExecutor,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Single LLM entrypoint with env-configured model name and tool-calling loop."""
    lang = normalize_language(language)
    lang_code = get_language_code(lang)
    model = model_name or os.getenv("SAATHI_LLM_MODEL", "gemini-4-hydrogen")
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

    if not api_key:
        result = _local_tool_agent(history, user_text, lang, session_context, tool_executor)
        result["model"] = f"{model} (local-fallback)"
        return result

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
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
            reply_text = get_template(lang, "error_handoff")
        return {
            "reply": reply_text,
            "tool_calls": executed,
            "escalated": escalated,
            "model": model,
        }
    except Exception:
        return {
            "reply": get_template(lang, "error_handoff"),
            "tool_calls": [],
            "escalated": False,
            "model": model,
        }
