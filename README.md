# Park Assist

A camera-only smart parking system for a small 10-bay lot (two facing rows, **A1–A5** and **B1–B5**).
Drivers scan a QR code and see which bays are free. A phone acts as the camera.

## How it works (2 minutes)

1. A **phone** (or any camera) watches the **entrance**, the **exit**, or the **10 bays**.
2. It sends its newest picture to the **server** a few times a second. The server keeps only the latest picture per camera.
3. Separate **AI workers** (Pass 2) read those pictures: plates at the gates, free/taken bays. They report results to the server.
4. The server stores results in a small **SQLite** file and applies the rules in one readable file, `app/rules.py`.
5. **Drivers** open the QR link and see the live bay map. They never see plate numbers.

If anything is unclear (a blurry plate, a car that "exits" without entering, a camera that went quiet), the system
**does not guess**. Plates go to a **Review Queue** for a human, and bays show **unknown**.

```
 Phone camera ──(JPEG, HTTPS :8443)──►┌──────────────────────────────┐
 (3 modes: entrance/slots/exit)       │  FastAPI server (app/main.py)│◄── Driver phone
                                      │  ┌────────────┐ ┌──────────┐ │    QR → http :8000
 AI worker (Pass 2) ◄─ latest frame ──│  │ newest JPEG│ │ SQLite   │ │    shows A1-A5 | B1-B5
   │  reads plates / bays             │  │ per camera │ │ (WAL)    │ │
   └─ POST gate events + heartbeat ──►│  └────────────┘ └──────────┘ │
                                      │  rules.py = every decision   │
                                      └──────────────────────────────┘
```

## Quick start (Windows, 3 steps)

```powershell
git clone https://github.com/sais-vibing/Park-Assist C:\dev\Park-Assist   # keep it OUT of OneDrive
cd C:\dev\Park-Assist; py -3.11 -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python run.py
```

That runs the server only. For the AI workers (plates + bays) also install the AI packages, then run again:

```powershell
.\.venv\Scripts\pip install -r requirements-ai.txt
.\.venv\Scripts\pip uninstall -y opencv-python    # only opencv-python-headless may stay (see precautions.md)
.\.venv\Scripts\pip install --force-reinstall --no-deps opencv-python-headless==5.1.0.95
.\.venv\Scripts\python run.py
```

`run.py` prints three links and a QR code:

* **Driver map** `http://<laptop-ip>:8000/` is what the QR code opens.
* **Phone camera** `https://<laptop-ip>:8443/camera?token=...` opens on the phone (same Wi-Fi). Tap *Advanced → Proceed* on the one-time
  certificate warning, pick a mode, tap **Start**. Phones only allow the camera over HTTPS, hence the second port.
* **Bay calibrator** `https://<laptop-ip>:8443/calibrate?token=...`: show the lot on the phone's *Slot Monitoring* mode, press
  **Refresh Snapshot**, **Auto-Place 2×5 Facing Grid**, drag the corners onto the painted bays, **Save Layout**.

By default the workers read the phone's pictures (`buffer:slots`, `buffer:entrance`, `buffer:exit`). Other sources:
`python run.py --slots-source webcam:0 --entrance-source rtsp://... --exit-source file:clip.mp4`, or `--no-workers` for the server only.

If the phone can't connect, allow Python through Windows Firewall on **Private** networks.

### Try the map without AI (simulate a worker)

```powershell
# the token is in .env
Invoke-RestMethod -Method Post http://localhost:8000/api/v1/internal/slots/heartbeat `
  -Headers @{"X-Worker-Token"="<token>"} -ContentType application/json `
  -Body '{"slots":{"A1":"occupied","A2":"available"}}'
```

Without a heartbeat in the last 10 seconds every bay honestly reads **unknown**. A real worker should report all 10 bays
in every heartbeat; a bay that is not reported for 10 seconds also falls back to **unknown**.

## Where things are

| File | What it does |
|---|---|
| `app/rules.py` | All business rules, pure Python (plates, durations, heartbeat staleness) |
| `app/database.py` | SQLite tables, seed data, and the two worker writes |
| `app/camera_buffer.py` | Newest JPEG per camera, in memory |
| `app/certs.py` | Local HTTPS certificate for the phone |
| `app/main.py` | The web routes (no AI inside) |
| `workers/sources.py` | One camera adapter: `buffer:`, `file:`, `webcam:`, `rtsp://` / `http://` |
| `workers/slot_worker.py` | YOLO26n finds vehicles; a debouncer decides which of the 10 bays are taken |
| `workers/gate_worker.py` | fast-alpr reads plates at the entrance/exit; 3 agreeing reads confirm a plate |
| `run.py` | One command to start the server and the workers |
| `web/index.html`, `web/camera.html`, `web/calibrate.html` | The three pages (plain HTML/CSS/JS) |
| `tests/` | `pytest` suite; run `pytest` |

Brand assets live in `docs/brand_kit/`. Working notes: `task_plan.md`, `progress.md`, `findings.md`, `precautions.md`. Rules for contributors: `CLAUDE.md`.

**Status:** Pass 1 (backend, driver map, phone camera) and Pass 2 (YOLO + fast-alpr workers, `/calibrate`) are done. Next: test with a real phone and real cars.
