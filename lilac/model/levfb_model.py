"""Bit-exact models of the levfb blocks, and the filter-design helpers."""
from __future__ import annotations

import cmath, math

FS = 125.0e6
DIV = 32
FS_CH = FS / DIV                    # channel sample rate, 3.906 MS/s
Q31 = 1 << 31


def sat(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


class Biquad:
    """One section, arithmetic as biquad.v / bq_engine.v."""
    ROUND = 1 << 30

    def __init__(self):
        self.x1 = self.x2 = self.y1 = self.y2 = 0

    def step(self, x, b0, b1, b2, a1, a2):
        acc = b0 * x + b1 * self.x1 + b2 * self.x2 + self.ROUND - a2 * self.y2 - a1 * self.y1
        y = sat(acc >> 31, -(1 << 24), (1 << 24) - 1)
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y


class BqEngine:
    """bq_engine.v at the sample level: taps (input, then each section's output)."""

    def __init__(self, coefs):
        self.coefs = coefs
        self.secs = [Biquad() for _ in coefs]

    def step(self, x):
        taps = [x]
        for sec, c in zip(self.secs, self.coefs):
            x = sec.step(x, *c)
            taps.append(x)
        return taps


# ---------------------------------------------------------------- filter design (at FS_CH)
def _quantise(b, a):
    a0 = a[0]
    vals = [b[0] / a0, b[1] / a0, b[2] / a0, a[1] / a0, a[2] / a0]
    if max(abs(v) for v in vals) >= 4:
        raise ValueError("coefficient out of range (|c| < 4)")
    return [round(v * Q31) for v in vals]


def _rbj(f0, q, fs=FS_CH):
    w0 = 2 * math.pi * f0 / fs
    return math.cos(w0), math.sin(w0) / (2 * q)


def identity():
    return [Q31, 0, 0, 0, 0]


def bandpass(f0, q=1.0, fs=FS_CH):
    """Unit gain and zero phase at f0."""
    c, al = _rbj(f0, q, fs)
    return _quantise([al, 0, -al], [1 + al, -2 * c, 1 - al])


def notch(f0, q=5.0, fs=FS_CH):
    c, al = _rbj(f0, q, fs)
    return _quantise([1, -2 * c, 1], [1 + al, -2 * c, 1 - al])


def lowpass(f0, q=0.707, fs=FS_CH):
    c, al = _rbj(f0, q, fs)
    return _quantise([(1 - c) / 2, 1 - c, (1 - c) / 2], [1 + al, -2 * c, 1 - al])


def allpass(f0, q=0.707, fs=FS_CH):
    """Unit gain; phase -180 deg at f0."""
    c, al = _rbj(f0, q, fs)
    return _quantise([1 - al, -2 * c, 1 + al], [1 + al, -2 * c, 1 - al])


def response(coefs, f, fs=FS_CH):
    z1 = cmath.exp(-2j * math.pi * f / fs)
    b0, b1, b2, a1, a2 = (v / Q31 for v in coefs)
    return (b0 + b1 * z1 + b2 * z1 * z1) / (1 + a1 * z1 + a2 * z1 * z1)


def _clamp(v, lim):
    return lim if v > lim else -lim if v < -lim else v


class ChanEngine:
    """chan_engine.v at the sample level: (taps, lin, par)."""

    def __init__(self, coefs, lsel=0, asel=0, bsel=0, lgain=0, lshift=0, llim=(1 << 31) - 1,
                 pgain=0, pshift=0, plim=(1 << 31) - 1):
        self.bq = BqEngine(coefs)
        self.lsel, self.asel, self.bsel = lsel, asel, bsel
        self.lgain, self.lshift, self.llim = lgain, lshift, llim
        self.pgain, self.pshift, self.plim = pgain, pshift, plim

    def step(self, x):
        taps = self.bq.step(x)
        lin = _clamp((taps[self.lsel] * self.lgain) >> self.lshift, self.llim)
        p = sat((taps[self.asel] * taps[self.bsel]) >> 24, -(1 << 24), (1 << 24) - 1)
        par = _clamp((p * self.pgain) >> self.pshift, self.plim)
        return taps, lin, par


def gain_words(g: float) -> tuple[int, int]:
    """A real gain g -> (mantissa, shift) with g = mantissa * 2^-shift, mantissa
    a signed 25-bit integer (|m| < 2^24)."""
    if g == 0:
        return 0, 0
    shift = max(0, min(63, 23 - math.ceil(math.log2(abs(g)))))
    m = round(g * 2 ** shift)
    if abs(m) >= 1 << 24:
        raise ValueError("gain too large")
    return m, shift


def allpass90(f0, fs=FS_CH):
    """First-order all-pass with exactly -90 degrees at f0: the quadrature copy
    for parametric feedback.  H = (c + z^-1) / (1 + c z^-1)."""
    t = math.tan(math.pi * f0 / fs)
    c = (t - 1) / (t + 1)
    return _quantise([c, 1, 0], [1, c, 0])


def phase_shift(f0, phi_deg, fs=FS_CH):
    """First-order all-pass with phase phi_deg (between -180 and 0) at f0, unit
    gain everywhere: the phase adjustment of the linear path (a negative gain
    adds 180 degrees for the rest of the circle)."""
    if not -180 < phi_deg < 0:
        raise ValueError("phase must be between -180 and 0 degrees (flip the gain sign for the rest)")
    lo, hi = -0.999999, 0.999999           # the phase at f0 rises from -180 to 0 as c goes -1 -> 1
    for _ in range(60):
        c = (lo + hi) / 2
        ph = math.degrees(cmath.phase((c + cmath.exp(-2j * math.pi * f0 / fs))
                                      / (1 + c * cmath.exp(-2j * math.pi * f0 / fs))))
        if ph > phi_deg:
            hi = c
        else:
            lo = c
    return _quantise([c, 1, 0], [1, c, 0])


class FbChannel:
    """fb_channel.v: call step(adc1, adc2) once per 125 MHz clock with the
    tick flag; returns (lin, par) when a sample period closes, else None."""

    def __init__(self, coefs, sel=0, **cfg):
        self.eng = ChanEngine(coefs, **cfg)
        self.sel, self.acc = sel, 0

    def clock(self, adc1, adc2, tick):
        a = adc2 if self.sel else adc1
        if tick:
            x = (self.acc + a) << 5
            self.acc = 0
            _, lin, par = self.eng.step(x)
            return lin, par, x
        self.acc += a
        return None


def sat32(v):
    return 2147483647 if v > 2147483647 else -2147483647 if v < -2147483647 else v


def mix(lins, pars, w1l, w1p, w2l, w2p):
    """The mixer: (S1, S2), Q1.31, weights as signed integers (Q2.16)."""
    a1 = sum(w1l[k] * lins[k] + w1p[k] * pars[k] for k in range(len(lins)))
    a2 = sum(w2l[k] * lins[k] + w2p[k] * pars[k] for k in range(len(lins)))
    return sat32(a1 >> 16), sat32(a2 >> 16)


def direct_out(s, dc, tone=0):
    v = ((s + tone) >> 18) + dc
    return max(-8192, min(8191, v))



# ---------------------------------------------------------------- loop timing (measured: tb/test_timing.py)
# The test tone and the feedback meet at the output sum (S1 + tone).
ADC_TO_SUM_CLOCKS = 77.0    # ADC sample -> output sum through a channel and the mixer (identity filters),
                             # including the 32-sample input window and the output hold
TONE_TO_SUM_CLOCKS = 6.0     # tone accumulator -> output sum
# Measured by least squares (tb/timing_fit.py). The values used until 1 December 2026
# (78.63, 8.58) came from correlating over windows that were not whole numbers of cycles.


def tone_correction(f: float, dec: int) -> complex:
    """Factor turning a test-tone response measured from a raw capture (sample k
    labelled k*dec clocks, tone phase 0 at the label origin) into the response
    from the output sum to the ADC sample: the capture windows' centres lie
    (dec-1)/2 + 1 clocks after their labels, the tone restarts 1 clock after the
    start, and the tone takes TONE_TO_SUM_CLOCKS to reach the sum."""
    return cmath.exp(-2j * math.pi * f * ((dec - 1) / 2 - TONE_TO_SUM_CLOCKS) / FS)
