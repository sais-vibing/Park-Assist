"""One command to run Park Assist:  python run.py

Starts, in this one process:
  * HTTP  :8000  - driver map (QR code target). No certificate warning.
  * HTTPS :8443  - phone camera page. Phones only allow camera access over HTTPS.
and, as separate helper processes, the three AI workers (slots, entrance, exit).

Options:
  --no-workers               server only (no AI)
  --slots-source SPEC        default buffer:slots     (the phone's "Slot Monitoring" mode)
  --entrance-source SPEC     default buffer:entrance
  --exit-source SPEC         default buffer:exit
  SPEC can also be file:clip.mp4, webcam:0, or an rtsp:// / http:// camera URL.
"""

import argparse
import importlib.util
import os
import secrets
import subprocess
import sys
import threading

import qrcode
import uvicorn

from app import certs
from app.main import ROOT, Settings, app, init_state

HTTP_PORT, HTTPS_PORT = 8000, 8443


def ensure_env_file() -> None:
    """First run: create .env with a random worker token (the file is git-ignored)."""
    env = ROOT / ".env"
    if not env.exists():
        env.write_text(f"PARK_ASSIST_WORKER_TOKEN={secrets.token_urlsafe(24)}\n")
        print("Created .env with a new random worker token.")


def show_qr(url: str) -> None:
    """Save a printable QR PNG for drivers, and show one in the terminal if possible."""
    qr = qrcode.QRCode(border=2)
    qr.add_data(url)
    png = ROOT / "data" / "driver_map_qr.png"
    png.parent.mkdir(exist_ok=True)
    qr.make_image().save(png)
    print(f"  QR code image for drivers: {png}")
    try:
        qr.print_ascii(invert=True)
    except UnicodeEncodeError:
        pass  # old Windows console; the PNG above still works


class WorkerSupervisor:
    """Starts the worker programs, restarts any that crash, stops them all on exit."""

    def __init__(self, commands: dict[str, list[str]], token: str):
        self.commands = commands
        self.env = {**os.environ, "PARK_ASSIST_WORKER_TOKEN": token}  # token never on the command line
        self.procs: dict[str, subprocess.Popen] = {}
        self._stop = threading.Event()

    def _spawn(self, name: str) -> None:
        # Own process group on Windows: Ctrl+C then reaches only run.py, which stops workers itself.
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        self.procs[name] = subprocess.Popen(
            [sys.executable, "-m", *self.commands[name]], cwd=ROOT, env=self.env, creationflags=flags
        )

    def start(self) -> None:
        for name in self.commands:
            self._spawn(name)
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        while not self._stop.wait(5):
            for name, proc in list(self.procs.items()):
                if proc.poll() is not None and not self._stop.is_set():
                    print(f"[supervisor] worker '{name}' stopped (code {proc.returncode}); restarting")
                    self._spawn(name)

    def stop(self) -> None:
        self._stop.set()
        for proc in self.procs.values():
            proc.terminate()
        for proc in self.procs.values():
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def worker_commands(args: argparse.Namespace) -> dict[str, list[str]]:
    return {
        "slots": ["workers.slot_worker", "--source", args.slots_source],
        "entrance": ["workers.gate_worker", "--role", "entrance", "--source", args.entrance_source],
        "exit": ["workers.gate_worker", "--role", "exit", "--source", args.exit_source],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Park Assist (server + AI workers)")
    parser.add_argument("--no-workers", action="store_true", help="server only, no AI workers")
    parser.add_argument("--slots-source", default="buffer:slots")
    parser.add_argument("--entrance-source", default="buffer:entrance")
    parser.add_argument("--exit-source", default="buffer:exit")
    args = parser.parse_args()

    ensure_env_file()
    settings = Settings()
    lan_ip = certs.get_lan_ip()
    cert_file, key_file = certs.ensure_cert(lan_ip)

    # Set up the database and frame buffer BEFORE any server thread exists, so no request
    # can ever arrive early. (Both servers below therefore run with lifespan="off".)
    init_state(app)

    driver_url = f"http://{lan_ip}:{HTTP_PORT}/"
    token = settings.worker_token
    camera_url = f"https://{lan_ip}:{HTTPS_PORT}/camera?token={token}"
    calibrate_url = f"https://{lan_ip}:{HTTPS_PORT}/calibrate?token={token}"

    print("\n=== Park Assist is starting ===")
    if "onedrive" in str(ROOT).lower():
        print("WARNING: this folder is inside OneDrive. Move it out; sync can corrupt SQLite.")
    print(f"\n  Driver map (QR target):  {driver_url}")
    print(f"  Phone camera (HTTPS):    {camera_url}")
    print(f"  Bay calibrator (HTTPS):  {calibrate_url}")
    print("\n  On the phone: join the SAME Wi-Fi, open the camera link, tap 'Advanced' ->")
    print("  'Proceed' on the certificate warning (one time), then pick a mode and Start.")
    print("  Phone cannot connect? Allow Python through Windows Firewall (Private networks).")
    print("  The links contain the secret token - do not share or post them.\n")
    show_qr(driver_url)

    supervisor = None
    if args.no_workers:
        print("\nWorkers off (--no-workers): server only.")
    elif importlib.util.find_spec("ultralytics") is None or importlib.util.find_spec("fast_alpr") is None:
        print("\nAI packages not installed, so no workers. Run: pip install -r requirements-ai.txt")
    else:
        supervisor = WorkerSupervisor(worker_commands(args), token)
        supervisor.start()
        print("\nWorkers started: slots, entrance, exit (first start downloads models; be patient).")

    https = uvicorn.Server(
        uvicorn.Config(
            app, host="0.0.0.0", port=HTTPS_PORT, ssl_certfile=str(cert_file),
            ssl_keyfile=str(key_file), lifespan="off", log_level="warning",
        )
    )
    helper = threading.Thread(target=https.run, daemon=True)
    helper.start()

    http = uvicorn.Server(
        uvicorn.Config(app, host="0.0.0.0", port=HTTP_PORT, lifespan="off", log_level="info")
    )
    try:
        http.run()  # blocks until Ctrl+C
    finally:
        print("\nShutting down...")
        if supervisor:
            supervisor.stop()
        https.should_exit = True
        helper.join(timeout=5)


if __name__ == "__main__":
    main()
