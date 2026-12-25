# Park Assist: current state (handover)

Updated 2026-12-25. Rules and architecture: `CLAUDE.md`. Public overview and setup: `README.md`.

## Done and on `main` (Vercel auto-deploys both sites from `main`)
- Backend complete: FastAPI + YOLO (`yolo26n.pt`, `yolo26n-obb.pt`) + PaddleOCR English. 60/60 pytest pass and
  `ruff check backend` is clean (re-run 2026-12-21 after the cleanup).
- `560bdf2` Teammate's vanilla UI on both sites, wired to live Supabase (her demo export stays in git-ignored
  `data/teammate_ui/`). `8ddd763` no Directions/Maps links. `59c3055` WYSIWYG 16:9 camera crop + phone Camera tab.
  `1cc4d8c` Apple-HIG layout pass (`css/hig.css`).
- `b9be69d` All UI polish and the repo cleanup are complete (dead CSS/JS out, review reason codes fixed, README rewrite).
- **Mall-garage camera + training experiment (2026-12-25).** `footprint()` in `vision.py` now measures the ground band in
  bay depths, not box heights: on the low garage camera the old band put the cars in 02/04 into 03/05 and lost 10. The
  live detector is now exact on all 5 local photos (50/50 bays, 0 false positives, ~35 ms/frame).
  `backend/scripts/train_slot_detector.py` builds `data/train_mall/`, trains `models/slot_mall_exp.pt` (15 CPU epochs) and
  prints the benchmark: 4/5 photos alone (misses straight-down cars, like plain `yolo26n`), 5/5 with OBB. No gain, so it is NOT the default;
  opt in for the slot camera only with `SLOT_WEIGHTS=slot_mall_exp.pt` in `backend/.env`.
- **Latency pass (2026-12-25).** Measured, camera to portals: slots 9.7/13.5 s → 3.4/3.9 s over Supabase, 1.7/1.6 s direct;
  gate 11.3 s → 6.1 s / 2.3 s (`backend/scripts/benchmark_latency.py`: real workers, simulated network). Causes were 3-5 slow
  frames in a row, 1280 px uploads, waiting for heartbeats, serial lookups in the frame loop, full-resolution OCR.
  Now: overlapped ETag looks at the authenticated Storage URL with a unique `?t=`; one batched upsert for changed bays;
  2 occupied / 3 empty frames spanning ≥ 0.4 s; OCR input capped at 736 px and skipped for unchanged frames; optional
  Fast Direct push (`/api/v1/ingest/{role}`). Env: `SLOT_OCCUPY_FRAMES`, `SLOT_VACATE_FRAMES`, `PLATE_AGREE`, `ADMIN_ORIGIN`.
- **Multi-angle Auto-Detect (2026-12-25).** New `backend/bay_finder.py` behind `detect_slot_polygons()`: overhead, garage and
  oblique views. Photos, worst corner error: `empty_lot` 7 px, `three_cars` 8 px, `angled_three_cars` 15 px, `mall_empty` 10 px,
  0.3-1.3 s on the laptop CPU. `mall_five_cars` is refused: cars in 04 and 10 hide the far end lines.
  Auto-detected polygons give exact occupancy (0 and `A2 A4 B3` on the lot and the angled view; 0 and 02 04 06 08 10 in the mall).
  440/440 camera warps of `empty_lot` (pitch 0-55°, yaw ±35°, roll -12 to 8°) within 6 px; 0 of 211 non-lot or partial
  pictures accepted by the new search. 151/151 pytest, ruff clean.
- **Known weak spot: oblique view WITH parked cars.** 60 further warps of `angled_three_cars`: 39 tight, 14 refused, 7 accepted
  but loose (worst bay IoU 0.62-0.77: a hidden divider guessed off, or a row edge on the kerb). None of the 7 changed the
  occupancy. For an oblique camera run Auto-Detect on an empty lot. Refusing layouts with paint inside a bay was tried: it
  caught none of the 7 and cost good results.
- **Slot camera off → every bay `unknown` in the admin dashboard (2026-12-25).** Stop writes it at once (`slotCameraStopped()`);
  silence over 10 s blanks the screen (`watchSlotCamera()`), and the slots worker resets the rows once (`reset_slots()`).
  Free slots and Occupancy show a grey `—` while no bay is known. The worker's reset skips bays written after the camera was gone
  (`updated_at`, database clock), so taps by hand survive. After a quick Stop → Start the worker finds the `unknown` rows and
  writes them again within ~3-6 s (`_rewrite_unknown()`). 159/159 pytest, ruff clean. Checked in the browser in preview mode
  and against an in-memory fake Supabase, not yet against the live project.
- NOT yet verified on a real phone or against the live Supabase project (see Next).

