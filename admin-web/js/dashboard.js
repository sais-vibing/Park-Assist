// Park Assist Operations dashboard.
// Views: Dashboard (stats, slot grid + manual override, vehicle log), Camera (3 modes + polygon editor), Review Queue.
// Every operator write goes through Supabase with the signed-in user's session (RLS: authenticated only).
import { connect, previewAllowed, PREVIEW_KEY, isFresh } from './supa.js';

const FAC = 'epcet';
const ROLES = { entrance: 'Entry', slots: 'Slots', exit: 'Exit' };
const QR_KEY = 'pa-public-site'; // localStorage: the public site address typed once for the entrance QR
const DIRECT_KEY = 'pa-direct-url'; // localStorage: optional Fast Direct URL of the backend (Camera tab)
const $ = (id) => document.getElementById(id);
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const normPlate = (p) => String(p || '').toUpperCase().replace(/[\s-]/g, ''); // never swaps O/0 or I/1

const S = {
  db: null, preview: false, user: null,
  slots: [], hb: {}, sessions: [], reviews: [],
  saved: {}, // slot id -> status as stored in Supabase (the tile can already show 'unknown', see blankSlots)
  slotsLive: null, // is the slot camera live? null until the first check
  view: 'parking', selected: null, sessFilter: 'active', revFilter: 'open',
  poly: {}, signed: {},
};

// ---------------- Formatting (stored UTC, shown IST) ----------------
const istFmt = new Intl.DateTimeFormat('en-IN', { timeZone: 'Asia/Kolkata', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: true });
const fmtIST = (iso) => (iso ? istFmt.format(new Date(iso)) : '—');
function fmtDur(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const p = (n) => String(n).padStart(2, '0');
  return h ? `${h}h ${p(m)}m ${p(s)}s` : `${m}m ${p(s)}s`;
}
const ago = (iso) => { const s = Math.round((Date.now() - Date.parse(iso)) / 1000); return s < 60 ? `${s}s` : `${Math.round(s / 60)}m`; };
let toastTimer;
function toast(text, err = false) {
  const t = $('toast');
  t.textContent = text; t.classList.toggle('err', err); t.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 3200);
}
const sound = (name) => { try { window.Sound?.[name]?.(); } catch { /* sound is optional */ } };

// ---------------- Data ----------------
async function loadSlots() {
  const { data, error } = await S.db.from('slots').select('*').eq('facility_id', FAC).order('row_label').order('position');
  if (error) throw error; S.slots = data; S.saved = Object.fromEntries(data.map((s) => [s.id, s.status]));
}
async function loadHeartbeats() {
  const { data, error } = await S.db.from('camera_heartbeats').select('*').eq('facility_id', FAC);
  if (error) throw error; S.hb = Object.fromEntries(data.map((r) => [r.role, r]));
}
async function loadSessions() {
  const { data, error } = await S.db.from('parking_sessions').select('*').eq('facility_id', FAC).order('entry_at', { ascending: false }).limit(500);
  if (error) throw error; S.sessions = data;
}
async function loadReviews() {
  const { data, error } = await S.db.from('review_items').select('*').eq('facility_id', FAC).order('created_at', { ascending: false }).limit(300);
  if (error) throw error; S.reviews = data;
}

// A Realtime event already carries the whole row: show it at once instead of asking for the table again (~0.5 s).
function merge(list, row) {
  const i = list.findIndex((r) => r.id === row.id);
  if (i >= 0) list[i] = row; else list.unshift(row); // lists are newest first
}
const debounced = {};
function later(key, fn) { clearTimeout(debounced[key]); debounced[key] = setTimeout(fn, 250); }

function subscribe() {
  S.db.channel('ops-live')
    .on('postgres_changes', { event: '*', schema: 'public', table: 'slots' }, ({ new: row }) => {
      if (!row?.id) return;
      const i = S.slots.findIndex((s) => s.id === row.id);
      const sameStatus = S.saved[row.id] === row.status; // a polygon write, not a new report about the bay
      S.saved[row.id] = row.status;
      if (detect.pending && i >= 0 && sameStatus) detectArrived(row);
      // While the camera is off, saving polygons must not bring an old 'free' or 'occupied' back.
      if (i >= 0) S.slots[i] = sameStatus && !S.slotsLive ? { ...row, status: S.slots[i].status } : row; else S.slots.push(row);
      renderParking();
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'camera_heartbeats' }, ({ new: row }) => {
      if (!row?.role) return;
      // The last "alive" can come back just after Stop was pressed here: it is older than the Stop.
      if (row.is_active && row.role === cam.endedRole && performance.now() < cam.endedUntil) return;
      S.hb[row.role] = row; renderHeartbeats();
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'parking_sessions' }, ({ new: row }) => {
      if (row?.id) { merge(S.sessions, row); renderSessions(); } else later('s', () => loadSessions().then(renderSessions));
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'review_items' }, ({ new: row }) => {
      if (row?.id) { merge(S.reviews, row); renderReviews(); } else later('r', () => loadReviews().then(renderReviews));
    })
    .subscribe();
}

