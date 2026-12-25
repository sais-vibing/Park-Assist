// Spaces: parking-area directory (#near), live bay map (#slots/<id>) and services (#services).
// Reads ONLY public tables (facilities, slots, camera_heartbeats). No plates, no sessions.
// UI: the Park Assist app design (topbar, area cards, counters, painted lot, tab bar).
import { connect, isFresh, isLocalhost } from './supa.js';

const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
const sound = (name) => { try { window.Sound?.[name]?.(); } catch { /* sound is optional */ } };
// Older links use /spaces.html?id=epcet; they still open that facility's live map.
const legacyId = new URLSearchParams(location.search).get('id');

const state = {
  db: null,            // Supabase client, or null in preview/offline mode
  mode: 'live',        // 'live' | 'preview' (localhost sample data) | 'offline' (public host, no config)
  reached: false,      // the live service has answered at least once
  facilities: [],
  slots: [],           // { id, facility_id, row_label, position, status, updated_at }
  heartbeats: {},      // role -> { role, facility_id, last_seen_at, is_active }
  view: 'near',
  facilityId: legacyId || null,
  lastStatus: {},      // bay id -> last shown status (for the change flash)
};

// ---------------- Fallback data (no Supabase config) ----------------
// The EPCET lot used by both fallbacks: one facility and its 10 bays, A1–A5 then B1–B5.
const EPCET = { id: 'epcet', name: 'EPCET', subtitle: 'East Point College of Engineering', city: 'Bengaluru', total_slots: 10, is_active: true };
const epcetSlots = (statusAt) => ['A', 'B'].flatMap((r, ri) => [1, 2, 3, 4, 5].map((p) => ({
  id: `${r}${p}`, facility_id: 'epcet', row_label: r, position: p, status: statusAt(ri * 5 + p - 1),
})));

// Preview: localhost only, sample data.
function previewData() {
  const pattern = ['occupied', 'available', 'occupied', 'occupied', 'available', 'available', 'occupied', 'occupied', 'available', 'occupied'];
  state.facilities = [{ ...EPCET }];
  state.slots = epcetSlots((i) => pattern[i]);
  const beat = () => { state.heartbeats.slots = { role: 'slots', facility_id: 'epcet', is_active: true, last_seen_at: new Date().toISOString() }; };
  beat();
  setInterval(beat, 2000);
  // Gently change one bay now and then so the preview feels alive.
  setInterval(() => {
    const s = state.slots[Math.floor(Math.random() * state.slots.length)];
    s.status = s.status === 'occupied' ? 'available' : 'occupied';
    render();
  }, 7000);
}

// Public host but no Supabase config yet: list the facility, show every bay as unknown, invent nothing.
function offlineData() {
  state.facilities = [{ ...EPCET }];
  state.slots = epcetSlots(() => 'unknown');
  state.heartbeats = {};
}

// ---------------- Live data ----------------
const LOAD_TIMEOUT = 10_000; // ms; a request that hangs must not stop the later ones
async function loadLive() {
  const db = state.db;
  const answers = Promise.all([
    db.from('facilities').select('id,name,subtitle,city,total_slots,is_active').eq('is_active', true).order('name'),
    db.from('slots').select('id,facility_id,row_label,position,status,updated_at'),
    db.from('camera_heartbeats').select('role,facility_id,last_seen_at,is_active'),
  ]);
  const tooLate = new Promise((_, fail) => setTimeout(() => fail(new Error('no answer')), LOAD_TIMEOUT));
  const [f, s, h] = await Promise.race([answers, tooLate]);
  if (f.error || s.error || h.error) throw f.error || s.error || h.error;
  // A Realtime event can overtake this answer: keep whichever row is newer.
  const held = Object.fromEntries(state.slots.map((row) => [row.id, row]));
  state.facilities = f.data;
  state.slots = s.data.map((row) => (Date.parse(held[row.id]?.updated_at) > Date.parse(row.updated_at) ? held[row.id] : row));
  state.heartbeats = Object.fromEntries(h.data.map((r) => [r.role, r]));
  state.reached = true;
}
// Realtime brings the changes. Reading everything now and then covers a socket that dropped silently,
// and a service that could not be reached when the page opened.
async function keepLoading() {
  try { await loadLive(); } catch { /* tried again below; old bays turn Unknown on their own */ }
  render();
  setTimeout(keepLoading, state.reached ? 30_000 : 15_000);
}

