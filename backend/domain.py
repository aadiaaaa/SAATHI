"""Core hospital coordination domain services shared by REST routes and agent tools."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
import sqlite3
import uuid

from db import audit, connect, get_ai_enabled, now
from i18n import get_template, normalize_language
from privacy import mask_phone, mask_phones_in_text, normalize_phone

DEPARTMENTS = [
    {"name": "Cardiology", "doctors": ["Dr. Meera Rao", "Dr. Arjun Nair"]},
    {"name": "General Medicine", "doctors": ["Dr. Kavya Menon", "Dr. Rohan Das"]},
    {"name": "Orthopaedics", "doctors": ["Dr. Neha Iyer"]},
    {"name": "ENT", "doctors": ["Dr. Vikram Shah"]},
]

DEPARTMENT_DOCTORS: dict[str, set[str]] = {
    d["name"]: set(d["doctors"]) for d in DEPARTMENTS
}
DOCTOR_TO_DEPARTMENT: dict[str, str] = {
    doc: d["name"] for d in DEPARTMENTS for doc in d["doctors"]
}

ALLOWED_TASK_TRANSITIONS: dict[str, set[str]] = {
    "OPEN": {"ACKNOWLEDGED"},
    "ACKNOWLEDGED": {"RESOLVED"},
    "RESOLVED": set(),
}

TRAVEL_RANGES: dict[str, tuple[int, int]] = {
    "10-15 mins": (10, 15),
    "15-30 mins": (15, 30),
    "30-45 mins": (30, 45),
    "45-60 mins": (45, 60),
}

DEMO_HOSPITAL = {"label": "Demo hospital", "lat": 12.9716, "lng": 77.5946}


def _synthetic_home_location(seed_key: str) -> dict:
    """Derive a deterministic synthetic home coordinate and fallback duration near Demo hospital."""
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()
    angle = (int.from_bytes(digest[:2], "big") / 65535.0) * 2.0 * math.pi
    radius_km = 2.4 + (int.from_bytes(digest[2:4], "big") / 65535.0) * 5.2
    lat_offset = (radius_km * math.cos(angle)) / 111.0
    lng_offset = (radius_km * math.sin(angle)) / (111.0 * math.cos(math.radians(DEMO_HOSPITAL["lat"])))
    home_lat = round(DEMO_HOSPITAL["lat"] + lat_offset, 5)
    home_lng = round(DEMO_HOSPITAL["lng"] + lng_offset, 5)
    distance_km = round(radius_km * 1.25, 1)  # conservative road factor over straight line
    fallback_mins = max(10, int(round(distance_km * 3.0)))
    return {
        "home_lat": home_lat,
        "home_lng": home_lng,
        "fallback_distance_km": distance_km,
        "fallback_travel_mins": fallback_mins,
    }

KNOWLEDGE_BASE: dict[str, str] = {
    "general": (
        "This is a synthetic demonstration hospital. "
        "For urgent concerns, SAATHI routes you immediately to hospital staff."
    ),
    "cardiology": (
        "Cardiology appointments are available by booking. "
        "Follow only the preparation instructions confirmed by hospital staff."
    ),
    "laboratory": (
        "Laboratory services are available on the demonstration schedule. "
        "Confirm test-specific preparation with staff."
    ),
    "preparation": (
        "Preparation requirements depend on the specific test and clinician instructions. "
        "SAATHI will not invent fasting or medication advice."
    ),
}

VERIFY_ERROR_MSG = "Verification failed. Please check your phone number and date of birth."


class DomainError(Exception):
    """Domain validation or state-transition error mapped to HTTP status codes."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


ALLOWED_NOTIFICATION_KINDS = {"LEAVE_NOW", "QUEUE_MOVED", "REPORT_READY", "FOLLOW_UP"}


def create_notification(
    con: sqlite3.Connection,
    patient_id: str | None,
    kind: str,
    title: str,
    message: str,
    appointment_id: str | None = None,
) -> dict:
    """Persist a mock SMS notification linked to a patient/scheduling event."""
    clean_kind = (kind or "LEAVE_NOW").strip().upper()
    if clean_kind not in ALLOWED_NOTIFICATION_KINDS:
        clean_kind = "LEAVE_NOW"
    masked = ""
    if patient_id:
        prow = con.execute("SELECT phone FROM patients WHERE id=?", (patient_id,)).fetchone()
        if prow:
            masked = mask_phone(prow["phone"])
    notif_id = "NOTIF-" + uuid.uuid4().hex[:8].upper()
    safe_msg = mask_phones_in_text((message or "").strip())
    ts = now()
    con.execute(
        """INSERT INTO notifications
           (id, patient_id, kind, title, message, channel, masked_phone, appointment_id, created_at)
           VALUES (?, ?, ?, ?, ?, 'mock SMS', ?, ?, ?)""",
        (notif_id, patient_id, clean_kind, title.strip(), safe_msg, masked, appointment_id, ts),
    )
    audit(
        con,
        "NOTIFICATION",
        "MOCK_SMS_SENT",
        notif_id,
        f"{clean_kind} [mock SMS] {masked or 'PATIENT'}: {safe_msg}",
    )
    return {
        "id": notif_id,
        "patient_id": patient_id,
        "kind": clean_kind,
        "title": title.strip(),
        "message": safe_msg,
        "channel": "mock SMS",
        "masked_phone": masked,
        "appointment_id": appointment_id,
        "created_at": ts,
    }


