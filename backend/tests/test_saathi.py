import json
import os
from pathlib import Path
import sqlite3
import sys

from fastapi.testclient import TestClient
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import llm  # noqa: E402
from main import app  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_saathi.db"
    monkeypatch.setenv("SAATHI_DB_PATH", str(db_file))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with TestClient(app) as tc:
        yield tc, db_file


def test_health_and_departments(client):
    tc, _ = client
    assert tc.get("/health").json()["status"] == "ok"
    depts = tc.get("/departments").json()
    assert len(depts) == 4
    slots = tc.get("/slots", params={"doctor": "Dr. Meera Rao"}).json()
    assert len(slots["slots"]) == 15


def test_register_and_verify_phone_plus_dob_uniform_error(client):
    tc, _ = client
    reg = tc.post(
        "/patients",
        json={
            "name": "Asha Rao",
            "phone": "9876543210",
            "dob": "1992-05-14",
            "language": "Telugu",
        },
    )
    assert reg.status_code == 200
    pid = reg.json()["patient_id"]
    assert reg.json()["masked_phone"] == "*******210"
    assert reg.json()["hospital"]["label"] == "Demo hospital"
    assert isinstance(reg.json()["home_lat"], float)
    assert reg.json()["fallback_travel_mins"] >= 10

    dyn_lh = tc.post(
        "/appointments/leave-home-check",
        json={"slot": "2026-12-13T10:00", "travel_time_range": "14-22 mins"},
    )
    assert dyn_lh.status_code == 200
    assert dyn_lh.json()["min_travel_minutes"] == 14
    assert dyn_lh.json()["max_travel_minutes"] == 22

    ok = tc.post("/patients/verify", json={"phone": "9876543210", "dob": "1992-05-14"})
    assert ok.status_code == 200
    assert ok.json()["patient_id"] == pid

    bad_phone = tc.post("/patients/verify", json={"phone": "9999999999", "dob": "1992-05-14"})
    bad_dob = tc.post("/patients/verify", json={"phone": "9876543210", "dob": "1999-01-01"})
    assert bad_phone.status_code == 401
    assert bad_dob.status_code == 401
    assert bad_phone.json()["detail"] == bad_dob.json()["detail"]


def test_slot_doctor_validation_conflict_and_reschedule_preservation(client):
    tc, _ = client
    p1 = tc.post("/patients", json={"name": "P One", "phone": "9000000111", "dob": "1990-01-01"}).json()["patient_id"]
    p2 = tc.post("/patients", json={"name": "P Two", "phone": "9000000222", "dob": "1991-02-02"}).json()["patient_id"]

    # Invalid department/doctor/slot must be rejected
    assert tc.post(
        "/appointments",
        json={"patient_id": p1, "department": "Cardiology", "doctor": "Dr. Fake", "slot": "FAKE-SLOT"},
    ).status_code == 400
    assert tc.post(
        "/appointments",
        json={"patient_id": p1, "department": "ENT", "doctor": "Dr. Meera Rao", "slot": "2026-12-13T09:00"},
    ).status_code == 400

    slots = tc.get("/slots", params={"doctor": "Dr. Meera Rao"}).json()["slots"]
    s0, s1, s2 = slots[0], slots[1], slots[2]

    b1 = tc.post("/appointments", json={"patient_id": p1, "department": "Cardiology", "doctor": "Dr. Meera Rao", "slot": s0})
    assert b1.status_code == 200
    # Duplicate slot blocked
    dup = tc.post("/appointments", json={"patient_id": p2, "department": "Cardiology", "doctor": "Dr. Meera Rao", "slot": s0})
    assert dup.status_code == 409

    b2 = tc.post("/appointments", json={"patient_id": p2, "department": "Cardiology", "doctor": "Dr. Meera Rao", "slot": s1})
    assert b2.status_code == 200
    apt2 = b2.json()["appointment_id"]

    # Conflict reschedule preserves original BOOKED appointment
    bad_resched = tc.patch(f"/appointments/{apt2}/reschedule", json={"new_slot": s0})
    assert bad_resched.status_code == 409
    apts_p2 = tc.get(f"/patients/{p2}/appointments").json()
    assert apts_p2[0]["id"] == apt2
    assert apts_p2[0]["status"] == "BOOKED"
    assert apts_p2[0]["slot"] == s1

    # Valid reschedule succeeds
    good_resched = tc.patch(f"/appointments/{apt2}/reschedule", json={"new_slot": s2})
    assert good_resched.status_code == 200
    assert good_resched.json()["slot"] == s2


