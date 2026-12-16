// Procedural "instrument" art for the operator landing. Generated SVG only: no photos, no third-party assets.
import { carSVG } from './car.js';

const Y = '#FFEC00';
const PAINT = 'rgba(239,239,239,.55)';
const MONO = 'JetBrains Mono, monospace';

function car(x, y, w, h, rot, seed) {
  return `<g transform="translate(${x} ${y})">${carSVG(w, h, rot, seed).replace(/<\/?svg[^>]*>/g, '')}</g>`;
}

// ---------------- Gauge with seven-segment read-out ----------------
const SEGS = { a: [2, 0, 10, 2.2], b: [12, 2, 2.2, 9], c: [12, 13, 2.2, 9], d: [2, 21.8, 10, 2.2], e: [0, 13, 2.2, 9], f: [0, 2, 2.2, 9], g: [2, 10.9, 10, 2.2] };
const DIGITS = ['abcdef', 'bc', 'abdeg', 'abcdg', 'bcfg', 'acdfg', 'acdefg', 'abc', 'abcdefg', 'abcdfg'];
const N = 41;

export function gaugeSVG(unit = 'SCAN %') {
  let g = '';
  for (let i = 0; i < N; i++) {
    const a = Math.PI * (1 - i / (N - 1));
    const major = i % 4 === 0;
    const r1 = 86, r2 = major ? 76 : 81;
    g += `<line class="tk" data-i="${i}" x1="${(100 + r1 * Math.cos(a)).toFixed(2)}" y1="${(100 - r1 * Math.sin(a)).toFixed(2)}" x2="${(100 + r2 * Math.cos(a)).toFixed(2)}" y2="${(100 - r2 * Math.sin(a)).toFixed(2)}" stroke-width="${major ? 1.6 : 1}"/>`;
    if (major) g += `<text class="num" x="${(100 + 67 * Math.cos(a)).toFixed(1)}" y="${(102 - 67 * Math.sin(a)).toFixed(1)}" text-anchor="middle">${i / 4}</text>`;
  }
  // Upper-end bars (the "redline" of a tachometer), lit near the end of the page.
  for (let k = 0; k < 6; k++) {
    const a = Math.PI * (0.16 - k * 0.03);
    g += `<line class="red" data-r="${k}" x1="${(100 + 90 * Math.cos(a)).toFixed(2)}" y1="${(100 - 90 * Math.sin(a)).toFixed(2)}" x2="${(100 + 97 * Math.cos(a)).toFixed(2)}" y2="${(100 - 97 * Math.sin(a)).toFixed(2)}" stroke-width="3.4"/>`;
  }
  let d = '';
  for (let k = 0; k < 3; k++) {
    d += `<g transform="translate(${70 + k * 18} 74) skewX(-8)" data-dig="${k}">${Object.entries(SEGS).map(([s, [x, y, w, h]]) => `<rect class="seg" data-s="${s}" x="${x}" y="${y}" width="${w}" height="${h}" rx=".6"/>`).join('')}</g>`;
  }
  return `<svg viewBox="0 -4 200 110">${g}${d}<text class="unit" x="128" y="96">${unit}</text></svg>`;
}

export function setGauge(root, v) {
  v = Math.max(0, Math.min(100, v));
  const lit = Math.round((v / 100) * (N - 1));
  root.querySelectorAll('.tk').forEach((t) => t.classList.toggle('on', +t.dataset.i <= lit && v > 0));
  root.querySelectorAll('.red').forEach((r) => r.classList.toggle('on', v >= 86 + +r.dataset.r * 2.4));
  const s = String(Math.round(v)).padStart(3, ' ');
  root.querySelectorAll('[data-dig]').forEach((g, k) => {
    const ch = s[k];
    const on = ch === ' ' ? '' : DIGITS[+ch];
    g.querySelectorAll('.seg').forEach((r) => r.classList.toggle('on', on.includes(r.dataset.s)));
  });
}

// ---------------- Hero: overhead camera feed with detections ----------------
export function feedSVG() {
  const bw = 170, bh = 290, x0 = 120;
  let g = `<rect width="1600" height="900" fill="#111"/>`;
  const st = ['c', 'f', 'c', 'c', 'f', 'f', 'c', 'c', 'f', 'c'];
  for (let r = 0; r < 2; r++) {
    const y0 = r ? 570 : 40;
    g += `<rect x="${x0}" y="${r ? y0 + bh - 1.5 : y0 - 1.5}" width="${8 * bw}" height="3" fill="${PAINT}"/>`;
    for (let c = 0; c <= 8; c++) g += `<rect x="${x0 + c * bw - 1.5}" y="${y0 + (r ? bh * 0.06 : 0)}" width="3" height="${bh * 0.94}" fill="${PAINT}"/>`;
    for (let c = 0; c < 8; c++) {
      const x = x0 + c * bw;
      const inRoi = c >= 2 && c <= 6;
      const k = r * 5 + (c - 2);
      const taken = inRoi ? st[k] === 'c' : (c * 7 + r * 3) % 5 !== 0;
      if (taken) g += car(x, y0, bw, bh, r ? 0 : 180, c * 5 + r * 11);
      if (inRoi) {
        const id = `${r ? 'B' : 'A'}${c - 1}`;
        if (taken) g += `<rect x="${x + 22}" y="${y0 + 24}" width="${bw - 44}" height="${bh - 48}" fill="none" stroke="${Y}" stroke-width="2"/><text x="${x + 22}" y="${y0 + 16}" font-family="${MONO}" font-size="15" fill="${Y}">${id} car 0.9${(c + r) % 8 + 1}</text>`;
        else g += `<rect x="${x + 22}" y="${y0 + 24}" width="${bw - 44}" height="${bh - 48}" fill="${Y}" fill-opacity=".05" stroke="${Y}" stroke-width="1.5" stroke-dasharray="7 7"/><text x="${x + 22}" y="${y0 + 16}" font-family="${MONO}" font-size="15" fill="${Y}">${id} free</text>`;
      }
    }
  }
  g += `<line x1="0" y1="450" x2="1600" y2="450" stroke="rgba(239,239,239,.22)" stroke-width="3" stroke-dasharray="40 30"/>`;
  g += `<rect x="0" y="0" width="${x0 + 2 * bw}" height="900" fill="#0E0E0E" opacity=".55"/><rect x="${x0 + 7 * bw}" y="0" width="1600" height="900" fill="#0E0E0E" opacity=".55"/>`;
  g += `<text x="${x0 + 2 * bw + 8}" y="890" font-family="${MONO}" font-size="14" fill="rgba(239,239,239,.6)">ROI · A1–A5 · B1–B5 · slot cam</text>`;
  return `<svg viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice" style="filter:grayscale(.55) brightness(.82)">${g}</svg><div class="scan"></div>`;
}

// ---------------- Gate band ----------------
export function gateSVG() {
  let g = `<rect width="1600" height="900" fill="#0F0F0F"/>`;
  g += `<rect x="0" y="290" width="1600" height="320" fill="#151515"/>`;
  g += `<rect x="0" y="286" width="1600" height="4" fill="rgba(239,239,239,.35)"/><rect x="0" y="610" width="1600" height="4" fill="rgba(239,239,239,.35)"/>`;
  g += `<line x1="0" y1="450" x2="1600" y2="450" stroke="rgba(239,239,239,.3)" stroke-width="4" stroke-dasharray="46 34"/>`;
  g += `<rect x="1040" y="292" width="6" height="156" fill="rgba(239,239,239,.25)"/>`;
  g += `<rect x="1026" y="270" width="34" height="34" fill="#222" stroke="rgba(239,239,239,.4)"/><rect x="1038" y="300" width="10" height="148" fill="${Y}" opacity=".85"/>`;
  for (let k = 0; k < 6; k++) g += `<rect x="1038" y="${310 + k * 24}" width="10" height="10" fill="#0F0F0F"/>`;
  g += car(1120, 300, 320, 140, -90, 4);
  g += car(260, 460, 320, 140, -90, 13);
  g += `<g fill="none" stroke="${Y}" stroke-width="2.5"><path d="M1110 330v-18h18M1110 410v18h18"/></g>`;
  g += `<line x1="1110" y1="312" x2="860" y2="170" stroke="${Y}" stroke-width="1.5"/>`;
  g += `<rect x="560" y="110" width="300" height="80" rx="6" fill="#EDEBE4" stroke="#1A1A1A" stroke-width="4"/>`;
  g += `<text x="710" y="162" text-anchor="middle" font-family="${MONO}" font-size="34" font-weight="400" fill="#111" letter-spacing="2">KA05AB1234</text>`;
  g += `<text x="560" y="94" font-family="${MONO}" font-size="16" fill="${Y}">entry · read 0.97 · session opened</text>`;
  return `<svg viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---------------- Brief: outline of the 2 × 5 lot, drawn on scroll ----------------
export function outlineSVG() {
  const bw = 260, x0 = 150;
  let p = '';
  const line = (d) => { p += `<path class="draw" pathLength="1" d="${d}"/>`; };
  line(`M${x0} 20H${x0 + 5 * bw}`);
  for (let c = 0; c <= 5; c++) line(`M${x0 + c * bw} 20V190`);
  line(`M${x0} 420H${x0 + 5 * bw}`);
  for (let c = 0; c <= 5; c++) line(`M${x0 + c * bw} 420V250`);
  line(`M0 220H1600`);
  line(`M${x0 + 5 * bw + 60} 220l-30 -14v28z`);
  let t = '';
  for (let c = 0; c < 5; c++) {
    t += `<text x="${x0 + c * bw + 16}" y="48">A${c + 1}</text><text x="${x0 + c * bw + 16}" y="406">B${c + 1}</text>`;
  }
  return `<svg viewBox="0 0 1600 440"><g fill="none" stroke="#0E0E0E" stroke-width="1.2" vector-effect="non-scaling-stroke">${p}</g><g class="outline-labels" font-family="${MONO}" font-size="16" fill="rgba(14,14,14,.55)">${t}</g><text x="16" y="226" font-family="${MONO}" font-size="14" fill="rgba(14,14,14,.55)">LANE</text></svg>`;
}

// ---------------- Camera shots ----------------
function quads() {
  // Two facing rows seen from a pole camera: a little narrower at the top of the frame.
  const out = [];
  for (let r = 0; r < 5; r++) {
    const t = r / 5, b = (r + 1) / 5;
    const y0 = 70 + t * 470, y1 = 70 + b * 470;
    const inset = (yy) => 60 - (yy - 70) * 0.08;
    const L = (yy) => [inset(yy) + 40, 380 - (inset(yy) - 30)];
    const R = (yy) => [420 + (inset(yy) - 30), 760 - inset(yy)];
    out.push({ id: `A${r + 1}`, pts: [[L(y0)[0], y0], [L(y0)[1], y0], [L(y1)[1], y1], [L(y1)[0], y1]] });
    out.push({ id: `B${r + 1}`, pts: [[R(y0)[0], y0], [R(y0)[1], y0], [R(y1)[1], y1], [R(y1)[0], y1]] });
  }
  return out;
}
export function shotSVG(kind) {
  let g = `<rect width="800" height="600" fill="#151515"/>`;
  const qs = quads();
  const pts = (q) => q.pts.map((p) => p.map((n) => n.toFixed(1)).join(',')).join(' ');
  qs.forEach((q) => { g += `<polygon points="${pts(q)}" fill="none" stroke="rgba(239,239,239,.35)" stroke-width="2"/>`; });
  g += `<line x1="400" y1="40" x2="400" y2="570" stroke="rgba(239,239,239,.2)" stroke-width="3" stroke-dasharray="20 16"/>`;
  if (kind === 'polygons') {
    qs.forEach((q) => {
      const [cx, cy] = q.pts.reduce((a, p) => [a[0] + p[0] / 4, a[1] + p[1] / 4], [0, 0]);
      g += `<polygon points="${pts(q)}" fill="${Y}" fill-opacity=".1" stroke="${Y}" stroke-width="2"/>`;
      g += q.pts.map((p) => `<circle cx="${p[0]}" cy="${p[1]}" r="6" fill="${Y}" stroke="#000" stroke-width="2"/>`).join('');
      g += `<text x="${cx}" y="${cy + 6}" text-anchor="middle" font-family="${MONO}" font-size="18" fill="${Y}">${q.id}</text>`;
    });
  } else if (kind === 'detect') {
    qs.forEach((q, k) => {
      const [a, b, c, d] = q.pts;
      g += `<line x1="${a[0]}" y1="${a[1]}" x2="${d[0]}" y2="${d[1]}" stroke="${Y}" stroke-width="3" opacity="${0.5 + (k % 3) * 0.2}"/><line x1="${b[0]}" y1="${b[1]}" x2="${c[0]}" y2="${c[1]}" stroke="${Y}" stroke-width="3" opacity="${0.5 + (k % 2) * 0.3}"/>`;
    });
    g += `<rect x="24" y="24" width="250" height="34" fill="#0E0E0E" stroke="rgba(239,239,239,.25)"/><text x="38" y="47" font-family="${MONO}" font-size="16" fill="${Y}">lines 22 · bays 10 · ok</text>`;
  } else {
    const taken = { A1: 1, A3: 1, A4: 1, B2: 1, B3: 1, B5: 1 };
    qs.forEach((q) => {
      const [a, , c] = q.pts;
      const w = c[0] - a[0], h = c[1] - a[1];
      if (taken[q.id]) g += car(a[0] + 6, a[1] + 4, w - 12, h - 8, q.id[0] === 'A' ? 90 : -90, q.id.charCodeAt(1));
    });
    const A3 = qs.find((q) => q.id === 'A3'), B4 = qs.find((q) => q.id === 'B4');
    g += `<polygon points="${pts(A3)}" fill="${Y}" fill-opacity=".14" stroke="${Y}" stroke-width="2.5"/>`;
    g += `<polygon points="${pts(B4)}" fill="none" stroke="${Y}" stroke-width="2.5" stroke-dasharray="8 8"/>`;
    g += `<text x="26" y="${A3.pts[0][1] - 10}" font-family="${MONO}" font-size="16" fill="${Y}">A3 · overlap 0.82 → taken</text>`;
    g += `<text x="774" y="${B4.pts[0][1] - 10}" text-anchor="end" font-family="${MONO}" font-size="16" fill="${Y}">B4 · 0.00 → free</text>`;
  }
  return `<svg viewBox="0 0 800 600" preserveAspectRatio="xMidYMid slice">${g}</svg>`;
}

// ---------------- Review flow ----------------
export function flowSVG() {
  const ins = [['Unreadable', 90], ['Unmatched exit', 280], ['Duplicate entry', 470]];
  const outs = [['Approve', 90], ['Correct', 280], ['Resolve', 470]];
  let g = '';
  ins.forEach(([t, y]) => {
    g += `<path d="M300 ${y} C 560 ${y}, 560 280, 752 280" fill="none" stroke="rgba(239,239,239,.3)" stroke-width="1.4"/>`;
    g += `<text x="0" y="${y + 6}" font-family="${MONO}" font-size="18" fill="rgba(239,239,239,.8)">${t.toUpperCase()}</text><circle cx="300" cy="${y}" r="5" fill="#EFEFEF"/>`;
  });
  outs.forEach(([t, y]) => {
    g += `<path d="M848 280 C 1040 280, 1040 ${y}, 1300 ${y}" fill="none" stroke="rgba(239,239,239,.3)" stroke-width="1.4"/>`;
    g += `<text x="1600" y="${y + 6}" text-anchor="end" font-family="${MONO}" font-size="18" fill="rgba(239,239,239,.8)">${t.toUpperCase()}</text><circle cx="1300" cy="${y}" r="5" fill="#EFEFEF"/>`;
  });
  g += `<circle cx="800" cy="280" r="48" fill="#0E0E0E" stroke="rgba(239,239,239,.6)" stroke-width="1.4"/><text x="800" y="286" text-anchor="middle" font-family="${MONO}" font-size="16" fill="#EFEFEF">QUEUE</text>`;
  g += `<path id="flowRoute" d="M300 90 C 560 90, 560 280, 752 280 L848 280 C 1040 280, 1040 280, 1300 280" fill="none" stroke="${Y}" stroke-width="2" pathLength="1" class="flow-trail"/>`;
  g += `<circle id="flowDot" cx="1300" cy="280" r="9" fill="${Y}"/>`;
  return `<svg viewBox="0 0 1600 560">${g}</svg>`;
}

// ---------------- Engine: blueprint of a car seen from above ----------------
export function blueprintSVG() {
  const P = (d, extra = '') => `<path class="draw" pathLength="1" d="${d}" ${extra}/>`;
  let g = '';
  g += P('M470 170 H1130 Q1250 170 1260 300 V420 Q1250 550 1130 550 H470 Q350 550 340 420 V300 Q350 170 470 170 Z');
  g += P('M1060 200 Q1110 360 1060 520');
  g += P('M960 215 L1040 232 Q1070 360 1040 488 L960 505 Q975 360 960 215 Z');
  g += P('M720 232 H955 Q968 360 955 488 H720 Q708 360 720 232 Z');
  g += P('M640 240 L715 234 Q702 360 715 486 L640 480 Q630 360 640 240 Z');
  g += P('M470 200 Q430 360 470 520');
  g += P('M470 148 h120 v26 h-120 Z M470 546 h120 v26 h-120 Z M1010 148 h120 v26 h-120 Z M1010 546 h120 v26 h-120 Z');
  g += P('M950 170 l20 -30 h26 l-8 30 M950 550 l20 30 h26 l-8 -30');
  g += P('M360 360 H1250', 'stroke-dasharray="6 8"');
  g += `<g stroke="${Y}" stroke-width="1.6" fill="none">${P('M318 140 L1290 122 L1296 580 L324 598 Z')}</g>`;
  g += `<text x="318" y="124" font-family="${MONO}" font-size="18" fill="${Y}">car 0.96 · oriented box</text>`;
  g += `<g stroke="rgba(239,239,239,.45)" fill="none">${P('M340 650 H1260 M340 638 v24 M1260 638 v24')}${P('M1330 170 V550 M1318 170 h24 M1318 550 h24')}</g>`;
  g += `<g font-family="${MONO}" font-size="16" fill="rgba(239,239,239,.6)"><text x="800" y="684" text-anchor="middle">4 410 MM</text><text x="1352" y="366">1 750 MM</text></g>`;
  return `<svg viewBox="0 100 1600 620"><g fill="none" stroke="rgba(239,239,239,.7)" stroke-width="1.2" vector-effect="non-scaling-stroke">${g}</g></svg>`;
}
