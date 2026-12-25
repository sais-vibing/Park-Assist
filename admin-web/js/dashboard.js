// Park Assist Operations dashboard.
// Views: Dashboard (stats, slot grid + manual override, vehicle log), Camera (3 modes + polygon editor), Review Queue.
// Every operator write goes through Supabase with the signed-in user's session (RLS: authenticated only).
import { connect, previewAllowed, PREVIEW_KEY, isFresh } from './supa.js';

const FAC = 'epcet';
const ROLES = { entrance: 'Entry', slots: 'Slots', exit: 'Exit' };
const QR_KEY = 'pa-public-site'; // localStorage: the public site address typed once for the entrance QR
const DIRECT_KEY = 'pa-direct-url'; // localStorage: optional Local Backend URL (Camera tab)
const $ = (id) => document.getElementById(id);
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// localStorage throws when the browser blocks site data; the dashboard must still work then.
const remembered = (key) => { try { return localStorage.getItem(key) || ''; } catch { return ''; } };
const remember = (key, value) => { try { localStorage.setItem(key, value); } catch { /* typed again next time */ } };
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
const nowIST = () => istFmt.format(new Date());
const fmtIST = (iso) => (Number.isFinite(Date.parse(iso)) ? istFmt.format(new Date(iso)) : '—');
function fmtDur(sec) {
  if (!Number.isFinite(sec)) return '—';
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
async function rows(query) {
  const { data, error } = await query;
  if (error) throw error;
  return data || [];
}
const table = (name) => S.db.from(name).select('*').eq('facility_id', FAC);
async function loadSlots() {
  S.slots = await rows(table('slots').order('row_label').order('position'));
  S.saved = Object.fromEntries(S.slots.map((s) => [s.id, s.status]));
}
async function loadHeartbeats() { (await rows(table('camera_heartbeats'))).forEach(takeHeartbeat); }
async function loadSessions() { S.sessions = await rows(table('parking_sessions').order('entry_at', { ascending: false }).limit(500)); }
async function loadReviews() { S.reviews = await rows(table('review_items').order('created_at', { ascending: false }).limit(300)); }

function takeHeartbeat(row) {
  // The last "alive" can come back just after Stop was pressed here: it is older than the Stop.
  if (row.is_active && performance.now() < (cam.endedUntil[row.role] || 0)) return;
  S.hb[row.role] = row;
}
// While the slot camera is off, what is stored about the bays is old news (see watchSlotCamera).
async function refreshSlots() {
  await loadSlots();
  if (S.slotsLive) renderParking(); else blankSlots();
}
// Events sent while the socket was down (laptop asleep, phone in a pocket) never arrive: read everything again.
async function catchUp() {
  await Promise.all([loadHeartbeats(), loadSessions(), loadReviews()]);
  renderHeartbeats(); renderSessions(); renderReviews();
  if (S.slotsLive || !S.slots.length) await refreshSlots(); // camera off: keep bays that were set by hand
}

// A Realtime event already carries the whole row: show it at once instead of asking for the table again (~0.5 s).
function merge(list, row) {
  const i = list.findIndex((r) => r.id === row.id);
  if (i >= 0) list[i] = row; else list.unshift(row); // lists are newest first
}
const debounced = {};
function reloadSoon(key, load, render) {
  clearTimeout(debounced[key]);
  debounced[key] = setTimeout(() => load().then(render).catch(() => { /* the next event or reconnect tries again */ }), 250);
}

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
      if (row?.role) { takeHeartbeat(row); renderHeartbeats(); }
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'parking_sessions' }, ({ new: row }) => {
      if (row?.id) { merge(S.sessions, row); renderSessions(); } else reloadSoon('sessions', loadSessions, renderSessions);
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'review_items' }, ({ new: row }) => {
      if (row?.id) { merge(S.reviews, row); renderReviews(); } else reloadSoon('reviews', loadReviews, renderReviews);
    })
    .subscribe((status) => { if (status === 'SUBSCRIBED') catchUp().catch(() => { /* the next reconnect tries again */ }); });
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
const dayFmt = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kolkata' });
const istDay = (iso) => (Number.isFinite(Date.parse(iso)) ? dayFmt.format(new Date(iso)) : '');
function showKpi(id, value) { // null: not known, shown as a grey dash
  $(id).textContent = value ?? '—';
  $(id).classList.toggle('none', value == null);
}
function renderStats() {
  const free = S.slots.filter((s) => s.status === 'available').length;
  const taken = S.slots.filter((s) => s.status === 'occupied').length;
  const known = free + taken, unknown = S.slots.length - known;
  const today = istDay(new Date().toISOString());
  $('sInside').textContent = S.sessions.filter((s) => s.status === 'active').length;
  $('sToday').textContent = S.sessions.filter((s) => istDay(s.entry_at) === today).length;
  // An unknown bay is neither free nor taken. "0 free" is a claim about every bay, so it needs every bay known;
  // the occupancy is the share of the known bays, and says nothing while most bays are unknown.
  showKpi('sFree', free || (known && !unknown) ? free : null);
  showKpi('sOcc', known > unknown ? `${Math.round((taken / known) * 100)}%` : null);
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
  const find = () => S.slots.find((s) => s.id === id); // looked up again later: Realtime may replace the row meanwhile
  const before = find()?.status;
  if (!before) return;
  find().status = status;
  renderParking();
  if (S.preview) return toast(`${id} set to ${status} (preview, not saved)`);
  const { error } = await S.db.from('slots').update({ status }).eq('id', id);
  if (!error) return toast(`${id} set to ${status}`);
  if (find()?.status === status) find().status = before;
  renderParking();
  toast(`Could not update ${id}: ${error.message}`, true);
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
  if (back && S.db) refreshSlots().catch(() => { /* Realtime still updates the bays */ });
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
  stream: null, wanted: false, opening: 0, // wanted: open or opening; opening: counts openCam() calls
  role: '', streaming: false, run: 0, frames: 0, deviceId: '',
  beats: Promise.resolve(), beatAt: -Infinity, // last heartbeat, on the performance.now() clock
  direct: '', directRetryAt: 0,
  endedUntil: {}, // role -> just stopped here: ignore its late "alive" echoes until then (performance.now())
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
  const turn = ++cam.opening; // another device, Close or leaving the page makes this call void
  cam.wanted = true;
  $('openCam').disabled = true;
  stopTracks(cam.stream); // a phone opens only one camera at a time
  cam.stream = null;
  const pick = cam.deviceId ? { deviceId: { exact: cam.deviceId } } : { facingMode: { ideal: 'environment' } };
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { ...pick, width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
  } catch (e) {
    if (turn !== cam.opening) return;
    closeCam(); // also ends a stream that was running on the previous device
    return toast(e.name === 'NotAllowedError' ? 'Camera permission was denied.' : `Could not open camera: ${e.message}`, true);
  }
  if (turn !== cam.opening) return stopTracks(stream);
  stream.getVideoTracks().forEach((t) => t.addEventListener('ended', () => {
    if (cam.stream !== stream) return;
    closeCam();
    toast('The camera was disconnected.', true);
  }));
  cam.stream = stream;
  video.srcObject = stream;
  $('stageEmpty').hidden = true;
  $('closeCam').disabled = false; $('streamBtn').disabled = false;
  if (!cam.streaming) $('sStatus').textContent = 'Camera open';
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
function stopTracks(stream) { stream?.getTracks().forEach((t) => t.stop()); }
function closeCam() {
  cam.opening++;
  cam.wanted = false;
  stopStreaming();
  stopTracks(cam.stream);
  cam.stream = null;
  video.srcObject = null;
  $('stageEmpty').hidden = false;
  $('openCam').disabled = false; $('closeCam').disabled = true; $('streamBtn').disabled = true;
  $('sStatus').textContent = 'Idle'; $('sRes').textContent = '—';
}
// A camera that was unplugged, muted by the phone (a call, a locked screen) or paused keeps showing its last picture.
// Sending that would keep old bays alive, so nothing is sent and the camera counts as silent after 10 s.
function hasLivePicture() {
  const track = cam.stream?.getVideoTracks()[0];
  if (track?.readyState !== 'live' || track.muted || video.readyState < 2) return false;
  const playing = !video.paused;
  if (!playing) video.play().catch(() => { /* tried again before the next frame */ });
  return playing;
}

async function heartbeat(role, active) {
  const row = { role, facility_id: FAC, source_type: sourceType(), is_active: active, last_seen_at: new Date().toISOString() };
  if (S.preview) { S.hb[role] = { ...S.hb[role], ...row }; renderHeartbeats(); return; }
  const { error } = await S.db.from('camera_heartbeats').upsert(row, { onConflict: 'role' }).abortSignal(timeLimit(BEAT_TIMEOUT));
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
const BEAT_TIMEOUT = 5000;   // ms; heartbeats are chained, so one that hangs would hold up all later ones
const UPLOAD_TIMEOUT = 8000; // ms; a lost connection can otherwise stall the stream for minutes
const DETECT_UPLOAD_TIMEOUT = 45_000; // ms; the Auto-Detect picture is up to 2 MB and is sent once
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function timeLimit(ms) { // AbortSignal.timeout() is missing in older phone browsers
  const stop = new AbortController();
  setTimeout(() => stop.abort(new Error(`no answer within ${ms / 1000} s`)), ms);
  return stop.signal;
}

// Optional "Local Backend URL": https only, or this very machine. Anything else would send the sign-in token in the clear.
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
    method: 'POST', body: blob, signal: timeLimit(DIRECT_TIMEOUT),
    headers: { 'Content-Type': 'image/jpeg', Authorization: `Bearer ${data.session?.access_token || ''}` },
  });
  if (!res.ok) throw new Error(`backend answered ${res.status}`);
}
async function uploadToStorage(path, blob, limit = UPLOAD_TIMEOUT) {
  const upload = S.db.storage.from('live-frames').upload(`${FAC}/${path}`, blob, { upsert: true, contentType: 'image/jpeg', cacheControl: '0' });
  const { error } = await Promise.race([upload, sleep(limit).then(() => ({ error: new Error('no answer from Supabase Storage') }))]);
  if (error) throw error;
}
// The visible 16:9 crop as a JPEG, so that polygons line up with what the operator sees.
async function grabJpeg(target, side, quality) {
  drawCropped(target, side);
  const blob = await new Promise((r) => target.toBlob(r, 'image/jpeg', quality));
  if (!blob) throw new Error('the browser could not encode the picture');
  return blob;
}

