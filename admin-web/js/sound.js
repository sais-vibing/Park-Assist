/* ===== Park Assist – car sounds, made live with the Web Audio API (no audio files needed) ===== */
const Sound = (() => {
  let ctx = null;
  let enabled = true;
  try { enabled = localStorage.getItem("pa-sound") !== "off"; } catch (e) {}

  function audio() {
    if (!ctx) ctx = new (window.AudioContext || window.webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }

  // one tone with a quick fade in/out
  function tone(freq, start, dur, type = "square", vol = 0.12, filterHz = 4000) {
    const a = audio();
    const osc = a.createOscillator(), gain = a.createGain(), filt = a.createBiquadFilter();
    osc.type = type; osc.frequency.value = freq;
    filt.type = "lowpass"; filt.frequency.value = filterHz;
    gain.gain.setValueAtTime(0, a.currentTime + start);
    gain.gain.linearRampToValueAtTime(vol, a.currentTime + start + 0.01);
    gain.gain.setValueAtTime(vol, a.currentTime + start + dur - 0.03);
    gain.gain.linearRampToValueAtTime(0, a.currentTime + start + dur);
    osc.connect(filt).connect(gain).connect(a.destination);
    osc.start(a.currentTime + start); osc.stop(a.currentTime + start + dur + 0.05);
  }

  // short burst of noise (door thud, tyre whoosh)
  function noise(start, dur, vol = 0.25, filterHz = 300, type = "lowpass") {
    const a = audio();
    const len = Math.floor(a.sampleRate * dur), buf = a.createBuffer(1, len, a.sampleRate), d = buf.getChannelData(0);
    for (let i = 0; i < len; i++) d[i] = (Math.random() * 2 - 1) * (1 - i / len);
    const src = a.createBufferSource(), filt = a.createBiquadFilter(), gain = a.createGain();
    src.buffer = buf; filt.type = type; filt.frequency.value = filterHz; gain.gain.value = vol;
    src.connect(filt).connect(gain).connect(a.destination);
    src.start(a.currentTime + start);
  }

  return {
    get on() { return enabled; },
    toggle() {
      enabled = !enabled;
      try { localStorage.setItem("pa-sound", enabled ? "on" : "off"); } catch (e) {}
      return enabled;
    },
    unlock(t = 0) {               // key-fob "chirp chirp"
      if (!enabled) return;
      tone(2100, t, 0.07, "square", 0.06); tone(2100, t + 0.14, 0.07, "square", 0.06);
    },
    doorOpen(t = 0) { if (enabled) { noise(t, 0.12, 0.18, 1200, "bandpass"); tone(180, t, 0.08, "sine", 0.1); } },
    doorClose(t = 0) { if (enabled) { noise(t, 0.22, 0.45, 180); tone(70, t, 0.18, "sine", 0.25); } },
    engine(t = 0) {               // starter crank + idle rumble
      if (!enabled) return;
      const a = audio();
      const osc = a.createOscillator(), gain = a.createGain(), filt = a.createBiquadFilter();
      osc.type = "sawtooth"; filt.type = "lowpass"; filt.frequency.value = 260;
      const s = a.currentTime + t;
      osc.frequency.setValueAtTime(28, s);
      osc.frequency.linearRampToValueAtTime(55, s + 0.5);
      osc.frequency.linearRampToValueAtTime(38, s + 1.4);
      gain.gain.setValueAtTime(0, s);
      gain.gain.linearRampToValueAtTime(0.22, s + 0.15);
      gain.gain.setValueAtTime(0.22, s + 1.1);
      gain.gain.linearRampToValueAtTime(0, s + 1.8);
      osc.connect(filt).connect(gain).connect(a.destination);
      osc.start(s); osc.stop(s + 1.9);
    },
    horn(t = 0) {                 // two-tone car horn, "beep beep"
      if (!enabled) return;
      [0, 0.32].forEach((off, i) => {
        const d = i ? 0.42 : 0.2;
        tone(392, t + off, d, "sawtooth", 0.09, 1800);
        tone(494, t + off, d, "sawtooth", 0.08, 1800);
      });
    },
    whoosh(t = 0) { if (enabled) noise(t, 0.9, 0.22, 700, "bandpass"); },
    click() { if (enabled) tone(900, 0, 0.03, "square", 0.03); },
    ping() { if (enabled) { tone(1320, 0, 0.09, "sine", 0.08); tone(1760, 0.09, 0.14, "sine", 0.07); } },
  };
})();

// wire every .sound-toggle button on the page
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".sound-toggle").forEach(btn => {
    btn.classList.toggle("off", !Sound.on);
    btn.addEventListener("click", () => {
      const on = Sound.toggle();
      document.querySelectorAll(".sound-toggle").forEach(b => b.classList.toggle("off", !on));
      btn.setAttribute("aria-label", on ? "Turn sound off" : "Turn sound on");
    });
  });
});