def list_notifications_service(patient_id: str | None = None) -> list[dict]:
    """Return mock SMS notifications ordered newest first."""
    with connect() as con:
        if patient_id:
            rows = con.execute(
                "SELECT * FROM notifications WHERE patient_id=? ORDER BY created_at DESC LIMIT 30",
                (patient_id,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM notifications ORDER BY created_at DESC LIMIT 30"
            ).fetchall()
    return [dict(r) for r in rows]


def create_notification_service(
    patient_id: str | None,
    kind: str,
    title: str,
    message: str,
    appointment_id: str | None = None,
) -> dict:
    """Create a mock SMS notification via explicit event call."""
    with connect() as con:
        return create_notification(con, patient_id, kind, title, message, appointment_id=appointment_id)


def generate_candidate_slots() -> list[str]:
    """Generate the deterministic 3-day synthetic slot schedule."""
    base = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
    candidates: list[str] = []
    for day in range(3):
        for hour in (9, 10, 11, 14, 15):
            dt = (base + timedelta(days=day)).replace(hour=hour)
            candidates.append(dt.isoformat(timespec="minutes"))
    return candidates


def _parse_travel_range(travel_time_range: str | None) -> tuple[str, int, int]:
    raw = (travel_time_range or "").strip()
    if raw in TRAVEL_RANGES:
        lo, hi = TRAVEL_RANGES[raw]
        return raw, lo, hi
    m = re.search(r"(\d+)\s*[-–]\s*(\d+)", raw)
    if m:
        lo = max(1, int(m.group(1)))
        hi = max(lo, int(m.group(2)))
        return f"{lo}-{hi} mins", lo, hi
    return "15-30 mins", 15, 30


def compute_leave_home_check(
    slot: str,
    travel_time_range: str = "15-30 mins",
    fasting_required: bool = False,
    wheelchair_needed: bool = False,
) -> dict:
    """Calculate conservative leave-home / arrival window and grounded prep notes."""
    travel_key, min_travel, max_travel = _parse_travel_range(travel_time_range)
    checkin_buffer = 15
    mobility_buffer = 15 if wheelchair_needed else 0
    total_conservative_mins = max_travel + checkin_buffer + mobility_buffer

    try:
        slot_dt = datetime.fromisoformat(slot)
        leave_dt = slot_dt - timedelta(minutes=total_conservative_mins)
        arrive_earliest = slot_dt - timedelta(minutes=checkin_buffer + mobility_buffer + 10)
        arrive_latest = slot_dt - timedelta(minutes=checkin_buffer + mobility_buffer)
        leave_home_by = leave_dt.strftime("%Y-%m-%d %H:%M")
        arrival_window = (
            f"Leave by {leave_dt.strftime('%H:%M')} · Arrive {arrive_earliest.strftime('%H:%M')}"
            f"–{arrive_latest.strftime('%H:%M')} for {slot_dt.strftime('%H:%M')} slot"
        )
    except ValueError:
        leave_home_by = "Check slot time"
        arrival_window = f"Arrive {checkin_buffer + mobility_buffer} mins before appointment"

    instructions = [KNOWLEDGE_BASE["preparation"]]
    barriers = []
    if fasting_required:
        instructions.append(
            "Fasting flag recorded: Confirm exact fasting hours with your clinician or lab desk; "
            "do not alter prescribed medications without staff advice. Ward water requests route to a Nurse."
        )
        barriers.append("FASTING_PROTOCOL")
    if wheelchair_needed:
        instructions.append(
            f"Wheelchair assistance flagged: +{mobility_buffer} min mobility buffer included; "
            "porter & step-free entrance check scheduled."
        )
        barriers.append("WHEELCHAIR_ACCESS")
    if max_travel >= 45:
        instructions.append(
            f"Extended transit window ({travel_key}): Departure buffer padded conservatively for traffic variance."
        )
        barriers.append("EXTENDED_TRANSIT")

    return {
        "slot": slot,
        "travel_time_range": travel_key,
        "min_travel_minutes": min_travel,
        "max_travel_minutes": max_travel,
        "checkin_buffer_minutes": checkin_buffer,
        "mobility_buffer_minutes": mobility_buffer,
        "leave_home_by": leave_home_by,
        "arrival_window": arrival_window,
        "fasting_required": bool(fasting_required),
        "wheelchair_needed": bool(wheelchair_needed),
        "barriers": barriers,
        "instructions": instructions,
    }


def _validate_doctor_and_department(doctor: str, department: str | None = None) -> str:
    if department is not None and department not in DEPARTMENT_DOCTORS:
        raise DomainError(400, f"Unknown department: {department}")
    if doctor not in DOCTOR_TO_DEPARTMENT:
        raise DomainError(400, f"Unknown doctor: {doctor}")
    actual_dept = DOCTOR_TO_DEPARTMENT[doctor]
    if department is not None and actual_dept != department:
        raise DomainError(400, f"{doctor} does not practice in {department}")
    return actual_dept


def list_slots_service(doctor: str, department: str | None = None) -> dict:
    """Return available unbooked slots for a validated doctor."""
    resolved_dept = _validate_doctor_and_department(doctor, department)
    candidates = generate_candidate_slots()
    with connect() as con:
        doc_row = con.execute(
            "SELECT status, delay_reason FROM doctor_status WHERE doctor=?", (doctor,)
        ).fetchone()
        doc_state = doc_row["status"] if doc_row else "AVAILABLE"
        delay_reason = doc_row["delay_reason"] if doc_row else None
        if doc_state in {"DELAYED", "UNAVAILABLE"}:
            return {
                "department": resolved_dept,
                "doctor": doctor,
                "doctor_status": doc_state,
                "delay_reason": delay_reason,
                "slots": [],
            }
        booked = {
            r["slot"]
            for r in con.execute(
                "SELECT slot FROM appointments WHERE doctor=? AND status='BOOKED'",
                (doctor,),
            )
        }
    return {
        "department": resolved_dept,
        "doctor": doctor,
        "doctor_status": "AVAILABLE",
        "delay_reason": None,
        "slots": [s for s in candidates if s not in booked],
    }


def register_patient_service(
    name: str, phone: str, dob: str | None = None, language: str = "English"
) -> dict:
    """Register a synthetic patient and record an audit event with masked phone."""
    clean_name = (name or "").strip()
    clean_phone = normalize_phone(phone)
    clean_dob = (dob or "").strip() or None
    if len(clean_name) < 2:
        raise DomainError(400, "Patient name must be at least 2 characters.")
    if len(clean_phone) < 6:
        raise DomainError(400, "Phone number must be at least 6 digits.")
    patient_id = "PAT-" + uuid.uuid4().hex[:8].upper()
    loc = _synthetic_home_location(f"{clean_phone}:{patient_id}")
    with connect() as con:
        con.execute(
            "INSERT INTO patients (id, name, phone, dob, language, home_lat, home_lng, fallback_travel_mins, fallback_distance_km, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                patient_id,
                clean_name,
                clean_phone,
                clean_dob,
                language or "English",
                loc["home_lat"],
                loc["home_lng"],
                loc["fallback_travel_mins"],
                loc["fallback_distance_km"],
                now(),
            ),
        )
        audit(
            con,
            "PATIENT",
            "PATIENT_REGISTERED",
            patient_id,
            f"Synthetic demo registration ({mask_phone(clean_phone)})",
        )
    return {
        "patient_id": patient_id,
        "name": clean_name,
        "masked_phone": mask_phone(clean_phone),
        "language": language or "English",
        "home_lat": loc["home_lat"],
        "home_lng": loc["home_lng"],
        "fallback_travel_mins": loc["fallback_travel_mins"],
        "fallback_distance_km": loc["fallback_distance_km"],
        "hospital": DEMO_HOSPITAL,
        "verified": True,
    }