function subscribe() {
  state.db.channel('public-live')
    .on('postgres_changes', { event: '*', schema: 'public', table: 'slots' }, ({ new: row }) => {
      if (!row || !row.id) return;
      const i = state.slots.findIndex((s) => s.id === row.id);
      if (i >= 0) state.slots[i] = { ...state.slots[i], ...row }; else state.slots.push(row);
      render();
    })
    .on('postgres_changes', { event: '*', schema: 'public', table: 'camera_heartbeats' }, ({ new: row }) => {
      if (row && row.role) { state.heartbeats[row.role] = row; render(); }
    })
    .subscribe();
}

// ---------------- Status logic ----------------
// Why: a slot camera silent for more than 10 s means every bay is unknown. Never show a stale "available".
// Preview and offline modes override every live/stale label; returns null in live mode.
const byMode = (preview, offline) => (state.mode === 'preview' ? preview : state.mode === 'offline' ? offline : null);
const LABEL = { available: 'free', occupied: 'occupied', unknown: 'unknown' };
function slotsFresh(fid) {
  const hb = state.heartbeats.slots;
  return Boolean(hb && hb.facility_id === fid && isFresh(hb));
}
function effective(slot) {
  return slotsFresh(slot.facility_id) && slot.status in LABEL ? slot.status : 'unknown';
}
function counts(fid) {
  const c = { available: 0, occupied: 0, unknown: 0, total: 0 };
  state.slots.filter((s) => s.facility_id === fid).forEach((s) => { c[effective(s)]++; c.total++; });
  return c;
}
function ago(iso) {
  const sec = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000));
  return sec < 60 ? `${sec}s ago` : `${Math.round(sec / 60)} min ago`;
}
function badge(fid) {
  if (state.mode === 'preview') return '<span class="chip chip-demo"><i class="dot"></i>Preview data</span>';
  if (state.mode === 'offline') return '<span class="chip chip-off"><i class="dot"></i>Not connected</span>';
  return slotsFresh(fid) ? '<span class="chip chip-live"><i class="dot"></i>Live camera</span>' : '<span class="chip chip-off"><i class="dot"></i>Camera offline</span>';
}

const NO_ANSWER = 'Could not reach the live service. Trying again…';
const waiting = () => state.mode === 'live' && !state.reached;

// The page redraws every second. Untouched HTML stays in place, so a tap or the keyboard focus is never lost.
const drawn = {};
function setHtml(id, html) {
  if (drawn[id] === html) return;
  drawn[id] = html;
  $(id).innerHTML = html;
}

// ---------------- Directory (#near) ----------------
// How full an area is. "Full" is a claim about every bay, so one unknown bay is enough not to make it.
function areaLevel(c, total) {
  if (c.available) return c.available / total <= 0.25 ? 'low' : 'free';
  return c.occupied && !c.unknown ? 'full' : 'off';
}
function areaCard(f) {
  const c = counts(f.id);
  const total = f.total_slots || c.total;
  const level = areaLevel(c, total);
  const known = level !== 'off';
  const note = level === 'full' ? 'Full' : c.available === 1 && !c.unknown ? 'Last slot!' : '';
  return `<article class="card area-card${f.id === state.facilityId ? ' sel' : ''}">
      <div class="ac-top">
        <div>
          <div class="ac-name">${esc(f.name)}</div>
          <div class="ac-addr">${esc([f.subtitle, f.city].filter(Boolean).join(', '))}</div>
          <div class="ac-badge">${badge(f.id)}</div>
        </div>
        <div class="ac-dist">${known ? c.available : '–'}<small>free now</small></div>
      </div>
      <div class="bar ${level}"><i style="width:${known ? (c.available / total) * 100 : 0}%"></i></div>
      <div class="ac-meta"><span>${known ? `<b>${c.available}</b> free of ${total}` : `${total} slots · live count unavailable`}</span><span>${note}</span></div>
      <div class="ac-actions">
        <a class="btn btn-amber" href="#slots/${encodeURIComponent(f.id)}">View slots
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg></a>
      </div>
    </article>`;
}
function renderDirectory() {
  const q = $('#dirSearch').value.trim().toLowerCase();
  const list = state.facilities.filter((f) => [f.name, f.subtitle, f.city].join(' ').toLowerCase().includes(q));
  setHtml('#dirList', list.map(areaCard).join('')
    || `<p class="notfound">${waiting() ? NO_ANSWER : 'No parking area matches that search yet.'}</p>`);
}

