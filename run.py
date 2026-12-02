"""One command to run Park Assist:  python run.py

Starts two servers in this one process (so they share the same camera frames):
  * HTTP  :8000  - driver map (QR code target). No certificate warning.
  * HTTPS :8443  - phone camera page. Phones only allow camera access over HTTPS.
"""

import secrets
import threading

import qrcode
import uvicorn

from app import certs
from app.main import ROOT, Settings, app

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


def main() -> None:
    ensure_env_file()
    settings = Settings()
    lan_ip = certs.get_lan_ip()
    cert_file, key_file = certs.ensure_cert(lan_ip)

    driver_url = f"http://{lan_ip}:{HTTP_PORT}/"
    camera_url = f"https://{lan_ip}:{HTTPS_PORT}/camera?token={settings.worker_token}"

    print("\n=== Park Assist is starting ===")
    if "onedrive" in str(ROOT).lower():
        print("WARNING: this folder is inside OneDrive. Move it out; sync can corrupt SQLite.")
    print(f"\n  Driver map (QR target):  {driver_url}")
    print(f"  Phone camera (HTTPS):    {camera_url}")
    print("\n  On the phone: join the SAME Wi-Fi, open the camera link, tap 'Advanced' ->")
    print("  'Proceed' on the certificate warning (one time), then pick a mode and Start.")
    print("  Phone cannot connect? Allow Python through Windows Firewall (Private networks).")
    print("  The camera link contains the secret token - do not share or post it.\n")
    show_qr(driver_url)

    # HTTPS server runs in a helper thread. Its lifespan is off because the HTTP
    # server (main thread) already sets up the shared app state and database.
    https = uvicorn.Server(
        uvicorn.Config(
            app, host="0.0.0.0", port=HTTPS_PORT, ssl_certfile=str(cert_file),
            ssl_keyfile=str(key_file), lifespan="off", log_level="warning",
        )
    )
    helper = threading.Thread(target=https.run, daemon=True)
    helper.start()

    http = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=HTTP_PORT, log_level="info"))
    try:
        http.run()  # blocks until Ctrl+C
    finally:
        https.should_exit = True
        helper.join(timeout=5)


if __name__ == "__main__":
    main()
