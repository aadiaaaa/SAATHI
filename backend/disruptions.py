"""OneVisit Dynamic Rerouting Engine: Doctor Delay, Waitlist Sniper, and Lab Boomerang."""

from datetime import datetime, timedelta
import sqlite3
import uuid

from db import audit, connect, now, set_ai_enabled
from domain import (
    DEPARTMENT_DOCTORS,
    DOCTOR_TO_DEPARTMENT,
    DomainError,
    book_appointment_service,
    compute_leave_home_check,
    create_notification,
    create_task_service,
    generate_candidate_slots,
    register_patient_service,
)
from llm import reset_circuit_breaker


def join_waitlist_service(
    patient_id: str,
    department: str,
    doctor: str | None = None,
    travel_time_minutes: int = 25,
    priority: int = 5,
    opted_in: bool = True,
) -> dict:
    """Add a verified synthetic patient to the opted-in waitlist."""
    if department not in DEPARTMENT_DOCTORS:
        raise DomainError(400, f"Unknown department: {department}")
    if doctor and doctor not in DEPARTMENT_DOCTORS[department]:
        raise DomainError(400, f"{doctor} does not belong to {department}")
    wid = "WAIT-" + uuid.uuid4().hex[:8].upper()
    with connect() as con:
        if not con.execute("SELECT id FROM patients WHERE id=?", (patient_id,)).fetchone():
            raise DomainError(404, "Patient not found")
        con.execute(
            """INSERT INTO waitlist
               (id, patient_id, department, doctor, travel_time_minutes, priority, opted_in, status, assigned_appointment_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'WAITING', NULL, ?)""",
            (wid, patient_id, department, doctor, int(travel_time_minutes), int(priority), 1 if opted_in else 0, now()),
        )
        audit(
            con,
            "PATIENT",
            "WAITLIST_JOINED",
            wid,
            f"Patient {patient_id} joined {department} waitlist (travel={travel_time_minutes}m, priority={priority})",
        )
    return {
        "waitlist_id": wid,
        "patient_id": patient_id,
        "department": department,
        "travel_time_minutes": int(travel_time_minutes),
        "priority": int(priority),
        "status": "WAITING",
    }


def _ensure_synthetic_booking(doctor: str, department: str, name: str, phone: str, travel_range: str = "15-30 mins") -> str:
    """Seed one valid synthetic booking for live disruption demonstrations."""
    p = register_patient_service(name=name, phone=phone, dob="1991-07-12", language="English")
    candidates = generate_candidate_slots()
    with connect() as con:
        booked = {
            r["slot"]
            for r in con.execute(
                "SELECT slot FROM appointments WHERE doctor=? AND status='BOOKED'",
                (doctor,),
            )
        }
    free_slot = next((s for s in candidates if s not in booked), None)
    if not free_slot:
        raise DomainError(409, f"No candidate slots left to seed demo booking for {doctor}.")
    res = book_appointment_service(
        patient_id=p["patient_id"],
        department=department,
        doctor=doctor,
        slot=free_slot,
        travel_time_range=travel_range,
    )
    return res["appointment_id"]


