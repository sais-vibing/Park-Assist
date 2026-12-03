# Progress

## 2026-12-03: Pass 2 (AI workers, calibrator)
- Housekeeping: repo-local git email set (no history rewrite); `run.py` now sets up the database before any server thread starts, and stops servers and workers on Ctrl+C.
- AI deps in `requirements-ai.txt`; only `opencv-python-headless` installed (rule in `precautions.md`). Weights cached in git-ignored `models/`.
- Workers + `/calibrate` + config endpoints built; "no frame yet" now returns 204 (no console error).
- Verified: models load and run (YOLO26n about 18 ms/frame, fast-alpr tens of ms/frame on this laptop's CPU); calibrator worked in the browser pane (snapshot, auto-grid, save -> layout v1); ruff and pytest green.
- NOT verified: anything on real footage. Fake clips were dropped (the vehicle detector ignores drawings). Needs a real phone at a real lot and gate, day and night.

## 2026-12-02: Pass 0 + Pass 1
- Cloned empty repo to `C:\dev\Park-Assist` (outside OneDrive); Python 3.11.9 venv.
- Built `app/` (rules, database, camera_buffer, certs, main), `run.py`, two web pages, 64 tests.
- Verified locally: `ruff check` clean, `pytest` 64 passed with warnings-as-errors.
- Verified in browser (mobile 375x812): `/` and `/camera` render, zero console errors.
- Verified live: frame POSTed to HTTPS :8443 is readable from HTTP :8000 (shared buffer).
- Fixed after review: a bay not reported in the last 10 s now reads `unknown` even if the camera is alive (partial heartbeats).
- Known edge (left as is): the HTTPS thread starts before the HTTP lifespan sets `app.state`; a request in that sub-second window would 500.
- NOT verified here: real phone camera capture (blocked in the desktop browser pane), Ctrl+C shutdown of both servers, Windows Firewall from a real phone.