def verify_patient_service(phone: str, dob: str, language: str = "English") -> dict:
    """Verify a returning synthetic patient using phone + DOB with uniform failure output."""
    lang = normalize_language(language)
    clean_phone = normalize_phone(phone)
    clean_dob = (dob or "").strip()
    if not clean_phone or not clean_dob:
        raise DomainError(400, "Both phone number and date of birth are required.")
    with connect() as con:
        rows = con.execute(
            "SELECT id, name, phone, dob, language, home_lat, home_lng, fallback_travel_mins, fallback_distance_km FROM patients"
        ).fetchall()
        matched = None
        for r in rows:
            if normalize_phone(r["phone"]) == clean_phone and (r["dob"] or "").strip() == clean_dob:
                matched = r
                break
        if not matched:
            audit(
                con,
                "PATIENT",
                "PATIENT_VERIFY_FAILED",
                mask_phone(clean_phone) or "UNKNOWN",
                f"Verification failed for phone {mask_phone(clean_phone)}",
            )
            raise DomainError(401, get_template(lang, "verify_failed"))
        loc = {
            "home_lat": matched["home_lat"],
            "home_lng": matched["home_lng"],
            "fallback_travel_mins": matched["fallback_travel_mins"],
            "fallback_distance_km": matched["fallback_distance_km"],
        }
        if loc["home_lat"] is None or loc["home_lng"] is None or loc["fallback_travel_mins"] is None:
            loc = _synthetic_home_location(f"{clean_phone}:{matched['id']}")
            con.execute(
                "UPDATE patients SET home_lat=?, home_lng=?, fallback_travel_mins=?, fallback_distance_km=? WHERE id=?",
                (
                    loc["home_lat"],
                    loc["home_lng"],
                    loc["fallback_travel_mins"],
                    loc["fallback_distance_km"],
                    matched["id"],
                ),
            )
        audit(
            con,
            "PATIENT",
            "PATIENT_VERIFIED",
            matched["id"],
            f"Verified synthetic patient ({mask_phone(matched['phone'])})",
        )
    return {
        "patient_id": matched["id"],
        "name": matched["name"],
        "language": matched["language"],
        "masked_phone": mask_phone(matched["phone"]),
        "home_lat": loc["home_lat"],
        "home_lng": loc["home_lng"],
        "fallback_travel_mins": loc["fallback_travel_mins"],
        "fallback_distance_km": loc["fallback_distance_km"],
        "hospital": DEMO_HOSPITAL,
        "verified": True,
    }