// ---------------- Preview data (localhost only, nothing saved) ----------------
function seedPreview() {
  const now = Date.now();
  const iso = (msAgo) => new Date(now - msAgo).toISOString();
  const min = 60_000;
  const pattern = ['occupied', 'available', 'occupied', 'occupied', 'available', 'available', 'occupied', 'occupied', 'available', 'unknown'];
  const grid = autoGrid();
  S.slots = ['A', 'B'].flatMap((r, ri) => [1, 2, 3, 4, 5].map((p) => ({ id: `${r}${p}`, facility_id: FAC, row_label: r, position: p, status: pattern[ri * 5 + p - 1], polygon: grid[`${r}${p}`], updated_at: iso(0) })));
  S.hb = {
    entrance: { role: 'entrance', facility_id: FAC, source_type: 'phone', is_active: true, last_seen_at: iso(0) },
    slots: { role: 'slots', facility_id: FAC, source_type: 'webcam', is_active: true, last_seen_at: iso(0) },
    exit: { role: 'exit', facility_id: FAC, source_type: null, is_active: false, last_seen_at: iso(40 * min) },
  };
  const sess = (plate, entryAgo, exitAgo) => ({
    id: crypto.randomUUID(), facility_id: FAC, event_uuid: crypto.randomUUID(), plate_raw: plate, plate_normalized: normPlate(plate),
    entry_at: iso(entryAgo), exit_at: exitAgo == null ? null : iso(exitAgo),
    duration_seconds: exitAgo == null ? null : Math.round((entryAgo - exitAgo) / 1000), status: exitAgo == null ? 'active' : 'closed',
  });
  S.sessions = [
    sess('23 BH 4567 AA', 8 * min), sess('KA01MJ4821', 25 * min), sess('KA 05 AB 1234', 72 * min),
    sess('KA03NM7788', 180 * min, 130 * min), sess('KA51C9090', 300 * min, 241 * min), sess('TN09BX3312', 26 * 60 * min, 25 * 60 * min - 55 * min),
  ];
  const rev = (raw, reason, role, ago, status = 'open', note = null) => ({ id: crypto.randomUUID(), facility_id: FAC, event_uuid: crypto.randomUUID(), role, plate_raw: raw, reason, crop_url: null, status, resolution_note: note, created_at: iso(ago) });
  S.reviews = [
    rev('KA0?MJ48', 'unreadable', 'entrance', 3 * min),
    rev('KA02HG5510', 'unmatched_exit', 'exit', 11 * min),
    rev('KA05AB1234', 'duplicate_entry', 'entrance', 19 * min),
    rev('IND KA 01', 'invalid_plate', 'exit', 47 * min),
    rev('KA19EQ2201', 'unreadable', 'entrance', 130 * min, 'resolved', 'Corrected: KA19EQ22O1 → KA19EQ2201'),
  ];
  setInterval(() => {
    ['entrance', 'slots'].forEach((r) => { if (S.hb[r].is_active) S.hb[r].last_seen_at = new Date().toISOString(); });
  }, 2000);
}

// ---------------- Routing ----------------
// Views: parking (dashboard), camera, sessions (vehicle log), review.
const VIEWS = ['parking', 'camera', 'sessions', 'review'];
function setView(v, push = true) {
  if (!VIEWS.includes(v)) v = 'parking';
  S.view = v;
  document.querySelectorAll('.tabbar .tab').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  document.querySelectorAll('[data-panel]').forEach((p) => { p.hidden = p.dataset.panel !== v; });
  if (push && location.hash !== `#${v}`) history.replaceState(null, '', `#${v}`);
  if (v === 'camera') renderPoly();
  if (v === 'review') renderReviews();
  if (v === 'sessions') renderSessions();
  scrollTo({ top: 0 });
}

// ---------------- Dashboard: slots grid, override menu, stats ----------------
const LABEL = { available: 'free', occupied: 'occupied', unknown: 'unknown' };
// Bay button text: [long label, short label for narrow screens].
const STATUS_TEXT = { available: ['Free', 'Free'], occupied: ['Occupied', 'Taken'], unknown: ['Unknown', '?'] };
const istDay = (d) => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata' }).format(d);
function renderStats() {
  const total = S.slots.length;
  const free = S.slots.filter((s) => s.status === 'available').length;
  const occ = S.slots.filter((s) => s.status === 'occupied').length;
  const known = free + occ > 0; // no bay known: show a dash, because 0 and 0% would be claims
  const today = istDay(new Date());
  $('sInside').textContent = S.sessions.filter((s) => s.status === 'active').length;
  ['sFree', 'sOcc'].forEach((id) => $(id).classList.toggle('none', !known));
  $('sFree').textContent = known ? free : '—';
  $('sToday').textContent = S.sessions.filter((s) => s.entry_at && istDay(new Date(s.entry_at)) === today).length;
  $('sOcc').textContent = known ? `${Math.round((occ / total) * 100)}%` : '—';
}
let slotKey = '';
function renderParking() {
  renderStats();
  const key = S.selected + S.slots.map((s) => s.id + s.status).join();
  if (key === slotKey) return;
  slotKey = key;
  const sorted = [...S.slots].sort((a, b) => a.row_label.localeCompare(b.row_label) || a.position - b.position);
  $('aSlots').innerHTML = sorted.map((s) => {
    const [long, short] = STATUS_TEXT[s.status] || STATUS_TEXT.unknown;
    return `<button class="adm-slot ${LABEL[s.status] || 'unknown'}${S.selected === s.id ? ' sel' : ''}" data-bay="${s.id}" aria-label="Slot ${s.id}, ${s.status}">
      <b>${s.id}</b><span class="st-long">${long}</span><span class="st-short" aria-hidden="true">${short}</span></button>`;
  }).join('');
  const sel = S.slots.find((s) => s.id === S.selected);
  $('slotMenu').classList.toggle('on', !!sel);
  $('smCode').textContent = sel ? sel.id : '';
  $('ovMsg').textContent = sel ? `Currently ${sel.status}.` : 'Select a slot above.';
  document.querySelectorAll('#ovSeg button').forEach((b) => { b.disabled = !sel || b.dataset.status === sel?.status; });
}

async function setSlotStatus(id, status) {
  const slot = S.slots.find((s) => s.id === id);
  if (!slot) return;
  const prev = slot.status;
  slot.status = status;
  renderParking();
  if (S.preview) return toast(`${id} set to ${status} (preview, not saved)`);
  const { error } = await S.db.from('slots').update({ status }).eq('id', id);
  if (error) { slot.status = prev; renderParking(); return toast(`Could not update ${id}: ${error.message}`); }
  toast(`${id} set to ${status}`);
}

