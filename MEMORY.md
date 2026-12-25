# Park Assist: current state (handover)

Updated 2026-12-25. Rules and architecture: `CLAUDE.md`. Public overview and setup: `README.md`.

## Done and on `main` (Vercel auto-deploys both sites from `main`)
- Backend, both sites and all UI polish are complete. 171/171 pytest pass, `ruff check backend` is clean.
- **Final cleanup and bug hunt (2026-12-25).** `vision.py` split into `frames.py`, `occupancy.py`, `overhead_finder.py`,
  `plates.py`; long functions in both bay finders broken up. Bay detection and occupancy are identical to the old code on 548
  comparison cases. Web fixes: no frozen camera uploads, no camera left running, time limits on uploads and heartbeats,
  Free slots `—` instead of a false 0 while bays are unknown, "Full" only when every bay is known, reload after a reconnect.
  Checked in headless Chrome with a fake camera and a fake Supabase, at 1440×900, 390×844 and 844×390.
- **Live slot detector:** exact on all 5 local photos (50/50 bays, 0 false positives, ~35 ms/frame). `footprint()` in
  `occupancy.py` measures the ground band in bay depths, which fits high and low cameras. The trained `slot_mall_exp.pt` brought
  no gain, so it is NOT the default (opt in with `SLOT_WEIGHTS`, slot camera only).
- **Latency,** camera to portals: slots 3.4/3.9 s over Supabase, 1.7/1.6 s with the Local Backend URL; gate 6.1 s / 2.3 s
  (`backend/scripts/benchmark_latency.py`: real workers, simulated network). Overlapped ETag looks at the Storage URL with a
  unique `?t=`; one batched upsert for changed bays; OCR input capped at 736 px and skipped for unchanged frames.
- **Multi-angle Auto-Detect:** worst corner error `empty_lot` 7 px, `three_cars` 8 px, `angled_three_cars` 15 px, `mall_empty`
  10 px, 0.3-1.3 s on the laptop CPU. `mall_five_cars` is refused (cars hide the far end lines). 440/440 warps of `empty_lot`
  within 6 px; 0 of 211 pictures that show no whole lot accepted.
- **Known weak spot: oblique view WITH parked cars.** Of 60 warps of `angled_three_cars`, 14 were refused and 7 accepted but
  loose (worst bay IoU 0.62-0.77, occupancy still right). Run Auto-Detect on an empty lot there. Refusing layouts with paint
  inside a bay was tried: it caught none of the 7 and cost good results.
- **Slot camera off → every bay `unknown`:** Stop writes it at once (`slotCameraStopped()`), silence over 10 s blanks the screen
  (`watchSlotCamera()`), and the slots worker resets the rows once (`reset_slots()`), skipping bays set by hand afterwards.
  After a quick Stop → Start the worker writes the bays again within ~3-6 s (`_rewrite_unknown()`).
- NOT yet verified on a real phone or against the live Supabase project (see Next).

## File map (each site also has `assets/favicon.svg`, `api/config.js`, `vercel.json`)
customer-web/
- `index.html` + `css/style.css`, `css/landing.css`, `css/hig.css`, `js/sound.js`, `js/landing.js` (loader, scroll story)
- `spaces.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `js/sound.js`, `js/spaces.js` (module), `js/supa.js`
  - ids: `liveChip`, `modeBanner`, views `v-near` / `v-slots` / `v-services` (shown with `.on`), `dirSearch`, `dirList`,
    `slArea`, `slAddr`, `slUpdated`, `cFree`, `cBusy`, `cUnknown`, `reco`, `recoSlot`, `recoText`, `lot`, `lotMsg`;
    tab bar `.tab[data-v]`.

admin-web/
- `index.html` + `css/style.css`, `css/landing.css`, `css/hig.css`, `js/landing.js`
- `login.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `js/login.js`, `js/supa.js`
  - ids: `loginForm` (keep `onsubmit="event.preventDefault()"`), `email`, `password`, `msg`, `submit`, `previewBtn`