const isCurrent = (run) => cam.streaming && cam.run === run; // false once stopped or restarted
// Straight to the backend when a Local Backend URL is set and answers, else to Supabase Storage (one file per role,
// overwritten). Returns the way it went.
async function deliver(role, blob, run) {
  if (S.preview) return 'preview';
  if (cam.direct && performance.now() >= cam.directRetryAt) {
    try {
      await pushDirect(role, blob);
      setDirectState('Pushing straight to the backend.');
      return 'direct';
    } catch (e) {
      cam.directRetryAt = performance.now() + DIRECT_RETRY;
      setDirectState(`Direct push failed (${e.message || e}). Using Supabase, trying again in 5 s.`);
    }
  }
  if (isCurrent(run)) await uploadToStorage(`${role}.jpg`, blob);
  return 'storage';
}
// Send ONLY the newest frame. Returns how long to rest before the next one.
const SENT = { preview: 'Streaming (preview: not uploaded)', direct: 'Streaming (direct)', storage: 'Streaming' };
async function sendFrame(run) {
  const { role } = cam;
  const started = performance.now();
  const blob = await grabJpeg(canvas, FRAME[role].side, FRAME[role].quality);
  const way = await deliver(role, blob, run);
  if (!isCurrent(run)) return 0;
  // Only a DELIVERED frame may keep the camera alive: if uploads fail, bays must turn Unknown within 10 s.
  if (performance.now() - cam.beatAt >= BEAT_EVERY) { cam.beatAt = performance.now(); beat(role, true); }
  const took = performance.now() - started;
  $('sFrames').textContent = ++cam.frames;
  $('sLast').textContent = `${nowIST().split(', ')[1]} · ${Math.round(blob.size / 1024)} KB · ${Math.round(took)} ms`;
  $('sStatus').textContent = SENT[way];
  return way === 'direct' ? Math.max(50, DIRECT_PERIOD - took) : UPLOAD_GAP;
}
// One upload at a time: the next one starts only after this one has finished and rested.
async function streamLoop(run) {
  while (isCurrent(run)) {
    let rest = UPLOAD_GAP;
    try {
      if (hasLivePicture()) rest = await sendFrame(run);
      else $('sStatus').textContent = 'Waiting for a picture from the camera…';
    } catch (e) {
      if (isCurrent(run)) $('sStatus').textContent = `Upload failed: ${e.message || e}`;
      rest = ERROR_GAP;
    }
    await sleep(rest);
  }
}
function startStreaming() {
  cam.streaming = true; cam.frames = 0; cam.beatAt = -Infinity; cam.directRetryAt = 0;
  delete cam.endedUntil[cam.role];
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
  cam.endedUntil[cam.role] = performance.now() + BEAT_EVERY;
  beat(cam.role, false);
  if (cam.role === 'slots') slotCameraStopped(); // the gate cameras say nothing about the bays
}
function setDirectState(text) { $('directState').textContent = text; }
function applyDirectUrl(text) {
  cam.direct = directBase(text);
  cam.directRetryAt = 0;
  setDirectState(cam.direct ? 'Frames go straight to this backend. Supabase takes over if it stops answering.'
    : text.trim() ? 'Use http://127.0.0.1:8000 on the computer that runs the backend, or an https:// address.' : 'Empty: frames go through Supabase.');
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
const isQuad = (p) => Array.isArray(p) && p.length === 4 && p.every((pt) => Array.isArray(pt) && pt.length === 2 && pt.every(Number.isFinite));
const copyQuad = (p) => p.map((pt) => [...pt]);
function loadSavedPoly() {
  const grid = autoGrid();
  S.poly = Object.fromEntries(S.slots.map((s) => [s.id, isQuad(s.polygon) ? copyQuad(s.polygon) : grid[s.id]]).filter(([, quad]) => quad));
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
  if (!e.buttons || !S.poly[drag.id]) return endDrag(); // released where we could not see it, or the bays were replaced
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
  const quads = Object.entries(S.poly);
  if (!quads.length) { $('polyMsg').textContent = 'The bays have not loaded yet, so there is nothing to save.'; return; }
  if (S.preview) {
    S.slots.forEach((s) => { if (S.poly[s.id]) s.polygon = copyQuad(S.poly[s.id]); });
    $('polyMsg').textContent = 'Saved in this preview only (no Supabase).';
    return;
  }
  $('savePoly').disabled = true;
  $('polyMsg').textContent = 'Saving…';
  const results = await Promise.all(quads.map(([id, polygon]) => S.db.from('slots').update({ polygon }).eq('id', id)));
  const failed = results.filter((r) => r.error);
  $('savePoly').disabled = detect.pending;
  $('polyMsg').textContent = failed.length ? `Could not save ${failed.length} bays: ${failed[0].error.message}` : `Saved ${quads.length} polygons at ${nowIST()} IST.`;
}

// ---------------- Auto-Detect Slots (OpenCV in the backend) ----------------
// No new tables: we upload the frame to live-frames/epcet/slots.jpg plus a tiny request file. The backend's
// slots worker sees the request, finds the painted lines, and writes slots.polygon. Those 10 writes arrive
// here over Realtime and snap onto the editor, where every corner can still be dragged by hand.
const DETECT_REQUEST = 'detect_slots_request.json';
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
  if (!isQuad(row.polygon)) return;
  detect.got[row.id] = row.polygon;
  if (Object.keys(detect.got).length >= S.slots.length) finishDetect(true);
}

