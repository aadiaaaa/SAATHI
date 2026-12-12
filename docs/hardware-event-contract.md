# SAATHI hardware event contract

Agree to this contract before either ESP32 is integrated.

## Controller → Gateway → Backend
```json
{
  "event_id": "REQ-000001",
  "device_id": "BED-04",
  "request_type": "WATER",
  "timestamp": "2026-12-12T10:30:00+05:30",
  "status": "PENDING",
  "payload": {
    "bed_id": "BED-04"
  }
}
```

## Rules
- `event_id` is generated once at the controller and reused on every retry.
- Gateway acknowledges receipt; this is not staff acknowledgment or resolution.
- Backend deduplicates by `event_id`.
- Request remains open until staff documents resolution.
- Device loss must not silently close a request.
- Patient/bed association must be verified by authorised staff; do not infer it from a device alone.

## Backend endpoint
`POST http://<laptop-ip>:8000/device-events`

The starter backend persists unique event IDs and creates one staff task per first delivery.