- `dashboard.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `vendor/qrcode.js`, `js/sound.js`, `js/dashboard.js`
  - shell: `app`, `facSelect` (single EPCET option, no listener; kept as layout), `avatar`, `userName`, `userEmail`,
    `signOut`, `previewBar`, `toast`, tab bar `.tabbar .tab[data-view]` (parking | camera | sessions | review),
    panels `[data-panel]` (hidden attr), `[data-goto]` shortcuts, `[data-review-count]` badges.
  - dashboard: `dArea` (static label), `staleBanner`, `sInside`, `sFree`, `sToday`, `sOcc`, `aSlots` (`[data-bay]`),
    `slotMenu`, `smCode`, `ovMsg`, `ovSeg` (`[data-status]`), `queueOpen`, `hbPills` (camera rows), `qrBase`, `qr`,
    `qrUrl`, `qrWarn`, `qrDl`, `qrPrint`, `.qr-frame`.
  - camera: `modeSeg` (`[data-role]`), `stage`, `video`, `stageEmpty`, `polyLayer`, `recBadge`, `deviceSelect`, `openCam`,
    `closeCam`, `streamBtn`, `sStatus`, `sFrames`, `sLast`, `sRes`, `sTarget`, `directBox`, `directUrl`, `directState`,
    `polyPanel`, `autoDetect`, `autoGrid`, `resetPoly`, `savePoly`, `polyMsg`.
  - log: `logCard`, `sessSeg` (`[data-f]`), `sessSearch`, `sessCount`, `sessBody`.
  - review: `revSeg` (`[data-f]`), `reviewGrid` (`[data-id]`, `[data-plate]`, `[data-note]`, `[data-act]`).

backend/: `run.py`, `main.py`, `rules.py`, `db.py`, `vision.py`, `frames.py`, `occupancy.py`, `overhead_finder.py`,
`bay_finder.py`, `plates.py`, `scripts/`, `tests/`, `requirements*.txt`, `ruff.toml`, `.env.example`.

## Gotchas
- With the backend off, a camera that drops without Stop leaves old statuses in `slots`: both sites hide them while the
  heartbeat is stale, but they show again when the camera returns, until the worker reports.
- `isFresh` compares the server's heartbeat time with the device clock: a phone whose clock runs slow can show old bays as live.
- Backend review codes: `low_confidence_or_invalid_plate`, `duplicate_active_session`, `unmatched_exit`, `exit_before_entry`. The
  localhost preview seeds older demo codes; `REASONS` and the `.r-*` chips cover both sets.
- Restart `backend/run.py` after every pull. Local test photos live in git-ignored `data/test_slots/`; tests skip without them.
- A stored frame older than 10 s (server clock) is ignored. OCR text with fewer than two digits is a sign, not a plate.
- Low cameras: a car in front can hide the bottom of the car behind, which then counts for the next bay. A higher camera avoids it.
- Auto-Detect: the first and last divider of both rows must be visible, plus a painted rail on one long side of each row (not
  needed straight from above). One hidden divider per row is placed halfway (off by up to ~0.2 bay). Bad polygons → bad occupancy.
- Auto-Detect numbers from the far end: in the mall photos A1-A5 = painted 05, 04, 03, 02, 1 and B1-B5 = 10, 09, 08, 07, 06.
- iPhone portrait streams 720×1280; stream and Auto-Detect both use the centered 16:9 crop (`crop16x9`/`drawCropped`).
- Her `.view`, `.toast`, `.demo-banner` show via classes (`.on`, `.show`, `body.demo`), not the `hidden` attribute. Her CSS
  scrolls smoothly: measure layout with `scrollTo({ behavior: 'instant' })`.
- Entrance QR needs the public site address typed once (`localStorage` `pa-public-site`). No GPS, distances or Maps by design.
- `.plate .ind` and `.sound-toggle` in admin `style.css` are unused there but kept so the file stays identical. The accent is
  `#FFEC00` via `hig.css`; ~20 old `#f5b400` literals remain on purpose (changing them is a visible change).

## Next (verification only; no UI work pending)
1. Restart `backend/run.py`. On a real phone open `dashboard.html#camera`, stream Slot Monitoring in portrait, confirm that
   `live-frames/epcet/slots.jpg` matches the viewfinder, drag a corner by touch, Save, and time both upload paths.
2. Re-run Auto-Detect (empty lot) or Auto-Place 2×5 and Save: polygons saved before `59c3055` on a portrait stream are stale.
3. Smoke-test the live sites against Supabase: Stop turns dashboard and customer map Unknown at once, 10 s of silence does too,
   operator login/logout, override, review resolve (check the reason labels on real items).
