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
ADC_TO_SUM_CLOCKS = 83.0    # ADC sample -> output sum through an IQ channel and the mixer (levfb: 77; the IQ engine takes 6 clocks more),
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


# ---------------------------------------------------------------- levfbIQ: the IQ channel
# iq_engine.v at the sample level. Per sample n (input x, 25 bit, ADC LSB * 1024):
#   phase  t = (n - 1) * fw          (sample 0: all sines and cosines 0)
#   demod  Id = (x cos t) >> 17,  Qd = (x (-sin t)) >> 17
#   low-pass, one or two first-order stages, state y * 2^24:
#          y += (u - (y >> 24)) * k                 (k = round((1 - exp(-2 pi fc / fs)) 2^24))
#   remod  r  = sat25((uI cos(t + phi) - uQ sin(t + phi)) >> 16)   unit gain at f0
#   lin    = clamp((r * lgain) >> lshift, llim)
#   param  e_re = sat25((uI^2 - uQ^2) >> 21),  e_im = sat25((uI uQ) >> 20)
#          pr = sat25((e_re cos(2t + psi) - e_im sin(2t + psi)) >> 19)   = 2 Re[E^2 e^(i(2t+psi))] / 2^24
#          par = clamp((pr * pgain) >> pshift, plim)
# pr matches chan_engine's p = (x * x90) >> 24 when psi = -90 degrees (x90 = x lagging by 90 degrees).
def _sincos(phase):
    """sincos.v's bit-exact sine and cosine; loaded on first use, so that the board (which
    runs only the driver, not this model) does not need fixedpoint_pictrap.py."""
    from fixedpoint_pictrap import sincos_comb
    return sincos_comb(phase)

M32_IQ = (1 << 32) - 1


def _sat25(v):
    return sat(v, -(1 << 24), (1 << 24) - 1)


def _sat26(v):
    return sat(v, -(1 << 25), (1 << 25) - 1)


