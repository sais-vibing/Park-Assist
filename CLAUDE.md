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
13. **Camera deps:** use `opencv-python-headless` (Pass 2, to match `fast-alpr`), never `opencv-python`.

## Workflow
- `ruff check .` and `pytest` must be clean (pytest treats warnings as errors) before every commit.
- Run: `python run.py`. Tests: `pytest`.
- Update `progress.md` / `findings.md` when something is learned or finished.