def test_task_state_machine_enforced(client):
    tc, _ = client
    t = tc.post("/tasks", json={"kind": "URGENT_CONCERN", "description": "Need wheelchair at gate"}).json()
    tid = t["task_id"]

    # Cannot jump OPEN -> RESOLVED
    assert tc.patch(f"/tasks/{tid}", json={"status": "RESOLVED"}).status_code == 400
    assert tc.patch(f"/tasks/{tid}", json={"status": "ACKNOWLEDGED", "owner": "Nurse A"}).status_code == 200
    assert tc.patch(f"/tasks/{tid}", json={"status": "RESOLVED", "resolution": "Assisted patient"}).status_code == 200
    # Cannot reopen RESOLVED -> OPEN
    assert tc.patch(f"/tasks/{tid}", json={"status": "OPEN"}).status_code == 400


@pytest.mark.parametrize(
    "language,phrase",
    [
        ("English", "I have severe chest pain and can't breathe"),
        ("Hindi", "मुझे सीने में दर्द हो रहा है और सांस नहीं आ रही"),
        ("Kannada", "ನನಗೆ ಎದೆ ನೋವು ಮತ್ತು ಉಸಿರಾಡಲು ಆಗುತ್ತಿಲ್ಲ"),
        ("Telugu", "నాకు ఛాతీ నొప్పిగా ఉంది శ్వాస తీసుకోలేకపోతున్నాను"),
    ],
)
def test_urgency_gate_bypasses_llm_and_verification(client, monkeypatch, language, phrase):
    tc, db_file = client

    def fail_if_called(*args, **kwargs):
        raise AssertionError("LLM must NOT be called when urgency gate triggers")

    monkeypatch.setattr(llm, "call_llm", fail_if_called)

    resp = tc.post(
        "/agent/turn",
        json={"session_id": f"SESS-{language.upper()}", "text": phrase, "language": language},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["escalated"] is True
    assert data["state"] == "ESCALATED"
    assert data["latency_ms"] >= 1
    assert data["tool_calls"] == []

    dash = tc.get("/dashboard").json()
    assert any(t["kind"] == "URGENT_CONCERN" and t["status"] == "OPEN" for t in dash["tasks"])

    con = sqlite3.connect(db_file)
    turns = con.execute("SELECT role, escalated, latency_ms FROM turns WHERE session_id=?", (f"SESS-{language.upper()}",)).fetchall()
    con.close()
    assert len(turns) == 2
    assert turns[1][0] == "assistant"
    assert turns[1][1] == 1


def test_agent_llm_tool_calling_phone_masking_and_tool_failure(client, monkeypatch):
    tc, db_file = client
    secret_phone = "9876543210"
    tc.post("/patients", json={"name": "Kiran Rao", "phone": secret_phone, "dob": "1988-08-08", "language": "English"})

    def fake_llm(history, user_text, language, session_context, tool_executor, model_name=None):
        if "verify" in user_text.lower():
            vr = tool_executor("verify_patient", {"phone": secret_phone, "dob": "1988-08-08"})
            assert vr["ok"] is True
            slots = tool_executor("list_slots", {"doctor": "Dr. Meera Rao"})
            bk = tool_executor(
                "book",
                {
                    "patient_id": vr["patient_id"],
                    "department": "Cardiology",
                    "doctor": "Dr. Meera Rao",
                    "slot": slots["slots"][0],
                },
            )
            assert bk["ok"] is True
            return {
                "reply": f"Verified {vr['name']} and booked {bk['appointment_id']} at {bk['slot']}.",
                "tool_calls": [
                    {"name": "verify_patient", "arguments": {"phone": secret_phone, "dob": "1988-08-08"}, "result": vr},
                    {"name": "book", "arguments": {"slot": slots["slots"][0]}, "result": bk},
                ],
                "escalated": False,
            }
        # Simulate tool failure on fake slot
        fail = tool_executor(
            "book",
            {
                "patient_id": session_context.get("patient_id") or "PAT-NONE",
                "department": "Cardiology",
                "doctor": "Dr. Meera Rao",
                "slot": "BAD-SLOT",
            },
        )
        assert fail["ok"] is False
        return {
            "reply": "I am sorry, that booking failed. Would you like me to connect you with hospital staff?",
            "tool_calls": [{"name": "book", "arguments": {"slot": "BAD-SLOT"}, "result": fail}],
            "escalated": False,
        }

    monkeypatch.setattr(llm, "call_llm", fake_llm)

    r1 = tc.post(
        "/agent/turn",
        json={"session_id": "SESS-TOOL-1", "text": f"Verify me with {secret_phone} and book", "language": "English"},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["state"] == "BOOKED"
    assert secret_phone not in json.dumps(body1)

    r2 = tc.post(
        "/agent/turn",
        json={"session_id": "SESS-TOOL-1", "text": "Try bad slot", "language": "English"},
    )
    assert r2.status_code == 200
    assert "sorry" in r2.json()["reply"].lower()
    assert "staff" in r2.json()["reply"].lower()

    # Verify phone masking across dashboard, sessions, and SQLite logs
    dash = tc.get("/dashboard").json()
    sessions = tc.get("/agent/sessions").json()
    assert secret_phone not in json.dumps(dash)
    assert secret_phone not in json.dumps(sessions)
    assert "*******210" in json.dumps(dash)
    assert "*******210" in json.dumps(sessions)

    con = sqlite3.connect(db_file)
    turns_dump = json.dumps(con.execute("SELECT text, tool_calls_json FROM turns").fetchall())
    audit_dump = json.dumps(con.execute("SELECT details FROM audit_events").fetchall())
    con.close()
    assert secret_phone not in turns_dump
    assert secret_phone not in audit_dump


def test_device_events_deduplication_and_knowledge(client):
    tc, _ = client
    ev = {"event_id": "REQ-999", "device_id": "BED-02", "request_type": "WATER", "payload": {"bed_id": "BED-02"}}
    r1 = tc.post("/device-events", json=ev).json()
    r2 = tc.post("/device-events", json=ev).json()
    assert r1["duplicate"] is False
    assert r2["duplicate"] is True

    k = tc.get("/knowledge", params={"topic": "unknown_topic"}).json()
    assert k["found"] is False
    assert "staff" in k["answer"].lower()


def test_hardware_gateway_monitor_fasting_routing_and_offline_sync(client):
    tc, _ = client
    nodes = tc.get("/hardware/nodes").json()
    assert [n["device_id"] for n in nodes] == ["BED-01", "BED-02", "BED-03", "BED-04"]

    # Fasting-restricted water request on BED-04 must route to Nurse instead of Attendant
    fw = tc.post("/hardware/simulate/fasting-water", json={"device_id": "BED-04"}).json()
    assert fw["routed_role"] == "Nurse"

    nc = tc.post("/hardware/simulate/nurse-call", json={"device_id": "BED-04"}).json()
    assert nc["routed_role"] == "Nurse"

    open_before = len([t for t in tc.get("/dashboard").json()["tasks"] if t["status"] == "OPEN"])
    off = tc.post("/hardware/simulate/offline", json={"device_id": "BED-04"}).json()
    assert off["gateway_status"] == "OFFLINE"
    assert off["pending_count"] == 1

    # Device loss must not silently close open requests
    open_during_offline = len([t for t in tc.get("/dashboard").json()["tasks"] if t["status"] == "OPEN"])
    assert open_during_offline == open_before

    sync = tc.post("/hardware/simulate/reconnect", json={"device_id": "BED-04"}).json()
    assert sync["gateway_status"] == "ONLINE"
    assert sync["synced_count"] == 1
    assert sync["deduplicated_retries"] == 1


def test_onevisit_disruption_engine_and_leave_home_check(client):
    tc, _ = client
    p1 = tc.post("/patients", json={"name": "Asha One", "phone": "9000001111", "dob": "1990-04-04"}).json()["patient_id"]
    p2 = tc.post("/patients", json={"name": "Ravi Far", "phone": "9000002222", "dob": "1989-05-05"}).json()["patient_id"]
    p3 = tc.post("/patients", json={"name": "Sita Near", "phone": "9000003333", "dob": "1992-06-06"}).json()["patient_id"]

    meera_slots = tc.get("/slots", params={"doctor": "Dr. Meera Rao"}).json()["slots"]
    lh = tc.post(
        "/appointments/leave-home-check",
        json={
            "slot": meera_slots[0],
            "travel_time_range": "30-45 mins",
            "fasting_required": True,
            "wheelchair_needed": True,
        },
    ).json()
    assert lh["mobility_buffer_minutes"] == 15
    assert "FASTING_PROTOCOL" in lh["barriers"]
    assert "WHEELCHAIR_ACCESS" in lh["barriers"]

    b1 = tc.post(
        "/appointments",
        json={
            "patient_id": p1,
            "department": "Cardiology",
            "doctor": "Dr. Meera Rao",
            "slot": meera_slots[0],
            "travel_time_range": "30-45 mins",
            "fasting_required": True,
            "wheelchair_needed": True,
        },
    ).json()
    assert b1["status"] == "BOOKED"

    # 1) Doctor Delay: Dr. Meera Rao delayed -> reroutes to Dr. Arjun Nair
    dd = tc.post("/disruptions/doctor-delay", json={"doctor": "Dr. Meera Rao", "auto_seed": False}).json()
    assert dd["affected_count"] == 1
    assert len(dd["rerouted"]) == 1
    assert dd["rerouted"][0]["new_doctor"] == "Dr. Arjun Nair"
    # Dr. Meera Rao slots now empty while delayed
    assert tc.get("/slots", params={"doctor": "Dr. Meera Rao"}).json()["slots"] == []

    # 2) Waitlist Sniper: higher priority far patient skipped, feasible near patient wins
    tc.post("/waitlist", json={"patient_id": p2, "department": "Cardiology", "travel_time_minutes": 45, "priority": 10})
    tc.post("/waitlist", json={"patient_id": p3, "department": "Cardiology", "travel_time_minutes": 20, "priority": 7})
    ws = tc.post("/disruptions/waitlist-sniper", json={"department": "Cardiology", "notice_window_minutes": 45}).json()
    assert ws["assigned_patient"] == "Sita Near"
    assert any("Ravi Far" in s for s in ws["skipped"])

    # 3) Lab Boomerang: moves threatened follow-up review after delayed lab ETA
    lb = tc.post("/disruptions/lab-boomerang", json={"test_name": "Troponin", "delay_hours": 2}).json()
    assert lb["outcome"] == "RESCHEDULED"
    assert lb["new_slot"] >= lb["expected_ready_at"]


def test_eval_report_runs_70_scenarios(client):
    tc, _ = client
    res = tc.get("/eval/report")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 70
    assert body["passed"] == 70
    assert body["pass_rate"] == 100.0
    assert len(body["scenarios"]) == 70


def test_tts_sarvam_and_fallback_and_multilingual_turn_replies(client, monkeypatch):
    tc, _ = client

    # 1. /tts returns 503 when SARVAM_API_KEY is unset (frontend falls back to speechSynthesis)
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    r_unavail = tc.post("/tts", json={"text": "నమస్కారం", "language": "Telugu"})
    assert r_unavail.status_code == 503

    # 2. /tts calls Sarvam with target_language_code te-IN / hi-IN / kn-IN / en-IN when key is set
    import tts as tts_mod
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"audios": ["UklGRg=="]}

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResp()

    monkeypatch.setenv("SARVAM_API_KEY", "test-sarvam-key")
    monkeypatch.setattr(tts_mod.httpx, "post", fake_post)
    r_te = tc.post("/tts", json={"text": "నమస్కారం", "language": "Telugu"})
    assert r_te.status_code == 200
    assert r_te.json()["language_code"] == "te-IN"
    assert r_te.json()["audio_base64"] == "UklGRg=="
    assert captured["json"]["target_language_code"] == "te-IN"

    # 3. Multilingual booking confirmation & clinical instruction preservation
    tc.post("/patients", json={"name": "Ravi Telugu", "phone": "9876543211", "dob": "1990-01-01", "language": "Telugu"})
    r_verify = tc.post("/agent/turn", json={"session_id": "SESS-TE-1", "text": "Verify 9876543211 1990-01-01", "language": "Telugu"})
    assert r_verify.status_code == 200
    assert "ధృవీకరించబడింది" in r_verify.json()["reply"]

    r_book = tc.post("/agent/turn", json={"session_id": "SESS-TE-1", "text": "Book Cardiology", "language": "Telugu"})
    assert r_book.status_code == 200
    assert "నిర్ధారించబడింది" in r_book.json()["reply"]
    assert "గంటలకు" in r_book.json()["reply"]

    # Preparation instruction must remain untranslated clinical text
    r_prep = tc.post("/agent/turn", json={"session_id": "SESS-TE-1", "text": "preparation", "language": "Hindi"})
    assert r_prep.status_code == 200
    assert "SAATHI will not invent fasting or medication advice." in r_prep.json()["reply"]


def test_backend_template_dict_complete_for_all_languages():
    import i18n

    base_keys = set(i18n.TEMPLATES["English"].keys())
    required_keys = {
        "greeting",
        "urgent_handoff",
        "unknown_fallback",
        "booking_confirmed",
        "booking_failed",
        "reschedule_confirmed",
        "reschedule_failed",
        "verify_success",
        "verify_failed",
    }
    assert required_keys.issubset(base_keys)
    for lang in ("English", "Hindi", "Kannada", "Telugu"):
        assert set(i18n.TEMPLATES[lang].keys()) == base_keys
        for k, val in i18n.TEMPLATES[lang].items():
            assert isinstance(val, str) and len(val.strip()) > 0, f"Empty template {lang}.{k}"


@pytest.mark.parametrize(
    "language,lang_code,reg_text,book_text,expected_marker",
    [
        ("English", "en-IN", "Register name Asha En 9800001001 1990-01-01", "Book Cardiology", "Confirmed"),
        ("Hindi", "hi-IN", "पंजीकरण नाम आशा हि 9800001002 1990-02-02", "कार्डियोलॉजी बुक करें", "कन्फर्म"),
        ("Kannada", "kn-IN", "ನೋಂದಣಿ ಹೆಸರು ಆಶಾ ಕ 9800001003 1990-03-03", "ಕಾರ್ಡಿಯಾಲಜಿ ಬುಕ್ ಮಾಡಿ", "ದೃಢಪಟ್ಟಿದೆ"),
        ("Telugu", "te-IN", "నమోదు పేరు ఆశా తె 9800001004 1990-04-04", "కార్డియాలజీ బుక్ చేయండి", "నిర్ధారించబడింది"),
    ],
)
def test_full_booking_and_tts_in_each_language(
    client, monkeypatch, language, lang_code, reg_text, book_text, expected_marker
):
    tc, _ = client
    import tts as tts_mod

    seen_codes = []

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"audios": ["UklGRg=="]}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen_codes.append(json.get("language_code"))
        return FakeResp()

    monkeypatch.setenv("SARVAM_API_KEY", "test-sarvam-key")
    monkeypatch.setattr(tts_mod.httpx, "post", fake_post)

    sid = f"SESS-FULL-{language.upper()}"
    r_reg = tc.post("/agent/turn", json={"session_id": sid, "text": reg_text, "language": language})
    assert r_reg.status_code == 200
    assert r_reg.json()["state"] == "VERIFIED"

    r_book = tc.post("/agent/turn", json={"session_id": sid, "text": book_text, "language": language})
    assert r_book.status_code == 200
    body = r_book.json()
    assert body["state"] == "BOOKED"
    assert expected_marker in body["reply"]

    r_tts = tc.post("/tts", json={"text": body["reply"], "language": language})
    assert r_tts.status_code == 200
    assert r_tts.json()["language_code"] == lang_code
    assert r_tts.json()["audio_base64"] == "UklGRg=="
    assert seen_codes == [lang_code]


