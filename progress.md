# Progress

## 2026-12-02: Pass 0 + Pass 1
- Cloned empty repo to `C:\dev\Park-Assist` (outside OneDrive); Python 3.11.9 venv.
- Built `app/` (rules, database, camera_buffer, certs, main), `run.py`, two web pages, 64 tests.
- Verified locally: `ruff check` clean, `pytest` 64 passed with warnings-as-errors.
- Verified in browser (mobile 375x812): `/` and `/camera` render, zero console errors.
- Verified live: frame POSTed to HTTPS :8443 is readable from HTTP :8000 (shared buffer).
- Fixed after review: a bay not reported in the last 10 s now reads `unknown` even if the camera is alive (partial heartbeats).
- Known edge (left as is): the HTTPS thread starts before the HTTP lifespan sets `app.state`; a request in that sub-second window would 500.
- NOT verified here: real phone camera capture (blocked in the desktop browser pane), Ctrl+C shutdown of both servers, Windows Firewall from a real phone.