def simulate_doctor_delay_service(
    doctor: str = "Dr. Meera Rao",
    reason: str = "Emergency cath-lab procedure (+90 mins delay)",
    auto_seed: bool = False,
) -> dict:
    """Mark doctor delayed/unavailable and atomically reroute affected BOOKED appointments."""
    if doctor not in DOCTOR_TO_DEPARTMENT:
        raise DomainError(400, f"Unknown doctor: {doctor}")
    department = DOCTOR_TO_DEPARTMENT[doctor]

    with connect() as con:
        affected = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM appointments WHERE doctor=? AND status='BOOKED' ORDER BY slot ASC",
                (doctor,),
            )
        ]

    if not affected and auto_seed:
        _ensure_synthetic_booking(doctor, department, "Rohan Kapoor (Demo)", "9811100444")
        with connect() as con:
            affected = [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM appointments WHERE doctor=? AND status='BOOKED' ORDER BY slot ASC",
                    (doctor,),
                )
            ]

    ts = now()
    with connect() as con:
        con.execute(
            """INSERT OR REPLACE INTO doctor_status (doctor, department, status, delay_reason, updated_at)
               VALUES (?, ?, 'DELAYED', ?, ?)""",
            (doctor, department, reason, ts),
        )
        audit(con, "SYSTEM", "DISRUPTION_DOCTOR_DELAY", doctor, f"Marked DELAYED: {reason}")

    candidates = generate_candidate_slots()
    rerouted: list[dict] = []
    preserved_exceptions: list[dict] = []

    for apt in affected:
        with connect() as con:
            alt_doctors = [
                d
                for d in sorted(DEPARTMENT_DOCTORS[department])
                if d != doctor
                and not con.execute(
                    "SELECT 1 FROM doctor_status WHERE doctor=? AND status IN ('DELAYED', 'UNAVAILABLE')",
                    (d,),
                ).fetchone()
            ]
            chosen_doc = None
            chosen_slot = None
            # Prefer exact same slot time with an available peer doctor, else earliest free slot
            for alt in alt_doctors:
                booked = {
                    r["slot"]
                    for r in con.execute(
                        "SELECT slot FROM appointments WHERE doctor=? AND status='BOOKED'",
                        (alt,),
                    )
                }
                if apt["slot"] not in booked:
                    chosen_doc, chosen_slot = alt, apt["slot"]
                    break
                next_free = next((s for s in candidates if s not in booked), None)
                if next_free and not chosen_slot:
                    chosen_doc, chosen_slot = alt, next_free

            if not chosen_doc or not chosen_slot:
                task = create_task_service(
                    kind="REROUTE_EXCEPTION",
                    description=(
                        f"No peer slot available for {apt['id']} ({doctor} delayed). "
                        f"Original booking {apt['slot']} preserved; offer remote review or manual rebook."
                    ),
                    patient_id=apt["patient_id"],
                    actor="DISRUPTION_ENGINE",
                    assigned_role="Staff",
                    owner="Scheduling Desk",
                )
                preserved_exceptions.append({"appointment_id": apt["id"], "task_id": task["task_id"]})
                continue

            leave_check = compute_leave_home_check(
                slot=chosen_slot,
                travel_time_range=apt["travel_time_range"] or "15-30 mins",
                fasting_required=bool(apt["fasting_required"]),
                wheelchair_needed=bool(apt["wheelchair_needed"]),
            )
            new_id = "APT-" + uuid.uuid4().hex[:8].upper()
            reroute_reason = f"Doctor Delay ({doctor}): rerouted to {chosen_doc} @ {chosen_slot}"
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    "UPDATE appointments SET status='RESCHEDULED', updated_at=? WHERE id=?",
                    (ts, apt["id"]),
                )
                con.execute(
                    """INSERT INTO appointments
                       (id, patient_id, department, doctor, slot, status, created_at,
                        travel_time_range, fasting_required, wheelchair_needed, arrival_window,
                        rerouted_from, reroute_reason, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_id,
                        apt["patient_id"],
                        department,
                        chosen_doc,
                        chosen_slot,
                        ts,
                        apt["travel_time_range"],
                        apt["fasting_required"],
                        apt["wheelchair_needed"],
                        leave_check["arrival_window"],
                        apt["id"],
                        reroute_reason,
                        ts,
                    ),
                )
                audit(
                    con,
                    "DISRUPTION_ENGINE",
                    "APPOINTMENT_REROUTED",
                    new_id,
                    f"Replaced {apt['id']} ({doctor} @ {apt['slot']}) -> {chosen_doc} @ {chosen_slot}; reason: {reason}",
                )
                create_notification(
                    con,
                    apt["patient_id"],
                    "QUEUE_MOVED",
                    f"Rerouted to {chosen_doc}",
                    f"mock SMS: {reroute_reason}. {leave_check['arrival_window']}.",
                    appointment_id=new_id,
                )
                rerouted.append(
                    {
                        "old_appointment_id": apt["id"],
                        "new_appointment_id": new_id,
                        "new_doctor": chosen_doc,
                        "new_slot": chosen_slot,
                        "reason": reroute_reason,
                    }
                )
            except sqlite3.IntegrityError:
                # Context manager rolls back so original appointment stays BOOKED
                preserved_exceptions.append({"appointment_id": apt["id"], "reason": "Conflict during reroute; original preserved"})

    return {
        "doctor": doctor,
        "status": "DELAYED",
        "affected_count": len(affected),
        "rerouted": rerouted,
        "preserved_exceptions": preserved_exceptions,
    }


def simulate_waitlist_sniper_service(
    department: str = "Cardiology",
    notice_window_minutes: int = 45,
    auto_seed: bool = False,
) -> dict:
    """Cancel an active booking and atomically assign it to the highest-priority feasible waitlisted patient."""
    if department not in DEPARTMENT_DOCTORS:
        raise DomainError(400, f"Unknown department: {department}")

    with connect() as con:
        target_apt = con.execute(
            """SELECT * FROM appointments
               WHERE department=? AND status='BOOKED'
               ORDER BY created_at DESC LIMIT 1""",
            (department,),
        ).fetchone()
        waiters = [
            dict(r)
            for r in con.execute(
                """SELECT w.*, p.name AS patient_name
                   FROM waitlist w
                   JOIN patients p ON p.id=w.patient_id
                   WHERE w.department=? AND w.status='WAITING' AND w.opted_in=1
                   ORDER BY w.priority DESC, w.created_at ASC""",
                (department,),
            )
        ]

    if not target_apt and auto_seed:
        # Pick an available doctor in department (preferring Dr. Arjun Nair if Dr. Meera Rao is delayed)
        with connect() as con:
            doc = next(
                (
                    d
                    for d in sorted(DEPARTMENT_DOCTORS[department])
                    if not con.execute(
                        "SELECT 1 FROM doctor_status WHERE doctor=? AND status IN ('DELAYED', 'UNAVAILABLE')",
                        (d,),
                    ).fetchone()
                ),
                None,
            )
        if not doc:
            doc = sorted(DEPARTMENT_DOCTORS[department])[0]
            with connect() as con:
                con.execute("DELETE FROM doctor_status WHERE doctor=?", (doc,))
        _ensure_synthetic_booking(doc, department, "Sonia Verma (Cancelling)", "9822200555")
        with connect() as con:
            target_apt = con.execute(
                "SELECT * FROM appointments WHERE department=? AND status='BOOKED' ORDER BY created_at DESC LIMIT 1",
                (department,),
            ).fetchone()

    if not waiters and auto_seed:
        p_far = register_patient_service("Farhan Ali (Waitlist-Far)", "9833300666", "1987-03-11", "English")
        p_near = register_patient_service("Nandini Rao (Waitlist-Near)", "9844400777", "1993-09-21", "Kannada")
        join_waitlist_service(p_far["patient_id"], department, None, travel_time_minutes=50, priority=10, opted_in=True)
        join_waitlist_service(p_near["patient_id"], department, None, travel_time_minutes=20, priority=8, opted_in=True)
        with connect() as con:
            waiters = [
                dict(r)
                for r in con.execute(
                    """SELECT w.*, p.name AS patient_name
                       FROM waitlist w
                       JOIN patients p ON p.id=w.patient_id
                       WHERE w.department=? AND w.status='WAITING' AND w.opted_in=1
                       ORDER BY w.priority DESC, w.created_at ASC""",
                    (department,),
                )
            ]

    if not target_apt:
        raise DomainError(404, f"No active BOOKED appointment in {department} to release.")

    target = dict(target_apt)
    # Filter candidates: travel_time_minutes + 15 min check-in buffer must fit notice_window_minutes
    skipped_reasons: list[str] = []
    winner = None
    for w in waiters:
        if w["patient_id"] == target["patient_id"]:
            skipped_reasons.append(f"{w['patient_name']} skipped (same patient)")
            continue
        if w["doctor"] and w["doctor"] != target["doctor"]:
            skipped_reasons.append(f"{w['patient_name']} skipped (requested {w['doctor']})")
            continue
        required_mins = int(w["travel_time_minutes"]) + 15
        if required_mins > notice_window_minutes:
            skipped_reasons.append(
                f"{w['patient_name']} (priority {w['priority']}) skipped: {w['travel_time_minutes']}m travel + 15m buffer > {notice_window_minutes}m window"
            )
            continue
        winner = w
        break

    ts = now()
    if not winner:
        with connect() as con:
            con.execute(
                "UPDATE appointments SET status='CANCELLED', updated_at=? WHERE id=?",
                (ts, target["id"]),
            )
            audit(
                con,
                "DISRUPTION_ENGINE",
                "WAITLIST_NO_MATCH",
                target["id"],
                f"Cancelled {target['id']} ({target['doctor']} @ {target['slot']}); no waitlisted patient fit {notice_window_minutes}m window. "
                + "; ".join(skipped_reasons),
            )
        return {
            "cancelled_appointment_id": target["id"],
            "assigned_appointment_id": None,
            "skipped": skipped_reasons,
            "reason": "Cancelled slot released; no opted-in waitlisted patient fit the travel-time window.",
        }

    new_id = "APT-" + uuid.uuid4().hex[:8].upper()
    travel_range = "15-30 mins" if winner["travel_time_minutes"] <= 30 else "30-45 mins"
    leave_check = compute_leave_home_check(target["slot"], travel_range, False, False)
    reason_text = (
        f"Waitlist Sniper: assigned cancelled slot ({target['doctor']} @ {target['slot']}) "
        f"to {winner['patient_name']} (priority {winner['priority']}, travel {winner['travel_time_minutes']}m fits {notice_window_minutes}m window)"
    )

    with connect() as con:
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "UPDATE appointments SET status='CANCELLED', updated_at=? WHERE id=?",
                (ts, target["id"]),
            )
            con.execute(
                """INSERT INTO appointments
                   (id, patient_id, department, doctor, slot, status, created_at,
                    travel_time_range, fasting_required, wheelchair_needed, arrival_window,
                    rerouted_from, reroute_reason, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, 0, 0, ?, ?, ?, ?)""",
                (
                    new_id,
                    winner["patient_id"],
                    target["department"],
                    target["doctor"],
                    target["slot"],
                    ts,
                    travel_range,
                    leave_check["arrival_window"],
                    target["id"],
                    reason_text,
                    ts,
                ),
            )
            con.execute(
                "UPDATE waitlist SET status='ASSIGNED', assigned_appointment_id=? WHERE id=?",
                (new_id, winner["id"]),
            )
            audit(
                con,
                "DISRUPTION_ENGINE",
                "WAITLIST_SNIPER_ASSIGNED",
                new_id,
                reason_text + (f" | Skipped: {'; '.join(skipped_reasons)}" if skipped_reasons else ""),
            )
            create_notification(
                con,
                winner["patient_id"],
                "LEAVE_NOW",
                f"Waitlist slot confirmed: {target['doctor']}",
                f"mock SMS: Opened slot {target['slot']} assigned to you. {leave_check['arrival_window']}.",
                appointment_id=new_id,
            )
        except sqlite3.IntegrityError as exc:
            raise DomainError(409, "Slot contention while assigning waitlist candidate; rolled back.") from exc

    return {
        "cancelled_appointment_id": target["id"],
        "assigned_appointment_id": new_id,
        "assigned_patient": winner["patient_name"],
        "doctor": target["doctor"],
        "slot": target["slot"],
        "skipped": skipped_reasons,
        "reason": reason_text,
    }


def simulate_lab_boomerang_service(
    test_name: str = "Cardiac Troponin & Lipid Panel",
    delay_hours: int = 2,
    auto_seed: bool = False,
) -> dict:
    """Flag a delayed lab report threatening a follow-up review and reschedule or escalate safely."""
    with connect() as con:
        apt_row = con.execute(
            """SELECT a.* FROM appointments a
               LEFT JOIN doctor_status ds ON ds.doctor = a.doctor
               WHERE a.status='BOOKED' AND COALESCE(ds.status, 'AVAILABLE') = 'AVAILABLE'
               ORDER BY a.slot ASC LIMIT 1"""
        ).fetchone()

    if not apt_row and auto_seed:
        _ensure_synthetic_booking("Dr. Kavya Menon", "General Medicine", "Lakshmi Nair (Lab Review)", "9855500888")
        with connect() as con:
            apt_row = con.execute(
                """SELECT a.* FROM appointments a
                   LEFT JOIN doctor_status ds ON ds.doctor = a.doctor
                   WHERE a.status='BOOKED' AND COALESCE(ds.status, 'AVAILABLE') = 'AVAILABLE'
                   ORDER BY a.slot ASC LIMIT 1"""
            ).fetchone()

    if not apt_row:
        raise DomainError(404, "No active BOOKED appointment available to evaluate lab delay.")

    apt = dict(apt_row)
    slot_dt = datetime.fromisoformat(apt["slot"])
    expected_ready_dt = slot_dt + timedelta(hours=delay_hours)
    expected_ready_iso = expected_ready_dt.isoformat(timespec="minutes")
    ts = now()
    report_id = "LAB-" + uuid.uuid4().hex[:8].upper()

    candidates = generate_candidate_slots()
    with connect() as con:
        booked = {
            r["slot"]
            for r in con.execute(
                "SELECT slot FROM appointments WHERE doctor=? AND status='BOOKED'",
                (apt["doctor"],),
            )
        }
        next_valid_slot = next(
            (s for s in candidates if s not in booked and datetime.fromisoformat(s) >= expected_ready_dt),
            None,
        )

        if next_valid_slot:
            new_id = "APT-" + uuid.uuid4().hex[:8].upper()
            leave_check = compute_leave_home_check(
                slot=next_valid_slot,
                travel_time_range=apt["travel_time_range"] or "15-30 mins",
                fasting_required=bool(apt["fasting_required"]),
                wheelchair_needed=bool(apt["wheelchair_needed"]),
            )
            reason = (
                f"Lab Boomerang: {test_name} delayed until {expected_ready_iso}; "
                f"review moved from {apt['slot']} to {next_valid_slot}"
            )
            try:
                con.execute("BEGIN IMMEDIATE")
                con.execute(
                    "UPDATE appointments SET status='RESCHEDULED', updated_at=? WHERE id=?",
                    (ts, apt["id"]),
                )
                con.execute(
                    """INSERT INTO appointments
                       (id, patient_id, department, doctor, slot, status, created_at,
                        travel_time_range, fasting_required, wheelchair_needed, arrival_window,
                        rerouted_from, reroute_reason, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'BOOKED', ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_id,
                        apt["patient_id"],
                        apt["department"],
                        apt["doctor"],
                        next_valid_slot,
                        ts,
                        apt["travel_time_range"],
                        apt["fasting_required"],
                        apt["wheelchair_needed"],
                        leave_check["arrival_window"],
                        apt["id"],
                        reason,
                        ts,
                    ),
                )
                con.execute(
                    """INSERT INTO lab_reports
                       (id, patient_id, appointment_id, test_name, status, expected_ready_at, delay_reason, updated_at)
                       VALUES (?, ?, ?, ?, 'DELAYED', ?, ?, ?)""",
                    (report_id, apt["patient_id"], new_id, test_name, expected_ready_iso, reason, ts),
                )
                audit(con, "DISRUPTION_ENGINE", "LAB_BOOMERANG_RESCHEDULED", new_id, reason)
                create_notification(
                    con,
                    apt["patient_id"],
                    "REPORT_READY",
                    f"Lab ETA updated: {test_name}",
                    f"mock SMS: {test_name} report expected {expected_ready_iso}. Follow-up moved to {next_valid_slot}.",
                    appointment_id=new_id,
                )
                create_notification(
                    con,
                    apt["patient_id"],
                    "FOLLOW_UP",
                    f"Follow-up rescheduled: {apt['doctor']}",
                    f"mock SMS: Please attend follow-up with {apt['doctor']} at {next_valid_slot} once report is ready.",
                    appointment_id=new_id,
                )
                return {
                    "report_id": report_id,
                    "outcome": "RESCHEDULED",
                    "old_appointment_id": apt["id"],
                    "new_appointment_id": new_id,
                    "new_slot": next_valid_slot,
                    "expected_ready_at": expected_ready_iso,
                    "reason": reason,
                }
            except sqlite3.IntegrityError:
                # Falls through to exception task below; original preserved via rollback
                pass

        # Fallback: preserve original booking and create an owned staff exception task
        con.execute(
            """INSERT INTO lab_reports
               (id, patient_id, appointment_id, test_name, status, expected_ready_at, delay_reason, updated_at)
               VALUES (?, ?, ?, ?, 'DELAYED', ?, ?, ?)""",
            (report_id, apt["patient_id"], apt["id"], test_name, expected_ready_iso, "Report delayed past follow-up review", ts),
        )

    task = create_task_service(
        kind="LAB_EXCEPTION",
        description=(
            f"Lab Boomerang: {test_name} delayed until {expected_ready_iso}, threatening {apt['id']} "
            f"({apt['doctor']} @ {apt['slot']}). Original booking preserved for coordinator follow-up."
        ),
        patient_id=apt["patient_id"],
        actor="DISRUPTION_ENGINE",
        assigned_role="Staff",
        owner="Lab Coordinator",
    )
    with connect() as con:
        audit(
            con,
            "DISRUPTION_ENGINE",
            "LAB_BOOMERANG_EXCEPTION",
            task["task_id"],
            f"Preserved {apt['id']} and created owned Lab Coordinator task {task['task_id']}",
        )
    return {
        "report_id": report_id,
        "outcome": "STAFF_EXCEPTION_CREATED",
        "preserved_appointment_id": apt["id"],
        "task_id": task["task_id"],
        "expected_ready_at": expected_ready_iso,
    }


