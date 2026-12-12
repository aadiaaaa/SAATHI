# SAATHI — CODERED 2026

Voice-first hospital coordination prototype built with:
- **Frontend**: React + Vite + CSS + Leaflet
- **Backend**: FastAPI + SQLite (`saathi.db`)
- **Multilingual Voice Agent**: Urgency gate + tool-calling orchestration + Sarvam TTS (`/tts`) + browser speech fallback
- **Command Center**: Live calls, OneVisit rerouting & disruption simulators, ward hardware floor plan, audit log, and eval suite
- **Synthetic data only**: Demonstration prototype; not a clinical system

---

## Requirements
- Python 3.10+
- Node.js 18+
- Chromium-based browser for Web Speech API microphone input

---

## Setup & Run Commands

### Quick Start (Backend + Frontend Together)
From the project root (after creating `backend/.venv` and running `npm install` in `frontend/`):
```bash
npm start
```
(Or from `frontend/`: `npm run start:all`.)

### 1. Environment Variables
Copy the example environment file before adding optional API keys (never commit `.env`):
```bash
cp .env.example .env
```
Frontend API base defaults to `http://127.0.0.1:8000` and can be overridden in `frontend/.env.local` with `VITE_API_BASE=http://127.0.0.1:8000`.

### 2. Run the Backend (`uvicorn`)
```bash
cd backend
python -m venv .venv

# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
uvicorn main:app --reload
```
- Backend API: `http://127.0.0.1:8000`
- Interactive API docs: `http://127.0.0.1:8000/docs`

### 3. Run the Frontend (`npm install && npm run dev`)
Open a second terminal in the project root:
```bash
cd frontend
npm install && npm run dev
```
- Frontend app: `http://localhost:5173`

---

## Git Branch & Collaboration Rules

To avoid merge conflicts between the software and hardware tracks:

1. **Software Contributors (`software-updates`)**:
   - Work on a dedicated feature branch named `software-updates`:
     ```bash
     git checkout -b software-updates
     ```
   - Scope changes to `backend/`, `frontend/`, and `docs/`. Do not modify `hardware/` or `bridge/` directly without coordinating.

2. **Hardware Teammates (`hardware-bridge`)**:
   - Work on a separate branch named `hardware-bridge`:
     ```bash
     git checkout -b hardware-bridge
     ```
   - Work **strictly inside** `hardware/` and `bridge/serial_bridge.py`.
   - Conform all device payloads and retry/deduplication behaviour to [`docs/hardware-event-contract.md`](docs/hardware-event-contract.md) (`POST http://<laptop-ip>:8000/device-events`).

3. **Shared `main` Branch**:
   - Keep `main` clean and verified before merging feature branches via pull requests.
   - Never commit `.env`, `*.db`, `.venv/`, or `node_modules/`.

---

## Important Boundaries
- All patient, coordinate, and device records are synthetic demonstration data.
- Verification uses a demo phone + date-of-birth check and is not production authentication.
- Urgent symptoms bypass the LLM and escalate directly to hospital staff tasks (`OPEN -> ACKNOWLEDGED -> RESOLVED`).
