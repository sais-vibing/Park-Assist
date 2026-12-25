# backend/ (Python AI backend)

FastAPI + OpenCV + Ultralytics YOLO + PaddleOCR, writing to Supabase with the backend secret key.

| File | What it does |
|---|---|
| `rules.py` | Pure business rules: UTC/IST time, exact `duration_seconds`, Indian plate normalization + quality gate, `SlotDebouncer` (2 occupied / 3 empty frames), `PlateVoter` (3 agreeing reads, 15 s cooldown), entry/exit routing. |
| `db.py` | Supabase client + session state machine: `process_entry`, `process_exit`, review items with plate crops, slot status, camera heartbeats. |
| `vision.py` | `FrameSource` (phone or local webcam), model loading, `SlotDetector` (COCO YOLO for angled cameras + YOLO-OBB for straight-down cameras), `detect_slot_polygons` (tries `overhead_finder.py`, then `bay_finder.py`), `PlateReader`, and the worker loops. |
| `frames.py` | The newest frame of each camera: `LocalCamera` (one shared reader thread per webcam), `DirectFrames` (pushed JPEGs), safe JPEG decoding. |
| `occupancy.py` | Which vehicle stands in which bay: merging boxes, footprints, overlap. Pure geometry. |
| `overhead_finder.py` | Bays from a straight-down view (the fast path), and the check that polygons follow the paint. |
| `bay_finder.py` | Bays from any camera angle: painted strips → vanishing points → homography → 2×5 grid (OpenCV + NumPy). |
| `plates.py` | Plate crops, CLAHE for low light, PaddleOCR, choosing the best read, skipping unchanged frames. |
| `main.py` | FastAPI: `GET /health`, `POST /api/v1/test-frame/{role}`, `POST /api/v1/auto-detect-slots`, `POST /api/v1/ingest/{role}`. |
| `run.py` | One launcher: 3 worker threads + the API on `http://127.0.0.1:8000`. |
| `tests/test_rules.py` | Tests for the rules and the entry/exit routing (fake Supabase, no models needed). |
| `tests/test_vision.py` | Auto-detect tests: synthetic 2×5 lots, blank/noise/partial fallbacks, the trigger handler, the endpoint. |
| `tests/test_bay_finder.py` | Synthetic lots from many camera angles, hidden dividers, and look-alikes that must be refused (no models). |
| `tests/test_live_path.py` | Phone frame to database: pushes, Storage fallback, batched writes, sign-in, the guard against outside requests, OCR skipping. |
| `tests/test_slot_detector.py` | Occupancy logic (no models) plus real-image checks on `data\test_slots\` (skipped when the images or weights are absent). |
| `scripts/train_slot_detector.py` | Experiment: fine-tune YOLO on the two mall-garage photos and benchmark it against the live detector (see section 7). |
| `scripts/benchmark_latency.py` | CPU per frame and camera-to-portal time, with simulated network delays (writes nothing). |
| `requirements.txt` / `requirements-dev.txt` | Runtime packages / test and lint extras (`pytest`, `ruff`; includes the runtime file). |
| `ruff.toml` | Lint rules for this folder. |

## 1. Setup (once)

All commands run from the repository root.

```powershell
.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
```

(`requirements-dev.txt` installs the runtime packages from `requirements.txt` plus `pytest` and `ruff`;
a machine that only runs the workers can install `requirements.txt` alone.)

PaddleOCR installs `opencv-contrib-python` (a GUI build). The project uses headless OpenCV only, so swap it back:

```powershell
.venv\Scripts\python -m pip uninstall -y opencv-contrib-python opencv-python
```

```powershell
.venv\Scripts\python -m pip install --force-reinstall --no-deps opencv-python-headless
```

Create `backend\.env` from `backend\.env.example` and fill in `SUPABASE_URL` and `SUPABASE_SECRET_KEY`
(Supabase → Project Settings → API Keys → secret key). `backend\.env` is git-ignored; the secret key never
goes to a browser.

YOLO weights are read from `models\yolo26n.pt` (git-ignored). If it is missing, `yolov8n.pt` is downloaded into `models\`.
The slot camera also uses `models\yolo26n-obb.pt` (YOLO26n-OBB, DOTAv1 aerial vehicles, about 6 MB), downloaded from
Ultralytics into `models\` on first start. Without it the slots worker logs a warning and uses the COCO model only.
PaddleOCR downloads its small PP-OCRv5 mobile models into `%USERPROFILE%\.paddlex` on first use.

## 2. Run

```powershell
.venv\Scripts\python backend\run.py
```

Open http://127.0.0.1:8000/health to see the workers, the loaded models and the Supabase check.
Press `Ctrl+C` to stop: the API stops first, then every worker, and local cameras are marked offline.
Loading and warming up the models takes about 20 s; wait for the `ready:` lines before streaming.
Always start it with `.venv\Scripts\python`, and restart it after pulling new code.

The terminal shows every phone frame as it is read:

```
10:59:43 [entrance] phone live: reading live-frames/epcet/entrance.jpg
10:59:48 [entrance] frame 720x1280 216 KB | OCR 'AP04 AK 3850' 0.94 -> AP04AK3850 (valid) | vote 1/3
10:59:49 [entrance] frame 720x1280 271 KB | OCR 'AP04 AK 3850' 0.98 -> AP04AK3850 (valid) | vote 2/3
10:59:50 [entrance] frame 720x1280 192 KB | OCR 'AP04 AK 3850' 0.98 -> AP04AK3850 (valid) | vote 3/3
10:59:50 [entrance] EVENT open_session | plate AP04AK3850 | event 74efc853
10:59:51 [entrance] frame 720x1280 198 KB | OCR 'AP04 AK 3850' 0.97 -> AP04AK3850 (valid) | vote cooldown
11:00:37 [slots] frame 720x1280 261 KB | 1 vehicles (obb 0.83 A1) | in bays: A1 | CPU coco 31 ms + obb 15 ms @320 = 46 ms | saved: A1->occupied
```

`waiting for phone ...` means that role's heartbeat is off or older than 10 s: on the phone, pick the matching
mode (Entry Camera = `entrance`) and press **Start streaming**. Webcams log only frames with plate text
(gates) or bay changes (slots). Errors are printed as `ERROR ...` and shown on `/health`.

## 3. Choose the camera for each role

Set these in `backend\.env` (default `mobile` for all three):

| Value | Camera |
|---|---|
| `mobile` | The phone. Open the admin dashboard on the phone, pick Entrance / Slots / Exit, press **Start streaming**. The backend reads `live-frames/<facility>/<role>.jpg` while that role's heartbeat is fresh (≤ 10 s). |
| `0` | Laptop built-in webcam |
| `1` | External USB webcam |

```
SLOTS_SOURCE=mobile
ENTRANCE_SOURCE=0
EXIT_SOURCE=1
```

Examples:

- Phone for everything (default): leave all three as `mobile`. The phone streams one role at a time.
- Laptop webcam watches the bays, phone at the gate: `SLOTS_SOURCE=0`, `ENTRANCE_SOURCE=mobile`.
- Laptop webcam at the entrance, USB webcam at the exit: `ENTRANCE_SOURCE=0`, `EXIT_SOURCE=1`.

Two roles may use the same index; they share one camera. For local cameras the backend writes
`camera_heartbeats` itself (`webcam` for 0, `usb` for 1). For `mobile` the phone writes its own heartbeat,
so a phone that stops streaming goes stale and customers see `unknown`, never an old `available`. When the slots worker
sees a live slot camera go silent for over 10 s, it also sets the stored bays to `unknown`, once.

## 4. Test an image without a camera

Dry run (shows what would happen, writes nothing):

```powershell
curl.exe -F "file=@C:\path\to\car.jpg" http://127.0.0.1:8000/api/v1/test-frame/entrance
```

`{role}` is `slots`, `entrance` or `exit`. Add `?commit=true` to an entrance/exit test to really open or close a
session (one frame skips the 3-read vote, so use it only for testing). Slot tests never write.

## 5. Auto-detect the 10 bay polygons

**From the admin dashboard (phone or laptop):** Camera → *Slot Monitoring* → **Auto-Detect Slots**. The page uploads
the current frame to `live-frames/epcet/slots.jpg` and a small request file `live-frames/epcet/detect_slots_request.json`
(no new tables). About once a second the slots worker looks for that file, deletes it, runs `detect_slot_polygons()` and,
if the result is clean, writes all 10 `slots.polygon` rows. The editor receives them over Realtime and you can still drag
any corner. If nothing comes back within 8 s, the page says so: use **Auto-Place 2×5 Grid** or drag corners by hand.

```
11:02:14 [slots] AUTO-DETECT requested at 2026-12-07T05:32:13.901Z: analysing live-frames/epcet/slots.jpg
11:02:14 [slots] AUTO-DETECT ok: saved 10 bay polygons to slots.polygon | A1(0.08,0.06) A2(0.08,0.24) ...
11:05:40 [slots] AUTO-DETECT failed: Could not detect clear bay lines — use manual grid or drag corners (polygons unchanged)
```

- An **empty** lot is safest. Some parked cars are fine, but the first and last divider of both rows must be visible;
  one hidden divider per row is placed halfway between its neighbours. With cars parked in an oblique view about 1 in 10
  test views came out loose, so use an empty lot there.
- A clean result is saved and used **at once**. Look at the bays in the editor straight away; drag corners and Save to correct.
- The backend must be running (`backend\run.py`); a request left over from before it started is deleted, never run.
- With `SLOTS_SOURCE=0` or `1` the worker analyses its **own** webcam frame, so the bays match the camera that judges them.
- What it looks for, from any camera angle: row A on the left and row B on the right of a driving lane, each with 6
  bright (white or yellow) divider lines (5 bays, 1 at the far end) and, unless seen straight from above, a painted
  line along at least one long side. Anything less clean returns `{"ok": false, "reason": "Could not detect clear bay lines — use manual grid or
  drag corners"}` and changes nothing.
- The request file is uploaded with the label `image/jpeg` because the `live-frames` bucket only accepts that type;
  the backend reads it as JSON.

**From the API (dry run, writes nothing):**

```powershell
curl.exe -X POST -F "file=@C:\path\to\lot.jpg" http://127.0.0.1:8000/api/v1/auto-detect-slots
```

Without `-F file=...` it uses the newest `live-frames/epcet/slots.jpg`. Add `?commit=true` to save a clean result to
`slots.polygon`.

## 6. Tests and lint

```powershell
.venv\Scripts\python -m pytest backend\tests -q
```

```powershell
.venv\Scripts\ruff check backend
```

171 tests; the 19 real-image tests skip themselves without the photos in `data\test_slots\` or the `models\*.pt` weights they need.

## 7. Slot-detector experiment (optional)

```powershell
.venv\Scripts\python backend\scripts\train_slot_detector.py
```

Builds `data\train_mall\` (40 augmented pictures from `mall_empty.jpg` and `mall_five_cars.jpg`), fine-tunes `yolo26n.pt`
for 15 epochs on the CPU (about 2 minutes), saves `models\slot_mall_exp.pt` and prints a comparison on the five test photos.
Add `prepare`, `train` or `benchmark` to run one step. Everything it writes is git-ignored; the live weights are only read.

| Detector | Exact photos | Bays right | False positives | CPU per frame |
|---|---|---|---|---|
| Live `SlotDetector` (`yolo26n` + `yolo26n-obb`) | 5 / 5 | 50 / 50 | 0 | about 35 ms |
| `slot_mall_exp` alone | 4 / 5 (misses all 3 cars seen from straight above, as plain `yolo26n` alone does) | 47 / 50 | 0 | about 23 ms |
| `slot_mall_exp` + `yolo26n-obb` | 5 / 5 | 50 / 50 | 0 | about 36 ms |

The mall photos are its training data, so this does not show that it generalizes, and it beats the live detector nowhere.
It therefore stays off. To try it on the slot camera only, set `SLOT_WEIGHTS=slot_mall_exp.pt` in `backend\.env`.

## 8. Local Backend URL (optional)

On the computer that runs the backend, type `http://127.0.0.1:8000` into *Camera → Local Backend URL*. The page then POSTs
each JPEG to `/api/v1/ingest/<role>` with the operator's sign-in token (checked with Supabase, cached for 5 minutes), and the
frame goes straight to that role's worker. Empty field, wrong address or no answer: Supabase Storage is used as before.
The API listens on this computer only. If you publish it under your own `https://` address, only the ingest endpoint answers
there; every other one returns 404. Set `ADMIN_ORIGIN` if the admin site is not on `*.vercel.app`.

## Rules the backend enforces

- **Time:** stored as UTC ISO-8601; `duration_seconds = max(0, int((exit_at - entry_at).total_seconds()))`, correct across midnight. Shown to humans in `Asia/Kolkata`.
- **Plates:** uppercase, no spaces/hyphens; a leading `IND` is removed only if the rest is a valid state or BH plate. `O`/`0` and `I`/`1` are never swapped. An invalid format or OCR confidence below 0.75 goes to `review_items` (`low_confidence_or_invalid_plate`).
- **Entry:** an existing active session for the plate → review (`duplicate_active_session`); otherwise a new `active` session.
- **Exit:** no active session → review (`unmatched_exit`); otherwise the session is closed with `exit_at` and `duration_seconds`.
- **Idempotent:** every event has a deterministic `event_uuid`; retrying it never creates a second row.
- **Slots:** a bay turns `occupied` after 2 occupied frames in a row, `available` after 3 empty ones, each spanning at least 0.4 s
  (`SLOT_OCCUPY_FRAMES`, `SLOT_VACATE_FRAMES`); changed bays are written in one request; `updated_at` is set by the database clock.
- **Slot cameras, any angle:** every frame goes through both COCO `yolo26n.pt` (cars seen from the side, e.g. angled CCTV)
  and `yolo26n-obb.pt` (`small`/`large vehicle` seen from straight above, where COCO finds nothing). The OBB input size
  is chosen from the bay polygons so a bay is about 80 px for the model. Duplicates are merged (the more confident one is
  kept; a COCO box spanning two overhead cars is dropped).
- **Which bay:** a vehicle's footprint must overlap the bay. For overhead boxes the footprint is the rotated box itself; for an
  angled COCO box it is a band 20-75 % of a bay depth above the box bottom, because the roof leans over the bay behind and the
  lowest edge over the bay in front. Measuring in bay depths makes it fit both a high camera and a low garage camera. The best bay needs at least 25 % of the footprint; a second bay is also marked only when the car really stands 40 %
  in it.
- **Gate:** a plate needs 3 agreeing reads (`PLATE_AGREE`); text with fewer than two digits is a sign and ignored; the same plate (and reads 1-2 characters away from it) is then ignored for 15 s; reads that never agree go to review. A failed Supabase write is retried with the same `event_uuid`.
