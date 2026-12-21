# Park Assist: current state (handover)

Updated 2026-12-21. Rules and architecture: `CLAUDE.md`.

## Done and on `main` (Vercel auto-deploys both sites from `main`)
- Backend complete: FastAPI + YOLO (`yolo26n.pt`, `yolo26n-obb.pt`) + PaddleOCR English; 60 pytest tests passing
  (as of the backend session; not re-run since).
- `560bdf2` Teammate's vanilla UI integrated on both sites, wired to live Supabase (her demo `api.js`/`app.js`/`admin.js`
  are NOT shipped; her export lives in git-ignored `data/teammate_ui/`).
- `8ddd763` customer-web: "Directions" button and every Google Maps link removed; full-width "View slots" card action.
- `59c3055` admin-web Camera: fixed 16:9 viewfinder + identical centered 16:9 upload crop (WYSIWYG polygons),
  portrait layout with sticky viewfinder and dock clearance, landscape 62/38 split with dock in the top bar,
  `touch-action: none` handles with near-press grabbing.
- `1cc4d8c` Apple-HIG layout pass on every page/tab of both sites (`css/hig.css`), Dashboard slots 5+5,
  balanced bento, left-aligned QR card (URL ellipsis, no-wrap Download PNG), Log as its own tab.
- Verified in local preview only (sample data): 1440×900, 390×844, 844×390 (admin Camera/Dashboard), 0 console
  errors, 0 404s, 0 horizontal overflow. NOT verified on a real phone or against the live Supabase project.

## File map
customer-web/
- `index.html` + `css/style.css`, `css/landing.css`, `css/hig.css`, `js/sound.js`, `js/landing.js` (loader, scroll story)
- `spaces.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `js/sound.js`, `js/spaces.js` (module), `js/supa.js`
  - ids: `liveChip`, `modeBanner`, views `v-near` / `v-slots` / `v-services` (shown with `.on`), `dirSearch`, `dirList`,
    `slArea`, `slAddr`, `slUpdated`, `cFree`, `cBusy`, `cUnknown`, `reco`, `recoSlot`, `recoText`, `lot`, `lotMsg`,
    `toast`; tab bar `.tab[data-v]`.
- `js/car.js` (unused, kept by convention), `assets/`, `api/config.js`, `vercel.json`

admin-web/
- `index.html` + `css/style.css`, `css/landing.css`, `css/hig.css`, `js/landing.js`
- `login.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `js/login.js`, `js/supa.js`
  - ids: `loginForm` (keep `onsubmit="event.preventDefault()"`), `email`, `password`, `msg`, `submit`, `previewBtn`
- `dashboard.html` + `css/style.css`, `css/app.css`, `css/hig.css`, `vendor/qrcode.js`, `js/sound.js`, `js/dashboard.js`
  - shell: `app`, `facSelect`, `avatar`, `userName`, `userEmail`, `signOut`, `previewBar`, `toast`,
    tab bar `.tabbar .tab[data-view]` (parking | camera | sessions | review), panels `[data-panel]` (hidden attr),
    `[data-goto]` shortcuts, `[data-review-count]` badges.
  - dashboard: `dArea`, `staleBanner`, `sInside`, `sFree`, `sToday`, `sOcc`, `aSlots` (`[data-bay]`), `slotMenu`,
    `smCode`, `ovMsg`, `ovSeg` (`[data-status]`), `queueOpen`, `hbPills` (camera rows), `qrBase`, `qr`, `qrUrl`,
    `qrWarn`, `qrDl`, `qrPrint`, `.qr-frame`.
  - camera: `modeSeg` (`[data-role]`), `stage`, `video`, `stageEmpty`, `polyLayer`, `recBadge`, `deviceSelect`,
    `openCam`, `closeCam`, `streamBtn`, `sStatus`, `sFrames`, `sLast`, `sRes`, `sTarget`, `polyPanel`, `autoDetect`,
    `autoGrid`, `resetPoly`, `savePoly`, `polyMsg`.
  - log: `sessSeg` (`[data-f]`), `sessSearch`, `sessCount`, `logCard`, `sessBody`.
  - review: `revSeg` (`[data-f]`), `reviewGrid` (`[data-id]`, `[data-plate]`, `[data-note]`, `[data-act]`).
- `js/car.js` (unused), `assets/`, `api/config.js`, `vercel.json`

## Gotchas
- `live-frames` bucket only accepts `image/jpeg`: the Auto-Detect request JSON is uploaded with JPEG MIME on purpose.
- Overhead OBB detection scales from the bay polygons; bad polygons → bad occupancy. Auto-Detect needs an empty lot.
- iPhone portrait camera streams 720×1280. The 16:9 viewfinder is matched by a centered 16:9 crop on BOTH the
  stream canvas and the Auto-Detect canvas (`crop16x9`/`drawCropped` in `dashboard.js`). Polygons saved before
  `59c3055` on a portrait stream refer to the old uncropped frame: re-run Auto-Detect/Auto-Place and Save.
- Her `.view`, `.toast`, `.demo-banner` show via classes (`.on`, `.show`, `body.demo`), not the `hidden` attribute.
- Her CSS sets `html { scroll-behavior: smooth }`; measure with `scrollTo({ behavior: 'instant' })`.
- Navigating to the same URL with only a hash change does not reload the page: force `location.reload()` in tests.
- The Entrance QR needs the public site address typed once (saved in `localStorage` key `pa-public-site`).
- Facilities have no coordinates and customer `vercel.json` blocks geolocation: no GPS / distances / Maps.
- Playwright MCP is not connected; the built-in browser pane was used for all visual checks.

## Next task (the three requested UI tasks are already done; see commits above)
1. Verify on a real phone: open `dashboard.html#camera` (Slot Monitoring), stream from an iPhone in portrait,
   confirm the uploaded `live-frames/epcet/slots.jpg` matches the viewfinder, drag a corner by touch, Save.
2. Re-run Auto-Detect (empty lot) or Auto-Place 2×5 and Save polygons, since the crop changed in `59c3055`.
3. Smoke-test the live Vercel sites against Supabase: customer map goes Unknown after 10 s of camera silence,
   operator login/logout, override, review resolve.
4. Optional polish: at 1440×900 the localhost preview banner pushes the bottom bay labels ~48 px below the fold
   on `spaces.html#slots/epcet` (production has no banner).