def book_appointment_service(
    patient_id: str,
    department: str,
    doctor: str,
    slot: str,
    travel_time_range: str | None = None,
    fasting_required: bool = False,
    wheelchair_needed: bool = False,
) -> dict:
    """Validate department/doctor/slot and atomically create a BOOKED appointment."""
    _validate_doctor_and_department(doctor, department)
    if slot not in generate_candidate_slots():
        raise DomainError(400, "Requested slot is not in available hospital schedule.")
    leave_check = compute_leave_home_check(
        slot=slot,
        travel_time_range=travel_time_range or "15-30 mins",
        fasting_required=fasting_required,
        wheelchair_needed=wheelchair_needed,
    )
    appointment_id = "APT-" + uuid.uuid4().hex[:8].upper()
    ts = now()
    with connect() as con:
        doc_row = con.execute("SELECT status FROM doctor_status WHERE doctor=?", (doctor,)).fetchone()
        if doc_row and doc_row["status"] in {"DELAYED", "UNAVAILABLE"}:
            raise DomainError(409, f"{doctor} is currently marked {doc_row['status']}.")
        patient = con.execute("SELECT id FROM patients WHERE id=?", (patient_id,)).fetchone()
        if not patient:
            raise DomainError(404, "Patient not found")
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                """INSERT INTO appointments
                   (id, patient_id, department, doctor, slot, status, created_at,
                    travel_time_range, fasting_required, wheelchair_needed, arrival_window,
                    rerouted_from, reroute_reason, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?, ?, ?, NULL, NULL, ?)""",
                (
                    appointment_id,
                    patient_id,
                    department,
                    doctor,
                    slot,
                    ts,
                    leave_check["travel_time_range"],
                    1 if fasting_required else 0,
                    1 if wheelchair_needed else 0,
                    leave_check["arrival_window"],
                    ts,
                ),
            )
            audit(
                con,
                "PATIENT",
                "APPOINTMENT_BOOKED",
                appointment_id,
                f"{doctor} @ {slot} | {leave_check['arrival_window']}",
            )
            create_notification(
                con,
                patient_id,
                "LEAVE_NOW",
                f"Confirmed: {department} ({doctor})",
                f"mock SMS: Booking {appointment_id} confirmed for {slot}. {leave_check['arrival_window']}.",
                appointment_id=appointment_id,
            )
            if wheelchair_needed:
                task_id = "TASK-" + uuid.uuid4().hex[:8].upper()
                con.execute(
                    """INSERT INTO tasks
                       (id, patient_id, kind, description, status, owner, resolution, assigned_role, created_at, updated_at)
                       VALUES (?, ?, 'ACCESSIBILITY_ASSIST', ?, 'OPEN', NULL, NULL, 'Attendant', ?, ?)""",
                    (
                        task_id,
                        patient_id,
                        f"Wheelchair escort requested for {appointment_id} ({department} @ {slot})",
                        ts,
                        ts,
                    ),
                )
                audit(con, "SYSTEM", "STAFF_TASK_CREATED", task_id, f"Wheelchair escort for {appointment_id}")
        except sqlite3.IntegrityError as exc:
            raise DomainError(409, "That doctor and slot are no longer available.") from exc
    return {
        "appointment_id": appointment_id,
        "patient_id": patient_id,
        "department": department,
        "doctor": doctor,
        "status": "BOOKED",
        "slot": slot,
        "leave_home": leave_check,
    }


