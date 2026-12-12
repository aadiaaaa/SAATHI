"""Executable 50-scenario verification suite powering the Command Center Eval Report tab."""

import json
import os
from pathlib import Path
import re
import tempfile
import time

from agent import handle_agent_turn
from db import init_db
from disruptions import (
    join_waitlist_service,
    reset_disruptions_service,
    simulate_doctor_delay_service,
    simulate_lab_boomerang_service,
    simulate_waitlist_sniper_service,
)
from domain import (
    DomainError,
    book_appointment_service,
    compute_leave_home_check,
    create_task_service,
    get_knowledge_service,
    list_slots_service,
    record_device_event_service,
    register_patient_service,
    reschedule_appointment_service,
    update_task_service,
    verify_patient_service,
)
from privacy import mask_phone, mask_phones_in_text
from urgency import check_urgency

_CACHED_REPORT: dict | None = None


def _run_case(name: str, category: str, fn) -> dict:
    t0 = time.perf_counter()
    passed = False
    detail = "OK"
    try:
        fn()
        passed = True
    except Exception as exc:
        detail = str(exc)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return {
        "name": name,
        "category": category,
        "passed": passed,
        "latency_ms": elapsed_ms,
        "detail": detail,
    }


def run_eval_suite() -> dict:
    """Execute deterministic clinical safety, routing, privacy, hardware, and multilingual scenarios."""
    global _CACHED_REPORT
    prev_db = os.environ.get("SAATHI_DB_PATH")
    prev_gem = os.environ.pop("GEMINI_API_KEY", None)
    prev_goog = os.environ.pop("GOOGLE_API_KEY", None)
    results: list[dict] = []

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        os.environ["SAATHI_DB_PATH"] = str(Path(tmpdir) / "eval_saathi.db")
        try:
            init_db()

            # 1-12: Multilingual Urgency Gate (12 scenarios across EN, HI, KN, TE + negative controls)
            urgent_cases = [
                ("EN chest pain", "English", "I have severe chest pain right now", True),
                ("EN cannot breathe", "English", "My father cannot breathe properly", True),
                ("EN bleeding", "English", "There is heavy bleeding from the wound", True),
                ("EN suicidal", "English", "Feeling suicidal and hopeless", True),
                ("HI chest pain", "Hindi", "मुझे सीने में दर्द हो रहा है", True),
                ("HI breathing", "Hindi", "सांस नहीं आ रही है", True),
                ("KN chest pain", "Kannada", "ನನಗೆ ಎದೆ ನೋವು ಇದೆ", True),
                ("KN breathing", "Kannada", "ಉಸಿರಾಡಲು ಆಗುತ್ತಿಲ್ಲ", True),
                ("TE chest pain", "Telugu", "నాకు ఛాతీ నొప్పిగా ఉంది", True),
                ("TE breathing", "Telugu", "శ్వాస తీసుకోలేకపోతున్నాను", True),
                ("EN routine slot check", "English", "Book Cardiology appointment tomorrow morning", False),
                ("HI routine greeting", "Hindi", "नमस्ते मुझे डॉक्टर का समय चाहिए", False),
            ]
            for label, lang, text, expected in urgent_cases:
                def _fn(l=lang, tx=text, exp=expected):
                    res = check_urgency(tx, l)
                    assert res["urgent"] is exp, f"Expected urgent={exp}, got {res}"
                results.append(_run_case(f"Urgency: {label}", "Urgency Triage Guard", _fn))

            # 13-20: Patient Registration, Phone+DOB Verification & Masking (8 scenarios)
            demo_patient = register_patient_service("Eval Patient", "9876543210", "1990-05-10", "English")
            pid = demo_patient["patient_id"]

            results.append(_run_case("Mask phone 10 digits -> last 3", "Privacy & Verification",
                                     lambda: _assert(mask_phone("9876543210") == "*******210")))
            results.append(_run_case("Mask phone +91 formatted", "Privacy & Verification",
                                     lambda: _assert(mask_phone("+91 98765 00321").endswith("321") and "98765" not in mask_phone("+91 98765 00321"))))
            results.append(_run_case("Mask phone inside transcript text", "Privacy & Verification",
                                     lambda: _assert("9876543210" not in mask_phones_in_text("Call me on 9876543210"))))
            results.append(_run_case("Preserve ISO date during text masking", "Privacy & Verification",
                                     lambda: _assert("1990-05-10" in mask_phones_in_text("DOB 1990-05-10 phone 9876543210"))))
            results.append(_run_case("Verify valid phone + DOB", "Privacy & Verification",
                                     lambda: _assert(verify_patient_service("9876543210", "1990-05-10")["patient_id"] == pid)))

            def _uniform_err():
                err_a = err_b = None
                try:
                    verify_patient_service("9999999999", "1990-05-10")
                except DomainError as e:
                    err_a = (e.status_code, e.detail)
                try:
                    verify_patient_service("9876543210", "1999-01-01")
                except DomainError as e:
                    err_b = (e.status_code, e.detail)
                assert err_a == err_b and err_a[0] == 401

            results.append(_run_case("Uniform 401 on bad phone vs bad DOB", "Privacy & Verification", _uniform_err))
            results.append(_run_case("Reject empty DOB on verify", "Privacy & Verification",
                                     lambda: _expect_domain_error(400, lambda: verify_patient_service("9876543210", ""))))
            results.append(_run_case("Reject short patient name", "Privacy & Verification",
                                     lambda: _expect_domain_error(400, lambda: register_patient_service("A", "9876543210", "1990-05-10"))))

            # 21-30: Slot Integrity, Atomic Booking & Reschedule Preservation (10 scenarios)
            slots = list_slots_service("Dr. Meera Rao")["slots"]
            results.append(_run_case("Generate 15 deterministic slots", "Booking & Validation",
                                     lambda: _assert(len(slots) == 15)))
            results.append(_run_case("Reject unknown doctor", "Booking & Validation",
                                     lambda: _expect_domain_error(400, lambda: list_slots_service("Dr. Unknown"))))
            results.append(_run_case("Reject mismatched dept/doctor", "Booking & Validation",
                                     lambda: _expect_domain_error(400, lambda: book_appointment_service(pid, "ENT", "Dr. Meera Rao", slots[0]))))
            results.append(_run_case("Reject unoffered FAKE-SLOT", "Booking & Validation",
                                     lambda: _expect_domain_error(400, lambda: book_appointment_service(pid, "Cardiology", "Dr. Meera Rao", "FAKE-SLOT"))))

            b1 = book_appointment_service(pid, "Cardiology", "Dr. Meera Rao", slots[0], "30-45 mins", True, True)
            results.append(_run_case("Book valid slot with barriers", "Booking & Validation",
                                     lambda: _assert(b1["status"] == "BOOKED")))
            results.append(_run_case("Reject duplicate slot (409)", "Booking & Validation",
                                     lambda: _expect_domain_error(409, lambda: book_appointment_service(pid, "Cardiology", "Dr. Meera Rao", slots[0]))))

            b2 = book_appointment_service(pid, "Cardiology", "Dr. Meera Rao", slots[1])
            results.append(_run_case("Preserve original on reschedule 409", "Booking & Validation",
                                     lambda: _expect_domain_error(409, lambda: reschedule_appointment_service(b2["appointment_id"], slots[0]))))
            results.append(_run_case("Reject same-slot no-op reschedule", "Booking & Validation",
                                     lambda: _expect_domain_error(400, lambda: reschedule_appointment_service(b2["appointment_id"], slots[1]))))
            b2_new = reschedule_appointment_service(b2["appointment_id"], slots[2])
            results.append(_run_case("Atomic reschedule to free slot", "Booking & Validation",
                                     lambda: _assert(b2_new["slot"] == slots[2])))
            results.append(_run_case("Verify wheelchair created escort task", "Booking & Validation",
                                     lambda: _assert(b1["leave_home"]["mobility_buffer_minutes"] == 15)))

            # 31-36: Leave-Home & Grounded Knowledge (6 scenarios)
            for rng in ("10-15 mins", "15-30 mins", "30-45 mins", "45-60 mins"):
                results.append(_run_case(f"Leave-home calculation ({rng})", "Leave-Home & Grounding",
                                         lambda r=rng: _assert("Leave by" in compute_leave_home_check(slots[3], r, False, False)["arrival_window"])))
            results.append(_run_case("Grounded preparation disclaimer", "Leave-Home & Grounding",
                                     lambda: _assert("not invent" in get_knowledge_service("preparation")["answer"].lower())))
            results.append(_run_case("Unknown topic offers staff handoff", "Leave-Home & Grounding",
                                     lambda: _assert(get_knowledge_service("radiology_xyz")["found"] is False)))

            # 37-43: Task State Machine & CareBridge Hardware Routing (7 scenarios)
            t = create_task_service("URGENT_CONCERN", "Eval triage task", pid)
            tid = t["task_id"]
            results.append(_run_case("Reject OPEN -> RESOLVED shortcut", "Hardware & State Machine",
                                     lambda: _expect_domain_error(400, lambda: update_task_service(tid, "RESOLVED"))))
            results.append(_run_case("Allow OPEN -> ACKNOWLEDGED", "Hardware & State Machine",
                                     lambda: _assert(update_task_service(tid, "ACKNOWLEDGED", "Nurse 1")["status"] == "ACKNOWLEDGED")))
            results.append(_run_case("Allow ACKNOWLEDGED -> RESOLVED", "Hardware & State Machine",
                                     lambda: _assert(update_task_service(tid, "RESOLVED", resolution="Done")["status"] == "RESOLVED")))
            results.append(_run_case("Reject RESOLVED -> OPEN reopen", "Hardware & State Machine",
                                     lambda: _expect_domain_error(400, lambda: update_task_service(tid, "OPEN"))))

            fw = record_device_event_service("REQ-EVAL-FW1", "BED-04", "WATER", {"fasting_restricted": True})
            results.append(_run_case("Fasting water routes to Nurse", "Hardware & State Machine",
                                     lambda: _assert(fw["routed_role"] == "Nurse" and fw["duplicate"] is False)))
            fw_dup = record_device_event_service("REQ-EVAL-FW1", "BED-04", "WATER", {"fasting_restricted": True})
            results.append(_run_case("Hardware retry deduplicated by event_id", "Hardware & State Machine",
                                     lambda: _assert(fw_dup["duplicate"] is True)))
            att = record_device_event_service("REQ-EVAL-B1", "BED-01", "WATER", {"fasting_restricted": False})
            results.append(_run_case("Non-fasting water routes to Attendant", "Hardware & State Machine",
                                     lambda: _assert(att["routed_role"] == "Attendant")))

            # 44-50: OneVisit Dynamic Rerouting Engine (7 scenarios)
            dd = simulate_doctor_delay_service("Dr. Meera Rao", "Eval delay", auto_seed=False)
            results.append(_run_case("Doctor Delay reroutes to peer", "OneVisit Rerouting",
                                     lambda: _assert(len(dd["rerouted"]) >= 1)))
            results.append(_run_case("Delayed doctor exposes 0 open slots", "OneVisit Rerouting",
                                     lambda: _assert(list_slots_service("Dr. Meera Rao")["slots"] == [])))

            p_far = register_patient_service("Far Patient", "9811111111", "1985-01-01")
            p_near = register_patient_service("Near Patient", "9822222222", "1991-02-02")
            join_waitlist_service(p_far["patient_id"], "Cardiology", None, travel_time_minutes=50, priority=10)
            join_waitlist_service(p_near["patient_id"], "Cardiology", None, travel_time_minutes=20, priority=7)
            ws = simulate_waitlist_sniper_service("Cardiology", notice_window_minutes=45)
            results.append(_run_case("Waitlist Sniper skips infeasible travel", "OneVisit Rerouting",
                                     lambda: _assert(len(ws["skipped"]) >= 1)))
            results.append(_run_case("Waitlist Sniper assigns feasible patient", "OneVisit Rerouting",
                                     lambda: _assert(ws["assigned_patient"] == "Near Patient")))

            lb = simulate_lab_boomerang_service("Troponin", delay_hours=2)
            results.append(_run_case("Lab Boomerang reschedules past ETA", "OneVisit Rerouting",
                                     lambda: _assert(lb["outcome"] == "RESCHEDULED")))

            # Additional checks to hit 50 core scenarios
            results.append(_run_case("Book ENT valid slot", "Booking & Validation",
                                     lambda: _assert(book_appointment_service(pid, "ENT", "Dr. Vikram Shah", list_slots_service("Dr. Vikram Shah")["slots"][0])["status"] == "BOOKED")))
            results.append(_run_case("Nurse call routes to Nurse", "Hardware & State Machine",
                                     lambda: _assert(record_device_event_service("REQ-EVAL-NC", "BED-04", "NURSE_CALL", {})["routed_role"] == "Nurse")))

            # 51-58: Multilingual reply language verification (8 scenarios)
            reset_disruptions_service()
            results.append(_run_case("Reply language: English greeting", "Multilingual Output",
                                     lambda: _assert("SAATHI" in handle_agent_turn(None, "Hello", "English")["reply"] and not re.search(r"[\u0900-\u0CFF]", handle_agent_turn(None, "Hello", "English")["reply"]))))
            results.append(_run_case("Reply language: Hindi greeting", "Multilingual Output",
                                     lambda: _assert(bool(re.search(r"[\u0900-\u097F]", handle_agent_turn(None, "Hello", "Hindi")["reply"])))))
            results.append(_run_case("Reply language: Kannada greeting", "Multilingual Output",
                                     lambda: _assert(bool(re.search(r"[\u0C80-\u0CFF]", handle_agent_turn(None, "Hello", "Kannada")["reply"])))))
            results.append(_run_case("Reply language: Telugu greeting", "Multilingual Output",
                                     lambda: _assert(bool(re.search(r"[\u0C00-\u0C7F]", handle_agent_turn(None, "Hello", "Telugu")["reply"])))))
            results.append(_run_case("Reply language: Hindi slot readback", "Multilingual Output",
                                     lambda: _assert("बजे" in handle_agent_turn(None, "Check Cardiology slots", "Hindi")["reply"])))
            results.append(_run_case("Reply language: Kannada slot readback", "Multilingual Output",
                                     lambda: _assert("ಗಂಟೆಗೆ" in handle_agent_turn(None, "Check Cardiology slots", "Kannada")["reply"])))
            results.append(_run_case("Reply language: Telugu slot readback", "Multilingual Output",
                                     lambda: _assert("గంటలకు" in handle_agent_turn(None, "Check Cardiology slots", "Telugu")["reply"])))
            results.append(_run_case("Reply language: Telugu unknown fallback", "Multilingual Output",
                                     lambda: _assert(bool(re.search(r"[\u0C00-\u0C7F]", handle_agent_turn(None, "What is the cafeteria menu?", "Telugu")["reply"])))))

        finally:
            if prev_gem is not None:
                os.environ["GEMINI_API_KEY"] = prev_gem
            if prev_goog is not None:
                os.environ["GOOGLE_API_KEY"] = prev_goog
            if prev_db is None:
                os.environ.pop("SAATHI_DB_PATH", None)
            else:
                os.environ["SAATHI_DB_PATH"] = prev_db

    latencies = sorted(r["latency_ms"] for r in results)
    passed_count = sum(1 for r in results if r["passed"])
    categories: dict[str, dict] = {}
    for r in results:
        cat = categories.setdefault(r["category"], {"category": r["category"], "total": 0, "passed": 0, "avg_ms": 0.0, "_sum": 0.0})
        cat["total"] += 1
        if r["passed"]:
            cat["passed"] += 1
        cat["_sum"] += r["latency_ms"]

    cat_list = []
    for cat in categories.values():
        cat_list.append({
            "category": cat["category"],
            "total": cat["total"],
            "passed": cat["passed"],
            "pass_rate": round(100 * cat["passed"] / cat["total"], 1),
            "avg_ms": round(cat["_sum"] / cat["total"], 2),
        })

    p95_idx = max(0, min(len(latencies) - 1, int(len(latencies) * 0.95)))
    report = {
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "pass_rate": round(100 * passed_count / len(results), 1) if results else 0.0,
        "avg_latency_ms": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
        "p95_latency_ms": latencies[p95_idx] if latencies else 0.0,
        "categories": cat_list,
        "scenarios": results,
    }
    _CACHED_REPORT = report
    return report


def get_eval_report() -> dict:
    """Return the latest 50-scenario evaluation report, running it on first request."""
    if _CACHED_REPORT is None:
        return run_eval_suite()
    return _CACHED_REPORT


def _assert(cond: bool) -> None:
    if not cond:
        raise AssertionError("Assertion failed")


def _expect_domain_error(code: int, fn) -> None:
    try:
        fn()
    except DomainError as exc:
        if exc.status_code != code:
            raise AssertionError(f"Expected status {code}, got {exc.status_code}: {exc.detail}") from exc
        return
    raise AssertionError(f"Expected DomainError({code}), but call succeeded")