class IqEngine:
    """iq_engine.v, bit exact. State as in the RTL: th (the phase of the next lookup) and
    nx (the sines and cosines already looked up for the coming sample: t, t + phi,
    2t + psi), from reset 0 (so sample n uses t = (n - 1) fw; sample 0 zeros).
    mode 0: one first-order stage, 1: two, 2: second-order state-variable low-pass
    (k1 = f Q0.24, k2 = q Q1.23). notches: (z1r, z1i, w1r, w1i, z2r, z2i, w2r, w2i), Q1.23."""

    def __init__(self, fw=0, phi=0, psi=0, k1=0, k2=0, mode=1, notches=(0,) * 8, lgain=0, lshift=0,
                 llim=(1 << 31) - 1, pgain=0, pshift=0, plim=(1 << 31) - 1, th=0, nx=(0, 0, 0, 0, 0, 0), two=None):
        if two is not None:                          # the first version's flag
            mode = 1 if two else 0
        self.fw, self.phi, self.psi, self.k1, self.k2, self.mode = fw, phi, psi, k1, k2, mode
        self.nt = tuple(notches)
        self.lgain, self.lshift, self.llim = lgain, lshift, llim
        self.pgain, self.pshift, self.plim = pgain, pshift, plim
        self.th, self.nx = th, tuple(nx)
        self.y1, self.y2 = [0, 0], [0, 0]
        self.lp, self.bp, self.qbp = [0, 0], [0, 0], [0, 0]
        self.c1, self.c2 = [0, 0], [0, 0]

    def step(self, x):
        c0, s0, c1, s1, c2, s2 = self.nx
        t = self.th
        sa, ca = _sincos(t)
        sb, cb = _sincos((t + self.phi) & M32_IQ)
        sc, cc = _sincos(((t << 1) + self.psi) & M32_IQ)
        self.nx = (ca, sa, cb, sb, cc, sc)
        self.th = (t + self.fw) & M32_IQ
        d = [(x * c0) >> 17, (x * -s0) >> 17]
        n1 = [_sat25(d[0] - self.c1[0]), _sat25(d[1] - self.c1[1])]
        n2 = [_sat25(n1[0] - self.c2[0]), _sat25(n1[1] - self.c2[1])]
        z1r, z1i, w1r, w1i, z2r, z2i, w2r, w2i = self.nt
        self.c1 = [_sat26((z1r * d[0] - z1i * d[1] - (w1r * n1[0] - w1i * n1[1])) >> 23),
                   _sat26((z1r * d[1] + z1i * d[0] - (w1r * n1[1] + w1i * n1[0])) >> 23)]
        self.c2 = [_sat26((z2r * n1[0] - z2i * n1[1] - (w2r * n2[0] - w2i * n2[1])) >> 23),
                   _sat26((z2r * n1[1] + z2i * n1[0] - (w2r * n2[1] + w2i * n2[0])) >> 23)]
        if self.mode == 2:
            out = [0, 0]
            for i in (0, 1):
                out[i] = _sat25(self.lp[i] >> 24)
                hp = _sat26(n2[i] - _sat26(self.lp[i] >> 24) - self.qbp[i])
                self.bp[i] += hp * self.k1
                bph = _sat26(self.bp[i] >> 24)
                self.lp[i] += bph * self.k1
                self.qbp[i] = _sat26((bph * self.k2) >> 23)
            ui, uq = out
        else:
            for i in (0, 1):
                self.y1[i] += (n2[i] - (self.y1[i] >> 24)) * self.k1
            if self.mode == 1:
                for i in (0, 1):
                    self.y2[i] += ((self.y1[i] >> 24) - (self.y2[i] >> 24)) * self.k2
            y = self.y2 if self.mode == 1 else self.y1
            ui, uq = y[0] >> 24, y[1] >> 24
        r = _sat25((ui * c1 - uq * s1) >> 16)
        lin = _clamp((r * self.lgain) >> self.lshift, self.llim)
        e_re = _sat25((ui * ui - uq * uq) >> 21)
        e_im = _sat25((ui * uq) >> 20)
        pr = _sat25((e_re * c2 - e_im * s2) >> 19)
        par = _clamp((pr * self.pgain) >> self.pshift, self.plim)
        return lin, par, ui, uq, r


class IqChannel:
    """iq_channel.v: call clock(adc1, adc2, tick) once per 125 MHz clock; returns
    (lin, par, x) when a sample period closes, else None (as FbChannel)."""

    def __init__(self, sel=0, **cfg):
        self.eng = IqEngine(**cfg)
        self.sel, self.acc = sel, 0

    def clock(self, adc1, adc2, tick):
        a = adc2 if self.sel else adc1
        if tick:
            x = (self.acc + a) << 5
            self.acc = 0
            lin, par, *_ = self.eng.step(x)
            return lin, par, x
        self.acc += a
        return None


def iq_fw(f0: float) -> int:
    """Frequency word: phase advance per channel sample (3.906 MS/s), 2^32 = one turn."""
    return round(f0 / FS_CH * 2 ** 32) & M32_IQ


def iq_phase_word(deg: float) -> int:
    return round(deg / 360.0 * 2 ** 32) & M32_IQ


def iq_k(fc: float) -> int:
    """First-order low-pass coefficient for corner fc (Hz) at the channel rate, Q0.24."""
    k = 1.0 - math.exp(-2 * math.pi * fc / FS_CH)
    return max(1, min((1 << 24) - 1, round(k * 2 ** 24)))


LOWPASS_Q = {"butterworth": 1 / math.sqrt(2), "bessel": 1 / math.sqrt(3)}


def _zinv(d):
    return cmath.exp(-2j * math.pi * d / FS_CH)


