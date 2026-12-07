// Park Assist Operations dashboard.
// Views: Parking spaces (map + manual override), Camera (3 modes + polygon editor), Sessions, Review Queue.
// Every operator write goes through Supabase with the signed-in user's session (RLS: authenticated only).
import { connect, previewAllowed, PREVIEW_KEY, isFresh } from './supa.js';
import { carSVG } from './car.js';

const FAC = 'epcet';
const ROLES = { entrance: 'Entry', slots: 'Slots', exit: 'Exit' };
const $ = (id) => document.getElementById(id);
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const normPlate = (p) => String(p || '').toUpperCase().replace(/[\s-]/g, ''); // never swaps O/0 or I/1

const S = {
  db: null, preview: false, user: null,
  slots: [], hb: {}, sessions: [], reviews: [],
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
function toast(text) {
  $('toast').textContent = text; $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3200);
}

// ---------------- Data ----------------
async function loadSlots() {
  const { data, error } = await S.db.from('slots').select('*').eq('facility_id', FAC).order('row_label').order('position');
  if (error) throw error; S.slots = data;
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

const debounced = {};
function later(key, fn) { clearTimeout(debounced[key]); debounced[key] = setTimeout(fn, 250); }

function subscribe() {
  S.db.channel('ops-live')
    .on('postgres_changes', { event: '*', schema: 'public', table: 'slots' }, ({ new: row }) => {
      if (!row?.id) return;
      const i = S.slots.findIndex((s) => s.id === row.id);
      if (detect.pending && i >= 0 && S.slots[i].status === row.status) detectArrived(row);
      if (i >= 0) S.slots[i] = row; else S.slots.push(row);
      renderParking();
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'camera_heartbeats' }, ({ new: row }) => {
      if (row?.role) { S.hb[row.role] = row; renderHeartbeats(); }
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'parking_sessions' }, () => later('s', () => loadSessions().then(renderSessions)))
    .on('postgres_changes', { event: '*', schema: 'public', table: 'review_items' }, () => later('r', () => loadReviews().then(renderReviews)))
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
const VIEWS = ['parking', 'camera', 'sessions', 'review'];
function setView(v, push = true) {
  if (!VIEWS.includes(v)) v = 'parking';
  S.view = v;
  document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('is-active', b.dataset.view === v));
  document.querySelectorAll('[data-panel]').forEach((p) => { p.hidden = p.dataset.panel !== v; });
  if (push && location.hash !== `#${v}`) history.replaceState(null, '', `#${v}`);
  if (v === 'camera') renderPoly();
  if (v === 'review') renderReviews();
  if (v === 'sessions') renderSessions();
}

// ---------------- Parking map ----------------
const mqMobile = matchMedia('(max-width: 820px)');
let lotKey = '';
function renderParking() {
  const counts = { available: 0, occupied: 0, unknown: 0 };
  S.slots.forEach((s) => { counts[s.status] = (counts[s.status] || 0) + 1; });
  $('cFilled').textContent = counts.occupied;
  $('cEmpty').textContent = counts.available;
  $('cUnknown').textContent = counts.unknown;

  const orient = mqMobile.matches ? 'v' : 'h';
  const key = orient + S.selected + S.slots.map((s) => s.id + s.status).join();
  if (key === lotKey) return;
  lotKey = key;

  const card = document.querySelector('.lot-card');
  card.className = `lot-card ${orient}`;
  const row = (r) => S.slots.filter((s) => s.row_label === r).sort((a, b) => a.position - b.position).map((s) => {
    const rot = orient === 'h' ? (r === 'A' ? 180 : 0) : (r === 'A' ? 90 : -90);
    const [w, h] = orient === 'h' ? [100, 140] : [160, 100];
    const seed = s.id.charCodeAt(0) * 3 + s.position * 5;
    const inner = s.status === 'occupied' ? carSVG(w, h, rot, seed)
      : `<span class="tag">${s.status === 'available' ? s.id : 'Unknown'}</span>`;
    return `<button class="bay is-${s.status}${S.selected === s.id ? ' is-selected' : ''}" data-bay="${s.id}" aria-label="Bay ${s.id}: ${s.status}">${inner}<span class="bay-label">${s.id}</span></button>`;
  }).join('');
  const arrow = '<svg viewBox="0 0 56 28" aria-hidden="true"><path d="M4 14h44M36 4l12 10-12 10"/></svg>';
  $('lot').className = `lot ${orient}`;
  $('lot').innerHTML = `<div class="row-bays row-a">${row('A')}</div><div class="lane">${arrow}${arrow}${arrow}</div><div class="row-bays row-b">${row('B')}</div>`;
  card.querySelectorAll('.edge').forEach((e) => e.remove());
  card.insertAdjacentHTML('beforeend', '<span class="edge entry">Entry</span><span class="edge exit">Exit</span>');

  $('bayChips').innerHTML = S.slots.map((s) => {
    const c = s.status === 'available' ? 'var(--yellow)' : s.status === 'occupied' ? '#E6E6EA' : 'var(--slate)';
    return `<button class="chip${S.selected === s.id ? ' is-selected' : ''}" data-bay="${s.id}"><i style="background:${c}"></i>${s.id}</button>`;
  }).join('');
  const sel = S.slots.find((s) => s.id === S.selected);
  $('ovMsg').textContent = sel ? `Bay ${sel.id} is stored as ${sel.status}.` : 'Select a bay on the map or above.';
  document.querySelectorAll('#ovSeg button').forEach((b) => { b.disabled = !sel; b.classList.toggle('is-on', !!sel && b.dataset.status === sel.status); });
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

function renderHeartbeats() {
  $('hbPills').innerHTML = Object.entries(ROLES).map(([role, label]) => {
    const hb = S.hb[role];
    const live = isFresh(hb);
    return `<span class="hb${live ? ' is-live' : ''}" title="${esc(hb?.source_type || 'no source')}"><i></i>${label} · ${live ? `live ${ago(hb.last_seen_at)}` : 'offline'}</span>`;
  }).join('');
  $('staleBanner').hidden = isFresh(S.hb.slots);
}

// ---------------- Camera (3 modes) ----------------
const cam = { stream: null, role: '', streaming: false, timer: null, busy: false, frames: 0, deviceId: '' };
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
  const video_ = cam.deviceId
    ? { deviceId: { exact: cam.deviceId }, width: { ideal: 1280 }, height: { ideal: 720 } }
    : { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } };
  try {
    cam.stream = await navigator.mediaDevices.getUserMedia({ video: video_, audio: false });
  } catch (e) {
    return toast(e.name === 'NotAllowedError' ? 'Camera permission was denied.' : `Could not open camera: ${e.message}`);
  }
  video.srcObject = cam.stream;
  $('stageEmpty').hidden = true;
  $('openCam').disabled = true; $('closeCam').disabled = false; $('streamBtn').disabled = false;
  $('sStatus').textContent = 'Camera open';
  listDevices();
}
video.addEventListener('loadedmetadata', () => {
  $('sRes').textContent = `${video.videoWidth} × ${video.videoHeight}`;
  $('stage').style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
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

async function heartbeat(active) {
  const row = { role: cam.role, facility_id: FAC, source_type: sourceType(), is_active: active, last_seen_at: new Date().toISOString() };
  if (S.preview) { S.hb[cam.role] = { ...S.hb[cam.role], ...row }; renderHeartbeats(); return; }
  const { error } = await S.db.from('camera_heartbeats').upsert(row, { onConflict: 'role' });
  if (error) throw error;
}

// Upload ONLY the newest frame, about once a second, overwriting one file per role.
async function sendFrame() {
  if (cam.busy || !cam.streaming || !video.videoWidth) return;
  cam.busy = true;
  try {
    // Cap the LONG side at 1280 px (not the width at 960): a landscape 1280x720 frame keeps full
    // resolution, so a number plate stays large and sharp enough for OCR. ~300-400 KB per frame.
    const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((r) => canvas.toBlob(r, 'image/jpeg', 0.8));
    if (!S.preview) {
      const { error } = await S.db.storage.from('live-frames').upload(`${FAC}/${cam.role}.jpg`, blob, { upsert: true, contentType: 'image/jpeg', cacheControl: '0' });
      if (error) throw error;
    }
    await heartbeat(true);
    cam.frames++;
    $('sFrames').textContent = cam.frames;
    $('sLast').textContent = `${fmtIST(new Date().toISOString())} · ${Math.round(blob.size / 1024)} KB`;
    $('sStatus').textContent = S.preview ? 'Streaming (preview: not uploaded)' : 'Streaming';
  } catch (e) {
    $('sStatus').textContent = `Upload failed: ${e.message || e}`; // next tick simply tries again
  } finally {
    cam.busy = false;
  }
}
function startStreaming() {
  cam.streaming = true; cam.frames = 0;
  $('streamBtn').textContent = 'Stop streaming'; $('streamBtn').classList.add('is-live');
  $('recBadge').hidden = false;
  sendFrame();
  cam.timer = setInterval(sendFrame, 1000);
}
function stopStreaming() {
  if (!cam.streaming) return;
  cam.streaming = false;
  clearInterval(cam.timer);
  $('streamBtn').textContent = 'Start streaming'; $('streamBtn').classList.remove('is-live');
  $('recBadge').hidden = true;
  $('sStatus').textContent = cam.stream ? 'Camera open' : 'Idle';
  heartbeat(false).catch(() => {});
}
function setRole(role) {
  if (role === cam.role) return;
  if (cam.streaming) { stopStreaming(); toast('Streaming stopped. Press Start to stream in the new mode.'); }
  cam.role = role;
  document.querySelectorAll('#modeSeg button').forEach((b) => { const on = b.dataset.role === role; b.classList.toggle('is-on', on); b.setAttribute('aria-selected', String(on)); });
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
const vh = () => { const r = video.videoWidth ? video.videoHeight / video.videoWidth : 9 / 16; return Math.round(VW * r); };
function renderPoly() {
  const H = vh();
  const svg = $('polyLayer');
  svg.setAttribute('viewBox', `0 0 ${VW} ${H}`);
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.innerHTML = Object.entries(S.poly).map(([id, pts]) => {
    const P = pts.map(([x, y]) => [x * VW, y * H]);
    const cx = P.reduce((a, p) => a + p[0], 0) / 4, cy = P.reduce((a, p) => a + p[1], 0) / 4;
    return `<g data-id="${id}"><polygon points="${P.map((p) => p.join(',')).join(' ')}"/><text x="${cx}" y="${cy}">${id}</text>${P.map((p, k) => `<circle data-k="${k}" cx="${p[0]}" cy="${p[1]}" r="13"/>`).join('')}</g>`;
  }).join('');
}
function updatePolyEl(id) {
  const H = vh();
  const g = $('polyLayer').querySelector(`g[data-id="${id}"]`);
  const P = S.poly[id].map(([x, y]) => [x * VW, y * H]);
  g.querySelector('polygon').setAttribute('points', P.map((p) => p.join(',')).join(' '));
  const t = g.querySelector('text');
  t.setAttribute('x', P.reduce((a, p) => a + p[0], 0) / 4); t.setAttribute('y', P.reduce((a, p) => a + p[1], 0) / 4);
  g.querySelectorAll('circle').forEach((c, k) => { c.setAttribute('cx', P[k][0]); c.setAttribute('cy', P[k][1]); });
}
let drag = null;
$('polyLayer').addEventListener('pointerdown', (e) => {
  const c = e.target.closest('circle');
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
  const scale = Math.min(1, 1600 / Math.max(video.videoWidth, video.videoHeight)); // bucket limit is 2 MB
  grabCanvas.width = Math.round(video.videoWidth * scale);
  grabCanvas.height = Math.round(video.videoHeight * scale);
  grabCanvas.getContext('2d').drawImage(video, 0, 0, grabCanvas.width, grabCanvas.height);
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
    return `<tr>
      <td data-l="Plate"><span class="plate">${esc(s.plate_normalized)}</span>${raw}</td>
      <td data-l="Entry (IST)">${fmtIST(s.entry_at)}</td>
      <td data-l="Exit (IST)">${fmtIST(s.exit_at)}</td>
      <td data-l="Duration" class="mono">${dur}</td>
      <td data-l="Status"><span class="st st-${s.status}">${s.status === 'active' ? 'Active' : 'Closed'}</span></td>
    </tr>`;
  }).join('') : `<tr><td colspan="5" class="empty">No ${S.sessFilter === 'all' ? '' : S.sessFilter + ' '}sessions${q ? ` match “${esc(q)}”` : ' yet'}.</td></tr>`;
}
function tickDurations() {
  document.querySelectorAll('#sessBody [data-entry]').forEach((el) => { el.textContent = fmtDur((Date.now() - Date.parse(el.dataset.entry)) / 1000); });
}

// ---------------- Review Queue ----------------
const REASONS = { unreadable: 'Unreadable', invalid_plate: 'Invalid plate', duplicate_entry: 'Duplicate entry', unmatched_exit: 'Unmatched exit', conflict: 'Conflict' };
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
}
function renderReviews() {
  renderReviewBadges();
  if (S.view !== 'review') return;
  const list = S.reviews.filter((r) => r.status === S.revFilter);
  $('reviewGrid').innerHTML = list.length ? list.map((r) => `
    <article class="review-card" data-id="${r.id}">
      <div class="crop"><span>Loading crop…</span></div>
      <div class="rc-body">
        <div class="rc-top"><span class="ocr">${esc(r.plate_raw || '— no text —')}</span><span class="reason r-${esc(r.reason)}">${esc(REASONS[r.reason] || r.reason)}</span></div>
        <div class="rc-meta"><span>${esc(ROLES[r.role] || r.role || '—')} camera</span><span>${fmtIST(r.created_at)} IST</span></div>
        ${r.status === 'open' ? `
          <label class="field"><span>Correct plate</span><input data-plate value="${esc(normPlate(r.plate_raw))}" autocapitalize="characters" spellcheck="false"></label>
          <label class="field"><span>Note (optional)</span><input data-note placeholder="e.g. checked on CCTV"></label>
          <div class="rc-actions">
            <button class="btn-ghost" data-act="approve" ${r.plate_raw ? '' : 'disabled'}>Approve</button>
            <button class="btn-ghost" data-act="correct">Correct</button>
            <button class="btn-yellow" data-act="resolve">Resolve</button>
          </div>` : `<p class="rc-note">${esc(r.resolution_note || 'Resolved')}</p>`}
      </div>
    </article>`).join('') : `<p class="empty panel">${S.revFilter === 'open' ? 'Nothing to review. Every plate was read cleanly.' : 'No resolved items yet.'}</p>`;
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
  document.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));
  $('cameraCta').addEventListener('click', () => setView('camera'));
  $('bell').addEventListener('click', () => { S.revFilter = 'open'; segOn('revSeg', 'open'); setView('review'); });
  addEventListener('hashchange', () => setView(location.hash.slice(1), false));

  document.querySelector('.park-grid').addEventListener('click', (e) => {
    const b = e.target.closest('[data-bay]');
    if (b) { S.selected = b.dataset.bay; renderParking(); }
    const st = e.target.closest('#ovSeg button');
    if (st && S.selected) setSlotStatus(S.selected, st.dataset.status);
  });
  mqMobile.addEventListener('change', renderParking);

  $('openCam').addEventListener('click', openCam);
  $('closeCam').addEventListener('click', closeCam);
  $('streamBtn').addEventListener('click', () => (cam.streaming ? stopStreaming() : startStreaming()));
  $('deviceSelect').addEventListener('change', (e) => { cam.deviceId = e.target.value; if (cam.stream) openCam(); });
  $('modeSeg').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) setRole(b.dataset.role); });
  $('autoGrid').addEventListener('click', () => { S.poly = autoGrid(); renderPoly(); $('polyMsg').textContent = 'Grid placed. Drag corners, then Save.'; });
  $('resetPoly').addEventListener('click', () => { loadSavedPoly(); renderPoly(); $('polyMsg').textContent = 'Reloaded the saved polygons.'; });
  $('savePoly').addEventListener('click', savePoly);
  $('autoDetect').addEventListener('click', autoDetectSlots);
  addEventListener('pagehide', () => { stopStreaming(); closeTracks(); });

  const seg = (id, key, render) => $(id).addEventListener('click', (e) => {
    const b = e.target.closest('button'); if (!b) return;
    S[key] = b.dataset.f; segOn(id, b.dataset.f); render();
  });
  seg('sessSeg', 'sessFilter', renderSessions);
  seg('revSeg', 'revFilter', renderReviews);
  $('sessSearch').addEventListener('input', renderSessions);
  $('topSearch').addEventListener('input', (e) => {
    $('sessSearch').value = e.target.value;
    if (e.target.value && S.view !== 'sessions') { S.sessFilter = 'all'; segOn('sessSeg', 'all'); setView('sessions'); }
    renderSessions();
  });
  $('reviewGrid').addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]'); if (!b) return;
    const card = b.closest('.review-card');
    resolveReview(card.dataset.id, b.dataset.act, card);
  });

  $('signOut').addEventListener('click', async () => {
    stopStreaming();
    if (S.preview) { sessionStorage.removeItem(PREVIEW_KEY); location.replace('login.html'); return; }
    await S.db.auth.signOut();
    location.replace('login.html');
  });
}
function segOn(id, f) { document.querySelectorAll(`#${id} button`).forEach((b) => b.classList.toggle('is-on', b.dataset.f === f)); }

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
  setView(location.hash.slice(1) || 'parking', false);
  setInterval(() => { renderHeartbeats(); tickDurations(); }, 1000);
})();