def reset_disruptions_service() -> dict:
    """Clear active doctor delay overrides and refresh simulated hardware heartbeats cleanly."""
    ts = now()
    with connect() as con:
        con.execute("DELETE FROM doctor_status")
        con.execute(
            """UPDATE hardware_nodes
               SET gateway_status='ONLINE', heartbeat_status='ONLINE',
                   transport_mode='SIMULATED', serial_port=NULL, ack_latency_ms=NULL,
                   last_heartbeat_at=?, updated_at=?""",
            (ts, ts),
        )
        con.execute(
            "UPDATE gateway_state SET mode='SIMULATED', port=NULL, last_heartbeat_ms=NULL, last_heartbeat_at=NULL WHERE id=1"
        )
        audit(con, "STAFF", "DISRUPTIONS_RESET", "ALL_DOCTORS", "Cleared doctor delay/unavailable flags")
    return {"reset": True}


def seed_clean_demo_service() -> dict:
    """Reset transactional state and restore a clean deterministic baseline demo seed."""
    ts = now()
    set_ai_enabled(True)
    reset_circuit_breaker()
    with connect() as con:
        for tbl in (
            "turns",
            "sessions",
            "notifications",
            "lab_reports",
            "waitlist",
            "appointments",
            "tasks",
            "device_events",
            "doctor_status",
        ):
            con.execute(f"DELETE FROM {tbl}")
        con.execute("DELETE FROM patients")
        con.execute(
            "UPDATE gateway_state SET mode='SIMULATED', port=NULL, last_heartbeat_ms=NULL, last_heartbeat_at=NULL WHERE id=1"
        )
        con.execute("DELETE FROM hardware_nodes")
        for idx, bed_id in enumerate(("BED-01", "BED-02", "BED-03", "BED-04"), start=1):
            con.execute(
                """INSERT INTO hardware_nodes
                   (device_id, node_type, bed_label, gateway_status, heartbeat_status,
                    transport_mode, serial_port, ack_latency_ms, fasting_restricted,
                    last_request_id, pending_queue_json, last_heartbeat_at, updated_at)
                   VALUES (?, 'Adaptive Patient Controller + Local Ward Gateway', ?, 'ONLINE', 'ONLINE',
                           'SIMULATED', NULL, NULL, ?, NULL, '[]', ?, ?)""",
                (bed_id, f"Ward A · Bed 0{idx}", 1 if bed_id == "BED-04" else 0, ts, ts),
            )

    p1 = register_patient_service("Ananya Sharma", "9800102088", "1993-04-12", "English")
    p2 = register_patient_service("Ramesh Kumar", "9800102041", "1978-09-21", "Hindi")
    slots_meera = generate_candidate_slots()
    b1 = book_appointment_service(
        p1["patient_id"], "Cardiology", "Dr. Meera Rao", slots_meera[0], "15-30 mins", True, False
    )
    b2 = book_appointment_service(
        p2["patient_id"], "General Medicine", "Dr. Kavya Menon", slots_meera[1], "30-45 mins", False, True
    )
    with connect() as con:
        create_notification(
            con,
            p1["patient_id"],
            "FOLLOW_UP",
            "Follow-up prep reminder",
            "mock SMS: Fasting check flagged for Cardiology follow-up. Confirm exact fasting instructions with staff.",
            appointment_id=b1["appointment_id"],
        )
        audit(
            con,
            "DEMO",
            "DEMO_CLEAN_SEED_RESET",
            "SEED",
            f"Reset to clean deterministic seed: {p1['patient_id']}, {p2['patient_id']}, {b1['appointment_id']}, {b2['appointment_id']}",
        )
    return {
        "seeded": True,
        "patients": [p1["patient_id"], p2["patient_id"]],
        "appointments": [b1["appointment_id"], b2["appointment_id"]],
    }
