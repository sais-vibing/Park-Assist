/* ===== Park Assist – landing page animations (plain JavaScript, no libraries) ===== */
document.documentElement.classList.add("js");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const q = s => document.querySelector(s);
const sleep = ms => new Promise(r => setTimeout(r, ms));
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const ease = t => t < .5 ? 2 * t * t : 1 - Math.pow(-2 * t + 2, 2) / 2;   // easeInOutQuad

// animate a number from a to b and call fn(value) every frame
function tween(a, b, ms, fn, easing = ease) {
  return new Promise(res => {
    const t0 = performance.now();
    (function frame(now) {
      const t = clamp((now - t0) / ms);
      fn(a + (b - a) * easing(t));
      t < 1 ? requestAnimationFrame(frame) : res();
    })(t0);
  });
}

/* ---------- 1. Loader: unlock, doors, headlights, engine, horn, drive away ----------
   Why the class is added here and not in the HTML: if this script ever fails to load, the page must not stay
   locked behind the loader. Reduced motion skips the loader entirely. */
(function loader() {
  if (reduced) {
    q("#loader").remove();
    document.body.classList.add("ready");
    return;
  }
  document.body.classList.add("is-loading");
  const fill = q("#ldFill"), pct = q("#ldPct"), status = q("#ldStatus");
  const startBtn = q("#startBtn"), skipBtn = q("#skipBtn");
  const setPct = v => { fill.style.width = v + "%"; pct.textContent = Math.round(v) + "%"; };
  let loaded = document.readyState === "complete";
  addEventListener("load", () => { loaded = true; });

  (async () => {
    await tween(0, 92, 1600, setPct, t => 1 - Math.pow(1 - t, 2));
    while (!loaded) await sleep(100);
    await tween(92, 100, 300, setPct);
    status.textContent = "Ready. Tap the key to unlock.";
    startBtn.disabled = skipBtn.disabled = false;
    startBtn.classList.add("pop");
    startBtn.focus();
  })();

  const doorL = q("#doorL"), doorR = q("#doorR"), ind = q(".indicator"), car = q("#ldCar");
  const setDoors = a => {
    doorL.setAttribute("transform", `rotate(${-a} 24 -45)`);
    doorR.setAttribute("transform", `rotate(${a} 24 45)`);
  };
  const lights = v => {
    q("#glowL").setAttribute("opacity", v); q("#glowR").setAttribute("opacity", v);
    q("#beams").setAttribute("opacity", v);
  };

  async function run(withSound) {
    startBtn.disabled = skipBtn.disabled = true;
    const S = withSound ? Sound : new Proxy({}, { get: () => () => {} });
    const k = withSound ? 1 : .6;                  // silent entry runs a bit faster
    // 1. key fob: chirp chirp + indicators blink twice
    status.textContent = "Unlocked"; S.unlock();
    for (let i = 0; i < 2; i++) { ind.setAttribute("opacity", 1); await sleep(110 * k); ind.setAttribute("opacity", 0); await sleep(110 * k); }
    await sleep(150 * k);
    // 2. doors swing open, then shut
    status.textContent = "Doors open"; S.doorOpen();
    await tween(0, 58, 420 * k, setDoors, t => 1 - Math.pow(1 - t, 3));
    await sleep(380 * k);
    await tween(58, 0, 200 * k, setDoors, t => t * t * t);
    S.doorClose();
    await sleep(250 * k);
    // 3. engine starts, headlights flicker on
    status.textContent = "Engine on"; S.engine(); car.classList.add("idle");
    lights(1); await sleep(90); lights(0); await sleep(90); lights(1);
    await sleep(650 * k);
    // 4. horn
    status.textContent = "Beep beep! Let's park."; S.horn();
    await sleep(700 * k);
    // 5. drive away and open the website
    S.whoosh(); car.classList.remove("idle"); car.classList.add("go");
    document.querySelectorAll(".ld-bay, .ld-bottom, .ld-brand").forEach(e => e.classList.add("fade"));
    await sleep(750);
    q("#loader").classList.add("gone");
    document.body.classList.remove("is-loading");
    document.body.classList.add("ready");
    await sleep(900);
    q("#loader").remove();
  }
  startBtn.addEventListener("click", () => run(Sound.on));
  skipBtn.addEventListener("click", () => run(false));
})();