def iq_lowpass(d, k1, k2=0, mode=0, two=None):
    """The envelope low-pass's exact response at frequency offset d (Hz), from the words
    as written. mode 0/1: one/two first-order stages (k Q0.24); mode 2: the
    state-variable low-pass (k1 = f Q0.24, k2 = q Q1.23)."""
    if two is not None:
        mode = 1 if two else 0
    zi = _zinv(d)
    if mode == 2:
        f, q = k1 / 2 ** 24, k2 / 2 ** 23
        return f * f * zi / ((1 - zi) ** 2 + f * f * zi + f * q * zi * (1 - zi))
    h = 1.0 + 0j
    for k in ((k1, k2) if mode == 1 else (k1,)):
        kk = k / 2 ** 24
        h *= kk / (1 - (1 - kk) * zi)
    return h


def iq_notch_response(d, nt):
    """The two envelope notches' response at offset d; nt = the 8 words (Q1.23)."""
    zi = _zinv(d)
    h = 1.0 + 0j
    for j in (0, 4):
        z0 = complex(nt[j], nt[j + 1]) / 2 ** 23
        w = complex(nt[j + 2], nt[j + 3]) / 2 ** 23
        h *= (1 - z0 * zi) / (1 - w * zi)
    return h


def iq_baseband(d, k1, k2, mode, nt=(0,) * 8):
    return iq_lowpass(d, k1, k2, mode) * iq_notch_response(d, nt)


def iq_response(f, f0, k1, k2=0, mode=0, phi_deg=0.0, nt=(0,) * 8, two=None):
    """The IQ channel's exact response at f (r per unit input). It is a linear,
    time-invariant filter: H(f) = C(f - f0) e^(i phi) + conj(C(-f - f0)) e^(-i phi), C the
    envelope filter (low-pass and notches); the second term is the input's
    negative-frequency half (for a real C: L(f + f0) e^(-i phi))."""
    if two is not None:
        mode = 1 if two else 0
    p = cmath.exp(1j * math.radians(phi_deg))
    return iq_baseband(f - f0, k1, k2, mode, nt) * p + iq_baseband(-f - f0, k1, k2, mode, nt).conjugate() / p


def iq_solve_phase(f0, k1, k2, mode, target_deg, nt=(0,) * 8):
    """The phase word's angle (degrees) that gives exactly target_deg at f0, and
    |H(f0)| there (to divide the gain by)."""
    phi = target_deg
    for _ in range(40):
        h = iq_response(f0, f0, k1, k2, mode, phi, nt)
        err = (target_deg - math.degrees(cmath.phase(h)) + 180.0) % 360.0 - 180.0
        phi += err
        if abs(err) < 1e-9:
            break
    return phi, abs(iq_response(f0, f0, k1, k2, mode, phi, nt))


def iq_design_lowpass(bw, kind):
    """Words for an envelope low-pass whose band-pass is bw wide (-3 dB, full width):
    kind "1" (one stage), "2" (two stages), "butterworth" or "bessel" (state-variable,
    Q 0.707 or 0.577). Returns (mode, k1, k2)."""
    half = bw / 2
    if kind in ("1", 1):
        return 0, iq_k(half), 0
    if kind in ("2", 2):
        k = iq_k(half / 0.6436)
        return 1, k, k
    q = round(1 / LOWPASS_Q[kind] * 2 ** 23)
    lo, hi = 1e-9, 0.5                       # f: the -3 dB point at the half width (bisection on the exact response)
    for _ in range(80):
        f = (lo + hi) / 2
        if abs(iq_lowpass(half, max(1, round(f * 2 ** 24)), q, 2)) ** 2 > 0.5:
            hi = f
        else:
            lo = f
    return 2, max(1, round((lo + hi) / 2 * 2 ** 24)), q


def iq_notch_words(offset, width):
    """One envelope notch at offset (Hz from f0, either sign), -3 dB full width `width`:
    z0 = e^(i 2 pi offset / fs), w = r z0, r = 1 - pi width / fs. Returns 4 words."""
    r = 1 - math.pi * width / FS_CH
    z0 = cmath.exp(2j * math.pi * offset / FS_CH)
    w = r * z0
    q = lambda v: max(-(1 << 24), min((1 << 24) - 1, round(v * 2 ** 23)))
    return [q(z0.real), q(z0.imag), q(w.real), q(w.imag)]
