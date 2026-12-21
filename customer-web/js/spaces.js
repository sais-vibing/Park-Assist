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
  facilities: [],
  slots: [],           // { id, facility_id, row_label, position, status, updated_at }
  heartbeats: {},      // role -> { role, facility_id, last_seen_at, is_active }
  view: 'near',
  facilityId: legacyId || null,
  lastStatus: {},      // bay id -> last shown status (for the change flash)
};

// ---------------- Preview data (localhost only, no Supabase config yet) ----------------
function previewData() {
  const pattern = ['occupied', 'available', 'occupied', 'occupied', 'available', 'available', 'occupied', 'occupied', 'available', 'occupied'];
  state.facilities = [{ id: 'epcet', name: 'EPCET', subtitle: 'East Point College of Engineering', city: 'Bengaluru', total_slots: 10, is_active: true }];
  state.slots = ['A', 'B'].flatMap((r, ri) => [1, 2, 3, 4, 5].map((p) => ({
    id: `${r}${p}`, facility_id: 'epcet', row_label: r, position: p, status: pattern[ri * 5 + p - 1],
  })));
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
  state.facilities = [{ id: 'epcet', name: 'EPCET', subtitle: 'East Point College of Engineering', city: 'Bengaluru', total_slots: 10, is_active: true }];
  state.slots = ['A', 'B'].flatMap((r) => [1, 2, 3, 4, 5].map((p) => ({ id: `${r}${p}`, facility_id: 'epcet', row_label: r, position: p, status: 'unknown' })));
  state.heartbeats = {};
}

// ---------------- Live data ----------------
async function loadLive() {
  const db = state.db;
  const [f, s, h] = await Promise.all([
    db.from('facilities').select('id,name,subtitle,city,total_slots,is_active').eq('is_active', true).order('name'),
    db.from('slots').select('id,facility_id,row_label,position,status,updated_at'),
    db.from('camera_heartbeats').select('role,facility_id,last_seen_at,is_active'),
  ]);
  if (f.error || s.error || h.error) throw f.error || s.error || h.error;
  state.facilities = f.data;
  state.slots = s.data;
  state.heartbeats = Object.fromEntries(h.data.map((r) => [r.role, r]));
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
  // Safety net if the socket silently drops: refetch now and then.
  setInterval(() => loadLive().then(render).catch(() => {}), 30_000);
}

