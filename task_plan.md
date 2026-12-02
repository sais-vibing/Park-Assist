# Task plan

## Pass 0: clean repo & docs ✅
Repo scaffold, strict `.gitignore`, venv + pinned `requirements.txt`, `.env.example`, living docs, CI (ruff + pytest).

## Pass 1: simple backend, public QR map, 3-mode phone camera ✅
- `app/` 5 files + `run.py` (HTTP :8000 + HTTPS :8443 in one process)
- `web/index.html` driver map, `web/camera.html` 3-mode camera
- Tests: rules, API (WAL, seeds, idempotency, review queue, privacy), camera buffer

## Pass 2: AI workers (next)
- [ ] Plate worker (`fast-alpr`, `opencv-python-headless`) for entrance/exit frames -> `POST /gate-events`
- [ ] Bay worker: classify A1–A5 / B1–B5 from the slots frame -> `POST /slots/heartbeat` every ~2 s
- [ ] Debounce bay flips; confidence thresholds -> Review Queue
- [ ] Test with recorded clips (kept out of git)

## Pass 3: staff & operations (later)
- [ ] Review Queue UI + staff login (`staff_users`), audit trail
- [ ] Session list / history views
