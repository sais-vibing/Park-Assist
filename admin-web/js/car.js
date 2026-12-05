// Crisp top-down car as an inline SVG string.
// The car is drawn nose-up in a 44 x 84 box, then rotated to face the driving lane.
// rot: 0 = nose up, 90 = nose right, 180 = nose down, -90 = nose left.

const PAINTS = [
  ['#F5F6F8', '#C7CBD2'], // white
  ['#BAC0C9', '#7B828E'], // silver
  ['#30353D', '#16191E'], // graphite
  ['#C43B30', '#82211A'], // red
  ['#3361A8', '#1D3B6B'], // blue
  ['#E8E2D6', '#B7AF9F'], // champagne
];

export function carSVG(w, h, rot = 0, seed = 0) {
  const [hi, lo] = PAINTS[Math.abs(seed) % PAINTS.length];
  const upright = Math.abs(rot) % 180 === 0;
  const along = upright ? h : w;   // length available for the car
  const across = upright ? w : h;  // width available for the car
  const s = Math.min((along * 0.8) / 84, (across * 0.62) / 44);
  const id = `pa-paint-${Math.abs(seed) % PAINTS.length}`;
  return `<svg class="car" viewBox="0 0 ${w} ${h}" aria-hidden="true">
  <defs><linearGradient id="${id}" x1="0" x2="1"><stop offset="0" stop-color="${lo}"/><stop offset=".22" stop-color="${hi}"/><stop offset=".78" stop-color="${hi}"/><stop offset="1" stop-color="${lo}"/></linearGradient></defs>
  <g transform="translate(${w / 2} ${h / 2}) rotate(${rot}) scale(${s.toFixed(3)}) translate(-22 -42)">
    <rect x="1" y="3" width="42" height="82" rx="13" fill="#000" opacity=".35"/>
    <ellipse cx="1.5" cy="27" rx="2.4" ry="3.2" fill="${lo}"/><ellipse cx="42.5" cy="27" rx="2.4" ry="3.2" fill="${lo}"/>
    <rect x="3" y="1" width="38" height="82" rx="11" fill="url(#${id})"/>
    <path d="M8 23 Q22 16 36 23 L33 35 Q22 32 11 35 Z" fill="#11151B"/>
    <rect x="10.5" y="36" width="23" height="21" rx="4" fill="${hi}" opacity=".9"/>
    <path d="M11 58 Q22 61 33 58 L35 68 Q22 72 9 68 Z" fill="#11151B"/>
    <path d="M7 36 L10 37 L10 57 L7 58 Z M37 36 L34 37 L34 57 L37 58 Z" fill="#11151B" opacity=".75"/>
    <rect x="7" y="2.5" width="8" height="3" rx="1.5" fill="#FFF7CF"/><rect x="29" y="2.5" width="8" height="3" rx="1.5" fill="#FFF7CF"/>
    <rect x="6" y="79" width="9" height="2.6" rx="1.3" fill="#E2463B"/><rect x="29" y="79" width="9" height="2.6" rx="1.3" fill="#E2463B"/>
  </g>
</svg>`;
}
