/* ===== Park Assist Operations – landing (plain JavaScript, same motion as the public site) =====
   Why .js is added here: the reveal and hero "before" states in landing.css only apply once this runs,
   so a script failure never leaves the page blank. */
document.documentElement.classList.add("js");
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
const nav = document.getElementById("nav");
const heroInner = document.querySelector(".hero-inner");

// Hero entrance (her landing shows it once the loader ends; the staff page has no loader).
requestAnimationFrame(() => document.body.classList.add("ready"));

function onScroll() {
  nav.classList.toggle("solid", scrollY > 40);
  if (!reduced) {
    const p = Math.min(1, Math.max(0, scrollY / innerHeight));
    heroInner.style.transform = `translateY(${-p * 30}vh)`;
    heroInner.style.opacity = 1 - p * 1.1;
  }
}
addEventListener("scroll", onScroll, { passive: true });
onScroll();

const io = new IntersectionObserver((entries) => entries.forEach((e) => {
  if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
}), { rootMargin: "0px 0px -10% 0px" });
document.querySelectorAll(".reveal, .flow-node").forEach((r, i) => { r.style.transitionDelay = (i % 3) * 70 + "ms"; io.observe(r); });
