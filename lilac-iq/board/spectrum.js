// spectrum.js -- spectrum maths shared by the board page and the master's
// spectrum page: FFT, Welch power spectral density, narrow-peak finder.
"use strict";
function fft(re, im) {                       // in place, length a power of 2
  const n = re.length;
  for (let i = 1, j = 0; i < n; i++) {
    let bit = n >> 1;
    for (; j & bit; bit >>= 1) j ^= bit;
    j ^= bit;
    if (i < j) { [re[i], re[j]] = [re[j], re[i]]; [im[i], im[j]] = [im[j], im[i]]; }
  }
  for (let len = 2; len <= n; len <<= 1) {
    const ang = -2 * Math.PI / len, wr = Math.cos(ang), wi = Math.sin(ang);
    for (let i = 0; i < n; i += len) {
      let cr = 1, ci = 0;
      for (let k = 0; k < len / 2; k++) {
        const a = i + k, b = a + len / 2;
        const tr = re[b] * cr - im[b] * ci, ti = re[b] * ci + im[b] * cr;
        re[b] = re[a] - tr; im[b] = im[a] - ti; re[a] += tr; im[a] += ti;
        const t = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = t;
      }
    }
  }
}
function welch(x, fs, N) {                   // one-sided PSD, units of x squared per Hz
  const w = new Float64Array(N);
  let s2 = 0;
  for (let i = 0; i < N; i++) { w[i] = 0.5 - 0.5 * Math.cos(2 * Math.PI * i / N); s2 += w[i] * w[i]; }
  const psd = new Float64Array(N / 2 + 1), re = new Float64Array(N), im = new Float64Array(N);
  let segs = 0;
  for (let start = 0; start + N <= x.length; start += N / 2) {
    let mean = 0;
    for (let i = 0; i < N; i++) mean += x[start + i];
    mean /= N;
    for (let i = 0; i < N; i++) { re[i] = (x[start + i] - mean) * w[i]; im[i] = 0; }
    fft(re, im);
    for (let k = 0; k <= N / 2; k++) psd[k] += re[k] * re[k] + im[k] * im[k];
    segs++;
  }
  const norm = 1 / (segs * fs * s2);
  for (let k = 0; k <= N / 2; k++) psd[k] *= (k === 0 || k === N / 2 ? 1 : 2) * norm;
  return psd;
}
function findPeaks(psd, df, nMax = 6) {      // narrow lines well above the local floor
  const n = psd.length, out = [];
  const sorted = Array.from(psd.slice(4)).sort((a, b) => a - b);
  const floor = sorted[Math.floor(sorted.length / 2)];
  for (let k = 4; k < n - 1; k++) {
    if (psd[k] > psd[k - 1] && psd[k] >= psd[k + 1] && psd[k] > 20 * floor) {
      const span = Math.max(5, Math.round(0.03 * k));          // the highest point within +-3 %
      let isMax = true;
      for (let j = Math.max(1, k - span); j <= Math.min(n - 1, k + span) && isMax; j++)
        if (psd[j] > psd[k]) isMax = false;
      if (!isMax) continue;
      const a = Math.log(psd[k - 1]), b = Math.log(psd[k]), c = Math.log(psd[k + 1]);
      const d = 0.5 * (a - c) / (a - 2 * b + c);
      out.push({ f: (k + (isFinite(d) ? d : 0)) * df, p: psd[k] });
    }
  }
  out.sort((u, v) => v.p - u.p);
  const kept = [];
  for (const pk of out) {
    if (kept.every((q) => Math.abs(q.f - pk.f) > Math.max(3 * df, 0.02 * q.f))) kept.push(pk);
    if (kept.length >= nMax) break;
  }
  return kept.sort((u, v) => u.f - v.f);
}