function finishDetect(ok) {
  clearTimeout(detect.timer);
  const got = detect.got;
  setDetectPending(false);
  if (ok) {
    Object.entries(got).forEach(([id, poly]) => { S.poly[id] = copyQuad(poly); });
    renderPoly();
    $('polyMsg').textContent = `Auto-detected ${Object.keys(got).length} bays at ${nowIST()} IST and saved them. Drag any corner to adjust, then Save polygons.`;
    return;
  }
  // No answer in time: detection found no clean 2×5 layout, or the backend is not running.
  S.db.storage.from('live-frames').remove([`${FAC}/${DETECT_REQUEST}`]).catch(() => {}); // never leave a stale request behind
  if (Object.keys(got).length) { loadSavedPoly(); renderPoly(); } // a partial write: show what is really saved
  $('polyMsg').textContent = `No bay lines came back within 8 s (the lines were not clear enough, or the backend is not running). ${FALLBACK_HINT}`;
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
      await uploadToStorage('slots.jpg', await grabJpeg(grabCanvas, 1600, 0.9), DETECT_UPLOAD_TIMEOUT); // bucket limit: 2 MB
    }
    const body = JSON.stringify({ requested_at: new Date().toISOString(), frame: haveCamera ? 'admin camera' : 'phone stream' });
    // Why labelled image/jpeg: the live-frames bucket only accepts image/jpeg (supabase/schema.sql), and the
    // schema stays unchanged. The backend reads this small file as JSON whatever its label says.
    await uploadToStorage(DETECT_REQUEST, new Blob([body], { type: 'image/jpeg' }), DETECT_UPLOAD_TIMEOUT);
    if (!detect.pending) return; // the bays were faster than the answer to this upload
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
  const list = S.sessions.filter((s) => (S.sessFilter === 'all' || s.status === S.sessFilter) && (!q || normPlate(s.plate_normalized).includes(q) || normPlate(s.plate_raw).includes(q)));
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
  const known = S.signed[item.crop_url];
  if (known && Date.now() < known.until) return known.url;
  const { data } = await S.db.storage.from('plate-crops').createSignedUrl(item.crop_url, 3600);
  if (!data?.signedUrl) return null;
  S.signed[item.crop_url] = { url: data.signedUrl, until: Date.now() + 3000_000 }; // renewed before the hour is over
  return data.signedUrl;
}
function renderReviewBadges() {
  const open = S.reviews.filter((r) => r.status === 'open').length;
  document.querySelectorAll('[data-review-count]').forEach((b) => { b.hidden = !open; b.textContent = open > 99 ? '99+' : open; });
  $('queueOpen').textContent = open;
}
function reviewCard(r) {
  const actions = `
          <label class="field">Correct plate<input class="input mono" data-plate value="${esc(normPlate(r.plate_raw))}" autocapitalize="characters" spellcheck="false"></label>
          <label class="field">Note (optional)<input class="input" data-note placeholder="e.g. checked on CCTV"></label>
          <div class="rc-actions">
            <button class="btn btn-ghost" data-act="approve" ${r.plate_raw ? '' : 'disabled'}>Approve</button>
            <button class="btn btn-ghost" data-act="correct">Correct</button>
            <button class="btn btn-amber" data-act="resolve">Resolve</button>
          </div>`;
  return `
    <article class="card review-card" data-id="${esc(r.id)}">
      <div class="crop"><span>Loading crop…</span></div>
      <div class="rc-body">
        <div class="rc-top"><span class="ocr">${esc(r.plate_raw || '— no text —')}</span><span class="reason r-${esc(r.reason)}">${esc(REASONS[r.reason] || r.reason)}</span></div>
        <div class="rc-meta"><span>${esc(ROLES[r.role] || r.role || '—')} camera</span><span>${fmtIST(r.created_at)} IST</span></div>
        ${r.status === 'open' ? actions : `<p class="rc-note">${esc(r.resolution_note || 'Resolved')}</p>`}
      </div>
    </article>`;
}
async function showCrop(card, item) {
  const src = await cropSrc(item).catch(() => null);
  card.querySelector('.crop').innerHTML = src ? `<img src="${esc(src)}" alt="Plate crop for ${esc(item.plate_raw || 'unreadable plate')}">`
    : `<span>${item.crop_url ? 'Crop could not be loaded' : 'No crop attached'}</span>`;
}
// A new item can arrive while the operator is typing: carry the typed text and the cursor over to the new cards.
function keepTyping(grid, redraw) {
  const fields = () => [...grid.querySelectorAll('[data-plate], [data-note]')].map((el) => [el.closest('[data-id]').dataset.id + ('note' in el.dataset), el]);
  const typed = Object.fromEntries(fields().filter(([, el]) => el.value !== el.defaultValue || el === document.activeElement)
    .map(([key, el]) => [key, { value: el.value, from: el.selectionStart, to: el.selectionEnd, active: el === document.activeElement }]));
  redraw();
  fields().forEach(([key, el]) => {
    const old = typed[key];
    if (!old) return;
    el.value = old.value;
    if (old.active) { el.focus({ preventScroll: true }); el.setSelectionRange(old.from, old.to); }
  });
}
function renderReviews() {
  renderReviewBadges();
  if (S.view !== 'review') return;
  const list = S.reviews.filter((r) => r.status === S.revFilter);
  const grid = $('reviewGrid');
  const none = S.revFilter === 'open' ? 'Nothing to review. Every plate was read cleanly.' : 'No resolved items yet.';
  keepTyping(grid, () => { grid.innerHTML = list.map(reviewCard).join('') || `<p class="card muted">${none}</p>`; });
  list.forEach((r, i) => showCrop(grid.children[i], r));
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
  const change = { status: 'resolved', resolution_note: text };
  if (!S.preview) {
    card.inert = true; // a second tap while this one is being saved must not overwrite it
    const { error } = await S.db.from('review_items').update(change).eq('id', id);
    card.inert = false;
    if (error) return toast(`Could not save: ${error.message}`, true);
  }
  merge(S.reviews, { ...item, ...change });
  toast(text);
  renderReviews();
}

