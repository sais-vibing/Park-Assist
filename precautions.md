# Precautions

- **Never commit:** `.env`, `data/` (SQLite + WAL files, certs, QR png), model files, raw videos, real plate photos.
- **OneDrive:** never keep the repo, `.venv` or the SQLite file inside OneDrive; sync corrupts WAL files.
- **Worker token:** `run.py` creates a random one in `.env`. The phone camera link contains it. Do not share or screenshot the link. Dev default `dev-worker-token` exists only for tests.
- **LAN exposure:** the servers listen on all interfaces. Use trusted Wi-Fi only. The driver map is public by design; everything else needs the token.
- **Self-signed cert:** phones show a one-time warning. It regenerates automatically if the laptop's Wi-Fi IP changes.
- **Never guess plates:** unreadable/invalid -> Review Queue. Do not add O/0 or I/1 "fixes".
- **Stale data:** if the slot camera is silent for >10 s, show `unknown`, never the last known state.
- **Privacy:** plates and camera frames are internal; the public API must stay plate-free.
