# Precautions

- **Never commit:** `.env`, `data/` (SQLite + WAL files, certs, QR png), model files, raw videos, real plate photos.
- **OneDrive:** never keep the repo, `.venv` or the SQLite file inside OneDrive; sync corrupts WAL files.
- **Worker token:** `run.py` creates a random one in `.env`. The phone camera link contains it. Do not share or screenshot the link. Dev default `dev-worker-token` exists only for tests.
- **LAN exposure:** the servers listen on all interfaces. Use trusted Wi-Fi only. The driver map is public by design; everything else needs the token.
- **Self-signed cert:** phones show a one-time warning. It regenerates automatically if the laptop's Wi-Fi IP changes.
- **OpenCV rule (important):** only `opencv-python-headless` may ever be installed, NEVER `opencv-python`. Both provide the same `cv2` package and overwrite each other's files, which breaks imports in confusing ways. `ultralytics` (and some other packages) list `opencv-python` as a dependency, so after every `pip install -r requirements-ai.txt` run: `pip uninstall -y opencv-python` then `pip install --force-reinstall --no-deps opencv-python-headless==5.1.0.95`. Check with `pip list | findstr opencv` (exactly one line, `-headless`). `pip check` then reports "ultralytics requires opencv-python": expected and harmless.
- **Model files:** weights live in `models/` (git-ignored, including sub-folders). Never commit `.pt` / `.onnx`. `data/crops/` (plate photos) and `data/pending_events/` are also git-ignored. Real plate photos are personal data: keep them local.
- **Vehicle detector confidence 0.25:** a stray false "car" is harmless because it must also sit inside a bay outline for 3 frames in a row. Do not lower it further without re-testing.
- **Not yet tested on real footage.** The models were checked only for loading and speed, plus unit tests of the logic. Before trusting bay states or plates, test with the real phone/camera at its real angle, in daylight and at night (the vehicle detector ignores flat drawings of cars, so fake clips prove nothing).
- **Never guess plates:** unreadable/invalid -> Review Queue. Do not add O/0 or I/1 "fixes".
- **Stale data:** if the slot camera is silent for >10 s, show `unknown`, never the last known state.
- **Privacy:** plates and camera frames are internal; the public API must stay plate-free.