// ---------------- Wiring ----------------
function wireNavigation() {
  document.querySelectorAll('.tabbar .tab').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));
  document.querySelectorAll('[data-goto]').forEach((b) => b.addEventListener('click', () => { S.revFilter = 'open'; segOn('revSeg', 'open'); setView(b.dataset.goto); }));
  addEventListener('hashchange', () => setView(location.hash.slice(1), false));
  document.querySelectorAll('.tab, .btn').forEach((b) => b.addEventListener('pointerdown', () => sound('click')));
  $('signOut').addEventListener('click', signOut);
}
// Pick a bay, then set its status from the menu (manual override for testing).
function wireSlots() {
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
}
function wireCamera() {
  $('openCam').addEventListener('click', openCam);
  $('closeCam').addEventListener('click', closeCam);
  $('streamBtn').addEventListener('click', () => (cam.streaming ? stopStreaming() : startStreaming()));
  $('deviceSelect').addEventListener('change', (e) => { cam.deviceId = e.target.value; if (cam.wanted) openCam(); });
  $('modeSeg').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setRole(b.dataset.role); });
  $('directUrl').value = remembered(DIRECT_KEY);
  applyDirectUrl($('directUrl').value);
  $('directBox').open = Boolean($('directUrl').value);
  $('directUrl').addEventListener('change', (e) => { remember(DIRECT_KEY, e.target.value.trim()); applyDirectUrl(e.target.value); });
  // closeCam and not only the tracks: the browser may bring this page back later exactly as it was left.
  addEventListener('pagehide', closeCam);
}
function wirePolygons() {
  $('autoGrid').addEventListener('click', () => { S.poly = autoGrid(); renderPoly(); $('polyMsg').textContent = 'Grid placed. Drag corners, then Save.'; });
  $('resetPoly').addEventListener('click', () => { loadSavedPoly(); renderPoly(); $('polyMsg').textContent = 'Reloaded the saved polygons.'; });
  $('savePoly').addEventListener('click', savePoly);
  $('autoDetect').addEventListener('click', autoDetectSlots);
  // Rotating a phone changes the stage size; redraw so corner handles keep their on-screen size.
  addEventListener('resize', () => { if (S.view === 'camera' && !drag) renderPoly(); });
}
function segOn(id, f) { document.querySelectorAll(`#${id} button[data-f]`).forEach((b) => b.classList.toggle('on', b.dataset.f === f)); }
function wireLists() {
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
}
function wireQR() {
  $('qrBase').value = remembered(QR_KEY);
  $('qrBase').addEventListener('change', () => { remember(QR_KEY, $('qrBase').value.trim()); drawQR(); });
  $('qrPrint').addEventListener('click', printQR);
}
async function signOut() {
  closeCam();
  if (S.preview) { sessionStorage.removeItem(PREVIEW_KEY); location.replace('login.html'); return; }
  await Promise.race([Promise.allSettled([cam.beats, cam.slotsReset]), sleep(2000)]); // these need the session
  const { error } = await S.db.auth.signOut();
  // Without a connection the sign-in stays on this device, and the login page would lead straight back here.
  if (error) return toast(`Could not log out: ${error.message}`, true);
  location.replace('login.html');
}

