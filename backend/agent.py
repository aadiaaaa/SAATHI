"""Voice-agent session orchestration, urgency gate execution, and Live Calls view."""

import json
import time
from typing import Any
import uuid

from db import audit, connect, now
from domain import (
    DomainError,
    book_appointment_service,
    create_task_service,
    get_knowledge_service,
    list_slots_service,
    register_patient_service,
    reschedule_appointment_service,
    verify_patient_service,
)
from i18n import normalize_language
import llm
from privacy import mask_phone, mask_phones_in_text, mask_sensitive_data
from urgency import check_urgency


def _get_or_create_session(session_id: str | None, language: str) -> dict[str, Any]:
    sid = (session_id or "").strip() or ("SESS-" + uuid.uuid4().hex[:8].upper())
    with connect() as con:
        row = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
        if row:
            if language and row["language"] != language:
                con.execute("UPDATE sessions SET language=? WHERE id=?", (language, sid))
            row = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            return dict(row)
        con.execute(
            "INSERT INTO sessions (id, patient_id, language, state, extracted_json, created_at) "
            "VALUES (?, NULL, ?, 'ACTIVE', '{}', ?)",
            (sid, language or "English", now()),
        )
        return dict(con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())


def _get_session_history(session_id: str) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT role, text, tool_calls_json, latency_ms, escalated, created_at "
            "FROM turns WHERE session_id=? ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _save_turn(
    session_id: str,
    role: str,
    text: str,
    tool_calls: list[dict[str, Any]],
    latency_ms: int,
    escalated: bool,
) -> None:
    safe_text = mask_phones_in_text(text)
    safe_tools = mask_sensitive_data(tool_calls)
    with connect() as con:
        con.execute(
            "INSERT INTO turns (id, session_id, role, text, tool_calls_json, latency_ms, escalated, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "TURN-" + uuid.uuid4().hex[:8].upper(),
                session_id,
                role,
                safe_text,
                json.dumps(safe_tools),
                int(latency_ms),
                1 if escalated else 0,
                now(),
            ),
        )


def _update_session_state(
    session_id: str,
    state: str,
    patient_id: str | None = None,
    extracted_updates: dict[str, Any] | None = None,
) -> None:
    with connect() as con:
        row = con.execute(
            "SELECT patient_id, extracted_json FROM sessions WHERE id=?",
            (session_id,),
        ).fetchone()
        if not row:
            return
        extracted = json.loads(row["extracted_json"] or "{}")
        if extracted_updates:
            extracted.update(mask_sensitive_data(extracted_updates))
        next_patient_id = patient_id or row["patient_id"]
        con.execute(
            "UPDATE sessions SET state=?, patient_id=?, extracted_json=? WHERE id=?",
            (state, next_patient_id, json.dumps(extracted), session_id),
        )