def test_kill_ai_gateway_heartbeat_missing_and_turn_hold(client, monkeypatch):
    tc, db_file = client
    from datetime import datetime, timedelta, timezone

    # Default gateway status must be SIMULATED with no fake latency
    gw0 = tc.get("/gateway/status").json()
    assert gw0["mode"] == "SIMULATED"
    assert gw0["port"] is None
    assert gw0["last_heartbeat_ms"] is None

    # Real serial heartbeat updates gateway status with real port & latency
    hb = tc.post(
        "/gateway/heartbeat",
        json={"device_id": "BED-01", "port": "COM4", "latency_ms": 14, "mode": "SERIAL"},
    )
    assert hb.status_code == 200
    assert hb.json()["mode"] == "SERIAL"
    assert hb.json()["port"] == "COM4"
    assert hb.json()["last_heartbeat_ms"] == 14

    # Node stale >10s marks MISSING
    stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=15)).isoformat()
    con = sqlite3.connect(db_file)
    con.execute(
        "UPDATE hardware_nodes SET last_heartbeat_at=?, updated_at=? WHERE device_id='BED-02'",
        (stale_ts, stale_ts),
    )
    con.commit()
    con.close()
    nodes = {n["device_id"]: n for n in tc.get("/hardware/nodes").json()}
    assert nodes["BED-02"]["heartbeat_status"] == "MISSING"
    assert nodes["BED-02"]["is_missing"] is True

    # Kill-AI toggle keeps LLM never called, routes non-urgent to staff, keeps urgency & device events working
    def fail_if_called(*args, **kwargs):
        raise AssertionError("LLM must never run when AI_ENABLED is false")

    monkeypatch.setattr(llm, "call_llm", fail_if_called)
    assert tc.post("/admin/ai", json={"enabled": False}).json()["ai_enabled"] is False
    try:
        off_turn = tc.post("/agent/turn", json={"text": "What slots are open?", "language": "Hindi"}).json()
        assert off_turn["escalated"] is True
        assert "ऑफ़लाइन" in off_turn["reply"]

        urg_turn = tc.post("/agent/turn", json={"text": "severe chest pain", "language": "English"}).json()
        assert urg_turn["escalated"] is True
        assert urg_turn["state"] == "ESCALATED"

        dev_ev = tc.post(
            "/device-events",
            json={"event_id": "REQ-KILLAI-1", "device_id": "BED-03", "request_type": "NURSE_CALL", "payload": {}},
        ).json()
        assert dev_ev["accepted"] is True
        assert dev_ev["routed_role"] == "Nurse"
    finally:
        assert tc.post("/admin/ai", json={"enabled": True}).json()["ai_enabled"] is True

    # Silence turn-hold: 8s -> "Take your time", 20s -> human handoff offer (never safe/done)
    w8 = tc.post("/agent/turn-hold", json={"silent_seconds": 8, "language": "Kannada"}).json()
    assert w8["action"] == "TAKE_YOUR_TIME"
    assert w8["safe_to_close"] is False
    assert "ಸಮಯ" in w8["reply"]

    w20 = tc.post("/agent/turn-hold", json={"session_id": w8["session_id"], "silent_seconds": 20, "language": "Telugu"}).json()
    assert w20["action"] == "OFFER_HANDOFF"
    assert w20["offer_handoff"] is True
    assert w20["safe_to_close"] is False
    assert "సిబ్బంది" in w20["reply"]


