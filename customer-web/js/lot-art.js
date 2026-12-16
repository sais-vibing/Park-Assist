// Procedural top-down parking art for the landing page. Everything is generated SVG: no photos, no third-party assets.
// Cars come from car.js; their paint gradients are defined once in the page (paintDefs) so that a car inside a
// hidden or clipped SVG never loses its fill.
import { carSVG } from './car.js';

const PAINTS = [['#F5F6F8', '#C7CBD2'], ['#BAC0C9', '#7B828E'], ['#30353D', '#16191E'], ['#C43B30', '#82211A'], ['#3361A8', '#1D3B6B'], ['#E8E2D6', '#B7AF9F']];
const Y = '#FFEC00';
const PAINT = 'rgba(242,241,237,.62)';

// One hidden SVG holding every paint gradient used by car.js (ids pa-paint-0 … pa-paint-5).
export function paintDefs() {
  const grads = PAINTS.map(([hi, lo], i) => `<linearGradient id="pa-paint-${i}" x1="0" x2="1"><stop offset="0" stop-color="${lo}"/><stop offset=".22" stop-color="${hi}"/><stop offset=".78" stop-color="${hi}"/><stop offset="1" stop-color="${lo}"/></linearGradient>`).join('');
  return `<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false"><defs>${grads}
  <radialGradient id="la-lamp"><stop offset="0" stop-color="#FFD9A0" stop-opacity=".22"/><stop offset=".5" stop-color="#FFC978" stop-opacity=".07"/><stop offset="1" stop-color="#FFC978" stop-opacity="0"/></radialGradient>
  <radialGradient id="la-glow"><stop offset="0" stop-color="${Y}" stop-opacity=".32"/><stop offset="1" stop-color="${Y}" stop-opacity="0"/></radialGradient>
  <linearGradient id="la-beam" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="#FFF6D8" stop-opacity=".34"/><stop offset="1" stop-color="#FFF6D8" stop-opacity="0"/></linearGradient>
  <pattern id="la-hatch" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="10" height="10" fill="none"/><line x1="0" y1="0" x2="0" y2="10" stroke="rgba(242,241,237,.09)" stroke-width="4"/></pattern>
  </defs></svg>`;
}

// A car centred in a w×h box at (x, y). rot: 0 nose up, 180 nose down, 90 nose right, -90 nose left.
export function car(x, y, w, h, rot, seed) {
  const inner = carSVG(w, h, rot, seed).replace(/<\/?svg[^>]*>/g, '').replace(/<defs>[\s\S]*?<\/defs>/, '');
  return `<g transform="translate(${x} ${y})">${inner}</g>`;
}

// Deterministic pseudo-random so the art is identical on every load.
function rnd(seed) { const s = Math.sin(seed * 127.1 + 311.7) * 43758.5453; return s - Math.floor(s); }

