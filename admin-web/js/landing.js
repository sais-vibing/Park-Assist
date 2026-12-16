// Park Assist Operations landing: generated art, crosshair grid, section index, scroll-linked gauge HUD and
// scroll choreography. Why the guards: all content is visible by default; hidden "before" states are only set
// once GSAP is loaded and the visitor has not asked for reduced motion.
import { gaugeSVG, setGauge, feedSVG, gateSVG, outlineSVG, shotSVG, flowSVG, blueprintSVG } from './ops-art.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
const gsap = window.gsap;
const ST = window.ScrollTrigger;
const motion = Boolean(gsap && ST && !reduced);

// ---------------- Art ----------------
$('#hudGauge').innerHTML = gaugeSVG();
$('#loaderGauge').innerHTML = gaugeSVG('LOAD %');
$('#feed').innerHTML = feedSVG();
$('#gateArt').innerHTML = gateSVG();
$('#outline').innerHTML = outlineSVG();
$$('[data-shot]').forEach((el) => { el.innerHTML = shotSVG(el.dataset.shot); });
$('#flow').innerHTML = flowSVG();
$('#blueprint').innerHTML = blueprintSVG();

// "+" crosshairs where the column hairlines meet each section edge.
$$('main > section').forEach((sec) => {
  ['25%', '50%', '75%'].forEach((x) => sec.insertAdjacentHTML('beforeend', `<i class="cross" style="left:${x};top:0" aria-hidden="true"></i>`));
});

// Brief statement: one span per word so the fill can be scrubbed.
const fill = $('.fill-words');
fill.innerHTML = fill.textContent.trim().split(/\s+/).map((w) => `<span class="wf">${w}</span>`).join(' ');

// ---------------- HUD gauge + section index (plain scroll state; works with or without Lenis) ----------------
const hud = $('#hud');
const hudGauge = $('#hudGauge');
const index = $('#index');
const links = $$('a', index);
const targets = links.map((a) => $(a.getAttribute('href')));
const bar = $('#indexBar');
const end = $('#end');
function onScroll() {
  const max = document.documentElement.scrollHeight - innerHeight;
  const p = max > 0 ? (scrollY / max) * 100 : 0;
  setGauge(hudGauge, p);
  const pastHero = scrollY > innerHeight * 0.75;
  const atEnd = end.getBoundingClientRect().top < innerHeight * 0.55;
  hud.classList.toggle('on', pastHero && !atEnd);
  index.classList.toggle('on', pastHero && !atEnd);
  let active = 0;
  targets.forEach((t, i) => { if (t.getBoundingClientRect().top < innerHeight * 0.5) active = i; });
  links.forEach((a, i) => a.classList.toggle('is-active', i === active));
  bar.style.transform = `translateY(${links[active].offsetTop}px)`;
}
addEventListener('scroll', onScroll, { passive: true });
addEventListener('resize', onScroll);
onScroll();

// ---------------- Links ----------------
let lenis = null;
function goTo(el) {
  if (lenis) lenis.scrollTo(el, { duration: 1.5 });
  else if (el === 0) scrollTo({ top: 0 }); else el.scrollIntoView();
}
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[href^="#"]');
  if (!a) return;
  const el = $(a.getAttribute('href'));
  if (!el) return;
  e.preventDefault();
  goTo(el);
});
$('#toTop').addEventListener('click', () => goTo(0));

// ---------------- Flow dot ----------------
const route = $('#flowRoute');
const dot = $('#flowDot');
const routeLen = route.getTotalLength();
function setDot(p) {
  const pt = route.getPointAtLength(p * routeLen);
  dot.setAttribute('cx', pt.x.toFixed(1));
  dot.setAttribute('cy', pt.y.toFixed(1));
}

if (motion) runMotion(); else setDot(1);

