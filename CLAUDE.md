# Park Assist: project rules (read first)

Smart parking for the EPCET campus (Bengaluru): 10 bays, A1–A5 and B1–B5. Current state and next task: `MEMORY.md`.

## Architecture (hybrid, locked)
| Folder | What | Runs on |
|---|---|---|
| `supabase/schema.sql` | Postgres tables, RLS, Realtime, private storage buckets. One idempotent file. | Supabase |
| `customer-web/` | Public site: landing + `spaces.html` (directory, live bay map, services). | Vercel project #1 |
| `admin-web/` | Operator site: landing, `login.html`, `dashboard.html` (dashboard, camera, log, review). | Vercel project #2 |
| `backend/` | FastAPI + OpenCV + YOLO + PaddleOCR workers. Finished; do not touch unless asked. | Laptop / server |
| `docs/brand_kit/` | Logos, `brand.json` (#000000, #FFEC00, #FFF200). | — |

- The two sites are **standalone Vercel deployments with separate Root Directories**. Each folder is self-contained
  (`assets/`, `css/`, `js/`, `vendor/`, `api/config.js`, `vercel.json`). **Never use `../` imports across folders.**
- Plain HTML/CSS/JS only. **No React, Vite, Tailwind or any build step.** supabase-js v2 from the jsDelivr CDN.
- Do not edit `backend/`, `supabase/`, any `api/config.js` or `vercel.json` unless the user explicitly asks.

## Backend stack (for reference)
FastAPI · OpenCV (`opencv-python-headless` only, never `opencv-python`) · Ultralytics YOLO `yolo26n.pt` (COCO cars)
+ `yolo26n-obb.pt` (overhead oriented boxes) · PaddleOCR English recogniser `en_PP-OCRv5_mobile_rec` · pytest suite
in `backend/tests/` (171 tests) · ruff (`backend/ruff.toml`). Service-role key lives only in the backend `.env`.

**Modules:** `vision.py` (models, workers) re-exports `frames.py`, `occupancy.py`, `overhead_finder.py`, `plates.py`. Tests
replace names on `vision` (`DIRECT`, `STATUS`, `load_yolo`, ...): code that uses those names must stay in `vision.py`.

**Bay auto-detect** (`detect_slot_polygons()`) works from any camera angle: `overhead_finder.py` when a straight-down answer
follows the paint exactly, else `bay_finder.py` (painted strips → two vanishing points → homography → 2×5 grid → photo).
OpenCV + NumPy only. It must refuse rather than guess: a wrong polygon marks the wrong bay as taken. A = left row,
B = right row, 1 = far end. When changing it, re-run the look-alike tests in `test_bay_finder.py`, not only the lots.

## Invariants (never break)
1. **Public privacy:** `anon` may only `SELECT` `facilities`, `slots`, `camera_heartbeats`. `customer-web` never queries
   any other table, never shows plates and never links to the admin site.
2. **Operators:** `authenticated` = invited operator with full access. Public sign-ups stay disabled.
3. **Keys:** browsers only get `SUPABASE_URL` + `SUPABASE_PUBLISHABLE_KEY` via `/api/config`. Never commit `.env` or keys.
4. **Staleness:** slot-camera heartbeat older than **10 s** (or `is_active = false`) → every bay is `unknown` to customers.
   Re-checked on a **1-second timer**, not only on Realtime events. Never show a stale `available`.
5. **Server clock:** `slots.updated_at` and `camera_heartbeats.last_seen_at` are set by DB triggers, not browsers.
6. **Time:** store UTC (`timestamptz`, ISO-8601); display `Asia/Kolkata` (IST).
7. **Plates (Indian rules):** keep `plate_raw` untouched; `plate_normalized` = uppercase without spaces/hyphens;
   **never silently swap O/0 or I/1**. Uncertain reads go to `review_items`; the system never guesses.
8. **Sessions:** one active session per plate; `event_uuid` unique; `exit_at >= entry_at`; exact integer `duration_seconds`.
9. **Latest frame only:** one JPEG per camera role, overwritten about twice a second. Nothing queues.
10. **Local preview mode** (sample data, nothing saved) only on `localhost` when no Supabase config exists.
11. **References:** `docs/references/` is git-ignored; take only layout/motion ideas from reference sites, never fonts,
    images, video or copy.
12. **Git-ignored, never stage:** `.env*`, `data/` (incl. `data/teammate_ui/`), `models/`, `*.pt`, `docs/references/`.

## Live JS contracts (never break when editing UI)
Restyle around these; keep every DOM id and `data-*` attribute the scripts read (see `MEMORY.md` for the id map).
- `js/supa.js` (both sites): fetches `/api/config`, creates the Supabase client, exports `isFresh` (10 s rule).
- **customer-web `js/spaces.js`:** loads `facilities`/`slots`/`camera_heartbeats`, Realtime channel on `slots` and
  `camera_heartbeats`, 30 s safety refetch, 1 s render timer, search, hash routes `#near`, `#slots/<id>`, `#services`
  (legacy `?id=epcet` still opens the map). "Full" and "Last slot!" only when no bay is unknown.
- **admin-web `js/login.js`:** Supabase email/password sign-in, redirect if already signed in, localhost-only preview button.
- **admin-web `js/dashboard.js`:**
  - Route guard (no session → `login.html`), sign-out. Realtime on `slots`, `camera_heartbeats`, `parking_sessions`,
    `review_items`. Manual bay override (`slots.status` = `available` | `occupied` | `unknown` only).
  - **Slot camera off → bays `unknown`:** Stop on `slots` (never on a gate camera) blanks the tiles at once and sends one
    batched `slots` update. Silence over 10 s, or opening the page with the camera off, blanks this screen only (no write).
    Runs on the live → offline change, never on every tick, so a bay set by hand while the camera is off stays.
  - 3-mode camera streamer: roles `entrance`, `slots`, `exit` → uploads `live-frames/epcet/{role}.jpg` (one at
    a time, 250 ms rest, centered 16:9 crop; slots 640 px @ 0.65, gates 1024 px @ 0.75). `camera_heartbeats` every 3 s in
    parallel, but ONLY after a delivered frame from a live, unmuted, playing camera, or a dead one looks alive (invariant 4).
  - **Local Backend URL** (optional, `localStorage` `pa-direct-url`; https or this computer only): POSTs the JPEG to
    `{url}/api/v1/ingest/{role}` with the operator's sign-in token; any failure falls back to Storage for 5 s.
  - **Auto-Detect Slots:** uploads the frame, then `live-frames/epcet/detect_slots_request.json` **with JPEG MIME**
    (bucket only accepts `image/jpeg`); backend writes `slots.polygon`; 8 s timeout with fallback message.
  - **Polygon Editor:** `Auto-Place 2×5 Grid`, draggable corners (`touch-action: none`), Reload, Save; 0–1 fractions of the frame.
  - Sessions table (IST times, live durations), entrance QR (`vendor/qrcode.js`), Review Queue (signed `plate-crops` URLs,
    approve/correct/resolve); `REASONS` maps the backend codes (`rules.py` `REASON_*`) plus demo codes; `.r-<code>` chips.

## Design system
Teammate's UI (asphalt surfaces, Big Shoulders Display / Manrope / IBM Plex Mono, cards, chips, floating tab dock,
Web Audio sounds) + `css/hig.css` per site (Apple-HIG layer: 8pt spacing, hairlines, translucent chrome, #FFEC00
accent, tabular numbers, 44px no-wrap controls). Edit `hig.css` for layout polish. The two `hig.css` files share the
same tokens and base rules but are site-specific by design (admin has dashboard/camera/log/review layout): change a
shared rule in both, never copy one file over the other. `style.css`, `sound.js` and `api/config.js` stay byte-identical.

## Tooling rules
- **Never call Context7** (it hangs). Use Context7-free knowledge or read local code.
- Git: run from the repository root (or `git -C <repo root>`). Stage explicit paths only.
- Backend checks: `.venv\Scripts\python -m pytest backend\tests -q` (159 pass) and `.venv\Scripts\ruff check backend`.
- Before committing: `git diff --cached --name-only` shows no `.env`, `data/`, `models/`, `docs/references/`;
  grep the staged diff for `service_role`, `sb_secret`, `eyJ` (must find nothing).
- End commit messages with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Local preview: a static server per site folder whose `/api/config` returns `{}` (forces preview mode), or
  `npx vercel dev` inside a site folder. Dashboard preview: open `login.html` → "Open local UI preview".
- **Always stop temporary preview servers and close browser tabs before finishing.**
- Her CSS sets `scroll-behavior: smooth`: use `scrollTo({ behavior: 'instant' })` when measuring layout in scripts.

## Research papers (design input, not proof of accuracy)
IEEE AREEV 2025 (plate recognition) · IEEE Sensors Letters 2025 (camera-CNN fusion) · Scientific Reports 2026
(campus parking) · GEITS 2026 (smart parking review).