// A row of bays. dir 'down' = cars nose toward +y (lane below), 'up' = nose toward -y (lane above).
function row({ x0, y0, n, bw, bh, dir, seed = 0, empty = [], target = -1, labels = null, fill = 0.62 }) {
  let g = '';
  const backY = dir === 'down' ? y0 : y0 + bh;
  // Back line and separators: painted white, slightly worn.
  g += `<rect x="${x0}" y="${backY - 1.5}" width="${n * bw}" height="3" fill="${PAINT}"/>`;
  for (let c = 0; c <= n; c++) {
    const x = x0 + c * bw;
    g += `<rect x="${x - 1.5}" y="${dir === 'down' ? y0 : y0 + bh * 0.06}" width="3" height="${bh * 0.94}" fill="${PAINT}"/>`;
  }
  for (let c = 0; c < n; c++) {
    const x = x0 + c * bw;
    const s = seed + c * 7;
    // Oil stain where engines sit.
    g += `<ellipse cx="${x + bw / 2}" cy="${y0 + bh * (dir === 'down' ? 0.62 : 0.38)}" rx="${bw * 0.22}" ry="${bh * 0.12}" fill="#000" opacity="${0.18 + rnd(s) * 0.2}"/>`;
    const isEmpty = empty.includes(c) || c === target || (empty.length === 0 && target < 0 && rnd(s + 3) > fill);
    if (c === target) {
      g += `<rect x="${x + 6}" y="${y0 + 6}" width="${bw - 12}" height="${bh - 12}" fill="none" stroke="${Y}" stroke-width="3" data-target="1"/>`;
      g += `<ellipse cx="${x + bw / 2}" cy="${y0 + bh / 2}" rx="${bw}" ry="${bh * 0.7}" fill="url(#la-glow)"/>`;
    } else if (!isEmpty) {
      g += car(x, y0, bw, bh, dir === 'down' ? 180 : 0, Math.floor(rnd(s + 1) * 60));
    }
    if (labels) {
      const ly = dir === 'down' ? y0 + bh - 18 : y0 + 30;
      g += `<text x="${x + bw / 2}" y="${ly}" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="${Math.round(bw * 0.13)}" fill="${c === target ? Y : 'rgba(242,241,237,.42)'}">${labels[c]}</text>`;
    }
  }
  return g;
}

function lane(x0, x1, y, { arrows = true, dash = true } = {}) {
  let g = '';
  if (dash) g += `<line x1="${x0}" y1="${y}" x2="${x1}" y2="${y}" stroke="rgba(242,241,237,.28)" stroke-width="3" stroke-dasharray="34 26"/>`;
  if (arrows) for (let x = x0 + 160; x < x1 - 100; x += 420) {
    g += `<path d="M${x} ${y - 32}h46v-12l26 20-26 20v-12h-46z" fill="rgba(242,241,237,.16)"/>`;
  }
  return g;
}

const wrap = (vb, body, extra = '') => `<svg viewBox="${vb}" preserveAspectRatio="xMidYMid slice" ${extra}>${body}</svg>`;

// ---- Hero: a large lot at night, four rows, sodium lamps on the centre island ----
export function heroLot() {
  const n = 15, bw = 112, bh = 200, x0 = 60;
  let g = `<rect width="1800" height="1240" fill="#0B0B0C"/>`;
  g += `<rect x="0" y="0" width="1800" height="1240" fill="url(#la-hatch)" opacity=".18"/>`;
  g += row({ x0, y0: 40, n, bw, bh, dir: 'down', seed: 11 });
  g += lane(0, 1800, 320);
  g += row({ x0, y0: 400, n, bw, bh, dir: 'up', seed: 29, target: 7 });
  g += `<rect x="${x0}" y="604" width="${n * bw}" height="32" fill="#121313"/>`;
  g += row({ x0, y0: 640, n, bw, bh, dir: 'down', seed: 47 });
  g += lane(0, 1800, 920);
  g += row({ x0, y0: 1000, n, bw, bh, dir: 'up', seed: 71 });
  for (let x = x0 + bw * 2; x < x0 + n * bw; x += bw * 4) {
    g += `<circle cx="${x}" cy="620" r="460" fill="url(#la-lamp)"/><circle cx="${x}" cy="620" r="5" fill="#FFE3B0" opacity=".9"/>`;
  }
  return wrap('0 0 1800 1240', g);
}