def _build_tool_executor(session_id: str, session_context: dict[str, Any]):
    def execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "register_patient":
                res = register_patient_service(
                    name=args.get("name", ""),
                    phone=args.get("phone", ""),
                    dob=args.get("dob"),
                    language=args.get("language") or session_context.get("language", "English"),
                )
                session_context["patient_id"] = res["patient_id"]
                _update_session_state(
                    session_id,
                    "VERIFIED",
                    patient_id=res["patient_id"],
                    extracted_updates={
                        "patient_id": res["patient_id"],
                        "patient_name": res["name"],
                        "masked_phone": res["masked_phone"],
                    },
                )
                return {"ok": True, **res}

            if name == "verify_patient":
                res = verify_patient_service(
                    phone=args.get("phone", ""),
                    dob=args.get("dob", ""),
                    language=session_context.get("language", "English"),
                )
                session_context["patient_id"] = res["patient_id"]
                _update_session_state(
                    session_id,
                    "VERIFIED",
                    patient_id=res["patient_id"],
                    extracted_updates={
                        "patient_id": res["patient_id"],
                        "patient_name": res["name"],
                        "masked_phone": res["masked_phone"],
                    },
                )
                return {"ok": True, **res}

            if name == "list_slots":
                res = list_slots_service(
                    doctor=args.get("doctor", ""),
                    department=args.get("department"),
                )
                _update_session_state(
                    session_id,
                    session_context.get("state", "ACTIVE"),
                    extracted_updates={"department": res["department"], "doctor": res["doctor"]},
                )
                return {"ok": True, **res}

            if name == "book":
                pid = args.get("patient_id") or session_context.get("patient_id") or ""
                res = book_appointment_service(
                    patient_id=pid,
                    department=args.get("department", ""),
                    doctor=args.get("doctor", ""),
                    slot=args.get("slot", ""),
                    travel_time_range=args.get("travel_time_range") or session_context.get("travel_time_range"),
                    fasting_required=bool(args.get("fasting_required", session_context.get("fasting_required", False))),
                    wheelchair_needed=bool(args.get("wheelchair_needed", session_context.get("wheelchair_needed", False))),
                )
                lh = res.get("leave_home") or {}
                _update_session_state(
                    session_id,
                    "BOOKED",
                    patient_id=pid,
                    extracted_updates={
                        "appointment_id": res["appointment_id"],
                        "department": res["department"],
                        "doctor": res["doctor"],
                        "slot": res["slot"],
                        "arrival_window": lh.get("arrival_window"),
                        "barriers": lh.get("barriers", []),
                    },
                )
                return {"ok": True, **res}

            if name == "reschedule":
                res = reschedule_appointment_service(
                    appointment_id=args.get("appointment_id", ""),
                    new_slot=args.get("new_slot", ""),
                )
                _update_session_state(
                    session_id,
                    "BOOKED",
                    extracted_updates={
                        "appointment_id": res["appointment_id"],
                        "department": res["department"],
                        "doctor": res["doctor"],
                        "slot": res["slot"],
                    },
                )
                return {"ok": True, **res}

            if name == "get_knowledge":
                res = get_knowledge_service(
                    topic=args.get("topic", "general"),
                    language=session_context.get("language", "English"),
                )
                return {"ok": True, **res}

            if name == "handoff_to_staff":
                reason = (args.get("reason") or "STAFF_ASSISTANCE").strip()
                summary = (args.get("summary") or "Patient requested staff assistance.").strip()
                res = create_task_service(
                    kind="URGENT_CONCERN" if "urgent" in reason.lower() else "STAFF_HANDOFF",
                    description=f"[{reason}] {summary}",
                    patient_id=session_context.get("patient_id"),
                    actor="AGENT",
                )
                _update_session_state(
                    session_id,
                    "ESCALATED",
                    extracted_updates={"handoff_task_id": res["task_id"], "handoff_reason": reason},
                )
                return {"ok": True, **res}

            return {"ok": False, "error": f"Unknown tool: {name}"}
        except DomainError as exc:
            return {"ok": False, "error": exc.detail, "status_code": exc.status_code}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    return execute_tool