// ---------------- Live slots (#slots/<id>) ----------------
const CAR_COLORS = ['#d9dde3', '#3e7bd6', '#f5b400', '#7a5af8', '#22b8cf', '#c27ba0', '#e06c3c'];
const carSvg = (c) => `<svg class="mini-car" viewBox="0 0 88 200" aria-hidden="true"><rect x="2" y="2" width="84" height="196" rx="30" fill="${c}" stroke="#15171b" stroke-width="3"/>
  <path d="M10 62 L18 38 Q44 26 70 38 L78 62 Z" fill="#1e2a38"/><rect x="12" y="68" width="64" height="74" rx="12" fill="#000" opacity=".15"/>
  <path d="M12 148 L76 148 L70 170 Q44 178 18 170 Z" fill="#1e2a38"/></svg>`;
let lotKey = '';

function showCounters(c) {
  $('#cFree').textContent = c?.available ?? '–';
  $('#cBusy').textContent = c?.occupied ?? '–';
  $('#cUnknown').textContent = c?.unknown ?? '–';
}
function showMessage(text) {
  $('#lotMsg').hidden = !text;
  $('#lotMsg').textContent = text;
}
function renderNoArea() {
  $('#slArea').textContent = 'Parking';
  $('#slAddr').textContent = $('#slUpdated').textContent = '';
  $('#reco').hidden = true;
  showCounters(null);
  showMessage('');
  lotKey = '';
  $('#lot').innerHTML = `<p class="notfound">${waiting() ? NO_ANSWER : 'This parking area is not available. Go back to see all parking spaces.'}</p>`;
}
function renderReco(rec, live, c) {
  const [slot, text] = rec ? [rec.id, `Nearest free slot to the entrance. Drive in and park at <b>${esc(rec.id)}</b>.`]
    : !live ? ['?', 'The bay camera is not reporting, so we cannot recommend a slot right now.']
      : c.unknown || !c.total ? ['?', 'No slot is known to be free right now, but some could not be checked.']
        : ['FULL', 'No free slots right now. Try another parking area nearby.'];
  $('#reco').hidden = false;
  $('#reco').classList.toggle('none', !rec);
  $('#recoSlot').textContent = slot;
  setHtml('#recoText', text);
}
// Rebuild the lot only when something visible changed.
function renderLot(bays, rec) {
  const key = bays.map((s) => s.id + effective(s)).join('|') + (rec ? rec.id : '');
  if (key === lotKey) return;
  const first = lotKey === '';
  lotKey = key;
  let changed = false;
  const bay = (s) => {
    const st = effective(s);
    const prev = state.lastStatus[s.id];
    const flash = prev && prev !== st;
    if (flash) changed = true;
    state.lastStatus[s.id] = st;
    const cls = [LABEL[st], s === rec ? 'rec' : '', flash ? 'flash' : '', flash && st === 'occupied' ? 'enter' : ''].join(' ');
    const inner = st === 'occupied' ? carSvg(CAR_COLORS[(s.position * 3 + (s.row_label === 'B' ? 1 : 0)) % CAR_COLORS.length])
      : `<span class="p">${st === 'unknown' ? '?' : 'P'}</span>`;
    return `<div class="bay ${cls}" role="img" aria-label="Bay ${esc(s.id)}: ${LABEL[st]}">${inner}<span class="code">${esc(s.id)}</span></div>`;
  };
  const row = (label) => bays.filter((s) => s.row_label === label).map(bay).join('');
  $('#lot').innerHTML = `<div class="lot-row top">${row('A')}</div><div class="lot-lane">ENTRY →</div><div class="lot-row bottom">${row('B')}</div>`;
  if (changed && !first) sound('ping');
}
function renderSlots() {
  const fac = state.facilities.find((f) => f.id === state.facilityId);
  if (!fac) return renderNoArea();
  document.title = `${fac.name} · Live slots · Park Assist`;
  $('#slArea').textContent = fac.name;
  $('#slAddr').textContent = [fac.subtitle, fac.city].filter(Boolean).join(', ');

  const live = slotsFresh(fac.id);
  const c = counts(fac.id);
  showCounters(c);
  $('#slUpdated').textContent = byMode('Preview data · localhost only', 'Live service not connected')
    ?? (live ? `Live · camera checked in ${ago(state.heartbeats.slots.last_seen_at)}` : 'Camera offline for over 10 s');

  const bays = state.slots.filter((s) => s.facility_id === fac.id)
    .sort((a, b) => a.row_label.localeCompare(b.row_label) || a.position - b.position);
  // Nearest free slot to the entrance: the first available bay in A1–A5, then B1–B5. Only when the camera is live.
  const rec = bays.find((s) => effective(s) === 'available');
  renderReco(rec, live, c);
  renderLot(bays, rec);
  showMessage(live ? '' : byMode('', 'Live data is not connected yet, so every slot shows Unknown instead of guessing.')
    ?? 'The bay camera is not reporting right now, so we show every slot as Unknown instead of guessing.');
}