// ---- EPCET lot, the real 2 × 5 layout, with camera read-outs ----
export function epcetLot({ readouts = true } = {}) {
  const bw = 200, bh = 320, x0 = 300;
  const A = ['A1', 'A2', 'A3', 'A4', 'A5'], B = ['B1', 'B2', 'B3', 'B4', 'B5'];
  let g = `<rect width="1600" height="1000" fill="#0A0A0B"/>`;
  g += `<rect x="0" y="0" width="1600" height="1000" fill="url(#la-hatch)" opacity=".14"/>`;
  g += row({ x0, y0: 50, n: 5, bw, bh, dir: 'down', seed: 5, empty: [1, 4], labels: A });
  g += lane(0, 1600, 500);
  g += row({ x0, y0: 630, n: 5, bw, bh, dir: 'up', seed: 19, empty: [0, 3], labels: B });
  g += `<circle cx="800" cy="500" r="620" fill="url(#la-lamp)"/>`;
  if (readouts) {
    const box = (x, y, w, h, t, free) => `<g fill="none" stroke="${Y}" stroke-width="2.5">
      <path d="M${x} ${y + 22}V${y}h22M${x + w - 22} ${y}h22v22M${x + w} ${y + h - 22}v22h-22M${x + 22} ${y + h}h-22v-22"/></g>
      <text x="${x + 4}" y="${y - 12}" font-family="JetBrains Mono, monospace" font-size="20" fill="${Y}">${t}</text>${free ? `<rect x="${x + 10}" y="${y + 10}" width="${w - 20}" height="${h - 20}" fill="${Y}" opacity=".06"/>` : ''}`;
    g += box(x0 + bw * 1 + 14, 64, bw - 28, bh - 28, 'A2 · free', true);
    g += box(x0 + bw * 2 + 14, 64, bw - 28, bh - 28, 'A3 · car', false);
    g += box(x0 + bw * 3 + 14, 644, bw - 28, bh - 28, 'B4 · free', true);
  }
  return wrap('0 0 1600 1000', g);
}

