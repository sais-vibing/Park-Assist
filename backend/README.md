# backend/ (Step 3, not built yet)

This folder is a placeholder. In Step 3 it becomes a small **Python FastAPI** service that:

1. Downloads the newest JPEG per camera role from the private Supabase bucket `live-frames`
   (`epcet/entrance.jpg`, `epcet/slots.jpg`, `epcet/exit.jpg`), using the **service-role key from `.env`**
   (never committed, never sent to a browser).
2. Runs **OpenCV** + **Ultralytics YOLO** on the slot frame and checks each bay polygon from `slots.polygon`,
   then writes `slots.status` and touches `camera_heartbeats`.
3. Runs **PaddleOCR** on entry/exit frames, normalizes the plate (uppercase, no spaces/hyphens, never swap O/0 or I/1),
   and opens/closes `parking_sessions` with a unique `event_uuid` (retries change nothing).
4. Sends anything uncertain (unreadable, invalid, duplicate entry, unmatched exit) to `review_items`,
   with the plate crop uploaded to the private `plate-crops` bucket.

No AI packages are installed in Step 1. Nothing here runs yet.
