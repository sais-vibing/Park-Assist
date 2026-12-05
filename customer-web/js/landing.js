import { carSVG } from './car.js';

document.documentElement.classList.add('js');

// ---- Hero background: a slow-drifting, desaturated top-down lot (replaces a video) ----
const lot = document.getElementById('lot');
const cols = matchMedia('(max-width: 820px)').matches ? 7 : 14;
let html = '';
for (let row = 0; row < 4; row++) {
  if (row === 2) html += '<div class="lane"></div>';
  for (let c = 0; c < cols; c++) {
    const seed = row * 31 + c * 7;
    const taken = (seed * 13) % 10 < 6;
    html += `<div class="bay">${taken ? carSVG(100, 170, row < 2 ? 180 : 0, seed) : ''}</div>`;
  }
}
lot.innerHTML = html;
document.querySelectorAll('.step').forEach((s, i) => s.setAttribute('data-n', `0${i + 1}`));

// ---- Split display lines into words for the staggered reveal ----
document.querySelectorAll('.display.reveal').forEach((el) => {
  const lines = el.querySelectorAll('.line');
  const targets = lines.length ? lines : [el];
  let d = 0;
  targets.forEach((t) => {
    t.innerHTML = t.textContent.trim().split(/\s+/).map((w) => `<span class="w" style="--d:${d++}">${w}</span>`).join(' ');
  });
});

// ---- Reveal on scroll ----
const io = new IntersectionObserver((entries) => {
  entries.forEach((e) => {
    if (e.isIntersecting) { e.target.classList.add('in'); io.unobserve(e.target); }
  });
}, { threshold: 0.15, rootMargin: '0px 0px -5% 0px' });
document.querySelectorAll('section, footer').forEach((sec) => {
  sec.querySelectorAll('.reveal').forEach((el, i) => { el.style.setProperty('--i', i); io.observe(el); });
});

// ---- Navigate menu ----
const btn = document.getElementById('navOpen');
const menu = document.getElementById('menu');
function setMenu(open) {
  btn.setAttribute('aria-expanded', String(open));
  menu.hidden = !open;
  document.body.style.overflow = open ? 'hidden' : '';
}
btn.addEventListener('click', () => setMenu(menu.hidden));
menu.addEventListener('click', (e) => { if (e.target.closest('a')) setMenu(false); });
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !menu.hidden) setMenu(false); });
