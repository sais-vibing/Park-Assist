# Park Assist

Camera-only smart parking for the 10-bay lot at **East Point College of Engineering & Technology (EPCET), Bengaluru**:
two facing rows, **A1–A5** and **B1–B5**. A phone or webcam is the only sensor. Drivers see which bays are free right
now; operators see plates, parking sessions and a review queue for anything the system is not sure about.

---

## 1. What it does

| Who | Where | What they get |
|---|---|---|
| **Drivers** | `customer-web/` (public site) | Parking-area directory with live free counts, a live bay map with the nearest free slot, and a "services" preview. No login, no plates, no sessions. |
| **Operators** | `admin-web/` (staff site) | Invite-only email login. **Dashboard**: stats, 10-bay grid with manual override, camera heartbeats, entrance QR code. **Camera**: stream a phone or webcam as Entry, Slot Monitoring or Exit camera, edit bay polygons, Auto-Detect bays. **Log**: sessions with IST times and exact durations. **Review**: plate crops with Approve / Correct / Resolve. |
| **The system** | `backend/` (Python) | Reads the newest frame per camera, detects cars in bays, reads plates at the gates, opens and closes sessions, and sends every uncertain read to the review queue. |

## 2. Architecture and data flow

```
 Operator phone / webcam (admin-web Camera tab)                Driver phone (customer-web)
   │ newest JPEG ~2/s per role ──► Storage: live-frames          │ reads facilities · slots · camera_heartbeats
   │ heartbeat ─────────────────► camera_heartbeats              │ (Realtime + 1 s staleness timer)
   ▼                                                              ▼
 ┌──────────────────────────────┐   frames    ┌──────────────────────────────────┐
 │ backend/ (laptop or server)  │◄────────────│ Supabase                         │
 │ FastAPI + 3 worker threads   │             │ Postgres + Row Level Security    │──► admin-web
 │ OpenCV · YOLO · YOLO-OBB ·   │────writes──►│ Realtime · Auth (operators)      │    (Realtime on slots,
 │ PaddleOCR                    │             │ Storage: live-frames, plate-crops│     heartbeats, sessions,
 └──────────────────────────────┘             └──────────────────────────────────┘     review items)
```

1. **Capture.** The admin Camera tab crops the video to a centred 16:9 frame (what you see is what is uploaded),
   overwrites `live-frames/epcet/<role>.jpg` about twice a second and refreshes that role's `camera_heartbeats` row every 3 s.
   Nothing queues: only the latest frame exists.
2. **Slots worker.** Runs COCO `yolo26n.pt` (angled cameras) and `yolo26n-obb.pt` (straight-down cameras) on each new
   slot frame, measures how much of each car's footprint falls inside each bay polygon, debounces (2 occupied / 3 empty
   frames in a row) and writes only changed `slots.status` values.
3. **Gate workers (entrance, exit).** Vehicle crop → low-light enhancement → PaddleOCR (English PP-OCRv5) → Indian plate
   check → a plate counts only after 3 agreeing reads (15 s cooldown). A clean read opens or closes a
   `parking_sessions` row; anything uncertain becomes a `review_items` row with a plate crop.
4. **Auto-Detect Slots.** The Camera tab uploads the frame plus `detect_slots_request.json`; the slots worker finds the
   painted bay lines with OpenCV and writes all 10 `slots.polygon` values, or refuses and leaves the manual tools.
   It works from any camera angle (straight down, garage, oblique pole camera): the two directions of painted lines
   give the perspective, the lot is flattened to a plan, and the 2×5 grid found there is projected back.
5. **Display.** Both sites subscribe to Supabase Realtime. The public map re-checks camera freshness every second.

Operator decisions in the Review Queue are stored on the review item (`status`, `resolution_note`) as an audit trail.
The backend does not read them back.

## 3. Safety and privacy rules

- **Public privacy:** the public site's `anon` key can only read `facilities`, `slots` and `camera_heartbeats`.
  Plates, sessions, review items and both storage buckets are operator-only (Row Level Security).
- **Never a stale "free":** if the slot camera's heartbeat is older than **10 s** (or inactive), every bay shows
  *Unknown* to drivers. Heartbeat and slot timestamps come from database triggers, not device clocks.
