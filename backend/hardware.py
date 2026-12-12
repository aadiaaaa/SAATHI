"""Hardware & Local Ward Gateway monitor and deterministic simulator services."""

from datetime import datetime, timezone
import json
import uuid

from db import audit, connect, now
from domain import (
    DomainError,
    apply_node_heartbeat_staleness,
    get_gateway_status_service,
    record_device_event_service,
)


def list_hardware_nodes_service() -> list[dict]:
    """Return live status for BED-01..BED-04 nodes, flagging MISSING after 10s without heartbeat."""
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM hardware_nodes ORDER BY device_id ASC"
        ).fetchall()
    now_dt = datetime.now(timezone.utc)
    return [apply_node_heartbeat_staleness(dict(r), now_dt=now_dt) for r in rows]


def record_gateway_heartbeat_service(
    device_id: str = "BED-01",
    port: str | None = None,
    latency_ms: int | None = None,
    mode: str = "SERIAL",
) -> dict:
    """Record a real serial bridge heartbeat (or reset to SIMULATED) and update node last_seen."""
    ts = now()
    mode_upper = (mode or "SIMULATED").strip().upper()
    clean_port = (port or "").strip() or None
    is_real_serial = mode_upper == "SERIAL" and clean_port is not None and latency_ms is not None

    with connect() as con:
        node = con.execute("SELECT device_id FROM hardware_nodes WHERE device_id=?", (device_id,)).fetchone()
        if not node:
            raise DomainError(404, f"Hardware node not found: {device_id}")

        if is_real_serial:
            stored_latency = max(0, int(latency_ms))
            con.execute(
                """UPDATE gateway_state
                   SET mode='SERIAL', port=?, last_heartbeat_ms=?, last_heartbeat_at=?
                   WHERE id=1""",
                (clean_port, stored_latency, ts),
            )
            con.execute(
                """UPDATE hardware_nodes
                   SET heartbeat_status='ONLINE', gateway_status='ONLINE',
                       transport_mode='SERIAL', serial_port=?, ack_latency_ms=?,
                       last_heartbeat_at=?, updated_at=?
                   WHERE device_id=?""",
                (clean_port, stored_latency, ts, ts, device_id),
            )
            audit(
                con,
                "GATEWAY",
                "SERIAL_HEARTBEAT",
                device_id,
                f"GATEWAY {clean_port} heartbeat {stored_latency}ms",
            )
        else:
            con.execute(
                """UPDATE gateway_state
                   SET mode='SIMULATED', port=NULL, last_heartbeat_ms=NULL, last_heartbeat_at=?
                   WHERE id=1""",
                (ts,),
            )
            con.execute(
                """UPDATE hardware_nodes
                   SET heartbeat_status='ONLINE', gateway_status='ONLINE',
                       transport_mode='SIMULATED', serial_port=NULL, ack_latency_ms=NULL,
                       last_heartbeat_at=?, updated_at=?
                   WHERE device_id=?""",
                (ts, ts, device_id),
            )
    return get_gateway_status_service()


def simulate_nurse_call_service(device_id: str = "BED-04") -> dict:
    """Simulate a bedside Adaptive Patient Controller nurse call."""
    event_id = "REQ-" + uuid.uuid4().hex[:6].upper()
    return record_device_event_service(
        event_id=event_id,
        device_id=device_id,
        request_type="NURSE_CALL",
        payload={"bed_id": device_id, "source": "Adaptive Patient Controller"},
        ack_latency_ms=None,
    )


def simulate_fasting_water_service(device_id: str = "BED-04") -> dict:
    """Simulate a water request from a fasting-restricted bed, routing to Nurse instead of Attendant."""
    with connect() as con:
        node = con.execute("SELECT device_id FROM hardware_nodes WHERE device_id=?", (device_id,)).fetchone()
        if not node:
            raise DomainError(404, f"Hardware node not found: {device_id}")
        con.execute(
            "UPDATE hardware_nodes SET fasting_restricted=1, updated_at=? WHERE device_id=?",
            (now(), device_id),
        )
    event_id = "REQ-" + uuid.uuid4().hex[:6].upper()
    return record_device_event_service(
        event_id=event_id,
        device_id=device_id,
        request_type="WATER",
        payload={"bed_id": device_id, "fasting_restricted": True},
        ack_latency_ms=None,
    )