// ---------------- Entrance QR code (opens the public live-slots page) ----------------
// Why an input: the public site is a separate Vercel project on its own domain, so the operator enters it once.
function drawQR() {
  const base = $('qrBase').value.trim().replace(/\/+$/, '');
  const ok = /^https?:\/\/[^\s/]+/i.test(base);
  ['qr', 'qrDl', 'qrPrint'].forEach((id) => { $(id).hidden = !ok; });
  document.querySelector('.qr-frame').classList.toggle('has-qr', ok);
  $('qrUrl').textContent = '';
  $('qrWarn').textContent = ok ? '' : base ? 'Use the full address, starting with https://' : 'Enter the public site address to make the QR code.';
  if (!ok) return;
  const url = `${base}/spaces.html#slots/${FAC}`;
  $('qrUrl').textContent = url;
  try {
    const cv = $('qr'), g = cv.getContext('2d');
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
  const email = S.preview ? 'localhost · sample data' : S.user.email || '';
  const name = S.preview ? 'Local preview' : (email.split('@')[0] || 'Operator');
  $('userName').textContent = name;
  $('userEmail').textContent = email;
  $('avatar').textContent = name.replace(/[^a-z]/gi, '').slice(0, 2).toUpperCase() || 'OP';
}

// ---------------- Boot ----------------
async function boot() {
  S.db = await connect();
  if (S.db) {
    const session = await S.db.auth.getSession().then(({ data }) => data.session, () => null); // no answer: not signed in
    if (!session) return location.replace('login.html');
    S.user = session.user;
    S.db.auth.onAuthStateChange((_ev, now) => { if (!now) location.replace('login.html'); });
    try {
      await Promise.all([loadSlots(), loadHeartbeats(), loadSessions(), loadReviews()]);
    } catch (e) {
      toast(`Could not load data: ${e.message}`, true);
    }
  } else if (previewAllowed()) {
    S.preview = true;
    seedPreview();
    $('previewBar').hidden = false;
  } else {
    return location.replace('login.html');
  }
  $('app').hidden = false;
  setUser();
  [wireNavigation, wireSlots, wireCamera, wirePolygons, wireLists, wireQR].forEach((wire) => wire());
  loadSavedPoly();
  setRole('slots');
  renderParking();
  renderHeartbeats();
  renderReviewBadges();
  drawQR();
  setView(location.hash.slice(1) || 'parking', false);
  if (S.db) subscribe();
  setInterval(() => { renderHeartbeats(); tickDurations(); }, 1000);
}
boot();