/* ---------- 2. Nav + hero parallax ---------- */
const nav = q("#nav"), heroInner = q(".hero-inner");
function onScrollBasics() {
  nav.classList.toggle("solid", scrollY > 40);
  if (!reduced) {
    const p = clamp(scrollY / innerHeight);
    heroInner.style.transform = `translateY(${-p * 30}vh)`;
    heroInner.style.opacity = 1 - p * 1.1;
  }
}

/* ---------- 3. Story: draw the parking lot ---------- */
const NS = "http://www.w3.org/2000/svg";
function el(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  parent.appendChild(e); return e;
}
function parkedCar(parent, cx, cy, color, up) {
  const g = el("g", { transform: `translate(${cx} ${cy}) rotate(${up ? -90 : 90}) scale(.55)` }, parent);
  el("rect", { x: -100, y: -44, width: 200, height: 88, rx: 30, fill: color, stroke: "#15171b", "stroke-width": 2 }, g);
  el("path", { d: "M30 -38 L60 -30 Q72 0 60 30 L30 38 Z", fill: "#1e2a38" }, g);
  el("rect", { x: -50, y: -36, width: 80, height: 72, rx: 14, fill: "#000", opacity: .15 }, g);
  el("path", { d: "M-50 -36 L-74 -30 Q-82 0 -74 30 L-50 36 Z", fill: "#1e2a38" }, g);
}
const baysA = q("#baysA"), baysB = q("#baysB");
// Illustration only: EPCET has five bays per row (A1–A5, B1–B5). A2 and A5 start taken.
const startFree = { A1: 1, A3: 1, A4: 1 };
for (let i = 0; i < 5; i++) {
  const x = 330 + i * 130, code = "A" + (i + 1);
  el("rect", { id: "tint" + code, x: x + 6, y: 66, width: 118, height: 228, rx: 6, fill: startFree[code] ? "#22c27a" : "#ef4b52", opacity: .22 }, baysA);
  el("text", { x: x + 65, y: 282, "text-anchor": "middle", class: "bay-label" }, baysA).textContent = code;
  if (!startFree[code]) parkedCar(baysA, x + 65, 170, code === "A2" ? "#d9dde3" : "#3e7bd6", true);
  const cols = { 0: "#7a5af8", 1: "#d9dde3", 3: "#22b8cf", 4: "#c27ba0" };
  if (cols[i]) parkedCar(baysB, x + 65, 600, cols[i], false);
  el("text", { x: x + 65, y: 492, "text-anchor": "middle", class: "bay-label" }, baysB).textContent = "B" + (i + 1);
}
for (let i = 0; i <= 5; i++) {
  el("line", { x1: 330 + i * 130, y1: 60, x2: 330 + i * 130, y2: 300, stroke: "#f2f0e9", "stroke-width": 5, "stroke-linecap": "round", opacity: .75 }, baysA);
  el("line", { x1: 330 + i * 130, y1: 460, x2: 330 + i * 130, y2: 720, stroke: "#f2f0e9", "stroke-width": 5, "stroke-linecap": "round", opacity: .75 }, baysB);
}
const phGrid = q("#phGrid");
["A1", "A2", "A3", "A4", "A5"].forEach(c => {
  const d = document.createElement("div");
  d.className = "ph-slot" + (startFree[c] ? "" : " busy") + (c === "A1" ? " rec" : "");
  d.id = "ph" + c; d.textContent = c; phGrid.appendChild(d);
});

/* ---------- 4. Story: scroll position -> scene ----------
   The scene runs on a 0..5 time line:
   0-1 arrive · 1-1.75 scan plate · 1.75-2.1 barrier up · 2.1-2.5 phone (QR) · 3-4.3 drive to A3 · 4.3 A3 occupied */
const story = q(".story"), car = q("#storyCar");
const path1 = q("#path1"), path2 = q("#path2");
const L1 = path1.getTotalLength(), L2 = path2.getTotalLength();
const steps = [...document.querySelectorAll(".step")];
const stepAt = [0, 1, 2.1, 3.0, 4.3];
const PLATE = "KA 01 AB 1234";
const entryTime = new Date().toTimeString().slice(0, 5);
let parkedShown = false, lastT = -1;