// ---------------- Chrome: live chip and banner ----------------
function renderChrome() {
  const chip = $('#liveChip');
  const fid = state.facilityId || state.facilities[0]?.id;
  const live = fid && slotsFresh(fid);
  const [cls, text] = byMode(['chip-demo', 'Preview'], ['chip-off', 'Offline'])
    ?? (waiting() ? ['chip-off', 'No connection'] : live ? ['chip-live', 'Live'] : ['chip-off', 'Camera offline']);
  chip.className = `chip ${cls}`;
  setHtml('#liveChip', `<i class="dot"></i>${text}`);
  const banner = $('#modeBanner');
  document.body.classList.toggle('demo', state.mode !== 'live');
  banner.textContent = state.mode === 'preview'
    ? 'Local preview (localhost only): sample data, nothing here is live.'
    : 'The live service is not connected yet, so every slot shows Unknown.';
}

function render() {
  renderChrome();
  if (state.view === 'near') renderDirectory();
  if (state.view === 'slots') renderSlots();
}

// ---------------- Router: #near, #slots/<id>, #services ----------------
function route() {
  const [v, id] = (location.hash.slice(1) || (state.facilityId && legacyId ? 'slots' : 'near')).split('/');
  const view = ['near', 'slots', 'services'].includes(v) ? v : 'near';
  if (id) { try { state.facilityId = decodeURIComponent(id); } catch { /* a damaged link: keep the current area */ } }
  if (view === 'slots' && !state.facilityId) state.facilityId = state.facilities[0]?.id || 'epcet';
  if (view === 'slots') { lotKey = ''; state.lastStatus = {}; }
  state.view = view;
  $$('.view').forEach((s) => s.classList.toggle('on', s.id === `v-${view}`));
  $$('.tab').forEach((t) => t.classList.toggle('on', t.dataset.v === view));
  $('.tab[data-v="slots"]').href = `#slots/${encodeURIComponent(state.facilityId || 'epcet')}`;
  if (view !== 'slots') document.title = 'Park Assist – Find Parking';
  scrollTo({ top: 0 });
  render();
}

// ---------------- Boot ----------------
async function boot() {
  addEventListener('hashchange', route);
  $('#dirSearch').addEventListener('input', renderDirectory);
  $$('.tab, .btn').forEach((b) => b.addEventListener('pointerdown', () => sound('click')));

  state.db = await connect();
  if (state.db) {
    subscribe();
    await keepLoading();
  } else if (isLocalhost) {
    state.mode = 'preview';
    previewData();
  } else {
    state.mode = 'offline';
    offlineData();
  }
  route();
  setInterval(render, 1000); // staleness must flip to Unknown even when no events arrive
}
boot();
