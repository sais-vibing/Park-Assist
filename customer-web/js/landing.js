// Park Assist landing: procedural art, menu, and scroll choreography.
// Why the guards: every element is visible by default in the HTML/CSS. Hidden "before" states are only set
// after GSAP has loaded and the visitor has not asked for reduced motion, so a CDN failure never hides content.
import { paintDefs, heroLot, epcetLot, stepArt, closeUp, panelArt, driveScene, DRIVE, placeArt, footerStrip } from './lot-art.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const gsap = window.gsap;
const ST = window.ScrollTrigger;
const motion = Boolean(gsap && ST && !reduced);

// ---------------- Art ----------------
document.body.insertAdjacentHTML('afterbegin', paintDefs());
$('#heroArt').innerHTML = heroLot();
$('#approachArt').innerHTML = epcetLot();
$$('.step-art').forEach((el) => { el.innerHTML = stepArt(+el.dataset.art); });
$('#statementArt').innerHTML = closeUp();
$$('[data-panel-art]').forEach((el) => { el.innerHTML = panelArt(el.dataset.panelArt); });
$('#driveArt').innerHTML = driveScene();
$$('[data-place-art]').forEach((el) => { el.innerHTML = placeArt(el.dataset.placeArt); });
$('#ftrArt').innerHTML = footerStrip();
// On phones the sticky card is replaced by one picture per step.
$$('.step').forEach((s) => s.insertAdjacentHTML('afterbegin', `<div class="step-mobile-art" aria-hidden="true">${stepArt(+s.dataset.step)}</div>`));

// ---------------- Text splitting ----------------
function splitWords(el) {
  const lines = $$('.line', el);
  (lines.length ? lines : [el]).forEach((line) => {
    line.innerHTML = line.textContent.trim().split(/\s+/).map((w) => `<span class="w"><span class="wi">${w}</span></span>`).join(' ');
  });
}
function splitChars(el) {
  // A hidden plain-text copy keeps the heading readable to assistive tech; the letters are decoration.
  const text = el.textContent.trim();
  el.innerHTML = `<span class="sr">${text}</span>` + text.split(/\s+/).map((w) =>
    `<span class="wd" aria-hidden="true">${[...w].map((c) => `<span class="ch">${c}</span>`).join('')}</span>`).join(' ');
}
$$('.split-words').forEach(splitWords);
$$('.fill-chars').forEach(splitChars);
// Button labels: each letter carries a copy of itself below, revealed on hover (CSS).
$$('.btn-label').forEach((b) => {
  const t = b.textContent;
  // A hidden plain-text copy keeps the link's accessible name; the rolling letters are decoration.
  b.innerHTML = `<span class="sr">${t}</span>` + [...t].map((c, i) => `<span class="ch" aria-hidden="true" data-c="${c === ' ' ? ' ' : c}" style="--i:${i}">${c === ' ' ? ' ' : c}</span>`).join('');
});

// ---------------- Steps: show the picture for the step in view ----------------
const arts = $$('.step-art');
const stepIO = new IntersectionObserver((entries) => entries.forEach((e) => {
  if (!e.isIntersecting) return;
  const i = +e.target.dataset.step;
  arts.forEach((a, k) => a.classList.toggle('is-on', k === i));
}), { rootMargin: '-45% 0px -45% 0px' });
$$('.step').forEach((s) => stepIO.observe(s));

// ---------------- Drive scene geometry ----------------
const dcar = $('#dcar');
const beams = $('[data-beams]', dcar);
const L1 = DRIVE.startY - DRIVE.turnY, L2 = (Math.PI / 2) * DRIVE.R, L3 = DRIVE.bayX - (DRIVE.laneX + DRIVE.R);
// p: 0 = below the frame, 1 = parked in B3. Straight up the lane, a quarter turn right, then into the bay.
function setCar(p) {
  const d = p * (L1 + L2 + L3);
  let x, y, r;
  if (d <= L1) { x = DRIVE.laneX; y = DRIVE.startY - d; r = 0; }
  else if (d <= L1 + L2) {
    const t = (d - L1) / DRIVE.R;
    x = DRIVE.laneX + DRIVE.R - DRIVE.R * Math.cos(t); y = DRIVE.turnY - DRIVE.R * Math.sin(t); r = (t * 180) / Math.PI;
  } else { x = DRIVE.laneX + DRIVE.R + (d - L1 - L2); y = DRIVE.turnY - DRIVE.R; r = 90; }
  dcar.setAttribute('transform', `translate(${x.toFixed(1)} ${y.toFixed(1)}) rotate(${r.toFixed(1)})`);
  beams.style.opacity = String(p > 0.96 ? Math.max(0, (1 - p) * 25) : 1);
}