def simulate_gateway_offline_service(device_id: str = "BED-04") -> dict:
    """Take Local Ward Gateway offline and buffer a persistent controller event ID."""
    buffered_event_id = "REQ-" + uuid.uuid4().hex[:6].upper()
    ts = now()
    with connect() as con:
        row = con.execute(
            "SELECT pending_queue_json FROM hardware_nodes WHERE device_id=?", (device_id,)
        ).fetchone()
        if not row:
            raise DomainError(404, f"Hardware node not found: {device_id}")
        queue = json.loads(row["pending_queue_json"] or "[]")
        queue.append(
            {
                "event_id": buffered_event_id,
                "device_id": device_id,
                "request_type": "NURSE_CALL",
                "payload": {"bed_id": device_id, "buffered_while_offline": True},
                "queued_at": ts,
            }
        )
        con.execute(
            """UPDATE hardware_nodes
               SET gateway_status='OFFLINE', heartbeat_status='OFFLINE',
                   ack_latency_ms=NULL, last_request_id=?, pending_queue_json=?, updated_at=?
               WHERE device_id=?""",
            (buffered_event_id, json.dumps(queue), ts, device_id),
        )
        audit(
            con,
            "GATEWAY",
            "GATEWAY_OFFLINE_BUFFERED",
            device_id,
            f"Local Ward Gateway OFFLINE; buffered {buffered_event_id} without closing open tasks",
        )
    return {
        "device_id": device_id,
        "gateway_status": "OFFLINE",
        "buffered_event_id": buffered_event_id,
        "pending_count": len(queue),
    }


def simulate_gateway_reconnect_sync_service(device_id: str = "BED-04") -> dict:
    """Reconnect gateway, replay buffered events idempotently (with retry check), and clear queue."""
    with connect() as con:
        row = con.execute(
            "SELECT pending_queue_json FROM hardware_nodes WHERE device_id=?", (device_id,)
        ).fetchone()
        if not row:
            raise DomainError(404, f"Hardware node not found: {device_id}")
        queue = json.loads(row["pending_queue_json"] or "[]")

    synced_events = []
    deduplicated_retries = 0
    for item in queue:
        first = record_device_event_service(
            event_id=item["event_id"],
            device_id=item["device_id"],
            request_type=item["request_type"],
            payload=item.get("payload") or {},
            ack_latency_ms=None,
        )
        retry = record_device_event_service(
            event_id=item["event_id"],
            device_id=item["device_id"],
            request_type=item["request_type"],
            payload=item.get("payload") or {},
            ack_latency_ms=None,
        )
        if retry["duplicate"]:
            deduplicated_retries += 1
        synced_events.append(first)

    ts = now()
    with connect() as con:
        con.execute(
            """UPDATE hardware_nodes
               SET gateway_status='ONLINE', heartbeat_status='ONLINE',
                   ack_latency_ms=NULL, pending_queue_json='[]', last_heartbeat_at=?, updated_at=?
               WHERE device_id=?""",
            (ts, ts, device_id),
        )
        audit(
            con,
            "GATEWAY",
            "GATEWAY_RECONNECTED_SYNCED",
            device_id,
            f"Reconnected ONLINE; synced {len(synced_events)} buffered event(s), deduplicated {deduplicated_retries} retry",
        )

    return {
        "device_id": device_id,
        "gateway_status": "ONLINE",
        "synced_count": len(synced_events),
        "deduplicated_retries": deduplicated_retries,
        "synced_events": synced_events,
    }


def rebind_device_bed_service(device_id: str, bed_label: str) -> dict:
    """Rebind a bedside hardware node to a new ward bed label with an audit trail."""
    clean_dev = (device_id or "").strip().upper()
    clean_label = (bed_label or "").strip()
    if len(clean_label) < 2:
        raise DomainError(400, "Bed label must be at least 2 characters.")
    ts = now()
    with connect() as con:
        row = con.execute(
            "SELECT * FROM hardware_nodes WHERE device_id=?", (clean_dev,)
        ).fetchone()
        if not row:
            raise DomainError(404, f"Hardware node not found: {clean_dev}")
        old_label = row["bed_label"]
        con.execute(
            "UPDATE hardware_nodes SET bed_label=?, updated_at=? WHERE device_id=?",
            (clean_label, ts, clean_dev),
        )
        audit(
            con,
            "NURSE",
            "DEVICE_REBOUND_TO_BED",
            clean_dev,
            f"Rebound {clean_dev} bed label: {old_label} -> {clean_label}",
        )
        updated = dict(
            con.execute("SELECT * FROM hardware_nodes WHERE device_id=?", (clean_dev,)).fetchone()
        )
    return apply_node_heartbeat_staleness(updated)


def set_device_fasting_service(device_id: str, fasting_restricted: bool) -> dict:
    """Enable or clear fasting restriction on a ward bedside device node."""
    clean_dev = (device_id or "").strip().upper()
    ts = now()
    with connect() as con:
        row = con.execute(
            "SELECT device_id FROM hardware_nodes WHERE device_id=?", (clean_dev,)
        ).fetchone()
        if not row:
            raise DomainError(404, f"Hardware node not found: {clean_dev}")
        con.execute(
            "UPDATE hardware_nodes SET fasting_restricted=?, updated_at=? WHERE device_id=?",
            (1 if fasting_restricted else 0, ts, clean_dev),
        )
        audit(
            con,
            "NURSE",
            "DEVICE_FASTING_UPDATED",
            clean_dev,
            f"{clean_dev} fasting_restricted={bool(fasting_restricted)}",
        )
        updated = dict(
            con.execute("SELECT * FROM hardware_nodes WHERE device_id=?", (clean_dev,)).fetchone()
        )
    return apply_node_heartbeat_staleness(updated)
