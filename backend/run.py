"""Single launcher: camera workers (slots, entrance, exit) + the API on http://127.0.0.1:8000.

    python backend/run.py

Camera sources come from backend/.env (SLOTS_SOURCE, ENTRANCE_SOURCE, EXIT_SOURCE):
'mobile' (default, the phone in the admin dashboard), 0 (laptop webcam) or 1 (USB webcam).
Ctrl+C stops the API, then every worker, and marks local cameras offline.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # flat backend/ imports from any folder

import uvicorn  # noqa: E402

import db  # noqa: E402
import main  # noqa: E402
import vision  # noqa: E402

HOST, PORT = "127.0.0.1", 8000


def _guarded(name: str, target, *args) -> None:
    """Run a worker; if it crashes, log it (it is also shown on /health) instead of killing the app."""
    try:
        target(*args)
    except Exception as err:  # noqa: BLE001
        print(f"[{name}] stopped with an error: {err}")


def start() -> None:
    # Supabase calls go through httpx; at INFO it would log every frame poll (3 roles x 1/s).
    logging.getLogger("httpx").setLevel(logging.WARNING)
    db.load_settings()  # loads backend/.env into the environment (camera sources, keys)
    store = db.ParkingStore()
    main.set_store(store)
    main.allow_admin_site()
    stop = threading.Event()
    workers = [
        threading.Thread(target=_guarded, args=("slots", vision.run_slots, store, stop), name="slots"),
        threading.Thread(target=_guarded, args=("entrance", vision.run_gate, "entrance", store, stop), name="entrance"),
        threading.Thread(target=_guarded, args=("exit", vision.run_gate, "exit", store, stop), name="exit"),
    ]
    for role in ("slots", "entrance", "exit"):
        print(f"[run] {role:<8} source = {vision.source_spec(role)}")
    for worker in workers:
        worker.start()

    # uvicorn runs in the main thread so it owns Ctrl+C; workers stop after it returns.
    server = uvicorn.Server(uvicorn.Config(main.app, host=HOST, port=PORT, log_level="info"))
    try:
        server.run()
    finally:
        print("[run] shutting down workers ...")
        stop.set()
        for worker in workers:
            worker.join(timeout=10)
        store.close()
        print("[run] stopped")


if __name__ == "__main__":
    start()