function placeCar(path, len, f) {
  const l = clamp(f) * len, p = path.getPointAtLength(l);
  const a = path.getPointAtLength(Math.max(0, l - 1)), b = path.getPointAtLength(Math.min(len, l + 1));
  const ang = Math.atan2(b.y - a.y, b.x - a.x) * 180 / Math.PI;
  car.setAttribute("transform", `translate(${p.x} ${p.y}) rotate(${ang})`);
}
function renderStory() {
  const total = story.offsetHeight - innerHeight;
  const p = clamp((scrollY - story.offsetTop) / total);
  const T = p * 5;
  if (Math.abs(T - lastT) < .001) return;
  q("#storyBar").style.width = p * 100 + "%";

  // car
  if (T < 3) placeCar(path1, L1, T);
  else placeCar(path2, L2, ease(clamp((T - 3) / 1.3)));

  // scanning
  const scanning = T >= 1 && T < 1.75;
  q("#scanBeam").setAttribute("opacity", scanning ? .3 : 0);
  q("#scanLine").setAttribute("opacity", scanning ? 1 : 0);
  q("#scanLine").setAttribute("y", 548 + 52 * Math.abs(Math.sin((T - 1) * Math.PI * 4)));
  q("#camLed").setAttribute("fill", T >= 1.6 ? "#22c27a" : "#ef4b52");

  // plate readout
  const ro = q("#readout"), meta = q("#readoutMeta");
  ro.style.opacity = clamp((T - 1) / .2);
  const n = Math.round(clamp((T - 1.05) / .5) * PLATE.length);
  q("#plateText").textContent = PLATE.slice(0, n) || " ";
  const parked = T >= 4.3;
  meta.textContent = parked ? "✓ Parked in A3" : T >= 1.6 ? "✓ Saved · entry " + entryTime : "Reading plate…";
  meta.classList.toggle("ok", T >= 1.6);

  // barrier
  let ang = 0;
  if (T >= 1.75 && T < 2.1) ang = -78 * ease((T - 1.75) / .35);
  else if (T >= 2.1 && T < 3.4) ang = -78;
  else if (T >= 3.4 && T < 3.7) ang = -78 * (1 - ease((T - 3.4) / .3));
  q("#barrier").setAttribute("transform", `rotate(${ang} 47 543)`);

  // phone (driver scanned the QR)
  const ph = clamp((T - 2.1) / .4);
  const phone = q("#phone");
  phone.style.opacity = ph;
  phone.style.setProperty("--shift", (1 - ease(ph)) * 40 + "px");

  // A3 becomes occupied
  q("#tintA3").setAttribute("fill", parked ? "#ef4b52" : "#22c27a");
  q("#phA3").classList.toggle("busy", parked);
  q("#phFree").textContent = parked ? "2" : "3";
  q("#phHint").innerHTML = parked ? `<b>${PLATE}</b> → A3 · occupied` : "Nearest free slot: <b>A1</b>";
  if (parked && !parkedShown && T > lastT) { parkedShown = true; Sound.ping(); }
  if (!parked) parkedShown = false;

  // captions
  let active = 0; stepAt.forEach((s, i) => { if (T >= s - .05) active = i; });
  steps.forEach((s, i) => s.classList.toggle("active", i === active));
  lastT = T;
}

/* ---------- 5. Reveal on scroll ---------- */
const io = new IntersectionObserver(entries => entries.forEach(e => {
  if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
}), { rootMargin: "0px 0px -10% 0px" });
document.querySelectorAll(".reveal").forEach((r, i) => { r.style.transitionDelay = (i % 3) * 70 + "ms"; io.observe(r); });

let ticking = false;
function onScroll() {
  if (ticking) return;
  ticking = true;
  requestAnimationFrame(() => { onScrollBasics(); renderStory(); ticking = false; });
}
addEventListener("scroll", onScroll, { passive: true });
addEventListener("resize", () => { lastT = -1; onScroll(); });
onScrollBasics(); renderStory();

// small click sound on buttons and cards
document.querySelectorAll(".btn, .feat").forEach(b => b.addEventListener("pointerdown", () => Sound.click()));