- **Plates are never guessed:** `plate_raw` is stored exactly as read; `plate_normalized` is uppercase without spaces or
  hyphens. `O`/`0` and `I`/`1` are never swapped. Low confidence or an invalid format goes to review.
- **Sessions:** one active session per plate, idempotent `event_uuid`, `exit_at >= entry_at`, exact integer
  `duration_seconds`. Times are stored in UTC and shown in IST (Asia/Kolkata).
- **Keys:** browsers only ever receive the Supabase URL and publishable key via `/api/config`. The secret key lives
  only in `backend/.env`, which is git-ignored.

## 4. Folder structure

```
Park-Assist/
├── customer-web/          Public site (Vercel project #1, Root Directory = customer-web)
│   ├── index.html         Landing page (loader, scroll story)
│   ├── spaces.html        Directory (#near), live bay map (#slots/<id>), services (#services)
│   ├── css/               style.css (tokens), landing.css, app.css, hig.css (layout polish layer)
│   ├── js/                supa.js (config + client + 10 s rule), spaces.js, landing.js, sound.js
│   ├── api/config.js      Serverless function: public Supabase URL + publishable key
│   └── vercel.json
├── admin-web/             Operator site (Vercel project #2, Root Directory = admin-web)
│   ├── index.html · login.html · dashboard.html
│   ├── css/  js/          dashboard.js (views, camera, polygons, log, review, QR), login.js, supa.js
│   ├── vendor/qrcode.js   QR generator for the entrance poster
│   ├── api/config.js
│   └── vercel.json
├── backend/               Python workers + FastAPI (runs on a laptop or server)
│   ├── run.py             One launcher: 3 workers + API on http://127.0.0.1:8000
│   ├── main.py            GET /health; POST /api/v1/test-frame/{role}, /auto-detect-slots, /ingest/{role}
│   ├── rules.py           Pure business rules (time, plates, debounce, voting, entry/exit decisions)
│   ├── db.py              Supabase reads/writes and the session state machine
│   ├── vision.py          YOLO models, slot detector, plate reader, bay auto-detect entry point, worker loops
│   ├── frames.py          Newest frame per camera: shared webcam reader, pushed frames, JPEG in and out
│   ├── occupancy.py       Which car stands in which bay (footprint geometry)
│   ├── overhead_finder.py Fast bay detection for a camera that looks straight down
│   ├── bay_finder.py      Multi-angle bay detection: painted lines → vanishing points → homography → 2×5 grid
│   ├── plates.py          Plate crops, low-light enhancement, OCR, choosing the best read
│   ├── scripts/           Latency benchmark and the optional training experiment
│   ├── tests/             pytest suite (171 tests)
│   └── requirements.txt · requirements-dev.txt · ruff.toml · .env.example
├── supabase/schema.sql    Tables, triggers, RLS, Realtime, private buckets, EPCET seed (idempotent)
└── docs/brand_kit/        Logos, palette (brand.json), brand board and mockups
```

Each site folder is fully self-contained (no `../` imports), because each is its own Vercel deployment.
Plain HTML, CSS and JavaScript: no framework and no build step; `supabase-js` v2 loads from the jsDelivr CDN.

## 5. Supabase setup (once)

1. Create a Supabase project → **SQL Editor** → paste and run `supabase/schema.sql` (safe to re-run).
2. **Authentication → Sign In / Providers:** turn **off** "Allow new users to sign up".
3. **Authentication → Users → Invite** each operator. Every signed-in user is a full operator.

## 6. Deploy the two sites on Vercel

Import this repository into Vercel **twice**:

| Project | Root Directory | Environment variables |
|---|---|---|
| Public site | `customer-web` | `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` |
| Operator site | `admin-web` | `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY` |

Use the **publishable** (anon) key only. Never put the secret / service-role key in Vercel or in browser code.
Both projects redeploy automatically on every push to `main`. In the operator dashboard, type the public site's address
once in the *Entrance QR* card to generate the poster QR code.

## 7. Run the backend locally

From the repository root, with Python 3.11 in `.venv`:

```powershell
.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
```

PaddleOCR pulls in a GUI build of OpenCV; the project uses the headless build only, so swap it back:

```powershell
.venv\Scripts\python -m pip uninstall -y opencv-contrib-python opencv-python
```

```powershell
.venv\Scripts\python -m pip install --force-reinstall --no-deps opencv-python-headless
```

