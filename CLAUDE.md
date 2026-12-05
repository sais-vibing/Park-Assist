# Park Assist: project rules (read first)

## Architecture (hybrid, locked)
| Folder | What | Runs on |
|---|---|---|
| `supabase/schema.sql` | Postgres tables, RLS, Realtime, private storage buckets. One idempotent file. | Supabase |
| `customer-web/` | Public site: landing + `spaces.html` (directory and live bay map). Vanilla HTML/CSS/JS. | Vercel project #1 |
| `admin-web/` | Operator site: landing, `login.html`, `dashboard.html` (map, 3-mode camera, sessions, review). | Vercel project #2 |
| `backend/` | Step 3: FastAPI + OpenCV + YOLO + PaddleOCR. Placeholder README only for now. | Laptop / server |
| `docs/brand_kit/` | Logos (SVG/PNG), `brand.json` (#000000, #FFEC00, #FFF200). | — |

The old single-server prototype (SQLite, `app/`, `workers/`) is preserved on branch `archive-v1`.

## Simplicity
- Plain HTML/CSS/JS. No React, no Tailwind, no build step. supabase-js v2 from the jsDelivr CDN.
- Each site deploys alone, so each has its own `assets/`, `js/supa.js`, `js/car.js`, `api/config.js`, `vercel.json`.
- Short functions, plain-English comments, a "why" comment on every critical rule.

## Invariants (never break)
1. **Public privacy:** `anon` may only `SELECT` `facilities`, `slots`, `camera_heartbeats`. Never plates, sessions,
   review items or storage. `customer-web` never queries any other table and never links to the admin site.
2. **Operators:** `authenticated` = operator with full access. Public sign-ups must stay **disabled** in Supabase Auth;
   operators are invited.
3. **Keys:** browsers only ever get `SUPABASE_URL` + `SUPABASE_PUBLISHABLE_KEY` via `/api/config`.
   The service-role/secret key lives only in the backend `.env`. Never commit `.env` or any key.
4. **Staleness:** slot camera heartbeat older than 10 s (or `is_active = false`) → every bay shows `unknown` to customers.
   Re-checked every second on a timer, not only on Realtime events. Never show a stale `available`.
5. **Server clock:** `slots.updated_at` and `camera_heartbeats.last_seen_at` are set by triggers (`now()`), not by browsers.
6. **Time:** store `timestamptz` (UTC); show `Asia/Kolkata` (IST) to humans.
7. **Plates:** keep `plate_raw` untouched; `plate_normalized` = uppercase without spaces/hyphens; never swap O/0 or I/1.
   Uncertain reads go to `review_items`; the system never guesses.
8. **Sessions:** one active session per plate (partial unique index); `event_uuid` unique (idempotent retries);
   `exit_at >= entry_at`; `duration_seconds` is exact integer seconds.
9. **Latest frame only:** the admin camera upserts one JPEG per role (`live-frames/epcet/<role>.jpg`) about once a second.
   Nothing queues.
10. **Local preview mode** (sample data, nothing saved) is allowed only on `localhost` when no Supabase config exists.
11. **References:** `docs/references/` (third-party screenshots) is git-ignored. Do not copy fonts, images, video or copy
    from the reference sites; only their layout/motion ideas. The "Parking Lot Monitoring System" is a concept reference
    only: zero code copied.
12. **Python (Step 3):** only `opencv-python-headless`, never `opencv-python`. No AI packages before Step 3.

## Research papers (design input, not proof of our accuracy)
1. *Automated Parking Lot Management System Using Number Plate Recognition*, IEEE AREEV 2025.
2. *Parking Occupancy Detection through Adaptive Multi-Sensor Camera-CNN Fusion*, IEEE Sensors Letters 2025.
3. *Smart mobility infrastructure: improving campus parking efficiency in real time*, Scientific Reports 2026.
4. *Smart parking systems: A comprehensive review of digitalization of parking services*, Green Energy and Intelligent Transportation 2026.

## Open-source building blocks
OpenCV · PaddleOCR · FastAPI · Ultralytics YOLO (Step 3 backend) · Supabase (DB/Auth/Realtime/Storage) ·
Parking Lot Monitoring System (concept only, no code, repository not yet identified, licence unchecked).

## Workflow
- Git: always `git -C C:\dev\Park-Assist ...` (the home folder above is a separate repo).
- Before committing: `git diff --cached --name-only` must show no `.env`, no `docs/references/`, no keys
  (grep staged files for `service_role`, `sb_secret`, `eyJ`).
- Preview locally with `npx vercel dev` inside a site folder (runs `api/config.js`), or any static server
  (then the site runs in preview mode).