// ---- Step cards (600 × 600) ----
export function stepArt(i) {
  let g = `<rect width="600" height="600" fill="#0A0A0A"/>`;
  if (i === 0) {
    g += `<rect width="600" height="600" fill="url(#la-hatch)" opacity=".2"/>`;
    g += row({ x0: 60, y0: 120, n: 3, bw: 160, bh: 300, dir: 'up', seed: 3, empty: [1] });
    g += `<g fill="none" stroke="${Y}" stroke-width="2"><rect x="76" y="136" width="128" height="268"/><rect x="396" y="136" width="128" height="268"/><rect x="236" y="136" width="128" height="268" stroke-dasharray="8 8"/></g>`;
    g += `<g font-family="JetBrains Mono, monospace" font-size="15" fill="${Y}"><text x="76" y="126">car 0.94</text><text x="236" y="126">free</text><text x="396" y="126">car 0.91</text></g>`;
    g += `<g stroke="rgba(242,241,237,.5)" stroke-width="2" fill="none"><path d="M24 64V24h40M536 24h40v40M576 536v40h-40M64 576H24v-40"/></g>`;
    g += `<text x="40" y="560" font-family="JetBrains Mono, monospace" font-size="14" fill="rgba(242,241,237,.5)">slot cam · 1 frame / s</text>`;
  } else if (i === 1) {
    g += `<circle cx="300" cy="300" r="250" fill="url(#la-glow)" opacity=".35"/>`;
    g += `<rect x="200" y="90" width="200" height="420" rx="30" fill="#111" stroke="rgba(242,241,237,.35)" stroke-width="2"/>`;
    g += `<rect x="268" y="104" width="64" height="10" rx="5" fill="rgba(242,241,237,.2)"/>`;
    const st = ['c', 'f', 'c', 'c', 'f', 'f', 'c', 'c', 'f', 'c'];
    for (let k = 0; k < 10; k++) {
      const col = k < 5 ? 0 : 1, r = k % 5;
      const x = 222 + col * 92, y = 150 + r * 64;
      const free = st[k] === 'f';
      g += `<rect x="${x}" y="${y}" width="64" height="52" rx="6" fill="${free ? Y : '#2A2D33'}" ${free ? '' : 'stroke="rgba(242,241,237,.12)"'}/>`;
      g += `<text x="${x + 32}" y="${y + 31}" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="13" fill="${free ? '#000' : 'rgba(242,241,237,.55)'}">${(k < 5 ? 'A' : 'B') + (r + 1)}</text>`;
    }
    g += `<line x1="300" y1="150" x2="300" y2="456" stroke="rgba(242,241,237,.18)" stroke-dasharray="6 6"/>`;
    g += `<g fill="none" stroke="${Y}" stroke-width="2" opacity=".8"><path d="M96 150a60 60 0 0 1 60 -60"/><path d="M70 150a86 86 0 0 1 86 -86" opacity=".6"/><path d="M44 150a112 112 0 0 1 112 -112" opacity=".35"/></g>`;
    g += `<text x="40" y="560" font-family="JetBrains Mono, monospace" font-size="14" fill="rgba(242,241,237,.5)">~1 s · live connection</text>`;
  } else {
    for (let k = 0; k < 10; k++) {
      const col = k < 5 ? 0 : 1, r = k % 5;
      const x = 96 + col * 298, y = 90 + r * 76;
      g += `<rect x="${x}" y="${y}" width="110" height="62" fill="url(#la-hatch)" stroke="rgba(242,241,237,.18)"/>`;
      g += `<text x="${x + 55}" y="${y + 37}" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="14" fill="rgba(242,241,237,.55)">${(k < 5 ? 'A' : 'B') + (r + 1)} · ?</text>`;
    }
    g += `<circle cx="300" cy="300" r="62" fill="#0A0A0A" stroke="rgba(242,241,237,.15)" stroke-width="6"/>`;
    g += `<circle cx="300" cy="300" r="62" fill="none" stroke="${Y}" stroke-width="6" stroke-dasharray="390" stroke-dashoffset="0" transform="rotate(-90 300 300)"/>`;
    g += `<text x="300" y="312" text-anchor="middle" font-family="Newsreader, serif" font-size="38" font-weight="300" fill="#F2F1ED">10 s</text>`;
    g += `<text x="40" y="560" font-family="JetBrains Mono, monospace" font-size="14" fill="rgba(242,241,237,.5)">camera silent → every bay Unknown</text>`;
  }
  return `<svg viewBox="0 0 600 600" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---- Statement close-up (600 × 800) ----
export function closeUp() {
  let g = `<rect width="600" height="800" fill="#090909"/><rect width="600" height="800" fill="url(#la-hatch)" opacity=".16"/>`;
  g += row({ x0: -80, y0: 120, n: 3, bw: 260, bh: 460, dir: 'up', seed: 8, empty: [1], target: 1 });
  g += `<text x="310" y="660" text-anchor="middle" font-family="Newsreader, serif" font-weight="200" font-size="92" fill="rgba(255,236,0,.85)" letter-spacing="-2">A2</text>`;
  g += lane(0, 600, 720, { arrows: false });
  return `<svg viewBox="0 0 600 800" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---- Panel art (800 × 900) ----
export function panelArt(kind) {
  let g = `<rect width="800" height="900" fill="#050505"/>`;
  if (kind === 'map') {
    g += `<rect width="800" height="900" fill="url(#la-hatch)" opacity=".12"/>`;
    const st = ['occ', 'free', 'occ', 'occ', 'free', 'free', 'occ', 'occ', 'free', 'occ'];
    for (let k = 0; k < 10; k++) {
      const col = k < 5 ? 0 : 1, r = k % 5;
      const x = col ? 470 : 110, y = 110 + r * 136, w = 220, h = 136;
      g += `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${st[k] === 'free' ? 'rgba(255,236,0,.05)' : 'none'}"/>`;
      g += `<line x1="${x}" y1="${y}" x2="${x + w}" y2="${y}" stroke="${PAINT}" stroke-width="3"/>`;
      if (r === 4) g += `<line x1="${x}" y1="${y + h}" x2="${x + w}" y2="${y + h}" stroke="${PAINT}" stroke-width="3"/>`;
      g += `<line x1="${col ? x + w : x}" y1="${y}" x2="${col ? x + w : x}" y2="${y + h}" stroke="${PAINT}" stroke-width="3"/>`;
      if (st[k] === 'occ') g += car(x, y, w, h, col ? -90 : 90, k * 5 + 3);
      else g += `<rect x="${x + w / 2 - 50}" y="${y + h / 2 - 22}" width="100" height="44" rx="22" fill="${Y}"/><text x="${x + w / 2}" y="${y + h / 2 + 7}" text-anchor="middle" font-family="Hanken Grotesk, sans-serif" font-weight="600" font-size="19" fill="#000">${(k < 5 ? 'A' : 'B') + (r + 1)}</text>`;
    }
    g += `<line x1="400" y1="80" x2="400" y2="820" stroke="rgba(242,241,237,.25)" stroke-width="3" stroke-dasharray="26 22"/>`;
  } else if (kind === 'plate') {
    g += `<circle cx="400" cy="450" r="360" fill="url(#la-lamp)"/>`;
    g += `<g transform="translate(400 450) rotate(-4)"><rect x="-260" y="-70" width="520" height="140" rx="12" fill="#EDEBE4" stroke="#2A2A2A" stroke-width="6"/>`;
    const parts = [[-210, 70], [-118, 70], [-26, 118], [114, 118]];
    parts.forEach(([x, w]) => { g += `<rect x="${x}" y="-38" width="${w}" height="76" rx="4" fill="#141414"/>`; });
    g += `</g>`;
    g += `<line x1="110" y1="560" x2="690" y2="330" stroke="${Y}" stroke-width="4"/>`;
    g += `<text x="400" y="700" text-anchor="middle" font-family="JetBrains Mono, monospace" font-size="20" fill="rgba(242,241,237,.55)">plate_raw → operators only</text>`;
  } else {
    const rows = [['EPCET', 'East Point College of Engineering', 'Live', true], ['Malls', 'Multi-floor directories', 'Next', false], ['Colleges', 'More campuses', 'Next', false]];
    rows.forEach(([t, s, b, live], k) => {
      const y = 200 + k * 180;
      g += `<line x1="90" y1="${y - 40}" x2="710" y2="${y - 40}" stroke="rgba(242,241,237,.12)"/>`;
      g += `<text x="90" y="${y + 30}" font-family="Newsreader, serif" font-weight="200" font-size="68" fill="${live ? '#F2F1ED' : 'rgba(242,241,237,.4)'}">${t}</text>`;
      g += `<text x="92" y="${y + 74}" font-family="Hanken Grotesk, sans-serif" font-size="20" fill="rgba(242,241,237,.5)">${s}</text>`;
      g += `<circle cx="604" cy="${y + 8}" r="6" fill="${live ? Y : 'rgba(242,241,237,.3)'}"/><text x="622" y="${y + 15}" font-family="JetBrains Mono, monospace" font-size="18" fill="${live ? Y : 'rgba(242,241,237,.45)'}">${b}</text>`;
    });
    g += `<line x1="90" y1="700" x2="710" y2="700" stroke="rgba(242,241,237,.12)"/>`;
  }
  return `<svg viewBox="0 0 800 900" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---- Drive scene (700 × 1600): A1–A5 left, B1–B5 right; the car enters bottom and parks in B3 ----
export const DRIVE = { laneX: 350, startY: 1780, turnY: 900, bayX: 552, bayY: 820, R: 80 };
export function driveScene() {
  const bw = 220, bh = 130, top = 500;
  let g = `<rect x="-400" width="1500" height="1600" fill="#060606"/>`;
  g += `<rect x="-400" width="1500" height="1600" fill="url(#la-hatch)" opacity=".12"/>`;
  for (let r = 0; r < 5; r++) {
    const y = top + r * bh;
    g += `<rect x="40" y="${y - 1.5}" width="${bw}" height="3" fill="${PAINT}"/><rect x="440" y="${y - 1.5}" width="${bw}" height="3" fill="${PAINT}"/>`;
    g += `<text x="64" y="${y + 74}" font-family="JetBrains Mono, monospace" font-size="18" fill="rgba(242,241,237,.35)">A${r + 1}</text>`;
    g += `<text x="636" y="${y + 74}" text-anchor="end" font-family="JetBrains Mono, monospace" font-size="18" fill="${r === 2 ? Y : 'rgba(242,241,237,.35)'}" ${r === 2 ? 'data-dlabel="1"' : ''}>B${r + 1}</text>`;
    const occA = [1, 0, 1, 1, 1][r], occB = [1, 1, 0, 1, 0][r];
    if (occA) g += car(40, y, bw, bh, 90, r * 3 + 1);
    if (occB) g += car(440, y, bw, bh, -90, r * 5 + 2);
  }
  g += `<rect x="40" y="${top + 5 * bh - 1.5}" width="${bw}" height="3" fill="${PAINT}"/><rect x="440" y="${top + 5 * bh - 1.5}" width="${bw}" height="3" fill="${PAINT}"/>`;
  g += `<rect x="38" y="${top}" width="3" height="${5 * bh}" fill="${PAINT}"/><rect x="659" y="${top}" width="3" height="${5 * bh}" fill="${PAINT}"/>`;
  g += `<rect x="452" y="${top + 2 * bh + 10}" width="${bw - 24}" height="${bh - 20}" fill="none" stroke="${Y}" stroke-width="3" opacity=".9" data-dbay="1"/>`;
  g += `<ellipse cx="550" cy="${top + 2.5 * bh}" rx="240" ry="170" fill="url(#la-glow)" opacity=".7" data-dglow="1"/>`;
  g += `<line x1="350" y1="0" x2="350" y2="1600" stroke="rgba(242,241,237,.22)" stroke-width="3" stroke-dasharray="30 26"/>`;
  g += `<path d="M330 1360h40v-50h14l-34-38-34 38h14z" fill="rgba(242,241,237,.14)"/>`;
  // The driven car, drawn around the origin so JS can translate + rotate it.
  const inner = carSVG(100, 170, 0, 2).replace(/<\/?svg[^>]*>/g, '').replace(/<defs>[\s\S]*?<\/defs>/, '');
  g += `<g id="dcar" transform="translate(${DRIVE.laneX} ${DRIVE.startY})"><g data-beams="1"><path d="M-30 -70 L-80 -330 L-6 -330 L-12 -70Z M30 -70 L80 -330 L6 -330 L12 -70Z" fill="url(#la-beam)"/></g><g transform="translate(-50 -85)">${inner}</g></g>`;
  return `<svg viewBox="0 260 700 1240" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---- Places ----
export function placeArt(kind) {
  if (kind === 'epcet') return epcetLot({ readouts: false });
  let g = `<rect width="1600" height="1000" fill="#080808"/>`;
  for (let f = 0; f < 4; f++) {
    const y = 760 - f * 150, on = f === 1;
    const stroke = on ? Y : 'rgba(242,241,237,.28)';
    g += `<path d="M420 ${y} L1180 ${y} L1360 ${y - 110} L600 ${y - 110} Z" fill="${on ? 'rgba(255,236,0,.04)' : 'none'}" stroke="${stroke}" stroke-width="2"/>`;
    for (let k = 1; k < 10; k++) { const x = 420 + k * 76; g += `<line x1="${x}" y1="${y}" x2="${x + 34}" y2="${y - 50}" stroke="${stroke}" stroke-opacity=".5"/>`; }
    g += `<text x="1390" y="${y - 40}" font-family="JetBrains Mono, monospace" font-size="20" fill="${on ? Y : 'rgba(242,241,237,.4)'}">L${f}</text>`;
  }
  return wrap('0 0 1600 1000', g);
}

// ---- Footer strip of parked cars ----
export function footerStrip() {
  let g = `<rect width="2400" height="460" fill="#050505"/>`;
  g += row({ x0: 0, y0: 120, n: 15, bw: 160, bh: 300, dir: 'down', seed: 91, fill: 0.8 });
  return `<svg viewBox="0 0 2400 460" preserveAspectRatio="xMidYMax slice">${g}</svg>`;
}