Copy `backend\.env.example` to `backend\.env` and fill in `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. Camera sources per
role (`SLOTS_SOURCE`, `ENTRANCE_SOURCE`, `EXIT_SOURCE`) are `mobile` (default), `0` (laptop webcam) or `1` (USB webcam).
YOLO weights go in `models\` (git-ignored). Then:

```powershell
.venv\Scripts\python backend\run.py
```

Open `http://127.0.0.1:8000/health` for workers, models and the Supabase check. More detail: `backend/README.md`.

### Local Backend URL (optional)

Frames normally travel camera → Supabase Storage → backend. When the Camera page is open on the computer that runs the
backend, it can skip that hop: type `http://127.0.0.1:8000` into **Camera → Local Backend URL**. An `https://` address of
the backend works too. Plain `http://` to another machine is refused, because the operator's sign-in token would travel
unprotected. If the backend stops answering, the page goes back to Supabase by itself.

| From the camera seeing it to the portals showing it | Before | Supabase path | Local Backend URL |
|---|---|---|---|
| Cars park → occupied | 9.7 s | 3.4 s | 1.7 s |
| Cars leave → free | 13.5 s | 3.9 s | 1.6 s |
| New plate at the gate → session | 11.3 s | 6.1 s | 2.3 s |

Medians of the real worker code with network delays measured on one laptop and project (2026-12-25); the direct push
itself is assumed to take 0.12 s. Reproduce with `backend\scripts\benchmark_latency.py`. A weak phone uplink adds to them.

## 8. Tests and lint

```powershell
.venv\Scripts\python -m pytest backend\tests -q
```

```powershell
.venv\Scripts\ruff check backend
```

171 tests cover the business rules, the session state machine (with a fake Supabase), occupancy, bay auto-detect from
many camera angles (and pictures it must refuse), the live frame path and the API. The 19 real-image tests need the photos
in `data\test_slots\`, 10 of them also the `models\*.pt` weights (both git-ignored), and skip themselves when those are
missing. `requirements-dev.txt` adds `pytest` and `ruff` to the runtime packages.

## 9. Preview the sites without Supabase

Serve a site folder with any static server on `localhost`, or run `npx vercel dev` inside it. Without Supabase config
the public map shows clearly labelled sample data, and the operator login offers **Open local UI preview**. Both
previews exist only on `localhost`; a public deployment without config never shows invented data.

## 10. Tech stack, credits and research

| Part | Used for |
|---|---|
| [Supabase](https://github.com/supabase/supabase) | Postgres, Row Level Security, Auth, Realtime, Storage |
| [FastAPI](https://github.com/fastapi/fastapi) | Backend API (`/health`, test and auto-detect endpoints) |
| [OpenCV](https://github.com/opencv/opencv) (headless) | Frames, crops, polygon geometry, painted-line bay detection |
| [Ultralytics YOLO](https://github.com/ultralytics/ultralytics) | `yolo26n` (COCO vehicles) and `yolo26n-obb` (overhead vehicles) |
| [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | Plate text (PP-OCRv5 mobile detector, English recogniser) |
| Google Fonts | Big Shoulders Display, Manrope, IBM Plex Mono |

Design input (their published results are not evidence that this system reaches the same accuracy):

- [Automated Parking Lot Management System Using Number Plate Recognition](https://ieeexplore.ieee.org/abstract/document/10925183) (IEEE AREEV, 2025)
- [Parking Occupancy Detection through Adaptive Multi-Sensor Camera-CNN Fusion](https://cris.fau.de/publications/348570390/) (IEEE Sensors Letters, 2025)
- [Smart mobility infrastructure: improving campus parking efficiency in real time](https://www.nature.com/articles/s41598-026-46053-4) (Scientific Reports, 2026)
- [Smart parking systems: A comprehensive review of digitalization of parking services](https://doi.org/10.1016/j.geits.2025.100293) (Green Energy and Intelligent Transportation, 2026)

Check model, dataset and code licences before any reuse. The earlier SQLite prototype lives on branch `archive-v1`.

## 11. Team

Team Park Assist: Sayed Afia, SonaLakshmi Bal, Vinyas C, Narasimha Sai V, Yuga Jignesh Soni, Yogieshwara S.
Guided by Rashmi T V, Department of CSE, East Point College of Engineering & Technology
(26IDL18 Innovation and Design Thinking Lab).