// ---- Slot camera off or silent: every bay turns unknown ----
// Only at the moment it goes off (or when the page opens with the camera already off), never on every tick:
// a bay set by hand while the camera is off must stay as it was set.
function blankSlots() {
  S.slots.forEach((s) => { s.status = 'unknown'; });
  renderParking();
}
function watchSlotCamera() {
  const live = isFresh(S.hb.slots);
  if (live === S.slotsLive) return;
  const back = live && S.slotsLive === false;
  S.slotsLive = live;
  if (!live) return blankSlots();
  // Back again: the worker writes only bays that change, so read what is stored instead of waiting for it.
  if (back && S.db) loadSlots().then(() => (S.slotsLive ? renderParking() : blankSlots())).catch(() => { /* Realtime still updates the bays */ });
}
// Stop was pressed on this device: blank the tiles now, and the stored rows (one request) for every other screen.
function slotCameraStopped() {
  S.hb.slots = { ...S.hb.slots, is_active: false };
  S.slotsLive = false;
  blankSlots();
  renderHeartbeats();
  if (S.preview) return;
  cam.slotsReset = S.db.from('slots').update({ status: 'unknown' }).eq('facility_id', FAC).neq('status', 'unknown')
    .then(({ error }) => { if (error) toast(`Could not save the bays as unknown: ${error.message}`, true); });
}

function renderHeartbeats() {
  watchSlotCamera();
  $('hbPills').innerHTML = Object.entries(ROLES).map(([role, label]) => {
    const hb = S.hb[role];
    const live = isFresh(hb);
    return `<div class="cam-row"><span class="cam-name">${label}<small>${esc(hb?.source_type || 'no source')}</small></span><span class="chip ${live ? 'chip-live' : 'chip-off'}"><i class="dot"></i>${live ? `Live · ${ago(hb.last_seen_at)}` : 'Offline'}</span></div>`;
  }).join('');
  $('staleBanner').hidden = S.slotsLive;
}

// ---------------- Camera (3 modes) ----------------
const cam = {
  stream: null, role: '', streaming: false, run: 0, frames: 0, deviceId: '',
  beats: Promise.resolve(), beatAt: -Infinity, // last heartbeat, on the performance.now() clock
  direct: '', directRetryAt: 0,
  endedRole: '', endedUntil: 0, // just stopped here: ignore its late "alive" echoes until then (performance.now())
  slotsReset: Promise.resolve(),
};
const video = $('video');
const canvas = document.createElement('canvas');
const sourceType = () => (matchMedia('(pointer: coarse)').matches ? 'phone' : 'webcam');

async function listDevices() {
  try {
    const devs = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === 'videoinput');
    $('deviceSelect').innerHTML = '<option value="">Rear camera (default)</option>' +
      devs.map((d, i) => `<option value="${esc(d.deviceId)}"${d.deviceId === cam.deviceId ? ' selected' : ''}>${esc(d.label || `Camera ${i + 1}`)}</option>`).join('');
  } catch { /* device list is optional */ }
}

