// Spaces: facility directory (/spaces.html) and live bay map (/spaces.html?id=epcet).
// Reads ONLY public tables (facilities, slots, camera_heartbeats). No plates, no sessions.
import { connect, isFresh, isLocalhost } from './supa.js';
import { carSVG } from './car.js';

const $ = (id) => document.getElementById(id);
const facilityId = new URLSearchParams(location.search).get('id');

const state = {
  db: null,            // Supabase client, or null in preview mode
  mode: 'live',        // 'live' | 'preview' (localhost sample data) | 'offline' (public host, no config)
  facilities: [],
  slots: [],           // { id, facility_id, row_label, position, status, updated_at }
  heartbeats: {},      // role -> { role, facility_id, last_seen_at, is_active }
};

// ---------------- Preview data (no Supabase config yet) ----------------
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
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));

// ---------------- Directory ----------------
function renderDirectory() {
  const q = $('dirSearch').value.trim().toLowerCase();
  const list = state.facilities.filter((f) => !q || `${f.name} ${f.subtitle} ${f.city}`.toLowerCase().includes(q));
  $('dirList').innerHTML = list.length ? list.map((f) => {
    const c = counts(f.id);
    const live = slotsFresh(f.id);
    const badge = state.mode === 'preview' ? ['badge-preview', 'Preview']
      : state.mode === 'offline' ? ['badge-off', 'Not connected']
        : live ? ['badge-live', 'Live'] : ['badge-off', 'Camera offline'];
    return `<li><a class="fac-card" href="spaces.html?id=${encodeURIComponent(f.id)}">
      <span class="fac-icon" aria-hidden="true">${esc(f.name.slice(0, 2))}</span>
      <span class="fac-main">
        <span class="fac-title">${esc(f.name)} <span class="badge ${badge[0]}">${badge[1]}</span></span>
        <span class="fac-sub">${esc(f.subtitle)}${f.city ? ', ' + esc(f.city) : ''}</span>
      </span>
      <span class="fac-count"><b>${live ? c.available : '–'}<span> / ${f.total_slots || c.total}</span></b><small>Available</small></span>
    </a></li>`;
  }).join('') : '<li class="dir-empty">No facility matches that search yet.</li>';
}

// ---------------- Live map ----------------
let lastKey = '';
function renderMap() {
  const fac = state.facilities.find((f) => f.id === facilityId);
  if (!fac) {
    $('lotMsg').hidden = false;
    $('lotMsg').textContent = 'This facility is not available. Go back to see all parking spaces.';
    return;
  }
  $('facName').textContent = fac.name;
  $('facSub').textContent = fac.subtitle || fac.city || '';
  document.title = `${fac.name} · Parking Spot · Park Assist`;

  const slots = state.slots.filter((s) => s.facility_id === fac.id).sort((a, b) => a.position - b.position);
  const key = slots.map((s) => s.id + effective(s)).join('|');
  if (key !== lastKey) {        // only rebuild bays when something actually changed
    lastKey = key;
    for (const [row, el, rot] of [['A', $('colA'), 90], ['B', $('colB'), -90]]) {
      el.innerHTML = slots.filter((s) => s.row_label === row).map((s) => {
        const st = effective(s);
        const seed = s.id.charCodeAt(0) * 3 + s.position * 5;
        const inner = st === 'occupied'
          ? `${carSVG(170, 100, rot, seed)}<span class="bay-id">${s.id}</span>`
          : st === 'available'
            ? `<span class="pill">${s.id}</span>`
            : `<span class="unk"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.3-1 .8-1 1.5M12 17h.01"/></svg>${s.id}</span>`;
        return `<div class="bay is-${st}" role="img" aria-label="Bay ${s.id}: ${st}">${inner}</div>`;
      }).join('');
    }
  }

  const c = counts(fac.id);
  $('nAv').textContent = c.available;
  $('nOc').textContent = c.occupied;
  $('nUn').textContent = c.unknown;

  const hb = state.heartbeats.slots;
  const fresh = $('fresh');
  const live = slotsFresh(fac.id);
  fresh.className = `fresh ${state.mode === 'preview' ? 'is-preview' : live ? 'is-live' : 'is-stale'}`;
  fresh.lastElementChild.textContent = state.mode === 'preview'
    ? 'Preview data (localhost only) · connect Supabase to go live'
    : state.mode === 'offline'
      ? 'Live service not connected · bays show Unknown'
      : live
      ? `Live · camera checked in ${ago(hb.last_seen_at)}`
      : 'Camera offline for over 10 s · bays show Unknown';
  $('lotMsg').hidden = live || state.mode === 'preview';
  $('lotMsg').textContent = state.mode === 'offline'
    ? 'Live data is not connected yet, so every bay shows Unknown instead of guessing.'
    : 'The bay camera is not reporting right now, so we show every bay as Unknown instead of guessing.';
}

function render() {
  if (facilityId) renderMap(); else renderDirectory();
}

// ---------------- Boot ----------------
(async function boot() {
  $(facilityId ? 'mapView' : 'directory').hidden = false;
  $('dirSearch').addEventListener('input', renderDirectory);

  state.db = await connect();
  if (state.db) {
    try { await loadLive(); subscribe(); }
    catch { state.facilities = []; $('lotMsg').hidden = false; $('lotMsg').textContent = 'Could not reach the live service. Retrying…'; setTimeout(() => location.reload(), 15_000); }
  } else if (isLocalhost) {
    state.mode = 'preview';
    previewData();
    document.querySelectorAll('[data-mode-badge]').forEach((b) => { b.hidden = false; b.textContent = 'Preview data'; });
  } else {
    state.mode = 'offline';
    offlineData();
  }
  render();
  setInterval(render, 1000); // staleness must flip to Unknown even when no events arrive
})();