function runMotion() {
  gsap.registerPlugin(ST);
  // Pinned scenes are measured from the top; a restored mid-page position would start them half-played.
  history.scrollRestoration = 'manual';
  scrollTo(0, 0);
  lenis = new window.Lenis({ lerp: 0.1, smoothWheel: true });
  lenis.on('scroll', ST.update);
  gsap.ticker.add((time) => lenis.raf(time * 1000));
  gsap.ticker.lagSmoothing(0);

  // ---- Loader: the gauge counts up, then the screen lifts ----
  const loader = $('#loader');
  const lg = $('#loaderGauge');
  gsap.set($('.word-park'), { yPercent: 40, opacity: 0, clipPath: 'inset(0 0 100% 0)' });
  gsap.set($('.word-assist'), { xPercent: 12, opacity: 0 });
  gsap.set($$('.hero-range, .hero-mods, .hero-list li, .hero-about > *'), { opacity: 0, y: 14 });
  const enterHero = () => gsap.timeline()
    .to('.word-park', { yPercent: 0, opacity: 1, clipPath: 'inset(0 0 0% 0)', duration: 1.4, ease: 'expo.out' })
    .to('.word-assist', { xPercent: 0, opacity: 1, duration: 1.4, ease: 'expo.out' }, 0.1)
    .to($$('.hero-range, .hero-mods, .hero-list li, .hero-about > *'), { opacity: 1, y: 0, duration: 0.9, ease: 'expo.out', stagger: 0.04 }, 0.25);
  if (!sessionStorage.getItem('pa-ops-loader')) {
    sessionStorage.setItem('pa-ops-loader', '1');
    loader.hidden = false;
    lenis.stop();
    const c = { v: 0 };
    gsap.timeline({ onComplete: () => { loader.remove(); lenis.start(); } })
      .to(c, { v: 100, duration: 1.1, ease: 'power2.inOut', onUpdate: () => setGauge(lg, c.v) })
      .to(lg, { scale: 0.92, opacity: 0, duration: 0.45, ease: 'power2.in' }, '+=0.15')
      .to(loader, { clipPath: 'inset(0 0 100% 0)', duration: 0.8, ease: 'expo.inOut' }, '-=0.1')
      .add(enterHero(), '-=0.45');
  } else {
    loader.remove();
    enterHero();
  }

  // ---- Hero recedes as the light brief rises over it ----
  gsap.to('.hero-grid, .feed', { yPercent: -8, opacity: 0.35, ease: 'none', scrollTrigger: { trigger: '#brief', start: 'top bottom', end: 'top top', scrub: true } });

  // ---- Staircase wipe: the four light columns rise at different speeds ----
  const teeth = $$('.wipe i');
  const wipe = gsap.timeline({ scrollTrigger: { trigger: '#brief', start: 'top bottom', end: 'top 35%', scrub: true } });
  teeth.forEach((t, i) => wipe.fromTo(t, { scaleY: 0 }, { scaleY: 1, ease: 'none', duration: 1 }, [0.35, 0, 0.55, 0.15][i]));

  // ---- Brief: words fill from grey to ink; the lot outline draws itself ----
  gsap.fromTo($$('.fill-words .wf'), { color: '#BDBDBD' }, {
    color: '#0E0E0E', stagger: 0.05, ease: 'none',
    scrollTrigger: { trigger: '.fill-words', start: 'top 72%', end: 'bottom 38%', scrub: true },
  });
  const outlinePaths = $$('#outline .draw');
  gsap.set(outlinePaths, { strokeDasharray: 1, strokeDashoffset: 1 });
  gsap.timeline({ scrollTrigger: { trigger: '#outline', start: 'top 85%', end: 'bottom 55%', scrub: true } })
    .to(outlinePaths, { strokeDashoffset: 0, stagger: 0.04, ease: 'none' })
    .from('#outline .outline-labels text', { opacity: 0, stagger: 0.03 }, 0.3);

  // ---- Gate: the band moves slower than the page (parallax) ----
  gsap.fromTo('#gateArt', { yPercent: -9 }, { yPercent: 9, ease: 'none', scrollTrigger: { trigger: '.band', start: 'top bottom', end: 'bottom top', scrub: true } });
  gsap.from('.gate-title', { xPercent: -6, opacity: 0, duration: 1.3, ease: 'expo.out', scrollTrigger: { trigger: '.gate-title', start: 'top 85%' } });

  // ---- Bays: the yellow echoes slide out from behind the headline ----
  gsap.timeline({ scrollTrigger: { trigger: '.bays-head', start: 'top 80%', end: 'bottom 50%', scrub: true } })
    .fromTo('.e1', { x: 0, y: 0 }, { x: '0.035em', y: '0.05em', ease: 'none' }, 0)
    .fromTo('.e2', { x: 0, y: 0 }, { x: '0.07em', y: '0.1em', ease: 'none' }, 0)
    .from('.bays-arrow', { xPercent: -60, opacity: 0, ease: 'none' }, 0);
  $$('.shot').forEach((s) => gsap.from(s, { clipPath: 'inset(0 0 100% 0)', y: 30, duration: 1.3, ease: 'expo.out', scrollTrigger: { trigger: s, start: 'top 85%' } }));

  // ---- Review: a yellow dot travels input → queue → decision ----
  const trail = $('.flow-trail');
  gsap.set(trail, { strokeDasharray: 1, strokeDashoffset: 1 });
  const d = { p: 0 };
  setDot(0);
  gsap.timeline({ scrollTrigger: { trigger: '#flow', start: 'top 75%', end: 'bottom 35%', scrub: true } })
    .to(d, { p: 1, ease: 'none', onUpdate: () => setDot(d.p) }, 0)
    .to(trail, { strokeDashoffset: 0, ease: 'none' }, 0);
  gsap.fromTo('.ghost', { xPercent: 8 }, { xPercent: -8, ease: 'none', scrollTrigger: { trigger: '.review-head', start: 'top bottom', end: 'bottom top', scrub: true } });

  // ---- Engine: the blueprint draws line by line ----
  const bp = $$('#blueprint .draw');
  gsap.set(bp, { strokeDasharray: 1, strokeDashoffset: 1 });
  gsap.to(bp, { strokeDashoffset: 0, stagger: 0.05, ease: 'none', scrollTrigger: { trigger: '#blueprint', start: 'top 80%', end: 'bottom 45%', scrub: true } });

  // ---- Copy blocks ease up as they enter ----
  // Triggers are untransformed containers: measuring an element that is itself offset can push its start
  // past the bottom of the page, and then it would never appear.
  $$('.statement-md, .spec-body').forEach((el) => gsap.from(el, {
    opacity: 0, y: 28, duration: 1.1, ease: 'expo.out', scrollTrigger: { trigger: el.parentElement, start: 'top 80%' },
  }));
  gsap.timeline({ scrollTrigger: { trigger: '#end', start: 'top 60%' } })
    .from('.end-word', { yPercent: 30, opacity: 0, duration: 1.4, ease: 'expo.out' })
    .from('.end-copy > *, .pixels > span', { opacity: 0, y: 20, duration: 1, ease: 'expo.out', stagger: 0.06 }, 0.2)
    .from('.credits > div', { opacity: 0, y: 20, duration: 1, ease: 'expo.out', stagger: 0.06 }, 0.4);

  document.fonts?.ready.then(() => ST.refresh());
}