// ---------------- Menu ----------------
let lenis = null;
const navBtn = $('#navOpen');
const menu = $('#menu');
const navText = $('.hdr-menu-text');
function setMenu(open) {
  navBtn.setAttribute('aria-expanded', String(open));
  navText.textContent = open ? navText.dataset.close : navText.dataset.open;
  menu.hidden = !open;
  document.body.classList.toggle('menu-open', open);
  document.body.style.overflow = open ? 'hidden' : '';
  if (lenis) open ? lenis.stop() : lenis.start();
  if (open) $('a', menu).focus();
}
navBtn.addEventListener('click', () => setMenu(menu.hidden));
addEventListener('keydown', (e) => { if (e.key === 'Escape' && !menu.hidden) { setMenu(false); navBtn.focus(); } });

// In-page links go through Lenis when it runs, so the smooth scroll and the pins stay in sync.
function goTo(target) {
  if (lenis) lenis.scrollTo(target, { offset: 0, duration: 1.4 });
  else (target === 0 ? scrollTo({ top: 0 }) : target.scrollIntoView());
}
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[href^="#"]');
  if (!a) return;
  const el = $(a.getAttribute('href'));
  if (!el) return;
  e.preventDefault();
  if (!menu.hidden) setMenu(false);
  goTo(el);
});
$('#toTop').addEventListener('click', () => goTo(0));

// ---------------- Without motion: final states, simple progress bar ----------------
const bar = $('#progressBar');
if (!motion) {
  setCar(1);
  const onScroll = () => {
    const max = document.documentElement.scrollHeight - innerHeight;
    bar.style.transform = `scaleX(${max > 0 ? scrollY / max : 0})`;
  };
  addEventListener('scroll', onScroll, { passive: true });
  onScroll();
} else {
  runMotion();
}

