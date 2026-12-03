# Task plan

## Pass 0: clean repo & docs ✅
Repo scaffold, strict `.gitignore`, venv + pinned `requirements.txt`, `.env.example`, living docs, CI (ruff + pytest).

## Pass 1: simple backend, public QR map, 3-mode phone camera ✅
- `app/` 5 files + `run.py` (HTTP :8000 + HTTPS :8443 in one process)
- `web/index.html` driver map, `web/camera.html` 3-mode camera
- Tests: rules, API (WAL, seeds, idempotency, review queue, privacy), camera buffer

## Pass 2: AI workers + calibrator ✅
- `workers/sources.py` (buffer / file / webcam / rtsp), `slot_worker.py` (YOLO26n + SlotDebouncer), `gate_worker.py` (fast-alpr + PlateVoter, offline retry queue)
- `/calibrate` page + `GET/PUT /api/v1/internal/slots/config` (versioned layout)
- `run.py` starts and supervises the workers; `requirements-ai.txt` keeps CI light
- Unit tests need no models (`tests/test_workers.py`)

## Next: real-world testing
- [ ] Phone on a real lot: calibrate bays, check A1-B5 states day and night
- [ ] Phone/camera at the gate: check plate reads at real distance and speed
- [ ] Tune thresholds (vehicle confidence, motion gate, debounce) from real footage

## Later: staff & operations
- [ ] Review Queue UI + staff login (`staff_users`), audit trail
- [ ] Session list / history views