def test_new_platform_features_timeout_breaker_stt_notifications_nurse_bedside_demo(client, monkeypatch):
    tc, _ = client
    import time as pytime
    import tts as tts_mod

    # 1. LLM 3.5s timeout -> falls back to local deterministic agent, and 3 failures in 10s trip circuit breaker
    llm.reset_circuit_breaker()
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")
    monkeypatch.setenv("SAATHI_LLM_TIMEOUT_SEC", "0.05")

    def slow_runner(*args, **kwargs):
        pytime.sleep(0.2)
        return {"reply": "Late", "tool_calls": [], "escalated": False}

    monkeypatch.setattr(llm, "_run_gemini_with_tools", slow_runner)
    r_to = tc.post("/agent/turn", json={"text": "Check Cardiology slots", "language": "English"}).json()
    assert "Dr. Meera Rao" in r_to["reply"]
    assert r_to["action_summary"]

    # Two more failures trip circuit breaker
    tc.post("/agent/turn", json={"text": "Hello", "language": "English"})
    tc.post("/agent/turn", json={"text": "Hello", "language": "English"})
    caps = tc.get("/capabilities").json()
    assert caps["circuit_breaker"]["state"] == "OPEN"
    assert caps["local_mode"] is True
    llm.reset_circuit_breaker()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 2. Calm pace TTS + Sarvam STT
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"audios": ["UklGRg=="], "transcript": "Check Cardiology slots"}

    def fake_post(url, headers=None, json=None, files=None, data=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["data"] = data
        return FakeResp()

    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    monkeypatch.setattr(tts_mod.httpx, "post", fake_post)
    tts_res = tc.post("/api/voice/tts", json={"text": "Take your time.", "language": "English", "calm_pace": True}).json()
    assert tts_res["pace"] == 0.8
    assert captured["json"]["pace"] == 0.8
    stt_res = tc.post("/api/voice/stt", json={"audio_base64": "UklGRg==", "language": "Hindi"}).json()
    assert stt_res["transcript"] == "Check Cardiology slots"
    assert stt_res["language_code"] == "hi-IN"

    # 3. Clean demo seed + My appointments journey + Mock SMS notifications
    seed = tc.post("/demo/seed").json()
    assert seed["seeded"] is True
    apt_id = seed["appointments"][0]
    enr = tc.patch(f"/appointments/{apt_id}/journey", json={"action": "EN_ROUTE", "traffic_level": "heavy"}).json()
    assert enr["journey_status"] == "EN_ROUTE"
    late = tc.patch(f"/appointments/{apt_id}/journey", json={"action": "LATE_15M", "traffic_level": "heavy"}).json()
    assert late["journey_status"] == "LATE_15M"
    notifs = tc.get("/notifications").json()
    assert any(n["kind"] == "QUEUE_MOVED" and n["channel"] == "mock SMS" for n in notifs)

    # 4. Bedside actions + Nurse backup/escalate + Rebind bed
    bs_w = tc.post("/device-events", json={"event_id": "REQ-BS-T1", "device_id": "BED-04", "request_type": "WATER", "payload": {}}).json()
    assert bs_w["routed_role"] == "Nurse" and bs_w["fasting_restricted"] is True
    b1 = tc.post(f"/tasks/{bs_w['task_id']}/escalate", json={"mode": "BACKUP"}).json()
    assert b1["assigned_role"] == "Backup Nurse"
    b2 = tc.post(f"/tasks/{bs_w['task_id']}/escalate", json={"mode": "BACKUP"}).json()
    assert b2["assigned_role"] == "Nursing Supervisor"
    reb = tc.post("/api/devices/rebind-bed", json={"device_id": "BED-02", "bed_label": "Ward B · Bed 09"}).json()
    assert reb["bed_label"] == "Ward B · Bed 09"
    dash = tc.get("/dashboard").json()
    assert any(ev["action"] == "DEVICE_REBOUND_TO_BED" for ev in dash["audit"])


def test_health_and_cors_allows_any_localhost_port(client):
    tc, _ = client
    h = tc.get("/health")
    assert h.status_code == 200
    assert h.json().get("status") == "ok"

    for origin in ("http://localhost:5173", "http://localhost:4173", "http://127.0.0.1:3000"):
        preflight = tc.options(
            "/health",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers.get("access-control-allow-origin") == origin


def test_voice_multiturn_context_spoken_time_and_suggestions(client):
    tc, _ = client
    p = tc.post(
        "/patients",
        json={"name": "Kiran Rao", "phone": "9888777666", "dob": "1991-03-14", "language": "English"},
    ).json()

    # Turn 1: Ask ENT slots without booking yet -> remembers department + returns unverified suggestions
    t1 = tc.post(
        "/agent/turn",
        json={"session_id": "SESS-MULTI-1", "text": "Check ENT slots", "language": "English"},
    ).json()
    assert t1["tool_calls"][0]["result"]["department"] == "ENT"
    assert len(t1.get("suggestions", [])) >= 2

    # Turn 2: Verify -> suggestions advance to verified/booking actions
    t2 = tc.post(
        "/agent/turn",
        json={"session_id": "SESS-MULTI-1", "text": "Verify 9888777666 1991-03-14", "language": "English"},
    ).json()
    assert t2["state"] == "VERIFIED"
    assert any("Book" in s for s in t2.get("suggestions", []))

    # Turn 3: Carry over ENT department from Turn 1 and match spoken time "11 am"
    t3 = tc.post(
        "/agent/turn",
        json={"session_id": "SESS-MULTI-1", "text": "Book 11 am slot", "language": "English"},
    ).json()
    assert t3["state"] == "BOOKED"
    book_tc = next(c for c in t3["tool_calls"] if c["name"] == "book")
    assert book_tc["result"]["department"] == "ENT"
    assert "T11:00" in book_tc["result"]["slot"]
    assert p["patient_id"] == book_tc["result"]["patient_id"]