## File map
customer-web/
- `index.html` + `css/style.css`, `css/landing.css`, `css/hig.css`, `js/sound.js`, `js/landing.js` (loader, scroll story)
- `spaces.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `js/sound.js`, `js/spaces.js` (module), `js/supa.js`
  - ids: `liveChip`, `modeBanner`, views `v-near` / `v-slots` / `v-services` (shown with `.on`), `dirSearch`, `dirList`,
    `slArea`, `slAddr`, `slUpdated`, `cFree`, `cBusy`, `cUnknown`, `reco`, `recoSlot`, `recoText`, `lot`, `lotMsg`;
    tab bar `.tab[data-v]`.
- `assets/favicon.svg`, `api/config.js`, `vercel.json`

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
  - camera: `modeSeg` (`[data-role]`), `stage`, `video`, `stageEmpty`, `polyLayer`, `recBadge`, `deviceSelect`,
    `openCam`, `closeCam`, `streamBtn`, `sStatus`, `sFrames`, `sLast`, `sRes`, `sTarget`, `polyPanel`, `autoDetect`,
    `autoGrid`, `resetPoly`, `savePoly`, `polyMsg`.
  - log: `logCard`, `sessSeg` (`[data-f]`), `sessSearch`, `sessCount`, `sessBody`.
  - review: `revSeg` (`[data-f]`), `reviewGrid` (`[data-id]`, `[data-plate]`, `[data-note]`, `[data-act]`).
- `assets/favicon.svg`, `api/config.js`, `vercel.json`

backend/: `run.py`, `main.py`, `rules.py`, `db.py`, `vision.py`, `bay_finder.py`, `scripts/`, `tests/`, `requirements.txt`,
`requirements-dev.txt` (pytest, ruff), `ruff.toml`, `.env.example`.

## Gotchas
- With the backend off, a camera that drops without Stop leaves old statuses in `slots`: both sites hide them while the
  heartbeat is stale, but they show again when the camera returns, until the worker reports.
- `live-frames` bucket only accepts `image/jpeg`: the Auto-Detect request JSON is uploaded with JPEG MIME on purpose.
- Review reason codes written by the backend: `low_confidence_or_invalid_plate`, `duplicate_active_session`,
  `unmatched_exit`, `exit_before_entry`. The localhost preview seeds older demo codes (`unreadable`, `invalid_plate`,
  `duplicate_entry`, `conflict`); `REASONS` and the `.r-*` chips cover both sets.
- Restart `backend/run.py` after every pull: an old backend waits for heartbeats (now every 3 s) to notice a new frame.
- Floor of the Supabase path from this laptop: round trip ~0.2 s, fresh download ~1 s, write → Realtime ~0.66 s (region?).
- A stored frame older than 10 s (server clock) is ignored even if the heartbeat is fresh. OCR text with fewer than two
  digits is treated as a sign, not a plate.
- Low cameras: a car parked in front can hide the bottom of the car behind, which then counts for the next bay (seen in a
  crude cut-and-paste full garage: 02 read as 03 with 1 taken). Needs a real full-garage photo; a higher camera avoids it.
- Local test photos live in `data/test_slots/` (5 files, git-ignored); tests skip per missing photo.
- Overhead OBB detection scales from the bay polygons; bad polygons → bad occupancy.
- Auto-Detect tolerates some parked cars, but the first and last divider of both rows must be visible; an empty lot is safest.
  At most one hidden divider per row is inferred (halfway, so off by up to ~0.2 bay if the paint is uneven). It also needs a
  painted rail on one long side of each row. The older fast path still accepts
  straight-down lots with 6-8 bays per row. `empty_lot` itself no longer ends on the fast path (its rails are slightly slanted,
  the new search follows them: 20 px → 7 px, but ~0.4 s instead of ~0.05 s).
- Auto-Detect numbers from the far end: in the mall photos A1-A5 = painted 05, 04, 03, 02, 1 and B1-B5 = 10, 09, 08, 07, 06.
- iPhone portrait streams 720×1280; the 16:9 viewfinder is matched by a centered 16:9 crop on the stream AND the
  Auto-Detect canvas (`crop16x9`/`drawCropped`). Polygons saved before `59c3055` on a portrait stream are stale.
- Her `.view`, `.toast`, `.demo-banner` show via classes (`.on`, `.show`, `body.demo`), not the `hidden` attribute.
- Her CSS sets `html { scroll-behavior: smooth }`; measure with `scrollTo({ behavior: 'instant' })`.
- Entrance QR needs the public site address typed once (`localStorage` key `pa-public-site`).
- Facilities have no coordinates and customer `vercel.json` blocks geolocation: no GPS / distances / Maps.
- `style.css`, `sound.js`, `api/config.js` are byte-identical in both sites; `.plate .ind` and `.sound-toggle` in admin
  `style.css` are unused there but kept for that parity. The accent is `#FFEC00` via `hig.css` (overrides `style.css`
  `--amber: #f5b400`); ~20 old `#f5b400` literals remain on purpose (changing them is a visible change).
- Playwright MCP is not connected; the built-in browser pane was used for all visual checks.

## Next (verification only; no UI work pending)
0. Restart `backend/run.py`, then time a real phone on both paths (Camera tab shows KB and ms per upload).
1. Real phone: open `dashboard.html#camera` (Slot Monitoring), stream from an iPhone in portrait, confirm the uploaded
   `live-frames/epcet/slots.jpg` matches the viewfinder, drag a corner by touch, Save.
2. Re-run Auto-Detect (empty lot is safest, any angle) or Auto-Place 2×5 and Save polygons (the crop changed in `59c3055`).
3. Smoke-test the live Vercel sites against Supabase: Stop on the phone turns the laptop dashboard and the customer map
   Unknown at once, customer map goes Unknown after 10 s of camera silence,
   operator login/logout, override, review resolve (check the new reason labels on real review items).
4. Known, localhost-only: at 1440×900 the preview banner pushes the bottom bay labels ~48 px below the fold on
   `spaces.html#slots/epcet`. Production has no banner, so no action is planned.