def patient_appointments_service(patient_id: str) -> list[dict]:
    """Return all appointments for a patient ordered newest first."""
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM appointments WHERE patient_id=? ORDER BY created_at DESC",
            (patient_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def reschedule_appointment_service(appointment_id: str, new_slot: str) -> dict:
    """Atomically reschedule an active BOOKED appointment while preserving it on conflict."""
    if new_slot not in generate_candidate_slots():
        raise DomainError(400, "Requested new slot is not in available hospital schedule.")
    with connect() as con:
        row = con.execute(
            "SELECT * FROM appointments WHERE id=? AND status='BOOKED'",
            (appointment_id,),
        ).fetchone()
        if not row:
            raise DomainError(404, "Active appointment not found")
        if row["slot"] == new_slot:
            raise DomainError(400, "Appointment is already scheduled for that slot.")
        leave_check = compute_leave_home_check(
            slot=new_slot,
            travel_time_range=row["travel_time_range"] or "15-30 mins",
            fasting_required=bool(row["fasting_required"]),
            wheelchair_needed=bool(row["wheelchair_needed"]),
        )
        ts = now()
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "UPDATE appointments SET status='RESCHEDULED', updated_at=? WHERE id=?",
                (ts, appointment_id),
            )
            new_id = "APT-" + uuid.uuid4().hex[:8].upper()
            con.execute(
                """INSERT INTO appointments
                   (id, patient_id, department, doctor, slot, status, created_at,
                    travel_time_range, fasting_required, wheelchair_needed, arrival_window,
                    rerouted_from, reroute_reason, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    new_id,
                    row["patient_id"],
                    row["department"],
                    row["doctor"],
                    new_slot,
                    ts,
                    row["travel_time_range"],
                    row["fasting_required"],
                    row["wheelchair_needed"],
                    leave_check["arrival_window"],
                    appointment_id,
                    "Patient reschedule",
                    ts,
                ),
            )
            audit(
                con,
                "PATIENT",
                "APPOINTMENT_RESCHEDULED",
                new_id,
                f"Replaced {appointment_id}; new slot {new_slot}",
            )
            create_notification(
                con,
                row["patient_id"],
                "QUEUE_MOVED",
                f"Rescheduled: {row['doctor']}",
                f"mock SMS: Appointment moved from {appointment_id} to {new_id} at {new_slot}.",
                appointment_id=new_id,
            )
        except sqlite3.IntegrityError as exc:
            raise DomainError(
                409, "New slot unavailable; original appointment is retained."
            ) from exc
    return {
        "appointment_id": new_id,
        "replaced_appointment_id": appointment_id,
        "doctor": row["doctor"],
        "department": row["department"],
        "status": "BOOKED",
        "slot": new_slot,
    }


def update_appointment_journey_service(
    appointment_id: str,
    action: str,
    traffic_level: str | None = None,
) -> dict:
    """Update patient journey status ('EN_ROUTE' / 'LATE_15M'), adjust queue/ETA, and emit mock SMS."""
    act = (action or "").strip().upper()
    if act not in {"EN_ROUTE", "LATE_15M"}:
        raise DomainError(400, "Journey action must be EN_ROUTE or LATE_15M.")
    clean_traffic = (traffic_level or "").strip().lower()
    if clean_traffic not in {"light", "moderate", "heavy"}:
        clean_traffic = None

    with connect() as con:
        row = con.execute(
            "SELECT * FROM appointments WHERE id=? AND status='BOOKED'",
            (appointment_id,),
        ).fetchone()
        if not row:
            raise DomainError(404, "Active appointment not found.")
        ts = now()
        next_traffic = clean_traffic or row["traffic_level"] or "moderate"
        next_reason = row["reroute_reason"]
        next_window = row["arrival_window"]

        if act == "EN_ROUTE":
            con.execute(
                """UPDATE appointments
                   SET journey_status='EN_ROUTE', traffic_level=?, updated_at=?
                   WHERE id=?""",
                (next_traffic, ts, appointment_id),
            )
            audit(
                con,
                "PATIENT",
                "JOURNEY_EN_ROUTE",
                appointment_id,
                f"Patient on the way ({row['doctor']} @ {row['slot']}, traffic={next_traffic})",
            )
            create_notification(
                con,
                row["patient_id"],
                "LEAVE_NOW",
                f"On the way: {row['doctor']}",
                f"mock SMS: We noted you are on your way for {row['slot']}. Proceed to {row['department']} check-in.",
                appointment_id=appointment_id,
            )
        else:
            next_reason = "Running 15m late — queue position shifted +15 mins"
            next_window = f"{row['arrival_window'] or ''} (+15m late shift)".strip()
            con.execute(
                """UPDATE appointments
                   SET journey_status='LATE_15M', traffic_level=?, reroute_reason=?,
                       arrival_window=?, updated_at=?
                   WHERE id=?""",
                (next_traffic, next_reason, next_window, ts, appointment_id),
            )
            audit(
                con,
                "PATIENT",
                "JOURNEY_LATE_15M",
                appointment_id,
                f"Queue updated for 15m delay ({row['doctor']} @ {row['slot']})",
            )
            create_notification(
                con,
                row["patient_id"],
                "QUEUE_MOVED",
                f"Queue updated (+15m): {row['doctor']}",
                f"mock SMS: Your queue slot with {row['doctor']} was adjusted for a 15-minute delay.",
                appointment_id=appointment_id,
            )

        updated = dict(con.execute("SELECT * FROM appointments WHERE id=?", (appointment_id,)).fetchone())
    updated["fasting_required"] = bool(updated.get("fasting_required"))
    updated["wheelchair_needed"] = bool(updated.get("wheelchair_needed"))
    return updated


def create_task_service(
    kind: str,
    description: str,
    patient_id: str | None = None,
    actor: str = "SYSTEM",
    assigned_role: str | None = None,
    owner: str | None = None,
) -> dict:
    """Create an OPEN staff task and mask any phone numbers in description."""
    task_id = "TASK-" + uuid.uuid4().hex[:8].upper()
    safe_desc = mask_phones_in_text((description or "").strip())
    if len(safe_desc) < 3:
        raise DomainError(400, "Task description must be at least 3 characters.")
    ts = now()
    with connect() as con:
        if patient_id and not con.execute(
            "SELECT id FROM patients WHERE id=?", (patient_id,)
        ).fetchone():
            raise DomainError(404, "Patient not found")
        con.execute(
            """INSERT INTO tasks
               (id, patient_id, kind, description, status, owner, resolution, assigned_role, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'OPEN', ?, NULL, ?, ?, ?)""",
            (task_id, patient_id, kind, safe_desc, owner, assigned_role, ts, ts),
        )
        audit(con, actor, "STAFF_TASK_CREATED", task_id, f"{kind}: {safe_desc}")
    return {
        "task_id": task_id,
        "status": "OPEN",
        "kind": kind,
        "assigned_role": assigned_role,
        "message": "Routed to hospital staff.",
    }


def update_task_service(
    task_id: str, status: str, owner: str | None = None, resolution: str | None = None
) -> dict:
    """Enforce OPEN -> ACKNOWLEDGED -> RESOLVED transitions only and log audit trail."""
    if status not in ALLOWED_TASK_TRANSITIONS:
        raise DomainError(400, "Invalid task status")
    with connect() as con:
        row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise DomainError(404, "Task not found")
        current = row["status"]
        if status not in ALLOWED_TASK_TRANSITIONS.get(current, set()):
            raise DomainError(400, f"Invalid task transition: {current} -> {status}")
        safe_res = mask_phones_in_text(resolution) if resolution else None
        con.execute(
            "UPDATE tasks SET status=?, owner=COALESCE(?, owner), resolution=COALESCE(?, resolution), updated_at=? "
            "WHERE id=?",
            (status, owner, safe_res, now(), task_id),
        )
        audit(con, "STAFF", "TASK_" + status, task_id, safe_res or "")
    return {"task_id": task_id, "status": status}


def route_or_escalate_task_service(task_id: str, mode: str = "BACKUP") -> dict:
    """Nurse escalation workflow: busy nurse -> Backup Nurse -> Nursing Supervisor."""
    act = (mode or "BACKUP").strip().upper()
    if act not in {"BACKUP", "ESCALATE"}:
        raise DomainError(400, "Mode must be BACKUP or ESCALATE.")

    with connect() as con:
        row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            raise DomainError(404, "Task not found")
        if row["status"] == "RESOLVED":
            raise DomainError(400, "Resolved tasks cannot be escalated.")

        cur_tier = int(row["escalation_tier"] or 0)
        prev_role = row["assigned_role"] or "Primary Nurse"

        if act == "BACKUP":
            if cur_tier == 0:
                next_tier = 1
                next_role = "Backup Nurse"
                next_owner = "Backup Nurse"
            else:
                next_tier = 2
                next_role = "Nursing Supervisor"
                next_owner = "Nursing Supervisor"
            action_name = "TASK_ROUTED_BACKUP"
        else:
            next_tier = 2
            next_role = "Nursing Supervisor"
            next_owner = "Nursing Supervisor"
            action_name = "TASK_ESCALATED"

        ts = now()
        con.execute(
            """UPDATE tasks
               SET assigned_role=?, owner=?, escalation_tier=?, updated_at=?
               WHERE id=?""",
            (next_role, next_owner, next_tier, ts, task_id),
        )
        audit(
            con,
            "NURSE",
            action_name,
            task_id,
            f"{prev_role} -> {next_role} (tier {cur_tier} -> {next_tier})",
        )
    return {
        "task_id": task_id,
        "assigned_role": next_role,
        "owner": next_owner,
        "escalation_tier": next_tier,
        "status": row["status"],
    }


HEARTBEAT_MISSING_AFTER_SECONDS = 10.0


def apply_node_heartbeat_staleness(node: dict, now_dt: datetime | None = None) -> dict:
    """Compute last_seen, mark MISSING after 10s without heartbeat, and strip fake latency."""
    item = dict(node)
    item["fasting_restricted"] = bool(item.get("fasting_restricted"))
    try:
        item["pending_queue"] = json.loads(item.pop("pending_queue_json", "[]") or "[]")
    except json.JSONDecodeError:
        item["pending_queue"] = []

    last_seen = item.get("last_heartbeat_at") or item.get("updated_at")
    item["last_seen"] = last_seen
    mode = (item.get("transport_mode") or "SIMULATED").upper()
    item["transport_mode"] = mode

    # Never report fake latency when not backed by a real serial heartbeat.
    if mode != "SERIAL":
        item["ack_latency_ms"] = None

    age_sec = 0.0
    if last_seen:
        try:
            seen_dt = datetime.fromisoformat(last_seen)
            if seen_dt.tzinfo is None:
                seen_dt = seen_dt.replace(tzinfo=timezone.utc)
            ref_dt = now_dt or datetime.now(timezone.utc)
            age_sec = max(0.0, (ref_dt - seen_dt).total_seconds())
        except ValueError:
            age_sec = 0.0
    item["seconds_since_seen"] = round(age_sec, 1)

    if item.get("gateway_status") == "OFFLINE" or item.get("heartbeat_status") == "OFFLINE":
        item["heartbeat_status"] = "OFFLINE"
        item["is_missing"] = False
    elif age_sec > HEARTBEAT_MISSING_AFTER_SECONDS:
        item["heartbeat_status"] = "MISSING"
        item["is_missing"] = True
    else:
        item["heartbeat_status"] = "ONLINE"
        item["is_missing"] = False
    return item


def get_gateway_status_service() -> dict:
    """Return SERIAL (port + real latency) only when a real serial heartbeat exists, else SIMULATED."""
    with connect() as con:
        row = con.execute("SELECT * FROM gateway_state WHERE id=1").fetchone()
    if row and (row["mode"] or "").upper() == "SERIAL" and row["port"] and row["last_heartbeat_ms"] is not None:
        return {
            "mode": "SERIAL",
            "port": row["port"],
            "last_heartbeat_ms": int(row["last_heartbeat_ms"]),
            "last_heartbeat_at": row["last_heartbeat_at"],
        }
    return {
        "mode": "SIMULATED",
        "port": None,
        "last_heartbeat_ms": None,
        "last_heartbeat_at": None,
    }


def record_device_event_service(
    event_id: str,
    device_id: str,
    request_type: str,
    payload: dict,
    ack_latency_ms: int | None = None,
) -> dict:
    """Persist hardware event idempotently, enforce fasting water routing, and update node status."""
    ts = now()
    serial_port = payload.get("serial_port") if isinstance(payload, dict) else None
    transport_mode = (
        "SERIAL"
        if (isinstance(payload, dict) and str(payload.get("transport_mode", "")).upper() == "SERIAL" and ack_latency_ms is not None)
        else "SIMULATED"
    )
    stored_latency = int(ack_latency_ms) if transport_mode == "SERIAL" and ack_latency_ms is not None else None
    with connect() as con:
        cur = con.execute(
            "INSERT OR IGNORE INTO device_events (event_id, device_id, request_type, payload, status, received_at) "
            "VALUES (?, ?, ?, ?, 'PROCESSED', ?)",
            (event_id, device_id, request_type, json.dumps(payload), ts),
        )
        inserted = cur.rowcount == 1
        node = con.execute(
            "SELECT fasting_restricted FROM hardware_nodes WHERE device_id=?", (device_id,)
        ).fetchone()
        is_fasting = bool(payload.get("fasting_restricted")) or (
            bool(node["fasting_restricted"]) if node else False
        )
        con.execute(
            """UPDATE hardware_nodes
               SET last_request_id=?, ack_latency_ms=?, transport_mode=?, serial_port=?,
                   heartbeat_status='ONLINE', gateway_status='ONLINE',
                   last_heartbeat_at=?, updated_at=?
               WHERE device_id=?""",
            (event_id, stored_latency, transport_mode, serial_port, ts, ts, device_id),
        )
        routed_role = None
        task_id = None
        if inserted:
            req_upper = request_type.upper()
            if req_upper == "WATER" and is_fasting:
                routed_role = "Nurse"
                desc = (
                    f"[ROUTED TO NURSE - FASTING RESTRICTED] {request_type} request from {device_id} "
                    f"({event_id}) — held for nurse clearance instead of Attendant."
                )
            elif req_upper in {"NURSE_CALL", "DISCOMFORT"}:
                routed_role = "Nurse"
                tag = "[NURSE CALL]" if req_upper == "NURSE_CALL" else "[PATIENT DISCOMFORT]"
                desc = f"{tag} {device_id} ({event_id}) requires nursing bedside review."
            else:
                routed_role = "Attendant"
                desc = f"{request_type} request from {device_id} ({event_id})"

            task_id = "TASK-" + uuid.uuid4().hex[:8].upper()
            con.execute(
                """INSERT INTO tasks
                   (id, patient_id, kind, description, status, owner, resolution, assigned_role,
                    device_id, event_id, created_at, updated_at)
                   VALUES (?, NULL, 'DEVICE_REQUEST', ?, 'OPEN', NULL, NULL, ?, ?, ?, ?, ?)""",
                (task_id, desc, routed_role, device_id, event_id, ts, ts),
            )
            lat_note = f", ack={stored_latency}ms" if stored_latency is not None else ", mode=SIMULATED"
            audit(
                con,
                "DEVICE",
                "DEVICE_EVENT_RECEIVED",
                event_id,
                f"{device_id} {request_type} -> {routed_role} ({task_id}{lat_note})",
            )
    return {
        "event_id": event_id,
        "device_id": device_id,
        "accepted": True,
        "duplicate": not inserted,
        "routed_role": routed_role,
        "fasting_restricted": is_fasting,
        "task_id": task_id,
        "ack_latency_ms": stored_latency,
    }


def get_knowledge_service(topic: str = "general", language: str = "English") -> dict:
    """Return approved clinical instructions verbatim, or localized unknown fallback."""
    lang = normalize_language(language)
    key = (topic or "general").strip().lower()
    if key in KNOWLEDGE_BASE:
        # Clinical instructions are never translated.
        return {"topic": key, "found": True, "answer": KNOWLEDGE_BASE[key]}
    return {
        "topic": key,
        "found": False,
        "answer": get_template(lang, "unknown_fallback"),
    }


def get_dashboard_service() -> dict:
    """Return tasks, active bookings, audit events, hardware nodes, and disruptions with masked phones."""
    with connect() as con:
        raw_tasks = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM tasks ORDER BY CASE status WHEN 'OPEN' THEN 0 WHEN 'ACKNOWLEDGED' THEN 1 ELSE 2 END, created_at DESC"
            )
        ]
        raw_appointments = [
            dict(r)
            for r in con.execute(
                """SELECT a.*, p.name AS patient_name, p.phone AS patient_phone
                   FROM appointments a
                   JOIN patients p ON p.id=a.patient_id
                   WHERE a.status='BOOKED' ORDER BY a.slot"""
            )
        ]
        raw_events = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT 40"
            )
        ]
        hardware_nodes = [
            dict(r)
            for r in con.execute("SELECT * FROM hardware_nodes ORDER BY device_id ASC")
        ]
        doctor_statuses = [
            dict(r)
            for r in con.execute("SELECT * FROM doctor_status ORDER BY doctor ASC")
        ]
        raw_waitlist = [
            dict(r)
            for r in con.execute(
                """SELECT w.*, p.name AS patient_name, p.phone AS patient_phone
                   FROM waitlist w
                   JOIN patients p ON p.id=w.patient_id
                   ORDER BY w.priority DESC, w.created_at ASC"""
            )
        ]
        raw_notifications = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM notifications ORDER BY created_at DESC LIMIT 30"
            )
        ]

    tasks = []
    for t in raw_tasks:
        t["description"] = mask_phones_in_text(t["description"])
        if t.get("resolution"):
            t["resolution"] = mask_phones_in_text(t["resolution"])
        tasks.append(t)

    appointments = []
    for a in raw_appointments:
        raw_phone = a.pop("patient_phone", "")
        a["masked_phone"] = mask_phone(raw_phone)
        a["fasting_required"] = bool(a.get("fasting_required"))
        a["wheelchair_needed"] = bool(a.get("wheelchair_needed"))
        appointments.append(a)

    events = []
    for ev in raw_events:
        ev["details"] = mask_phones_in_text(ev["details"])
        events.append(ev)

    now_dt = datetime.now(timezone.utc)
    processed_nodes = [apply_node_heartbeat_staleness(node, now_dt=now_dt) for node in hardware_nodes]

    waitlist = []
    for w in raw_waitlist:
        raw_phone = w.pop("patient_phone", "")
        w["masked_phone"] = mask_phone(raw_phone)
        w["opted_in"] = bool(w.get("opted_in"))
        waitlist.append(w)

    return {
        "tasks": tasks,
        "appointments": appointments,
        "audit": events,
        "hardware_nodes": processed_nodes,
        "doctor_statuses": doctor_statuses,
        "waitlist": waitlist,
        "notifications": raw_notifications,
        "gateway_status": get_gateway_status_service(),
        "ai_enabled": get_ai_enabled(),
    }