async function openCam() {
  if (!navigator.mediaDevices?.getUserMedia) return toast('Camera needs HTTPS (or localhost) and a supported browser.');
  closeTracks();
  const pick = cam.deviceId ? { deviceId: { exact: cam.deviceId } } : { facingMode: { ideal: 'environment' } };
  try {
    cam.stream = await navigator.mediaDevices.getUserMedia({ video: { ...pick, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
  } catch (e) {
    return toast(e.name === 'NotAllowedError' ? 'Camera permission was denied.' : `Could not open camera: ${e.message}`);
  }
  video.srcObject = cam.stream;
  $('stageEmpty').hidden = true;
  $('openCam').disabled = true; $('closeCam').disabled = false; $('streamBtn').disabled = false;
  $('sStatus').textContent = 'Camera open';
  listDevices();
}
// What you see is what is uploaded: the stage is always 16:9, the <video> fills it with a centered cover crop,
// and every uploaded frame is cut with the SAME centered 16:9 crop. Polygon fractions (0..1) therefore refer to
// exactly the visible box, whether the phone streams landscape 1280×720 or portrait 720×1280.
const CROP_RATIO = 16 / 9;
function crop16x9(w, h) {
  if (w / h > CROP_RATIO) { const sw = h * CROP_RATIO; return { sx: (w - sw) / 2, sy: 0, sw, sh: h }; }
  const sh = w / CROP_RATIO;
  return { sx: 0, sy: (h - sh) / 2, sw: w, sh };
}
// Draw the cropped frame onto a canvas, capping the long side at maxSide px.
function drawCropped(target, maxSide) {
  const c = crop16x9(video.videoWidth, video.videoHeight);
  const scale = Math.min(1, maxSide / Math.max(c.sw, c.sh));
  target.width = Math.round(c.sw * scale);
  target.height = Math.round(c.sh * scale);
  target.getContext('2d').drawImage(video, c.sx, c.sy, c.sw, c.sh, 0, 0, target.width, target.height);
}
video.addEventListener('loadedmetadata', () => {
  const c = crop16x9(video.videoWidth, video.videoHeight);
  const native = `${video.videoWidth} × ${video.videoHeight}`;
  $('sRes').textContent = Math.round(c.sw) === video.videoWidth && Math.round(c.sh) === video.videoHeight ? native : `${native} → 16:9 crop ${Math.round(c.sw)} × ${Math.round(c.sh)}`;
  renderPoly();
});
function closeTracks() { cam.stream?.getTracks().forEach((t) => t.stop()); cam.stream = null; }
function closeCam() {
  stopStreaming();
  closeTracks();
  video.srcObject = null;
  $('stageEmpty').hidden = false;
  $('openCam').disabled = false; $('closeCam').disabled = true; $('streamBtn').disabled = true;
  $('sStatus').textContent = 'Idle'; $('sRes').textContent = '—';
}

async function heartbeat(role, active) {
  const row = { role, facility_id: FAC, source_type: sourceType(), is_active: active, last_seen_at: new Date().toISOString() };
  if (S.preview) { S.hb[role] = { ...S.hb[role], ...row }; renderHeartbeats(); return; }
  const { error } = await S.db.from('camera_heartbeats').upsert(row, { onConflict: 'role' });
  if (error) throw error;
}
// Heartbeats run beside the uploads, never in front of them. They are chained so that a late "alive" can never
// land after the final "off".
function beat(role, active) {
  cam.beats = cam.beats.then(() => heartbeat(role, active)).catch((e) => {
    if (active && cam.streaming) $('sStatus').textContent = `Heartbeat failed: ${e.message || e}`;
  });
}

// ---- Upload settings per mode. Cars in bays need few pixels (same result on all test photos at 640 px, ~30 KB
// instead of ~160 KB); plate characters need many, so the gate cameras send a larger, sharper picture.
const GATE_FRAME = { side: 1024, quality: 0.75 };
const FRAME = { slots: { side: 640, quality: 0.65 }, entrance: GATE_FRAME, exit: GATE_FRAME };
const UPLOAD_GAP = 250;      // ms of rest after a Storage upload has finished
const DIRECT_PERIOD = 300;   // ms from one direct push to the next
const ERROR_GAP = 1000;      // ms before trying again after a failed upload
const BEAT_EVERY = 3000;     // ms; customers treat a camera as offline after 10 s
const DIRECT_RETRY = 5000;   // ms on the Supabase path after a failed direct push
const DIRECT_TIMEOUT = 2500;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Optional "Fast Direct URL": https only, or this very machine. Anything else would send the sign-in token in the clear.
function directBase(text) {
  try {
    const url = new URL(text.trim());
    const local = ['localhost', '127.0.0.1'].includes(url.hostname);
    return url.protocol === 'https:' || (local && url.protocol === 'http:') ? url.origin : '';
  } catch { return ''; }
}
async function pushDirect(role, blob) {
  const { data } = await S.db.auth.getSession();
  const res = await fetch(`${cam.direct}/api/v1/ingest/${role}`, {
    method: 'POST', body: blob, signal: AbortSignal.timeout(DIRECT_TIMEOUT),
    headers: { 'Content-Type': 'image/jpeg', Authorization: `Bearer ${data.session?.access_token || ''}` },
  });
  if (!res.ok) throw new Error(`backend answered ${res.status}`);
}
async function uploadToStorage(role, blob) {
  const { error } = await S.db.storage.from('live-frames').upload(`${FAC}/${role}.jpg`, blob, { upsert: true, contentType: 'image/jpeg', cacheControl: '0' });
  if (error) throw error;
}

// Send ONLY the newest frame: straight to the backend when a Fast Direct URL is set and answers, else to Supabase
// Storage (one file per role, overwritten). Returns how long to rest before the next one.
async function sendFrame(run) {
  const { role } = cam;
  const live = () => cam.streaming && cam.run === run; // false once stopped or restarted while we were waiting
  const started = performance.now();
  // The frame is the same centered 16:9 crop the operator sees, so polygons line up with it.
  drawCropped(canvas, FRAME[role].side);
  const blob = await new Promise((r) => canvas.toBlob(r, 'image/jpeg', FRAME[role].quality));
  let direct = false;
  if (!S.preview) {
    if (cam.direct && performance.now() >= cam.directRetryAt) {
      try {
        await pushDirect(role, blob);
        direct = true;
        setDirectState('Pushing straight to the backend.');
      } catch (e) {
        cam.directRetryAt = performance.now() + DIRECT_RETRY;
        setDirectState(`Direct push failed (${e.message || e}). Using Supabase, trying again in 5 s.`);
      }
    }
    if (!direct) { if (!live()) return 0; await uploadToStorage(role, blob); }
  }
  if (!live()) return 0;
  // Only a DELIVERED frame may keep the camera alive: if uploads fail, bays must turn Unknown within 10 s.
  if (performance.now() - cam.beatAt >= BEAT_EVERY) { cam.beatAt = performance.now(); beat(role, true); }
  const took = performance.now() - started;
  cam.frames++;
  $('sFrames').textContent = cam.frames;
  $('sLast').textContent = `${fmtIST(new Date().toISOString()).split(', ')[1]} · ${Math.round(blob.size / 1024)} KB · ${Math.round(took)} ms`;
  $('sStatus').textContent = S.preview ? 'Streaming (preview: not uploaded)' : direct ? 'Streaming (direct)' : 'Streaming';
  return direct ? Math.max(50, DIRECT_PERIOD - took) : UPLOAD_GAP;
}
// One upload at a time: the next one starts only after this one has finished and rested.
async function streamLoop(run) {
  while (cam.streaming && cam.run === run) {
    let rest = UPLOAD_GAP;
    if (video.videoWidth) {
      try { rest = await sendFrame(run); } catch (e) {
        if (cam.streaming && cam.run === run) $('sStatus').textContent = `Upload failed: ${e.message || e}`;
        rest = ERROR_GAP;
      }
    }
    await sleep(rest);
  }
}
function startStreaming() {
  cam.streaming = true; cam.endedRole = ''; cam.frames = 0; cam.beatAt = -Infinity; cam.directRetryAt = 0;
  $('streamBtn').textContent = 'Stop streaming'; $('streamBtn').classList.add('is-live');
  $('recBadge').hidden = false;
  streamLoop(++cam.run);
}
function stopStreaming() {
  if (!cam.streaming) return;
  cam.streaming = false;
  $('streamBtn').textContent = 'Start streaming'; $('streamBtn').classList.remove('is-live');
  $('recBadge').hidden = true;
  $('sStatus').textContent = cam.stream ? 'Camera open' : 'Idle';
  cam.endedRole = cam.role; cam.endedUntil = performance.now() + BEAT_EVERY;
  beat(cam.role, false);
  if (cam.role === 'slots') slotCameraStopped(); // the gate cameras say nothing about the bays
}
function setDirectState(text) { $('directState').textContent = text; }
function applyDirectUrl(text) {
  cam.direct = directBase(text);
  cam.directRetryAt = 0;
  setDirectState(cam.direct ? 'Frames go straight to this backend. Supabase takes over if it stops answering.'
    : text.trim() ? 'Use an https:// address (or http://127.0.0.1:8000 on this computer).' : 'Empty: frames go through Supabase.');
}
function setRole(role) {
  if (role === cam.role) return;
  if (cam.streaming) { stopStreaming(); toast('Streaming stopped. Press Start to stream in the new mode.'); }
  cam.role = role;
  document.querySelectorAll('#modeSeg button').forEach((b) => { const on = b.dataset.role === role; b.classList.toggle('on', on); b.setAttribute('aria-selected', String(on)); });
  $('sTarget').textContent = `live-frames/${FAC}/${role}.jpg`;
  $('polyPanel').hidden = role !== 'slots';
  $('polyLayer').style.display = role === 'slots' ? '' : 'none';
}

// ---------------- Slot polygon editor ----------------
function autoGrid() {
  // Two facing rows: A on the left half of the frame, B on the right; bays 1..5 top to bottom.
  const g = {};
  [['A', 0.06, 0.42], ['B', 0.58, 0.94]].forEach(([r, x0, x1]) => {
    for (let p = 1; p <= 5; p++) {
      const y0 = +((p - 1) * 0.18 + 0.05).toFixed(3), y1 = +(p * 0.18 + 0.03).toFixed(3);
      g[`${r}${p}`] = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
    }
  });
  return g;
}
function loadSavedPoly() {
  const grid = autoGrid();
  S.poly = Object.fromEntries(S.slots.map((s) => [s.id, Array.isArray(s.polygon) && s.polygon.length === 4 ? s.polygon.map((pt) => [...pt]) : grid[s.id]]));
}
const VW = 1600;
const vh = () => Math.round(VW / CROP_RATIO); // the overlay always covers the visible 16:9 box
// Corner handles keep a steady on-screen size (9 px radius on touch, 7 px with a mouse), whatever the stage width.
// On a phone the ten bays are small, so a press near (not exactly on) a corner also grabs it: see nearestHandle.
const coarsePointer = () => matchMedia('(pointer: coarse)').matches;
function handleR() {
  const px = $('polyLayer').getBoundingClientRect().width || VW;
  return +((coarsePointer() ? 9 : 7) * (VW / px)).toFixed(1);
}
function nearestHandle(e) {
  const reach = coarsePointer() ? 24 : 10; // screen px
  let best = null, bestD = reach;
  $('polyLayer').querySelectorAll('circle').forEach((c) => {
    const r = c.getBoundingClientRect();
    const d = Math.hypot(e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2));
    if (d < bestD) { bestD = d; best = c; }
  });
  return best;
}
// Polygon corners (0..1 fractions) -> overlay pixels, and the label position (mean of the 4 corners).
const toPx = (pts, H) => pts.map(([x, y]) => [x * VW, y * H]);
const centroid = (P) => [P.reduce((a, p) => a + p[0], 0) / P.length, P.reduce((a, p) => a + p[1], 0) / P.length];
const pointsAttr = (P) => P.map((p) => p.join(',')).join(' ');
function renderPoly() {
  const H = vh();
  const svg = $('polyLayer');
  svg.setAttribute('viewBox', `0 0 ${VW} ${H}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.innerHTML = Object.entries(S.poly).map(([id, pts]) => {
    const P = toPx(pts, H);
    const [cx, cy] = centroid(P);
    return `<g data-id="${id}"><polygon points="${pointsAttr(P)}"/><text x="${cx}" y="${cy}">${id}</text>${P.map((p, k) => `<circle data-k="${k}" cx="${p[0]}" cy="${p[1]}" r="${handleR()}"/>`).join('')}</g>`;
  }).join('');
}
function updatePolyEl(id) {
  const g = $('polyLayer').querySelector(`g[data-id="${id}"]`);
  const P = toPx(S.poly[id], vh());
  const [cx, cy] = centroid(P);
  g.querySelector('polygon').setAttribute('points', pointsAttr(P));
  const t = g.querySelector('text');
  t.setAttribute('x', cx); t.setAttribute('y', cy);
  g.querySelectorAll('circle').forEach((c, k) => { c.setAttribute('cx', P[k][0]); c.setAttribute('cy', P[k][1]); });
}
let drag = null;
$('polyLayer').addEventListener('pointerdown', (e) => {
  const c = e.target.closest('circle') || nearestHandle(e);
  if (!c) return;
  drag = { id: c.parentNode.dataset.id, k: +c.dataset.k };
  c.setPointerCapture(e.pointerId);
  e.preventDefault();
});
$('polyLayer').addEventListener('pointermove', (e) => {
  if (!drag) return;
  const r = $('polyLayer').getBoundingClientRect();
  const x = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
  const y = Math.min(1, Math.max(0, (e.clientY - r.top) / r.height));
  S.poly[drag.id][drag.k] = [+x.toFixed(4), +y.toFixed(4)];
  updatePolyEl(drag.id);
});
const endDrag = () => { drag = null; };
$('polyLayer').addEventListener('pointerup', endDrag);
$('polyLayer').addEventListener('pointercancel', endDrag);

async function savePoly() {
  if (S.preview) {
    S.slots.forEach((s) => { s.polygon = S.poly[s.id]; });
    $('polyMsg').textContent = 'Saved in this preview only (no Supabase).';
    return;
  }
  $('savePoly').disabled = true;
  $('polyMsg').textContent = 'Saving…';
  const results = await Promise.all(Object.entries(S.poly).map(([id, polygon]) => S.db.from('slots').update({ polygon }).eq('id', id)));
  const failed = results.filter((r) => r.error);
  $('savePoly').disabled = false;
  $('polyMsg').textContent = failed.length ? `Could not save ${failed.length} bays: ${failed[0].error.message}` : `Saved 10 polygons at ${fmtIST(new Date().toISOString())} IST.`;
}

// ---------------- Auto-Detect Slots (OpenCV in the backend) ----------------
// No new tables: we upload the frame to live-frames/epcet/slots.jpg plus a tiny request file. The backend's
// slots worker sees the request, finds the painted lines, and writes slots.polygon. Those 10 writes arrive
// here over Realtime and snap onto the editor, where every corner can still be dragged by hand.
const DETECT_REQUEST = `${FAC}/detect_slots_request.json`;
const DETECT_TIMEOUT_MS = 8000;
const FALLBACK_HINT = 'Use “Auto-Place 2×5 Grid” or drag the corners by hand, then Save polygons.';
const detect = { pending: false, got: {}, timer: null };
const grabCanvas = document.createElement('canvas');

function setDetectPending(on) {
  detect.pending = on;
  $('autoDetect').disabled = on;
  $('savePoly').disabled = on; // a manual Save now would be mistaken for detected polygons
  $('autoDetect').textContent = on ? 'Detecting…' : 'Auto-Detect Slots';
}

// A Realtime slots UPDATE whose status did not change is a polygon write (the worker only writes a
// status when it changes). Identical polygons still count: the row is updated, so an event fires.
function detectArrived(row) {
  if (!Array.isArray(row.polygon) || row.polygon.length !== 4) return;
  detect.got[row.id] = row.polygon;
  if (Object.keys(detect.got).length >= S.slots.length) finishDetect(true);
}

function finishDetect(ok) {
  clearTimeout(detect.timer);
  const got = detect.got;
  setDetectPending(false);
  if (ok) {
    Object.entries(got).forEach(([id, poly]) => { S.poly[id] = poly.map((pt) => [...pt]); });
    renderPoly();
    $('polyMsg').textContent = `Auto-detected ${Object.keys(got).length} bays at ${fmtIST(new Date().toISOString())} IST and saved them. Drag any corner to adjust, then Save polygons.`;
    return;
  }
  // No answer in time: detection found no clean 2×5 layout, or the backend is not running.
  S.db.storage.from('live-frames').remove([DETECT_REQUEST]).catch(() => {}); // never leave a stale request behind
  if (Object.keys(got).length) { loadSavedPoly(); renderPoly(); } // a partial write: show what is really saved
  $('polyMsg').textContent = `No bay lines came back within 8 s (the lines were not clear enough, or the backend is not running). ${FALLBACK_HINT}`;
}

function grabFrameJpeg() {
  drawCropped(grabCanvas, 1600); // bucket limit is 2 MB; same 16:9 crop as the preview and the stream
  return new Promise((r) => grabCanvas.toBlob(r, 'image/jpeg', 0.9));
}

async function autoDetectSlots() {
  if (S.preview) {
    $('polyMsg').textContent = `Auto-Detect needs Supabase and the backend, so it is off in the local preview. ${FALLBACK_HINT}`;
    return;
  }
  if (detect.pending) return;
  const haveCamera = Boolean(cam.stream && video.videoWidth);
  if (!haveCamera && !isFresh(S.hb.slots)) {
    $('polyMsg').textContent = 'Open the camera here (or stream Slot Monitoring from the phone) so there is a frame to analyse.';
    return;
  }
  detect.got = {};
  setDetectPending(true);
  try {
    if (haveCamera) {
      $('polyMsg').textContent = 'Uploading the current frame…';
      const frame = await grabFrameJpeg();
      const up = await S.db.storage.from('live-frames').upload(`${FAC}/slots.jpg`, frame, { upsert: true, contentType: 'image/jpeg', cacheControl: '0' });
      if (up.error) throw up.error;
    }
    const body = JSON.stringify({ requested_at: new Date().toISOString(), frame: haveCamera ? 'admin camera' : 'phone stream' });
    // Why labelled image/jpeg: the live-frames bucket only accepts image/jpeg (supabase/schema.sql), and the
    // schema stays unchanged. The backend reads this small file as JSON whatever its label says.
    const req = await S.db.storage.from('live-frames').upload(DETECT_REQUEST, new Blob([body], { type: 'image/jpeg' }), { upsert: true, contentType: 'image/jpeg', cacheControl: '0' });
    if (req.error) throw req.error;
    $('polyMsg').textContent = 'Finding the painted bay lines… (up to 8 s)';
    detect.timer = setTimeout(() => finishDetect(false), DETECT_TIMEOUT_MS);
  } catch (e) {
    setDetectPending(false);
    $('polyMsg').textContent = `Could not send the request: ${e.message || e}. ${FALLBACK_HINT}`;
  }
}

// ---------------- Sessions ----------------
function renderSessions() {
  const q = normPlate($('sessSearch').value);
  const list = S.sessions.filter((s) => (S.sessFilter === 'all' || s.status === S.sessFilter) && (!q || s.plate_normalized.includes(q) || normPlate(s.plate_raw).includes(q)));
  $('sessCount').textContent = `${list.length} session${list.length === 1 ? '' : 's'}`;
  $('sessBody').innerHTML = list.length ? list.map((s) => {
    const dur = s.status === 'closed'
      ? fmtDur(s.duration_seconds ?? (Date.parse(s.exit_at) - Date.parse(s.entry_at)) / 1000)
      : `<span data-entry="${esc(s.entry_at)}">${fmtDur((Date.now() - Date.parse(s.entry_at)) / 1000)}</span> <small class="muted">running</small>`;
    const raw = normPlate(s.plate_raw) !== s.plate_raw ? `<span class="raw">read: ${esc(s.plate_raw)}</span>` : '';
    return `<tr class="${s.status}">
      <td data-l="Plate"><span class="plate" style="font-size:12px"><span class="num">${esc(s.plate_normalized)}</span></span>${raw}</td>
      <td data-l="Entry (IST)">${fmtIST(s.entry_at)}</td>
      <td data-l="Exit (IST)">${fmtIST(s.exit_at)}</td>
      <td data-l="Duration" class="mono">${dur}</td>
      <td data-l="Status"><span class="status-pill ${s.status}">${s.status === 'active' ? 'Inside' : 'Left'}</span></td>
    </tr>`;
  }).join('') : `<tr><td colspan="5" class="muted">No ${S.sessFilter === 'all' ? '' : S.sessFilter + ' '}sessions${q ? ` match “${esc(q)}”` : ' yet'}.</td></tr>`;
  renderStats();
}
function tickDurations() {
  document.querySelectorAll('#sessBody [data-entry]').forEach((el) => { el.textContent = fmtDur((Date.now() - Date.parse(el.dataset.entry)) / 1000); });
}

// ---------------- Review Queue ----------------
const REASONS = {
  // Codes the backend writes (backend/rules.py REASON_*).
  low_confidence_or_invalid_plate: 'Unclear plate',
  duplicate_active_session: 'Duplicate entry',
  unmatched_exit: 'Unmatched exit',
  exit_before_entry: 'Exit before entry',
  // Sample-data codes used only by the localhost preview.
  unreadable: 'Unreadable', invalid_plate: 'Invalid plate', duplicate_entry: 'Duplicate entry', conflict: 'Conflict',
};
function plateImage(text) {
  // Preview-only stand-in for a real plate crop.
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100"><rect width="300" height="100" fill="#111"/><rect x="30" y="22" width="240" height="56" rx="6" fill="#f4f4f0" stroke="#222" stroke-width="3"/><text x="150" y="61" font-family="monospace" font-size="28" font-weight="700" text-anchor="middle" fill="#111" filter="blur(0.6px)">${esc(text)}</text></svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
async function cropSrc(item) {
  if (!item.crop_url) return S.preview ? plateImage(item.plate_raw || '????') : null;
  if (/^https?:\/\//.test(item.crop_url)) return item.crop_url;
  if (S.signed[item.crop_url]) return S.signed[item.crop_url];
  const { data } = await S.db.storage.from('plate-crops').createSignedUrl(item.crop_url, 3600);
  return (S.signed[item.crop_url] = data?.signedUrl || null);
}
function renderReviewBadges() {
  const open = S.reviews.filter((r) => r.status === 'open').length;
  document.querySelectorAll('[data-review-count]').forEach((b) => { b.hidden = !open; b.textContent = open > 99 ? '99+' : open; });
  $('queueOpen').textContent = open;
}
function renderReviews() {
  renderReviewBadges();
  if (S.view !== 'review') return;
  const list = S.reviews.filter((r) => r.status === S.revFilter);
  $('reviewGrid').innerHTML = list.length ? list.map((r) => `
    <article class="card review-card" data-id="${r.id}">
      <div class="crop"><span>Loading crop…</span></div>
      <div class="rc-body">
        <div class="rc-top"><span class="ocr">${esc(r.plate_raw || '— no text —')}</span><span class="reason r-${esc(r.reason)}">${esc(REASONS[r.reason] || r.reason)}</span></div>
        <div class="rc-meta"><span>${esc(ROLES[r.role] || r.role || '—')} camera</span><span>${fmtIST(r.created_at)} IST</span></div>
        ${r.status === 'open' ? `
          <label class="field">Correct plate<input class="input mono" data-plate value="${esc(normPlate(r.plate_raw))}" autocapitalize="characters" spellcheck="false"></label>
          <label class="field">Note (optional)<input class="input" data-note placeholder="e.g. checked on CCTV"></label>
          <div class="rc-actions">
            <button class="btn btn-ghost" data-act="approve" ${r.plate_raw ? '' : 'disabled'}>Approve</button>
            <button class="btn btn-ghost" data-act="correct">Correct</button>
            <button class="btn btn-amber" data-act="resolve">Resolve</button>
          </div>` : `<p class="rc-note">${esc(r.resolution_note || 'Resolved')}</p>`}
      </div>
    </article>`).join('') : `<p class="card muted">${S.revFilter === 'open' ? 'Nothing to review. Every plate was read cleanly.' : 'No resolved items yet.'}</p>`;
  list.forEach(async (r) => {
    const el = $('reviewGrid').querySelector(`[data-id="${r.id}"] .crop`);
    const src = await cropSrc(r).catch(() => null);
    if (el) el.innerHTML = src ? `<img src="${esc(src)}" alt="Plate crop for ${esc(r.plate_raw || 'unreadable plate')}">` : '<span>No crop attached</span>';
  });
}
async function resolveReview(id, act, card) {
  const item = S.reviews.find((r) => r.id === id);
  if (!item) return;
  const plate = normPlate(card.querySelector('[data-plate]').value);
  const note = card.querySelector('[data-note]').value.trim();
  let text;
  if (act === 'approve') text = `Approved as read: ${normPlate(item.plate_raw)}`;
  else if (act === 'correct') {
    if (!plate) return toast('Type the correct plate first.');
    if (plate === normPlate(item.plate_raw)) return toast('That is the same as the OCR text. Use Approve instead.');
    text = `Corrected: ${item.plate_raw || '—'} → ${plate}`;
  } else text = 'Resolved';
  if (note) text += ` · ${note}`;
  if (S.preview) {
    Object.assign(item, { status: 'resolved', resolution_note: text });
  } else {
    const { error } = await S.db.from('review_items').update({ status: 'resolved', resolution_note: text }).eq('id', id);
    if (error) return toast(`Could not save: ${error.message}`);
    Object.assign(item, { status: 'resolved', resolution_note: text });
  }
  toast(text);
  renderReviews();
}

// ---------------- Wiring ----------------
function wire() {
  document.querySelectorAll('.tabbar .tab').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));
  document.querySelectorAll('[data-goto]').forEach((b) => b.addEventListener('click', () => { S.revFilter = 'open'; segOn('revSeg', 'open'); setView(b.dataset.goto); }));
  addEventListener('hashchange', () => setView(location.hash.slice(1), false));

  // Slots: pick a bay, then set its status from the menu (manual override for testing).
  $('aSlots').addEventListener('click', (e) => {
    const b = e.target.closest('[data-bay]');
    if (!b) return;
    S.selected = S.selected === b.dataset.bay ? null : b.dataset.bay;
    renderParking();
  });
  $('ovSeg').addEventListener('click', (e) => {
    const st = e.target.closest('button[data-status]');
    if (st && S.selected) { setSlotStatus(S.selected, st.dataset.status); sound('ping'); }
  });

  $('openCam').addEventListener('click', openCam);
  $('closeCam').addEventListener('click', closeCam);
  $('streamBtn').addEventListener('click', () => (cam.streaming ? stopStreaming() : startStreaming()));
  $('deviceSelect').addEventListener('change', (e) => { cam.deviceId = e.target.value; if (cam.stream) openCam(); });
  $('modeSeg').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setRole(b.dataset.role); });
  $('directUrl').value = localStorage.getItem(DIRECT_KEY) || '';
  applyDirectUrl($('directUrl').value);
  $('directBox').open = Boolean($('directUrl').value);
  $('directUrl').addEventListener('change', (e) => { localStorage.setItem(DIRECT_KEY, e.target.value.trim()); applyDirectUrl(e.target.value); });
  $('autoGrid').addEventListener('click', () => { S.poly = autoGrid(); renderPoly(); $('polyMsg').textContent = 'Grid placed. Drag corners, then Save.'; });
  $('resetPoly').addEventListener('click', () => { loadSavedPoly(); renderPoly(); $('polyMsg').textContent = 'Reloaded the saved polygons.'; });
  $('savePoly').addEventListener('click', savePoly);
  $('autoDetect').addEventListener('click', autoDetectSlots);
  addEventListener('pagehide', () => { stopStreaming(); closeTracks(); });
  // Rotating a phone changes the stage size; redraw so corner handles keep their on-screen size.
  addEventListener('resize', () => { if (S.view === 'camera' && !drag) renderPoly(); });

  const seg = (id, key, render) => $(id).addEventListener('click', (e) => {
    const b = e.target.closest('button[data-f]'); if (!b) return;
    S[key] = b.dataset.f; segOn(id, b.dataset.f); render();
  });
  seg('sessSeg', 'sessFilter', renderSessions);
  seg('revSeg', 'revFilter', renderReviews);
  $('sessSearch').addEventListener('input', renderSessions);
  $('reviewGrid').addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const card = b.closest('.review-card');
    resolveReview(card.dataset.id, b.dataset.act, card);
  });
  document.querySelectorAll('.tab, .btn').forEach((b) => b.addEventListener('pointerdown', () => sound('click')));

  $('qrBase').value = localStorage.getItem(QR_KEY) || '';
  $('qrBase').addEventListener('change', () => { localStorage.setItem(QR_KEY, $('qrBase').value.trim()); drawQR(); });
  $('qrPrint').addEventListener('click', printQR);

  $('signOut').addEventListener('click', async () => {
    stopStreaming();
    if (S.preview) { sessionStorage.removeItem(PREVIEW_KEY); location.replace('login.html'); return; }
    await Promise.race([Promise.allSettled([cam.beats, cam.slotsReset]), sleep(2000)]); // these need the session
    await S.db.auth.signOut();
    location.replace('login.html');
  });
}
function segOn(id, f) { document.querySelectorAll(`#${id} button[data-f]`).forEach((b) => b.classList.toggle('on', b.dataset.f === f)); }

// ---------------- Entrance QR code (opens the public live-slots page) ----------------
// Why an input: the public site is a separate Vercel project on its own domain, so the operator enters it once.
function drawQR() {
  const base = $('qrBase').value.trim().replace(/\/+$/, '');
  const ok = /^https?:\/\/[^\s/]+/i.test(base);
  ['qr', 'qrDl', 'qrPrint'].forEach((id) => { $(id).hidden = !ok; });
  document.querySelector('.qr-frame').classList.toggle('has-qr', ok);
  $('qrUrl').textContent = '';
  $('qrWarn').textContent = ok ? '' : base ? 'Use the full address, starting with https://' : 'Enter the public site address to make the QR code.';
  if (!ok || typeof window.QRCodeLib !== 'function') return;
  const url = `${base}/spaces.html#slots/${FAC}`;
  $('qrUrl').textContent = url;
  const cv = $('qr'), g = cv.getContext('2d');
  try {
    const qr = new window.QRCodeLib(-1, window.QRErrorCorrectLevel.M);
    qr.addData(url); qr.make();
    const n = qr.getModuleCount(), quiet = 2, cell = Math.floor(cv.width / (n + quiet * 2));
    const off = Math.floor((cv.width - cell * n) / 2);
    g.fillStyle = '#fff'; g.fillRect(0, 0, cv.width, cv.height); g.fillStyle = '#15171b';
    for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) g.fillRect(off + c * cell, off + r * cell, cell, cell);
    $('qrDl').href = cv.toDataURL('image/png');
  } catch { $('qrWarn').textContent = 'QR code could not be generated.'; }
}
function printQR() {
  const w = open('', '_blank');
  if (!w) return toast('Allow pop-ups to print', true);
  w.document.write(`<title>Park Assist QR</title><body style="font-family:Arial;text-align:center;padding:40px">
    <h1 style="font-size:44px;margin:0">PARK ASSIST</h1><p style="font-size:22px">Scan to see free parking slots</p>
    <img src="${$('qr').toDataURL()}" style="width:340px;image-rendering:pixelated"><p style="font-size:14px;color:#555">${esc($('qrUrl').textContent)}</p></body>`);
  w.document.close(); w.focus(); setTimeout(() => w.print(), 300);
}

function setUser() {
  const email = S.preview ? 'localhost · sample data' : S.user?.email || '';
  const name = S.preview ? 'Local preview' : (email.split('@')[0] || 'Operator');
  $('userName').textContent = name;
  $('userEmail').textContent = email;
  $('avatar').textContent = name.replace(/[^a-z]/gi, '').slice(0, 2).toUpperCase() || 'OP';
}

// ---------------- Boot ----------------
(async function boot() {
  S.db = await connect();
  if (S.db) {
    const { data } = await S.db.auth.getSession();
    if (!data.session) return location.replace('login.html');
    S.user = data.session.user;
    S.db.auth.onAuthStateChange((_ev, session) => { if (!session) location.replace('login.html'); });
    try {
      await Promise.all([loadSlots(), loadHeartbeats(), loadSessions(), loadReviews()]);
    } catch (e) {
      toast(`Could not load data: ${e.message}`);
    }
    subscribe();
  } else if (previewAllowed()) {
    S.preview = true;
    seedPreview();
    $('previewBar').hidden = false;
  } else {
    return location.replace('login.html');
  }
  $('app').hidden = false;
  setUser();
  wire();
  loadSavedPoly();
  setRole('slots');
  renderParking();
  renderHeartbeats();
  renderReviewBadges();
  drawQR();
  setView(location.hash.slice(1) || 'parking', false);
  setInterval(() => { renderHeartbeats(); tickDurations(); }, 1000);
})();