function runMotion() {
  gsap.registerPlugin(ST);
  // Pinned scenes are measured from the top; a restored mid-page position would start them half-played.
  history.scrollRestoration = 'manual';
  scrollTo(0, 0);

  // Lenis + ScrollTrigger on one RAF (GSAP's ticker drives Lenis).
  lenis = new window.Lenis({ lerp: 0.09, smoothWheel: true });
  lenis.on('scroll', ST.update);
  gsap.ticker.add((time) => lenis.raf(time * 1000));
  gsap.ticker.lagSmoothing(0);

  // Header slides away while scrolling down, returns on the way up.
  const hdr = $('#hdr');
  lenis.on('scroll', ({ scroll, direction }) => {
    hdr.classList.toggle('is-hidden', scroll > 140 && direction === 1 && menu.hidden);
  });
  ST.create({ start: 0, end: 'max', onUpdate: (s) => { bar.style.transform = `scaleX(${s.progress.toFixed(4)})`; } });

  // ---- Intro (once per session) then the hero words arrive ----
  const heroWords = $$('#heroTitle .wi');
  const heroRest = $$('.hero-sub, .hero-copy .btn');
  gsap.set(heroWords, { yPercent: 110, opacity: 0, filter: 'blur(10px)' });
  gsap.set(heroRest, { opacity: 0, y: 16 });
  const enterHero = () => gsap.timeline()
    .to(heroWords, { yPercent: 0, opacity: 1, filter: 'blur(0px)', duration: 1.3, ease: 'expo.out', stagger: 0.06 })
    .to(heroRest, { opacity: 1, y: 0, duration: 1, ease: 'expo.out', stagger: 0.08 }, '-=0.9');
  const intro = $('#intro');
  if (!sessionStorage.getItem('pa-intro')) {
    sessionStorage.setItem('pa-intro', '1');
    intro.hidden = false;
    const line = $('.intro-line', intro);
    line.innerHTML = line.textContent.trim().split(/\s+/).map((w) => `<span class="w">${w}</span>`).join(' ');
    const ws = $$('.w', line);
    lenis.stop();
    gsap.timeline({ onComplete: () => { intro.remove(); lenis.start(); } })
      .from(ws, { opacity: 0, duration: 0.5, ease: 'power2.out', stagger: 0.02 })
      .to(ws, { opacity: 0, filter: 'blur(8px)', duration: 0.45, ease: 'power2.in', stagger: { each: 0.02, from: 'random' } }, '+=0.35')
      .to(intro, { opacity: 0, duration: 0.5, ease: 'power2.out' }, '-=0.25')
      .add(enterHero(), '-=0.5');
  } else {
    intro.remove();
    enterHero();
  }

  // ---- Hero: pin, dolly into the free bay, words blur away ----
  const heroArt = $('#heroArt');
  const target = $('[data-target]', heroArt);
  function bayOrigin() {
    const keep = heroArt.style.transform;
    heroArt.style.transform = 'none';
    const a = heroArt.getBoundingClientRect(), t = target.getBoundingClientRect();
    heroArt.style.transform = keep;
    return `${t.left - a.left + t.width / 2}px ${t.top - a.top + t.height / 2}px`;
  }
  gsap.timeline({
    scrollTrigger: { trigger: '#hero', start: 'top top', end: '+=110%', pin: true, scrub: 1, invalidateOnRefresh: true },
  })
    .fromTo(heroArt, { scale: 1, transformOrigin: bayOrigin }, { scale: 2.6, transformOrigin: bayOrigin, ease: 'power2.in' }, 0)
    .to($$('#heroTitle .w'), { opacity: 0, filter: 'blur(14px)', yPercent: -30, stagger: 0.04, ease: 'power1.in', duration: 0.5 }, 0)
    // Fade the wrappers, not the elements the entrance animates, so the two tweens never fight.
    .to('.hero-copy', { opacity: 0, duration: 0.35 }, 0.25)
    .to('.hero-foot', { opacity: 0, duration: 0.2 }, 0)
    .to('.hero-shade', { opacity: 0.35, duration: 0.6 }, 0)
    .to(heroArt, { opacity: 0, duration: 0.35, ease: 'power1.in' }, 0.65);

  // ---- Approach: words rise, then the card opens to full bleed ----
  const leadWords = $$('.approach-lead .wi');
  gsap.from(leadWords, {
    yPercent: 110, opacity: 0, filter: 'blur(8px)', duration: 1.2, ease: 'expo.out', stagger: 0.05,
    scrollTrigger: { trigger: '.approach-lead', start: 'top 78%' },
  });
  gsap.timeline({ scrollTrigger: { trigger: '#approachCard', start: 'top bottom', end: 'top top', scrub: 1 } })
    .fromTo('#approachCard', { clipPath: 'inset(16% 22% 16% 22%)' }, { clipPath: 'inset(0% 0% 0% 0%)', ease: 'none' }, 0)
    .fromTo('#approachArt', { scale: 1.3 }, { scale: 1, ease: 'none' }, 0);
  gsap.from('.facts li', {
    opacity: 0, y: 24, duration: 1, ease: 'expo.out', stagger: 0.07,
    scrollTrigger: { trigger: '.facts', start: 'top 88%' },
  });

  // ---- Statement: characters fill from dim to ink, a yellow edge leading ----
  const fill = (chars, trigger, start, end) => gsap.timeline({ scrollTrigger: { trigger, start, end, scrub: 1 } })
    .fromTo(chars, { color: 'rgba(242,241,237,.18)' }, { color: '#FFEC00', stagger: 0.02, duration: 0.05, ease: 'none' }, 0)
    .to(chars, { color: '#F2F1ED', stagger: 0.02, duration: 0.05, ease: 'none' }, 0.08);
  fill($$('.statement .ch'), '.statement', 'top 75%', 'center 40%');

  // ---- Copy blocks ease up as they enter (steps, panels, places) ----
  $$('.step, .panel-copy, .place-copy').forEach((el) => {
    gsap.from(el.children, {
      opacity: 0, y: 30, duration: 1.1, ease: 'expo.out', stagger: 0.07,
      scrollTrigger: { trigger: el, start: 'top 70%' },
    });
  });

  // ---- Signature: the car drives the lane and parks; "Circling" drains away; "stops here." arrives ----
  const driveChars = $$('.drive-word .ch');
  const dlabel = $('[data-dlabel]');
  const dbay = $('[data-dbay]');
  const dglow = $('[data-dglow]');
  gsap.set('.drive-end', { opacity: 0, y: 40, filter: 'blur(12px)' });
  gsap.set('.drive-note', { opacity: 0 });
  gsap.set([dbay, dglow], { opacity: 0.25 });
  const car = { p: 0 };
  setCar(0);
  gsap.timeline({
    scrollTrigger: { trigger: '#drive', start: 'top top', end: () => `+=${innerHeight * 2.4}`, pin: '.drive-stage', scrub: 1, invalidateOnRefresh: true },
  })
    .to(car, { p: 1, duration: 1, ease: 'power1.inOut', onUpdate: () => setCar(car.p) }, 0)
    .to(driveChars, { color: 'rgba(242,241,237,.1)', stagger: 0.04, duration: 0.12, ease: 'none' }, 0.15)
    .to([dbay, dglow], { opacity: 1, duration: 0.15 }, 0.85)
    .to(dlabel, { attr: { 'font-size': 24 }, duration: 0.1 }, 0.9)
    .to('.drive-end', { opacity: 1, y: 0, filter: 'blur(0px)', duration: 0.2, ease: 'power2.out' }, 0.88)
    .to('.drive-note', { opacity: 1, duration: 0.12 }, 0.98)
    .to({}, { duration: 0.15 });

  // ---- Footer title ----
  gsap.from('.ftr-title .line', {
    yPercent: 60, opacity: 0, filter: 'blur(10px)', duration: 1.3, ease: 'expo.out', stagger: 0.1,
    scrollTrigger: { trigger: '.ftr', start: 'top 60%' },
  });
  gsap.fromTo('#ftrArt', { yPercent: 18 }, { yPercent: 0, ease: 'none', scrollTrigger: { trigger: '.ftr', start: 'top bottom', end: 'bottom bottom', scrub: true } });

  // Fonts change line lengths; re-measure pins once they are in.
  document.fonts?.ready.then(() => ST.refresh());
}
