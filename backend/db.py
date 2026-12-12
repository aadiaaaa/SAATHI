"""SQLite connection management, schema initialization, and audit logging."""

from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import threading
import uuid

from privacy import mask_phones_in_text

DEFAULT_DB_PATH = Path(__file__).with_name("saathi.db")
AI_ENABLED: bool = True
_THREAD_LOCAL = threading.local()


def get_ai_enabled() -> bool:
    """Return runtime AI_ENABLED toggle state (or thread-local eval override)."""
    override = getattr(_THREAD_LOCAL, "ai_enabled_override", None)
    if override is not None:
        return bool(override)
    return AI_ENABLED


def set_ai_enabled(enabled: bool) -> bool:
    """Set runtime AI_ENABLED toggle state (scoped to thread override if active)."""
    global AI_ENABLED
    if getattr(_THREAD_LOCAL, "eval_active", False):
        _THREAD_LOCAL.ai_enabled_override = bool(enabled)
        return bool(enabled)
    AI_ENABLED = bool(enabled)
    return AI_ENABLED


@contextmanager
def thread_eval_context(db_path: str | Path):
    """Isolate DB path and AI_ENABLED overrides to the current eval thread."""
    prev_db = getattr(_THREAD_LOCAL, "db_path_override", None)
    prev_ai = getattr(_THREAD_LOCAL, "ai_enabled_override", None)
    prev_active = getattr(_THREAD_LOCAL, "eval_active", False)
    _THREAD_LOCAL.db_path_override = Path(db_path)
    _THREAD_LOCAL.ai_enabled_override = True
    _THREAD_LOCAL.eval_active = True
    try:
        yield
    finally:
        _THREAD_LOCAL.db_path_override = prev_db
        _THREAD_LOCAL.ai_enabled_override = prev_ai
        _THREAD_LOCAL.eval_active = prev_active


def get_db_path() -> Path:
    """Return the active SQLite database path (thread override, then SAATHI_DB_PATH, then default)."""
    tl_override = getattr(_THREAD_LOCAL, "db_path_override", None)
    if tl_override is not None:
        return tl_override
    override = os.getenv("SAATHI_DB_PATH")
    return Path(override) if override else DEFAULT_DB_PATH


def now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _open_connection() -> sqlite3.Connection:
    con = sqlite3.connect(get_db_path(), timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


@contextmanager
def connect():
    """Transactional SQLite connection context manager that always closes the connection."""
    con = _open_connection()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _ensure_column(con: sqlite3.Connection, table: str, column: str, ddl_type: str) -> None:
    cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}")


