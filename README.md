# Park Assist

Camera-only smart parking for a 10-bay lot at **EPCET** (East Point College of Engineering, Bengaluru):
two facing rows, **A1–A5** and **B1–B5**. Drivers see which bays are free. Operators see plates, sessions and a
review queue. A phone or laptop webcam is the camera.

## Architecture

```
 Phone / webcam (admin-web, 3 modes)              Driver phone (customer-web)
   │ newest JPEG ~1/s ──► Storage: live-frames       │ reads facilities · slots · heartbeats
   │ heartbeat ─────────► camera_heartbeats          ▼
   ▼                                          ┌────────────────────────────┐
 ┌─────────────────────────────┐               │ Supabase                   │
 │ backend/ (Step 3)           │──writes──────►│ Postgres + RLS + Realtime  │──► admin-web dashboard
 │ FastAPI · OpenCV · YOLO ·   │◄─frames───────│ Auth (operators only)      │    (map, sessions, review)
 │ PaddleOCR                   │               │ Storage: plate-crops,      │
 └─────────────────────────────┘               │          live-frames (private)
                                               └────────────────────────────┘
```

| Folder | What |
|---|---|
| `supabase/schema.sql` | Tables, seed data (EPCET + 10 bays + 3 camera roles), RLS, Realtime, private buckets. Idempotent. |
| `customer-web/` | Public site (Vercel #1): landing page → **Show parking spaces** → directory → live EPCET map. |
| `admin-web/` | Operator site (Vercel #2): landing → **Operator Login** → dashboard (map, camera, sessions, review). |
| `backend/` | Step 3 placeholder: Python FastAPI + OpenCV + YOLO + PaddleOCR. |
| `docs/brand_kit/` | Logos and palette (`#000000`, `#FFEC00`, `#FFF200`). |

The earlier SQLite prototype lives on branch **`archive-v1`**.

## Set up (once)

1. **Supabase:** create a project → *SQL Editor* → paste and run `supabase/schema.sql` (safe to re-run).
2. **Auth:** *Authentication → Sign In / Providers* → turn **off** "Allow new users to sign up".
   Invite each operator under *Authentication → Users*. Every signed-in user is a full operator.
3. **Vercel:** import this repo **twice**, once with Root Directory `customer-web`, once with `admin-web`.
   In both, add environment variables:
   - `SUPABASE_URL` = your project URL
   - `SUPABASE_PUBLISHABLE_KEY` = the publishable (anon) key

   Never add the service-role / secret key to Vercel or to any browser code. It belongs only in the backend's `.env`.

Without those variables the sites still load in clearly-labelled **preview mode** with sample data. On `localhost` the
admin login offers a *local UI preview* button; on a public URL it does not.

## How it behaves

- **Customer map:** a car = occupied, a yellow pill = free, a striped bay = unknown. If the slot camera has not checked
  in for **10 seconds**, every bay shows *Unknown* (re-checked every second). No plates, no admin links.
- **Admin camera:** pick *Entry Camera*, *Slot Monitoring* or *Exit Camera*, open the rear phone camera or a laptop/USB
  webcam, press **Start streaming**. The page overwrites `live-frames/epcet/<role>.jpg` about once a second and
  updates `camera_heartbeats`. In *Slot Monitoring*, **Auto-Place 2×5 Grid**, drag the corners onto the painted bays,
  **Save polygons** (stored in `slots.polygon`).
- **Manual override** (testing) sets a bay's stored status. Customers still see *Unknown* unless the slot camera is
  streaming, because a silent camera is never trusted.
- **Sessions:** plate, entry/exit in IST, exact duration (running for active sessions). **Review Queue:** crop, raw OCR
  text and reason, with Approve / Correct / Resolve. Step 3's backend acts on the recorded decision.

## Local preview

```powershell
cd C:\dev\Park-Assist\customer-web; npx vercel dev
```

`vercel dev` runs `api/config.js` with your local env. Any static server also works (preview mode).

## Research that informed the design

| Paper | Why it matters here |
|---|---|
| [Automated Parking Lot Management System Using Number Plate Recognition](https://ieeexplore.ieee.org/abstract/document/10925183) (IEEE AREEV, 2025) | Plate recognition at the gates; we add entry-to-exit sessions. |
| [Parking Occupancy Detection through Adaptive Multi-Sensor Camera-CNN Fusion](https://cris.fau.de/publications/348570390/) (IEEE Sensors Letters, 2025) | Multi-view occupancy under bad angles/light; our pilot uses one slot camera, so occlusion needs testing. |
| [Smart mobility infrastructure: improving campus parking efficiency in real time](https://www.nature.com/articles/s41598-026-46053-4) (Scientific Reports, 2026) | Closest reference: YOLO bay detection with a live web dashboard. |
| [Smart parking systems: A comprehensive review of digitalization of parking services](https://doi.org/10.1016/j.geits.2025.100293) (Green Energy and Intelligent Transportation, 2026) | Survey of sensors, data and driver interfaces; helps place camera-only limits. |

Their published results are not evidence that this system reaches the same accuracy.

## Open source

| Project | Use |
|---|---|
| [OpenCV](https://github.com/opencv/opencv) | Frame handling, crops, polygon geometry (Step 3, headless build only). |
| [Ultralytics YOLO](https://github.com/ultralytics/ultralytics) | Vehicle detection for bay occupancy (Step 3). |
| [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | Plate text recognition (Step 3). |
| [FastAPI](https://github.com/fastapi/fastapi) | Backend service (Step 3). |
| [Supabase](https://github.com/supabase/supabase) | Postgres, Auth, Realtime, Storage. |
| Parking Lot Monitoring System | **Concept reference only.** No code copied; repository not yet identified and licence unchecked. |

Check model, dataset and code licences before any reuse.

## Design references

Layout and motion ideas only (no fonts, images, video or copy taken): `forgeautomotive.co.uk` for the customer
landing, `s-2k.webflow.io` for the admin landing, and two local screenshots (git-ignored) for the mobile map and the
operator dashboard. Free stand-in fonts: Newsreader, Geist, Inter Tight, Barlow Condensed, IBM Plex Mono.
