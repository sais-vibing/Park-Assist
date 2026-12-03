# Park Assist: project rules (read first)

## Simplicity Principle (locked)
Anyone must understand this repo in 2 minutes. So:
- Flat, minimal structure. Backend is 5 files in `app/` + `run.py`.
- NO ORM (plain parameterized `sqlite3`), NO React/Tailwind/build tools (plain HTML/CSS/JS), NO factories or needless abstractions.
- Short functions, plain-English docstrings, and a "why" comment on every critical business rule.
- Simple does NOT mean fragile: every reliability rule below still applies.

## Invariants (never break; each has a test)
1. **Time:** store UTC ISO-8601 only; show `Asia/Kolkata` (fixed +05:30, no DST) to humans. Timestamps must carry a timezone.
2. **Plates:** keep `plate_raw` untouched; `plate_normalized` = uppercase, no spaces/hyphens; strip a leading `IND` ONLY if the rest is a valid plate. NEVER swap `O/0` or `I/1`.
3. **Plate gate:** must match the Indian state regex or the BH-series regex, otherwise -> Review Queue. Never guess.
4. **Sessions:** one active session per plate (code check + partial unique index). Duplicate entry, unmatched exit, exit-before-entry, invalid plate -> Review Queue.
5. **Idempotency:** `event_uuid` is unique; a retry returns the original result and changes nothing.
6. **Duration:** exact integer seconds, requires `exit_at >= entry_at` (works across midnight).
7. **Heartbeat:** slot camera silent for >10 s, or server just restarted -> every bay is `unknown`. A single bay not reported for >10 s is also `unknown`. Never show a stale `available`.
8. **Latest frame only:** `camera_buffer` keeps the newest JPEG per role and overwrites; nothing queues, nothing is written to disk.
9. **SQLite:** WAL, `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`, writes in `BEGIN IMMEDIATE`. One connection per request. DB lives outside OneDrive.
10. **Public privacy:** `GET /api/v1/public/slots` is `Cache-Control: no-store` and contains NO plates, camera URLs, tokens or staff controls.
11. **No AI in HTTP routes.** Workers (Pass 2) do inference and POST results.
12. **Secrets:** `.env`, `data/`, certs, models, videos and real plate photos are git-ignored. Never commit them. Worker endpoints need the token (`X-Worker-Token` or `?token=`), compared with `hmac.compare_digest`.
13. **OpenCV:** only `opencv-python-headless` is ever installed, never `opencv-python` (see `precautions.md`).
14. **Workers talk to the server only over HTTP** (`workers/`: sources, slot_worker, gate_worker). They keep only the newest frame, never guess, and stay silent (no heartbeat) when there is no fresh picture.
15. **Slot debouncing:** occupied needs 3 frames over >= 1.0 s; available needs 5 frames over >= 2.0 s; heartbeat at least every 2 s while frames flow.
16. **Plate voting:** >= 3 agreeing valid reads within 2.0 s, then lock until 2.5 s with no plate. Only junk for 3 s -> an "unreadable" event (Review Queue). Events are written to `data/pending_events/` BEFORE posting and reuse one UUID on every retry.
17. **CI stays light:** `requirements.txt` (server + tests) never contains torch/ultralytics/OpenCV; AI packages live in `requirements-ai.txt`. Tests must not need models.

## Workflow
- `ruff check .` and `pytest` must be clean (pytest treats warnings as errors) before every commit.
- Run: `python run.py`. Tests: `pytest`.
- Update `progress.md` / `findings.md` when something is learned or finished.