def init_db() -> None:
    """Create all core, hardware, disruption, and voice-agent tables and apply migrations."""
    with connect() as con:
        con.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS patients (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                dob TEXT,
                language TEXT NOT NULL DEFAULT 'English',
                home_lat REAL,
                home_lng REAL,
                fallback_travel_mins INTEGER,
                fallback_distance_km REAL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS appointments (
                id TEXT PRIMARY KEY,
                patient_id TEXT NOT NULL REFERENCES patients(id),
                department TEXT NOT NULL,
                doctor TEXT NOT NULL,
                slot TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'BOOKED',
                journey_status TEXT NOT NULL DEFAULT 'AT_HOME',
                traffic_level TEXT NOT NULL DEFAULT 'moderate',
                created_at TEXT NOT NULL,
                travel_time_range TEXT,
                fasting_required INTEGER NOT NULL DEFAULT 0,
                wheelchair_needed INTEGER NOT NULL DEFAULT 0,
                arrival_window TEXT,
                rerouted_from TEXT,
                reroute_reason TEXT,
                updated_at TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS uq_active_doctor_slot
                ON appointments(doctor, slot) WHERE status='BOOKED';
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                patient_id TEXT REFERENCES patients(id),
                kind TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                owner TEXT,
                resolution TEXT,
                assigned_role TEXT,
                escalation_tier INTEGER NOT NULL DEFAULT 0,
                device_id TEXT,
                event_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                patient_id TEXT REFERENCES patients(id),
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'mock SMS',
                masked_phone TEXT,
                appointment_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                details TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS device_events (
                event_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                request_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PROCESSED',
                received_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                patient_id TEXT REFERENCES patients(id),
                language TEXT NOT NULL DEFAULT 'English',
                state TEXT NOT NULL DEFAULT 'ACTIVE',
                extracted_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS turns (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES sessions(id),
                role TEXT NOT NULL,
                text TEXT NOT NULL,
                tool_calls_json TEXT NOT NULL DEFAULT '[]',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                escalated INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_turns_session_created
                ON turns(session_id, created_at);
            CREATE TABLE IF NOT EXISTS hardware_nodes (
                device_id TEXT PRIMARY KEY,
                node_type TEXT NOT NULL,
                bed_label TEXT NOT NULL,
                gateway_status TEXT NOT NULL DEFAULT 'ONLINE',
                heartbeat_status TEXT NOT NULL DEFAULT 'ONLINE',
                transport_mode TEXT NOT NULL DEFAULT 'SIMULATED',
                serial_port TEXT,
                ack_latency_ms INTEGER,
                fasting_restricted INTEGER NOT NULL DEFAULT 0,
                last_request_id TEXT,
                pending_queue_json TEXT NOT NULL DEFAULT '[]',
                last_heartbeat_at TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gateway_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                mode TEXT NOT NULL DEFAULT 'SIMULATED',
                port TEXT,
                last_heartbeat_ms INTEGER,
                last_heartbeat_at TEXT
            );
            CREATE TABLE IF NOT EXISTS doctor_status (
                doctor TEXT PRIMARY KEY,
                department TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'AVAILABLE',
                delay_reason TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS waitlist (
                id TEXT PRIMARY KEY,
                patient_id TEXT NOT NULL REFERENCES patients(id),
                department TEXT NOT NULL,
                doctor TEXT,
                travel_time_minutes INTEGER NOT NULL DEFAULT 25,
                priority INTEGER NOT NULL DEFAULT 5,
                opted_in INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'WAITING',
                assigned_appointment_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lab_reports (
                id TEXT PRIMARY KEY,
                patient_id TEXT NOT NULL REFERENCES patients(id),
                appointment_id TEXT REFERENCES appointments(id),
                test_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'READY',
                expected_ready_at TEXT,
                delay_reason TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        # Safe additive migrations for existing saathi.db files
        _ensure_column(con, "patients", "dob", "TEXT")
        _ensure_column(con, "patients", "home_lat", "REAL")
        _ensure_column(con, "patients", "home_lng", "REAL")
        _ensure_column(con, "patients", "fallback_travel_mins", "INTEGER")
        _ensure_column(con, "patients", "fallback_distance_km", "REAL")
        _ensure_column(con, "tasks", "resolution", "TEXT")
        _ensure_column(con, "tasks", "assigned_role", "TEXT")
        _ensure_column(con, "tasks", "escalation_tier", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(con, "tasks", "device_id", "TEXT")
        _ensure_column(con, "tasks", "event_id", "TEXT")
        _ensure_column(con, "hardware_nodes", "transport_mode", "TEXT NOT NULL DEFAULT 'SIMULATED'")
        _ensure_column(con, "hardware_nodes", "serial_port", "TEXT")
        _ensure_column(con, "hardware_nodes", "last_heartbeat_at", "TEXT")

        # Migrate legacy hardware_nodes where ack_latency_ms had NOT NULL constraint
        hw_cols = con.execute("PRAGMA table_info(hardware_nodes)").fetchall()
        ack_col = next((c for c in hw_cols if c["name"] == "ack_latency_ms"), None)
        if ack_col and ack_col["notnull"]:
            con.executescript(
                """
                CREATE TABLE hardware_nodes_new (
                    device_id TEXT PRIMARY KEY,
                    node_type TEXT NOT NULL,
                    bed_label TEXT NOT NULL,
                    gateway_status TEXT NOT NULL DEFAULT 'ONLINE',
                    heartbeat_status TEXT NOT NULL DEFAULT 'ONLINE',
                    transport_mode TEXT NOT NULL DEFAULT 'SIMULATED',
                    serial_port TEXT,
                    ack_latency_ms INTEGER,
                    fasting_restricted INTEGER NOT NULL DEFAULT 0,
                    last_request_id TEXT,
                    pending_queue_json TEXT NOT NULL DEFAULT '[]',
                    last_heartbeat_at TEXT,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO hardware_nodes_new
                    (device_id, node_type, bed_label, gateway_status, heartbeat_status,
                     transport_mode, serial_port, ack_latency_ms, fasting_restricted,
                     last_request_id, pending_queue_json, last_heartbeat_at, updated_at)
                SELECT device_id, node_type, bed_label, gateway_status, heartbeat_status,
                       COALESCE(transport_mode, 'SIMULATED'), serial_port,
                       CASE WHEN COALESCE(transport_mode, 'SIMULATED') = 'SERIAL' THEN ack_latency_ms ELSE NULL END,
                       fasting_restricted, last_request_id, pending_queue_json, last_heartbeat_at, updated_at
                FROM hardware_nodes;
                DROP TABLE hardware_nodes;
                ALTER TABLE hardware_nodes_new RENAME TO hardware_nodes;
                """
            )
        _ensure_column(con, "sessions", "extracted_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(con, "device_events", "status", "TEXT NOT NULL DEFAULT 'PROCESSED'")
        _ensure_column(con, "appointments", "journey_status", "TEXT NOT NULL DEFAULT 'AT_HOME'")
        _ensure_column(con, "appointments", "traffic_level", "TEXT NOT NULL DEFAULT 'moderate'")
        _ensure_column(con, "appointments", "travel_time_range", "TEXT")
        _ensure_column(con, "appointments", "fasting_required", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(con, "appointments", "wheelchair_needed", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(con, "appointments", "arrival_window", "TEXT")
        _ensure_column(con, "appointments", "rerouted_from", "TEXT")
        _ensure_column(con, "appointments", "reroute_reason", "TEXT")
        _ensure_column(con, "appointments", "updated_at", "TEXT")

        # Seed gateway_state and deterministic BED-01..BED-04 hardware nodes once
        con.execute(
            """INSERT OR IGNORE INTO gateway_state (id, mode, port, last_heartbeat_ms, last_heartbeat_at)
               VALUES (1, 'SIMULATED', NULL, NULL, NULL)"""
        )
        ts = now()
        for idx, bed_id in enumerate(("BED-01", "BED-02", "BED-03", "BED-04"), start=1):
            con.execute(
                """INSERT OR IGNORE INTO hardware_nodes
                   (device_id, node_type, bed_label, gateway_status, heartbeat_status,
                    transport_mode, serial_port, ack_latency_ms, fasting_restricted,
                    last_request_id, pending_queue_json, last_heartbeat_at, updated_at)
                   VALUES (?, 'Adaptive Patient Controller + Local Ward Gateway', ?, 'ONLINE', 'ONLINE',
                           'SIMULATED', NULL, NULL, ?, NULL, '[]', ?, ?)""",
                (bed_id, f"Ward A · Bed 0{idx}", 1 if bed_id == "BED-04" else 0, ts, ts),
            )


def audit(con: sqlite3.Connection, actor: str, action: str, entity_id: str, details: str) -> None:
    """Persist a phone-masked operational audit event."""
    con.execute(
        "INSERT INTO audit_events VALUES (?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), actor, action, entity_id, mask_phones_in_text(details), now()),
    )