def handle_agent_turn(
    session_id: str | None,
    text: str,
    language: str = "English",
    travel_time_range: str | None = None,
    fasting_required: bool = False,
    wheelchair_needed: bool = False,
) -> dict[str, Any]:
    """Process one voice/text turn: urgency gate first, else LLM tool-calling loop."""
    started = time.perf_counter()
    clean_text = (text or "").strip()
    if not clean_text:
        raise DomainError(400, "Turn text cannot be empty.")

    lang = normalize_language(language)
    session = _get_or_create_session(session_id, lang)
    sid = session["id"]
    history = _get_session_history(sid)

    # 1. URGENCY GATE FIRST (no LLM call, no verification required)
    urgency = check_urgency(clean_text, lang)
    if urgency["urgent"]:
        _save_turn(sid, "user", clean_text, [], 0, True)
        task = create_task_service(
            kind="URGENT_CONCERN",
            description=f"Urgency trigger ({urgency['matched']}): {clean_text}",
            patient_id=session.get("patient_id"),
            actor="AGENT",
        )
        _update_session_state(
            sid,
            "ESCALATED",
            extracted_updates={"urgency_keyword": urgency["matched"], "escalation_task_id": task["task_id"]},
        )
        latency_ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        _save_turn(sid, "assistant", urgency["reply"], [], latency_ms, True)
        with connect() as con:
            audit(
                con,
                "AGENT",
                "AGENT_URGENCY_ESCALATED",
                sid,
                f"Matched '{urgency['matched']}', task {task['task_id']}, latency={latency_ms}ms",
            )
        return {
            "session_id": sid,
            "reply": urgency["reply"],
            "state": "ESCALATED",
            "tool_calls": [],
            "escalated": True,
            "latency_ms": latency_ms,
        }

    # 2. Normal turn -> persist user turn, then call LLM with tool calling
    _save_turn(sid, "user", clean_text, [], 0, False)

    session_context = {
        "session_id": sid,
        "patient_id": session.get("patient_id"),
        "language": lang,
        "state": session.get("state", "ACTIVE"),
        "travel_time_range": travel_time_range,
        "fasting_required": fasting_required,
        "wheelchair_needed": wheelchair_needed,
    }
    tool_executor = _build_tool_executor(sid, session_context)
    llm_res = llm.call_llm(
        history=history,
        user_text=clean_text,
        language=lang,
        session_context=session_context,
        tool_executor=tool_executor,
    )

    with connect() as con:
        latest_session = dict(con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())

    escalated = bool(llm_res.get("escalated")) or latest_session["state"] == "ESCALATED"
    next_state = "ESCALATED" if escalated else latest_session["state"]
    masked_tool_calls = mask_sensitive_data(llm_res.get("tool_calls") or [])
    reply = mask_phones_in_text(llm_res.get("reply") or "")
    latency_ms = max(1, int(round((time.perf_counter() - started) * 1000)))

    _save_turn(sid, "assistant", reply, masked_tool_calls, latency_ms, escalated)
    with connect() as con:
        audit(
            con,
            "AGENT",
            "AGENT_TURN_COMPLETED",
            sid,
            f"state={next_state}, tools={len(masked_tool_calls)}, latency={latency_ms}ms",
        )

    return {
        "session_id": sid,
        "reply": reply,
        "state": next_state,
        "tool_calls": masked_tool_calls,
        "escalated": escalated,
        "latency_ms": latency_ms,
    }


def list_sessions_service() -> list[dict[str, Any]]:
    """Return voice-agent sessions with turns, extracted fields, tool calls, and masked phones."""
    with connect() as con:
        sessions_rows = con.execute(
            """SELECT s.*, p.name AS patient_name, p.phone AS patient_phone,
                      p.home_lat, p.home_lng, p.fallback_travel_mins, p.fallback_distance_km
               FROM sessions s
               LEFT JOIN patients p ON p.id = s.patient_id
               ORDER BY s.created_at DESC"""
        ).fetchall()
        turns_rows = con.execute(
            "SELECT * FROM turns ORDER BY created_at ASC"
        ).fetchall()

    turns_by_session: dict[str, list[dict[str, Any]]] = {}
    for tr in turns_rows:
        item = dict(tr)
        item["text"] = mask_phones_in_text(item["text"])
        try:
            item["tool_calls"] = mask_sensitive_data(json.loads(item.pop("tool_calls_json") or "[]"))
        except json.JSONDecodeError:
            item["tool_calls"] = []
        item["escalated"] = bool(item["escalated"])
        turns_by_session.setdefault(item["session_id"], []).append(item)

    result: list[dict[str, Any]] = []
    for s in sessions_rows:
        sd = dict(s)
        raw_phone = sd.pop("patient_phone", None)
        extracted = json.loads(sd.pop("extracted_json", "{}") or "{}")
        if raw_phone and "masked_phone" not in extracted:
            extracted["masked_phone"] = mask_phone(raw_phone)
        if sd.get("patient_name") and "patient_name" not in extracted:
            extracted["patient_name"] = sd["patient_name"]
        sd["masked_phone"] = mask_phone(raw_phone) if raw_phone else extracted.get("masked_phone", "")
        sd["extracted_fields"] = mask_sensitive_data(extracted)
        turns = turns_by_session.get(sd["id"], [])
        sd["turns"] = turns
        sd["escalated"] = sd["state"] == "ESCALATED" or any(t["escalated"] for t in turns)
        sd["tool_calls"] = [tc for t in turns for tc in t["tool_calls"]]
        result.append(sd)
    return result