// ---------------- Status logic ----------------
// Why: a slot camera silent for more than 10 s means every bay is unknown. Never show a stale "available".
function slotsFresh(fid) {
  const hb = state.heartbeats.slots;
  return Boolean(hb && hb.facility_id === fid && isFresh(hb));
}
function effective(slot) {
  return slotsFresh(slot.facility_id) ? slot.status : 'unknown';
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
const directionsUrl = (f) => `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent([f.subtitle || f.name, f.city].filter(Boolean).join(', '))}`;
function badge(fid) {
  if (state.mode === 'preview') return '<span class="chip chip-demo"><i class="dot"></i>Preview data</span>';
  if (state.mode === 'offline') return '<span class="chip chip-off"><i class="dot"></i>Not connected</span>';
  return slotsFresh(fid) ? '<span class="chip chip-live"><i class="dot"></i>Live camera</span>' : '<span class="chip chip-off"><i class="dot"></i>Camera offline</span>';
}

// ---------------- Directory (#near) ----------------
function renderDirectory() {
  const q = $('#dirSearch').value.trim().toLowerCase();
  const list = state.facilities.filter((f) => !q || `${f.name} ${f.subtitle} ${f.city}`.toLowerCase().includes(q));
  $('#dirList').innerHTML = list.length ? list.map((f) => {
    const c = counts(f.id);
    const live = slotsFresh(f.id);
    const total = f.total_slots || c.total;
    const pct = live && total ? (c.available / total) * 100 : 0;
    const level = !live ? 'off' : c.available === 0 ? 'full' : c.available / total <= 0.25 ? 'low' : 'free';
    return `<article class="card area-card${f.id === state.facilityId ? ' sel' : ''}">
      <div class="ac-top">
        <div>
          <div class="ac-name">${esc(f.name)}</div>
          <div class="ac-addr">${esc(f.subtitle)}${f.city ? ', ' + esc(f.city) : ''}</div>
          <div style="margin-top:8px">${badge(f.id)}</div>
        </div>
        <div class="ac-dist">${live ? c.available : '–'}<small>free now</small></div>
      </div>
      <div class="bar ${level}"><i style="width:${pct}%"></i></div>
      <div class="ac-meta"><span>${live ? `<b>${c.available}</b> free of ${total}` : `${total} slots · live count unavailable`}</span><span>${live && c.available === 0 ? 'Full' : live && c.available === 1 ? 'Last slot!' : ''}</span></div>
      <div class="ac-actions">
        <a class="btn btn-amber" href="#slots/${encodeURIComponent(f.id)}">View slots</a>
        <a class="btn btn-ghost" href="${directionsUrl(f)}" target="_blank" rel="noopener">Directions</a>
      </div>
    </article>`;
  }).join('') : '<p class="notfound">No parking area matches that search yet.</p>';
}

// ---------------- Live slots (#slots/<id>) ----------------
const CAR_COLORS = ['#d9dde3', '#3e7bd6', '#f5b400', '#7a5af8', '#22b8cf', '#c27ba0', '#e06c3c'];
const carSvg = (c) => `<svg class="mini-car" viewBox="0 0 88 200" aria-hidden="true"><rect x="2" y="2" width="84" height="196" rx="30" fill="${c}" stroke="#15171b" stroke-width="3"/>
  <path d="M10 62 L18 38 Q44 26 70 38 L78 62 Z" fill="#1e2a38"/><rect x="12" y="68" width="64" height="74" rx="12" fill="#000" opacity=".15"/>
  <path d="M12 148 L76 148 L70 170 Q44 178 18 170 Z" fill="#1e2a38"/></svg>`;
const LABEL = { available: 'free', occupied: 'occupied', unknown: 'unknown' };
let lotKey = '';

function renderSlots() {
  const fac = state.facilities.find((f) => f.id === state.facilityId);
  if (!fac) {
    $('#slArea').textContent = 'Parking';
    $('#lot').innerHTML = '<p class="notfound">This parking area is not available. Go back to see all parking spaces.</p>';
    $('#lotMsg').hidden = true;
    return;
  }
  document.title = `${fac.name} · Live slots · Park Assist`;
  $('#slArea').textContent = fac.name;
  $('#slAddr').textContent = [fac.subtitle, fac.city].filter(Boolean).join(', ');
  $('#slDir').href = directionsUrl(fac);

  const live = slotsFresh(fac.id);
  const c = counts(fac.id);
  $('#cFree').textContent = c.available;
  $('#cBusy').textContent = c.occupied;
  $('#cUnknown').textContent = c.unknown;

  const hb = state.heartbeats.slots;
  $('#slUpdated').textContent = state.mode === 'preview' ? 'Preview data · localhost only'
    : state.mode === 'offline' ? 'Live service not connected'
      : live ? `Live · camera checked in ${ago(hb.last_seen_at)}` : 'Camera offline for over 10 s';

  // Nearest free slot to the entrance: the first available bay in A1–A5, then B1–B5. Only when the camera is live.
  const ordered = state.slots.filter((s) => s.facility_id === fac.id)
    .sort((a, b) => a.row_label.localeCompare(b.row_label) || a.position - b.position);
  const rec = live ? ordered.find((s) => s.status === 'available') : null;
  const reco = $('#reco');
  reco.classList.toggle('none', !rec);
  $('#recoSlot').textContent = rec ? rec.id : live ? 'FULL' : '?';
  $('#recoText').innerHTML = rec ? `Nearest free slot to the entrance. Drive in and park at <b>${esc(rec.id)}</b>.`
    : live ? 'No free slots right now. Try another parking area nearby.'
      : 'The bay camera is not reporting, so we cannot recommend a slot right now.';

  // Rebuild the lot only when something visible changed.
  const key = ordered.map((s) => s.id + effective(s)).join('|') + (rec ? rec.id : '');
  if (key !== lotKey) {
    const first = lotKey === '';
    lotKey = key;
    let changed = false;
    const bay = (s) => {
      const st = effective(s);
      const prev = state.lastStatus[s.id];
      const flash = prev && prev !== st;
      if (flash) changed = true;
      const cls = [LABEL[st], rec && s.id === rec.id ? 'rec' : '', flash ? 'flash' : '', prev && prev !== 'occupied' && st === 'occupied' ? 'enter' : ''].join(' ');
      const inner = st === 'occupied' ? carSvg(CAR_COLORS[(s.position * 3 + (s.row_label === 'B' ? 1 : 0)) % CAR_COLORS.length])
        : st === 'unknown' ? '<span class="p">?</span>' : '<span class="p">P</span>';
      state.lastStatus[s.id] = st;
      return `<div class="bay ${cls}" role="img" aria-label="Bay ${s.id}: ${LABEL[st]}">${inner}<span class="code">${s.id}</span></div>`;
    };
    const rowA = ordered.filter((s) => s.row_label === 'A').map(bay).join('');
    const rowB = ordered.filter((s) => s.row_label === 'B').map(bay).join('');
    $('#lot').innerHTML = `<div class="lot-row top">${rowA}</div><div class="lot-lane">ENTRY →</div><div class="lot-row bottom">${rowB}</div>`;
    if (changed && !first) sound('ping');
  }

  $('#lotMsg').hidden = live || state.mode === 'preview';
  $('#lotMsg').textContent = state.mode === 'offline'
    ? 'Live data is not connected yet, so every slot shows Unknown instead of guessing.'
    : 'The bay camera is not reporting right now, so we show every slot as Unknown instead of guessing.';
}

// ---------------- Chrome: live chip and banner ----------------
function renderChrome() {
  const chip = $('#liveChip');
  const fid = state.facilityId || state.facilities[0]?.id;
  const live = fid && slotsFresh(fid);
  const [cls, text] = state.mode === 'preview' ? ['chip-demo', 'Preview']
    : state.mode === 'offline' ? ['chip-off', 'Offline']
      : live ? ['chip-live', 'Live'] : ['chip-off', 'Camera offline'];
  chip.className = `chip ${cls}`;
  chip.innerHTML = `<i class="dot"></i>${text}`;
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
  if (id) state.facilityId = decodeURIComponent(id);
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
(async function boot() {
  addEventListener('hashchange', route);
  $('#dirSearch').addEventListener('input', renderDirectory);
  $$('.tab, .btn').forEach((b) => b.addEventListener('pointerdown', () => sound('click')));

  state.db = await connect();
  if (state.db) {
    try { await loadLive(); subscribe(); }
    catch {
      state.facilities = [];
      $('#lotMsg').hidden = false;
      $('#lotMsg').textContent = 'Could not reach the live service. Retrying…';
      setTimeout(() => location.reload(), 15_000);
    }
  } else if (isLocalhost) {
    state.mode = 'preview';
    previewData();
  } else {
    state.mode = 'offline';
    offlineData();
  }
  route();
  setInterval(render, 1000); // staleness must flip to Unknown even when no events arrive
})();
