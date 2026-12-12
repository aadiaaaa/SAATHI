"""FastAPI application entrypoint preserving core endpoints and exposing SAATHI USPs."""

from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from agent import (
    evaluate_turn_hold_service,
    get_capabilities_service,
    handle_agent_turn,
    list_sessions_service,
    set_ai_enabled_service,
)
from db import get_ai_enabled, init_db
from disruptions import (
    join_waitlist_service,
    reset_disruptions_service,
    seed_clean_demo_service,
    simulate_doctor_delay_service,
    simulate_lab_boomerang_service,
    simulate_waitlist_sniper_service,
)
from eval_suite import get_eval_report, run_eval_suite
from domain import (
    DEPARTMENTS,
    DomainError,
    book_appointment_service,
    compute_leave_home_check,
    create_notification_service,
    create_task_service,
    get_dashboard_service,
    get_gateway_status_service,
    get_knowledge_service,
    list_notifications_service,
    list_slots_service,
    patient_appointments_service,
    record_device_event_service,
    register_patient_service,
    reschedule_appointment_service,
    route_or_escalate_task_service,
    update_appointment_journey_service,
    update_task_service,
    verify_patient_service,
)
from hardware import (
    list_hardware_nodes_service,
    rebind_device_bed_service,
    record_gateway_heartbeat_service,
    set_device_fasting_service,
    simulate_fasting_water_service,
    simulate_gateway_offline_service,
    simulate_gateway_reconnect_sync_service,
    simulate_nurse_call_service,
)
from tts import (
    STTUnavailableError,
    TTSUnavailableError,
    synthesize_speech,
    transcribe_speech,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="SAATHI Prototype API", version="0.3.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class PatientIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=6, max_length=20)
    dob: str | None = Field(default=None, max_length=20)
    language: str = "English"


class VerifyIn(BaseModel):
    phone: str = Field(min_length=6, max_length=20)
    dob: str = Field(min_length=4, max_length=20)


class LeaveHomeCheckIn(BaseModel):
    slot: str
    travel_time_range: str = "15-30 mins"
    fasting_required: bool = False
    wheelchair_needed: bool = False


class BookingIn(BaseModel):
    patient_id: str
    department: str
    doctor: str
    slot: str
    travel_time_range: str | None = None
    fasting_required: bool = False
    wheelchair_needed: bool = False


class RescheduleIn(BaseModel):
    new_slot: str


class TaskIn(BaseModel):
    patient_id: str | None = None
    kind: str = "URGENT_CONCERN"
    description: str = Field(min_length=3, max_length=500)


class TaskUpdate(BaseModel):
    status: str
    owner: str | None = None
    resolution: str | None = None


class DeviceEventIn(BaseModel):
    event_id: str
    device_id: str
    request_type: str
    payload: dict = {}


class AgentTurnIn(BaseModel):
    session_id: str | None = None
    text: str = Field(min_length=1, max_length=1000)
    language: str = "English"
    travel_time_range: str | None = None
    fasting_required: bool = False
    wheelchair_needed: bool = False


class TTSIn(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language: str = "English"
    calm_pace: bool = False


class STTIn(BaseModel):
    audio_base64: str = Field(min_length=1)
    language: str = "English"
    mime_type: str = "audio/webm"


class JourneyIn(BaseModel):
    action: str
    traffic_level: str | None = None


class TaskEscalateIn(BaseModel):
    mode: str = "BACKUP"


class RebindBedIn(BaseModel):
    device_id: str
    bed_label: str = Field(min_length=2, max_length=80)


class DeviceFastingIn(BaseModel):
    fasting_restricted: bool


class NotificationIn(BaseModel):
    patient_id: str | None = None
    kind: str = "LEAVE_NOW"
    title: str = Field(min_length=2, max_length=120)
    message: str = Field(min_length=2, max_length=500)
    appointment_id: str | None = None


class HardwareSimIn(BaseModel):
    device_id: str = "BED-04"


class WaitlistIn(BaseModel):
    patient_id: str
    department: str
    doctor: str | None = None
    travel_time_minutes: int = Field(default=25, ge=1, le=180)
    priority: int = Field(default=5, ge=1, le=10)
    opted_in: bool = True


class DoctorDelayIn(BaseModel):
    doctor: str = "Dr. Meera Rao"
    reason: str = "Emergency cath-lab procedure (+90 mins delay)"
    auto_seed: bool = False


class WaitlistSniperIn(BaseModel):
    department: str = "Cardiology"
    notice_window_minutes: int = Field(default=45, ge=15, le=240)
    auto_seed: bool = False


class LabBoomerangIn(BaseModel):
    test_name: str = "Cardiac Troponin & Lipid Panel"
    delay_hours: int = Field(default=2, ge=1, le=12)
    auto_seed: bool = False


class AIAdminIn(BaseModel):
    enabled: bool


class GatewayHeartbeatIn(BaseModel):
    device_id: str = "BED-01"
    port: str | None = None
    latency_ms: int | None = None
    mode: str = "SERIAL"


class TurnHoldIn(BaseModel):
    session_id: str | None = None
    silent_seconds: float = Field(ge=0, le=600)
    language: str = "English"


def _run_domain(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except DomainError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


@app.get("/health")
def health():
    return {"status": "ok", "service": "SAATHI API"}


@app.get("/departments")
def departments():
    return DEPARTMENTS


@app.get("/slots")
def slots(doctor: str, department: str | None = None):
    return _run_domain(list_slots_service, doctor=doctor, department=department)


@app.post("/patients")
def create_patient(data: PatientIn):
    return _run_domain(
        register_patient_service,
        name=data.name,
        phone=data.phone,
        dob=data.dob,
        language=data.language,
    )


@app.post("/patients/verify")
def verify_patient(
    phone: str | None = Query(default=None),
    dob: str | None = Query(default=None),
    body: VerifyIn | None = Body(default=None),
):
    resolved_phone = body.phone if body else (phone or "")
    resolved_dob = body.dob if body else (dob or "")
    return _run_domain(verify_patient_service, phone=resolved_phone, dob=resolved_dob)


@app.post("/appointments/leave-home-check")
def leave_home_check(data: LeaveHomeCheckIn):
    return _run_domain(
        compute_leave_home_check,
        slot=data.slot,
        travel_time_range=data.travel_time_range,
        fasting_required=data.fasting_required,
        wheelchair_needed=data.wheelchair_needed,
    )


@app.post("/appointments")
def book(data: BookingIn):
    return _run_domain(
        book_appointment_service,
        patient_id=data.patient_id,
        department=data.department,
        doctor=data.doctor,
        slot=data.slot,
        travel_time_range=data.travel_time_range,
        fasting_required=data.fasting_required,
        wheelchair_needed=data.wheelchair_needed,
    )


@app.get("/patients/{patient_id}/appointments")
def patient_appointments(patient_id: str):
    return _run_domain(patient_appointments_service, patient_id=patient_id)


@app.patch("/appointments/{appointment_id}/reschedule")
def reschedule(appointment_id: str, data: RescheduleIn):
    return _run_domain(
        reschedule_appointment_service,
        appointment_id=appointment_id,
        new_slot=data.new_slot,
    )


@app.patch("/appointments/{appointment_id}/journey")
def update_journey(appointment_id: str, data: JourneyIn):
    return _run_domain(
        update_appointment_journey_service,
        appointment_id=appointment_id,
        action=data.action,
        traffic_level=data.traffic_level,
    )


@app.get("/notifications")
def list_notifications(patient_id: str | None = None):
    return _run_domain(list_notifications_service, patient_id=patient_id)


@app.post("/notifications")
def create_notification_route(data: NotificationIn):
    return _run_domain(
        create_notification_service,
        patient_id=data.patient_id,
        kind=data.kind,
        title=data.title,
        message=data.message,
        appointment_id=data.appointment_id,
    )


@app.post("/tasks")
def create_task(data: TaskIn):
    return _run_domain(
        create_task_service,
        kind=data.kind,
        description=data.description,
        patient_id=data.patient_id,
        actor="SYSTEM",
    )


@app.get("/dashboard")
def dashboard():
    data = _run_domain(get_dashboard_service)
    data["capabilities"] = get_capabilities_service()
    return data


@app.get("/capabilities")
@app.get("/api/capabilities")
def capabilities():
    return get_capabilities_service()


@app.patch("/tasks/{task_id}")
def update_task(task_id: str, data: TaskUpdate):
    return _run_domain(
        update_task_service,
        task_id=task_id,
        status=data.status,
        owner=data.owner,
        resolution=data.resolution,
    )


@app.post("/tasks/{task_id}/escalate")
def escalate_or_backup_task(task_id: str, data: TaskEscalateIn = Body(default=TaskEscalateIn())):
    return _run_domain(route_or_escalate_task_service, task_id=task_id, mode=data.mode)


@app.post("/device-events")
def device_event(data: DeviceEventIn):
    return _run_domain(
        record_device_event_service,
        event_id=data.event_id,
        device_id=data.device_id,
        request_type=data.request_type,
        payload=data.payload,
    )


@app.get("/hardware/nodes")
def hardware_nodes():
    return _run_domain(list_hardware_nodes_service)


@app.get("/gateway/status")
def gateway_status():
    return _run_domain(get_gateway_status_service)


@app.post("/gateway/heartbeat")
def gateway_heartbeat(data: GatewayHeartbeatIn):
    return _run_domain(
        record_gateway_heartbeat_service,
        device_id=data.device_id,
        port=data.port,
        latency_ms=data.latency_ms,
        mode=data.mode,
    )


@app.get("/admin/ai")
def admin_ai_status():
    return {"ai_enabled": get_ai_enabled()}


@app.post("/admin/ai")
def admin_ai_toggle(data: AIAdminIn):
    return _run_domain(set_ai_enabled_service, enabled=data.enabled)


@app.post("/hardware/simulate/nurse-call")
def sim_nurse_call(data: HardwareSimIn = Body(default=HardwareSimIn())):
    return _run_domain(simulate_nurse_call_service, device_id=data.device_id)


@app.post("/hardware/simulate/fasting-water")
def sim_fasting_water(data: HardwareSimIn = Body(default=HardwareSimIn())):
    return _run_domain(simulate_fasting_water_service, device_id=data.device_id)


@app.post("/hardware/simulate/offline")
def sim_gateway_offline(data: HardwareSimIn = Body(default=HardwareSimIn())):
    return _run_domain(simulate_gateway_offline_service, device_id=data.device_id)


@app.post("/hardware/simulate/reconnect")
def sim_gateway_reconnect(data: HardwareSimIn = Body(default=HardwareSimIn())):
    return _run_domain(simulate_gateway_reconnect_sync_service, device_id=data.device_id)


@app.post("/waitlist")
def join_waitlist(data: WaitlistIn):
    return _run_domain(
        join_waitlist_service,
        patient_id=data.patient_id,
        department=data.department,
        doctor=data.doctor,
        travel_time_minutes=data.travel_time_minutes,
        priority=data.priority,
        opted_in=data.opted_in,
    )


@app.post("/disruptions/doctor-delay")
def disrupt_doctor_delay(data: DoctorDelayIn = Body(default=DoctorDelayIn())):
    return _run_domain(
        simulate_doctor_delay_service,
        doctor=data.doctor,
        reason=data.reason,
        auto_seed=data.auto_seed,
    )


@app.post("/disruptions/waitlist-sniper")
def disrupt_waitlist_sniper(data: WaitlistSniperIn = Body(default=WaitlistSniperIn())):
    return _run_domain(
        simulate_waitlist_sniper_service,
        department=data.department,
        notice_window_minutes=data.notice_window_minutes,
        auto_seed=data.auto_seed,
    )


@app.post("/disruptions/lab-boomerang")
def disrupt_lab_boomerang(data: LabBoomerangIn = Body(default=LabBoomerangIn())):
    return _run_domain(
        simulate_lab_boomerang_service,
        test_name=data.test_name,
        delay_hours=data.delay_hours,
        auto_seed=data.auto_seed,
    )


@app.post("/api/devices/rebind-bed")
def rebind_device_bed(data: RebindBedIn):
    return _run_domain(rebind_device_bed_service, device_id=data.device_id, bed_label=data.bed_label)


@app.post("/hardware/nodes/{device_id}/fasting")
def set_device_fasting(device_id: str, data: DeviceFastingIn):
    return _run_domain(
        set_device_fasting_service,
        device_id=device_id,
        fasting_restricted=data.fasting_restricted,
    )


@app.post("/demo/seed")
def demo_seed():
    return _run_domain(seed_clean_demo_service)


@app.post("/disruptions/reset")
def disrupt_reset():
    return _run_domain(reset_disruptions_service)


@app.get("/knowledge")
def knowledge(topic: str = "general"):
    return _run_domain(get_knowledge_service, topic=topic)


@app.post("/agent/turn")
def agent_turn(data: AgentTurnIn):
    return _run_domain(
        handle_agent_turn,
        session_id=data.session_id,
        text=data.text,
        language=data.language,
        travel_time_range=data.travel_time_range,
        fasting_required=data.fasting_required,
        wheelchair_needed=data.wheelchair_needed,
    )


@app.post("/agent/turn-hold")
def agent_turn_hold(data: TurnHoldIn):
    return _run_domain(
        evaluate_turn_hold_service,
        session_id=data.session_id,
        silent_seconds=data.silent_seconds,
        language=data.language,
    )


@app.get("/agent/sessions")
def agent_sessions():
    return _run_domain(list_sessions_service)


@app.get("/eval/report")
def eval_report():
    return get_eval_report()


@app.post("/eval/run")
def eval_run():
    return run_eval_suite()


@app.post("/tts")
@app.post("/api/voice/tts")
def text_to_speech(data: TTSIn):
    try:
        return synthesize_speech(
            text=data.text,
            language=data.language,
            calm_pace=data.calm_pace,
        )
    except TTSUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post("/voice/stt")
@app.post("/api/voice/stt")
def speech_to_text(data: STTIn):
    try:
        return transcribe_speech(
            audio_base64=data.audio_base64,
            language=data.language,
            mime_type=data.mime_type,
        )
    except STTUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc
