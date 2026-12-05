import { carSVG } from './car.js';

document.documentElement.classList.add('js');

// ---- Hero "camera feed": a dark top-down lot with yellow detection boxes ----
(function drawFeed() {
  const W = 1600, H = 900, bw = 120, bh = 200, x0 = 260;
  let g = '';
  for (let r = 0; r < 2; r++) {
    const y = r === 0 ? 140 : 560;
    for (let c = 0; c < 10; c++) {
      const x = x0 + c * bw;
      const seed = r * 17 + c * 5;
      const taken = (seed * 7) % 10 < 6;
      g += `<rect x="${x}" y="${y}" width="${bw}" height="${bh}" fill="none" stroke="rgba(255,255,255,.14)" stroke-dasharray="6 6"/>`;
      if (taken) {
        g += `<g transform="translate(${x} ${y})">${carSVG(bw, bh, r === 0 ? 180 : 0, seed).replace(/<\/?svg[^>]*>/g, '')}</g>`;
        if (c % 3 === r) g += `<rect x="${x + 14}" y="${y + 18}" width="${bw - 28}" height="${bh - 36}" fill="none" stroke="#FFEC00" stroke-width="2"/><text x="${x + 14}" y="${y + 12}" fill="#FFEC00" font-family="IBM Plex Mono, monospace" font-size="13">${r ? 'B' : 'A'}${(c % 5) + 1} 0.9${c}</text>`;
      }
    }
  }
  g += `<line x1="0" y1="450" x2="${W}" y2="450" stroke="rgba(255,255,255,.12)" stroke-width="3" stroke-dasharray="40 30"/>`;
  document.getElementById('feed').innerHTML =
    `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid slice" style="filter:grayscale(.6) brightness(.85)">${g}</svg><div class="scan"></div>`;
})();

// ---- Scroll HUD "speedometer" ----
const ticks = document.getElementById('ticks');
const N = 30;
let t = '';
for (let i = 0; i < N; i++) {
  const a = Math.PI * (1 - i / (N - 1));
  const r1 = 52, r2 = i % 5 === 0 ? 40 : 45;
  t += `<line data-i="${i}" x1="${60 + r1 * Math.cos(a)}" y1="${62 - r1 * Math.sin(a)}" x2="${60 + r2 * Math.cos(a)}" y2="${62 - r2 * Math.sin(a)}" stroke="#fff" stroke-width="${i % 5 === 0 ? 2 : 1.2}" opacity=".35"/>`;
}
ticks.innerHTML = t;
const lines = [...ticks.children];
const hudNum = document.getElementById('hudNum');
const sideNav = document.querySelector('.side-nav');
const navLinks = [...sideNav.querySelectorAll('a')];
const sections = navLinks.map((a) => document.querySelector(a.getAttribute('href')));

function onScroll() {
  const max = document.documentElement.scrollHeight - innerHeight;
  const p = max > 0 ? scrollY / max : 0;
  hudNum.textContent = Math.round(p * 100);
  const lit = Math.round(p * (N - 1));
  lines.forEach((l, i) => { l.setAttribute('opacity', i <= lit ? '1' : '.35'); });
  sideNav.classList.toggle('on', scrollY > innerHeight * 0.6);
  let active = 0;
  sections.forEach((s, i) => { if (s && s.getBoundingClientRect().top < innerHeight * 0.5) active = i; });
  navLinks.forEach((a, i) => a.classList.toggle('is-active', i === active));
}
addEventListener('scroll', onScroll, { passive: true });
onScroll();

// ---- Reveal on scroll ----
const io = new IntersectionObserver((es) => es.forEach((e) => {
  if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
}), { threshold: 0.2 });
document.querySelectorAll('.reveal').forEach((el) => io.observe(el));
