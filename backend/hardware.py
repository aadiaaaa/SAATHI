"""Hardware & Local Ward Gateway monitor and deterministic simulator services."""

import json
import uuid

from db import audit, connect, now
from domain import DomainError, record_device_event_service


def list_hardware_nodes_service() -> list[dict]:
    """Return live status for BED-01..BED-04 nodes."""
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM hardware_nodes ORDER BY device_id ASC"
        ).fetchall()
    nodes = []
    for r in rows:
        item = dict(r)
        item["fasting_restricted"] = bool(item.get("fasting_restricted"))
        try:
            item["pending_queue"] = json.loads(item.pop("pending_queue_json", "[]") or "[]")
        except json.JSONDecodeError:
            item["pending_queue"] = []
        nodes.append(item)
    return nodes


def simulate_nurse_call_service(device_id: str = "BED-04") -> dict:
    """Simulate a bedside Adaptive Patient Controller nurse call."""
    event_id = "REQ-" + uuid.uuid4().hex[:6].upper()
    return record_device_event_service(
        event_id=event_id,
        device_id=device_id,
        request_type="NURSE_CALL",
        payload={"bed_id": device_id, "source": "Adaptive Patient Controller"},
        ack_latency_ms=19,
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
        ack_latency_ms=23,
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
                   ack_latency_ms=0, last_request_id=?, pending_queue_json=?, updated_at=?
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
            ack_latency_ms=28,
        )
        retry = record_device_event_service(
            event_id=item["event_id"],
            device_id=item["device_id"],
            request_type=item["request_type"],
            payload=item.get("payload") or {},
            ack_latency_ms=26,
        )
        if retry["duplicate"]:
            deduplicated_retries += 1
        synced_events.append(first)

    ts = now()
    with connect() as con:
        con.execute(
            """UPDATE hardware_nodes
               SET gateway_status='ONLINE', heartbeat_status='ONLINE',
                   ack_latency_ms=26, pending_queue_json='[]', updated_at=?
               WHERE device_id=?""",
            (ts, device_id),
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
