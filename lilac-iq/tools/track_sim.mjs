// Peak tracking (Follow): the page's tracker (trackStep, read from board/levfb.html) against the
// one before it, on synthetic spectra: a Lorentzian mode drifting or wandering, its height
// fluctuating, weak, narrow, beside a stronger neighbour; each spectrum a periodogram, the page
// showing the rolling mean of 8 and tracking the mean of the last 3.
//   node tools/track_sim.mjs          (a table: runs of 12 in which each lost the peak)
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
const html = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "board", "levfb.html"), "utf8");
const src = html.slice(html.indexOf("function trackStep("), html.indexOf("\nconst trk = {};"));
const trackStep = new Function(`${src}; return trackStep;`)();
// Peak tracking: the page's present tracker against a candidate, on synthetic spectra.
// A Lorentzian mode (linewidth g) drifting at v Hz/s with a random walk, its height fluctuating
// frame to frame, on a flat floor, optionally a neighbour mode; each frame a periodogram
// (gamma noise, M segments); the tracker sees the rolling mean of the last NAVG frames.
let seed = 1; const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-12)) * Math.cos(2 * Math.PI * rnd());
const gam = (k) => { let s = 0; for (let i = 0; i < k; i++) s -= Math.log(rnd() + 1e-12); return s / k; };

function oldTrack(avg, df, st, bw, others) {           // the page's trackPeaks, one label (no follow)
  const half = Math.max(Math.min(bw / 4, 0.01 * st.f), 3 * df);
  const i0 = Math.max(4, Math.floor((st.f - half) / df)), i1 = Math.min(avg.length - 5, Math.ceil((st.f + half) / df));
  const sm = (i) => (avg[i - 2] + avg[i - 1] + avg[i] + avg[i + 1] + avg[i + 2]) / 5;
  const ring = [], wbin = i1 - i0, ic = Math.round(st.f / df);
  for (let i = Math.max(3, ic - 8 * wbin); i <= Math.min(avg.length - 3, ic + 8 * wbin); i++) if (Math.abs(i - ic) >= 2 * wbin) ring.push(sm(i));
  ring.sort((u, v) => u - v); const floor = ring.length ? ring[Math.floor(ring.length / 2)] : 0;
  let bi = -1, bd = Infinity;
  for (let i = i0; i <= i1; i++) {
    const f = i * df, v = sm(i);
    if (!(v > sm(i - 1) && v >= sm(i + 1))) continue;
    if (v < 3 * floor) continue;
    if (others.some((o) => Math.abs(f - o) < Math.abs(f - st.f))) continue;
    const d = Math.abs(f - st.f); if (d < bd) { bd = d; bi = i; }
  }
  if (bi < 1) return;
  const a = Math.log(sm(bi - 1)), b = Math.log(sm(bi)), c = Math.log(sm(bi + 1));
  const off = (a - 2 * b + c) < 0 ? 0.5 * (a - c) / (a - 2 * b + c) : 0;
  st.f += 0.5 * ((bi + Math.max(-0.5, Math.min(0.5, off))) * df - st.f);
}


function run({ K = 0, v = 50, walk = 0, g = 300, snr = 20, fluct = 1, neighbour = 0, nb = 1, df = 123, bw = 3000, fps = 10, T = 120, navg = 8, M = 4, which = "old" }) {
  const N = 4096, f0 = 120000, frames = Math.round(T * fps), dt = 1 / fps;
  let f = f0; const ring = []; let avg = null;
  const st = { f: f0, v: 0, t: 0, miss: 0, f0: f0 };
  let worst = 0, lostAt = null, sumErr = 0;
  for (let n = 0; n < frames; n++) {
    f += v * dt + walk * Math.sqrt(dt) * gauss();
    const h = snr * (fluct ? gam(fluct) : 1);           // the mode's height this frame, over the floor
    const sp = new Float64Array(N);
    for (let i = 0; i < N; i++) {
      const x = i * df, l = (g / 2) ** 2;
      let p = 1 + h * l / ((x - f) ** 2 + l);
      if (neighbour) p += nb * snr * l / ((x - (f + neighbour)) ** 2 + l);
      sp[i] = p * gam(M);
    }
    ring.push(sp); if (ring.length > navg) ring.shift();
    avg = new Float64Array(N); for (const r of ring) for (let i = 0; i < N; i++) avg[i] += r[i] / ring.length;
    let tv = avg;
    if (K && which !== "old") { const k = Math.min(K, ring.length); tv = new Float64Array(N); for (let j = ring.length - k; j < ring.length; j++) for (let i = 0; i < N; i++) tv[i] += ring[j][i] / k; }
    if (which === "old") oldTrack(avg, df, st, bw, []); else trackStep(tv, df, st, bw, [], n * dt * 1000);
    const err = Math.abs(st.f - f); sumErr += err;
    if (err > Math.max(2 * g, 3 * df) && lostAt === null) lostAt = n * dt;
    worst = Math.max(worst, err);
  }
  return { lost: lostAt !== null, lostAt, worst: Math.round(worst), mean: Math.round(sumErr / frames), end: Math.round(Math.abs(st.f - f)) };
}

const cases = [
  ["still, snr 20", { v: 0 }], ["10 Hz/s", { v: 10 }], ["50 Hz/s", { v: 50 }], ["200 Hz/s", { v: 200 }], ["600 Hz/s", { v: 600 }],
  ["random walk 100 Hz/√s", { v: 0, walk: 100 }], ["random walk 300 Hz/√s", { v: 0, walk: 300 }],
  ["50 Hz/s, snr 4", { v: 50, snr: 4 }], ["50 Hz/s, snr 2.5", { v: 50, snr: 2.5 }], ["200 Hz/s, snr 4", { v: 200, snr: 4 }],
  ["narrow (g 20 Hz), 50 Hz/s", { v: 50, g: 20 }], ["narrow (g 20 Hz), 200 Hz/s", { v: 200, g: 20 }],
  ["neighbour 1.5 kHz, 50 Hz/s", { v: 50, neighbour: 1500 }], ["neighbour 1.5 kHz ×3, 50 Hz/s", { v: 50, neighbour: 1500, nb: 3 }],
  ["filter bw 1 kHz, 100 Hz/s", { v: 100, bw: 1000 }], ["2 fps, 50 Hz/s", { v: 50, fps: 2, T: 300 }],
];
const SEEDS = 12;
let worse = 0;
console.log("case".padEnd(32), "old lost/12  new lost/12   old mean err  new mean err (Hz)");
for (const [name, c] of cases) {
  const r = {};
  for (const w of ["old", "new"]) {
    let lost = 0, mean = 0;
    for (let s = 0; s < SEEDS; s++) { globalThis.__seed = s; const x = run({ ...c, K: 3, which: w, T: c.T || 60, seedv: s }); lost += x.lost; mean += x.mean / SEEDS; }
    r[w] = [lost, Math.round(mean)];
  }
  if (r.new[0] > r.old[0]) worse++;
  console.log(name.padEnd(32), String(r.old[0]).padStart(6), String(r.new[0]).padStart(11), String(r.old[1]).padStart(14), String(r.new[1]).padStart(13));
}
console.log(worse ? `the tracker lost the peak more often than the one before it in ${worse} cases` : "track: OK");
process.exit(worse ? 1 : 0);
