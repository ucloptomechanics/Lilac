"""levfb calibration of one mode: detector sensitivity from thermal motion,
the actuator loop with the test tone, and the phase and gain for damping.

    cal = Calibrator(board, capture)          # capture(seconds, source) -> (x in LSB, fs)
    s = cal.thermal(f0, source=0, mass=3.4e-18, temperature=295)
    loop = cal.loop(f0, source=0, gamma=s["gamma"])
    cal.damp(k=0, f0, loop, extra_damping=4 * s["gamma"], source=0)

Needs numpy only (no scipy), so it runs on the board.
"""
from __future__ import annotations

import math, sys, pathlib
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402

KB = 1.380649e-23
# from an ADC sample to the output sum, where the test tone also enters (measured)
FEEDBACK_PATH = lm.ADC_TO_SUM_CLOCKS / lm.FS


def psd(x, fs, nper=16384):
    """One-sided power spectral density (Welch: Hann window, 50 % overlap,
    mean removed per segment), units of x squared per Hz. Single precision on strided
    segments (no copies; safe on the board's 32-bit address space), with SciPy's
    transforms over both cores when it is there: SciPy also releases Python's lock
    while it works, so the board's server keeps answering during a calibration."""
    from numpy.lib.stride_tricks import as_strided
    x = np.asarray(x, np.float32)
    n = int(min(nper, len(x)))
    step = max(1, n // 2)
    nseg = max(1, (len(x) - n) // step + 1)
    segs = as_strided(x, shape=(nseg, n), strides=(step * x.strides[0], x.strides[0]), writeable=False)
    w = np.hanning(n).astype(np.float32)
    try:
        from scipy import fft as fftmod
        kw = dict(workers=2)
    except ImportError:
        fftmod, kw = np.fft, {}
    acc = np.zeros(n // 2 + 1)
    for c0 in range(0, nseg, 16):
        seg = segs[c0:c0 + 16]
        X = fftmod.rfft((seg - seg.mean(axis=1, keepdims=True)) * w, axis=1, **kw)
        acc += (X.real * X.real + X.imag * X.imag).sum(axis=0)
    p = acc / nseg / (fs * float(np.sum(w.astype(float) ** 2)))
    p[1:-1] *= 2
    return np.fft.rfftfreq(n, 1.0 / fs), p


def _fit(model, x, y, p0, lo, hi, iters=200):
    """Least squares by Levenberg-Marquardt with box bounds (numpy only)."""
    p = np.clip(np.asarray(p0, float), lo, hi)
    lam = 1e-3

    def cost(q):
        r = model(x, *q) - y
        return float(r @ r), r
    c, r = cost(p)
    for _ in range(iters):
        jac = np.empty((len(x), len(p)))
        for k in range(len(p)):
            dp = 1e-6 * max(abs(p[k]), 1e-6)
            q = p.copy(); q[k] += dp
            jac[:, k] = (model(x, *q) - model(x, *p)) / dp
        a = jac.T @ jac
        g = jac.T @ r
        step = np.linalg.solve(a + lam * np.diag(np.diag(a) + 1e-12), -g)
        q = np.clip(p + step, lo, hi)
        c2, r2 = cost(q)
        if c2 < c:
            converged = c - c2 < 1e-12 * max(c, 1e-30)
            p, c, r, lam = q, c2, r2, lam / 3
            if converged:
                break
        else:
            lam *= 4
            if lam > 1e9:
                break
    return p


def fit_peak(f, p, f0, half, full=False):
    """Damped-oscillator lineshape on a flat floor near f0: (f0, linewidth Hz, area); with
    full, also the floor and the peak's height above it (both in p's units, per Hz)."""
    m = (f > f0 - half) & (f < f0 + half)
    ff, pp = f[m] / 1e3, p[m] / p[m].max()
    floor0 = float(np.percentile(pp, 20))
    i = int(np.argmax(pp))

    def model(x, h, fc, g, fl):
        return h * (g * fc) ** 2 / ((fc * fc - x * x) ** 2 + (g * x) ** 2) + fl
    h, fc, g, _ = _fit(model, ff, pp, (pp[i] - floor0, ff[i], 1.0, floor0),
                       np.array([0, ff[0], 1e-3, 0]), np.array([np.inf, ff[-1], 2 * half / 1e3, np.inf]))
    if full:
        return fc * 1e3, g * 1e3, 0.5 * math.pi * h * p[m].max() * g * 1e3, float(_ * p[m].max()), float(h * p[m].max())
    return fc * 1e3, g * 1e3, 0.5 * math.pi * h * p[m].max() * g * 1e3


# ---------------------------------------------------------------- the floor, and other modes nearby
def fit_peaks(f, p, centers, half):
    """Several damped-oscillator lineshapes on one flat floor, fitted together over the span of the
    centres +- half (neighbouring modes then do not bias each other's width). Returns
    [(f0 Hz, linewidth Hz, area)] in the order of `centers`."""
    cs = [float(c) for c in centers]
    m = (f > min(cs) - half) & (f < max(cs) + half)
    ff, pp = f[m] / 1e3, p[m] / p[m].max()
    floor0 = float(np.percentile(pp, 10))
    p0, lo, hi = [], [], []
    for c in cs:
        j = int(np.argmin(np.abs(ff - c / 1e3)))
        w = max(1, int(round(0.2 * half / 1e3 / max(ff[1] - ff[0], 1e-9))))
        jj = j - w + int(np.argmax(pp[max(0, j - w):j + w + 1]))
        p0 += [max(pp[jj] - floor0, 1e-6), ff[jj], 1.0]
        lo += [0, ff[jj] - half / 2e3, 1e-3]; hi += [np.inf, ff[jj] + half / 2e3, 2 * half / 1e3]
    p0.append(floor0); lo.append(0); hi.append(np.inf)

    def model(x, *q):
        y = np.full_like(x, q[-1])
        for i in range(len(cs)):
            h, fc, g = q[3 * i:3 * i + 3]
            y = y + h * (g * fc) ** 2 / ((fc * fc - x * x) ** 2 + (g * x) ** 2)
        return y
    q = _fit(model, ff, pp, p0, np.array(lo), np.array(hi))
    out = []
    for i in range(len(cs)):
        h, fc, g = q[3 * i:3 * i + 3]
        out.append((fc * 1e3, g * 1e3, 0.5 * math.pi * h * p[m].max() * g * 1e3))
    return out


def _smooth(p, h=2):
    k = np.ones(2 * h + 1) / (2 * h + 1)
    return np.convolve(p, k, mode="same")


def other_peaks(f, p, centers, near=None):
    """Simple shapes for the other modes near a mode: for each centre, the highest point of the
    smoothed spectrum within +-max(5 bins, 300 Hz), its height and its width at half height:
    (fc, linewidth Hz, height). The same estimate as the page's (for the same answers)."""
    df = float(f[1] - f[0]); ps = _smooth(p); n = len(p); out = []
    for c in centers:
        r = max(5, int(round(300.0 / df)))
        i0 = int(round(c / df))
        lo, hi = max(1, i0 - r), min(n - 2, i0 + r)
        if hi <= lo:
            continue
        ic = lo + int(np.argmax(ps[lo:hi + 1]))
        top = ps[ic]; a = b = ic
        while a > 1 and ps[a] > top / 2:
            a -= 1
        while b < n - 2 and ps[b] > top / 2:
            b += 1
        out.append((float(f[ic]), max((b - a) * df, df), float(top)))
    return out


def peak_shape(f, fc, lw, h):
    """A damped oscillator's power spectrum, height h at fc, linewidth lw (Hz)."""
    return h * (lw * fc) ** 2 / ((fc * fc - f * f) ** 2 + (lw * f) ** 2)


def strong_peaks(f, p, f_main, lw_main, half):
    """Local maxima of the smoothed spectrum, 10 times its median, near f_main (not f_main)."""
    df = float(f[1] - f[0]); ps = _smooth(p)
    m = np.flatnonzero((np.abs(f - f_main) <= half) & (f > 1e3))
    if len(m) < 10:
        return []
    med = float(np.median(p[m]))
    i = m[(ps[m] > 10 * med) & (ps[m] >= ps[m - 1]) & (ps[m] >= ps[np.minimum(m + 1, len(ps) - 1)])]
    i = [j for j in i if abs(f[j] - f_main) > 5 * lw_main]
    out = []
    for j in sorted(i, key=lambda j: -ps[j]):                         # strongest first, one per 1 kHz
        if all(abs(f[j] - q) > max(1e3, 3 * df) for q in out):
            out.append(float(f[j]))
        if len(out) >= 6:
            break
    return out


def floor_near(f, p, fc, lw, h, others=(), half=None):
    """The white floor near a mode: the most likely level (Whittle) under the mode's shape and
    the shapes of the other modes nearby, over +-max(6 kHz, 30 linewidths) less their centres.
    (A least-squares fit of the peak sees only the peak: the floor is a part in 10^4 of it.)"""
    df = float(f[1] - f[0])
    half = half or min(max(6e3, 30 * lw), 0.5 * fc)
    sh = other_peaks(f, p, others)
    m = (np.abs(f - fc) <= half) & (f > 1e3) & (np.abs(f - fc) > 3 * lw)
    for oc, ow, _ in sh:
        m &= np.abs(f - oc) > max(2 * ow, 3 * df)
    if m.sum() < 10:
        return None, sh
    ff, y = f[m], p[m].astype(float)
    base = peak_shape(ff, fc, lw, h) + sum(peak_shape(ff, oc, ow, oh) for oc, ow, oh in sh)

    def cost(lf):
        M = base + math.exp(lf)
        r = y / M
        return float(np.sum(np.where(r > 10.0, 10.0 + 10.0 * np.log(np.maximum(r, 10.0) / 10.0), r) + np.log(M)))
    a, b = math.log(max(h, 1e-30) * 1e-12), math.log(max(float(np.median(y)), 1e-30) * 10)
    lo = a
    for _ in range(80):                                                # golden section on log(floor)
        c1, c2 = b - 0.618 * (b - a), a + 0.618 * (b - a)
        if cost(c1) < cost(c2):
            b = c2
        else:
            a = c1
    est = math.exp(0.5 * (a + b))
    # buried under the peaks' tails here (it would run to the bottom of the search): not resolved
    if 0.5 * (a + b) < lo + 1.0 or est < 1e-3 * float(np.median(y)):
        return None, sh
    return est, sh


def floor_far(f, p, fc, others=()):
    """The floor where no mode is: above 2.5 times the mode (and the others), to 0.9 of the
    span; the mean of the bins under 3 times their median (a stray line counts little).
    For when the modes' tails cover the floor near the mode (high pressure, strong peaks)."""
    top = max([fc] + [o for o in others if o < 0.9 * f[-1]])
    m = (f > 2.5 * top) & (f < 0.9 * f[-1])
    if m.sum() < 50:
        return None
    y = p[m]
    y = y[y < 3 * np.median(y)]
    return float(np.mean(y)) if len(y) else None


class Calibrator:
    def __init__(self, board, capture, log=print):
        self.b, self.capture, self.log = board, capture, log

    def thermal(self, f0, source=0, mass=3.4e-18, temperature=295.0, seconds=0.5, half=6e3, others=()):
        """Feedback must be off for this mode. Returns the fitted frequency, linewidth,
        damping rate and the detector sensitivity (LSB per metre)."""
        x, fs = self.capture(seconds, source)
        f, p = psd(x, fs)
        fc, g, area, floor, height = fit_peak(f, p, f0, half, full=True)
        # the floor, which sets how far feedback can cool and is fed back in loop: the most likely
        # level under this mode and the other modes nearby (labelled ones, and strong peaks)
        cen = list(others) + [c for c in strong_peaks(f, p, fc, g, min(max(6e3, 30 * g), 0.5 * fc))
                              if all(abs(c - o) > 1e3 for o in others)]
        fl2, _ = floor_near(f, p, fc, g, height, cen)
        fl3 = None if fl2 else floor_far(f, p, fc, cen)
        floor_from = "near" if fl2 else "far" if fl3 else "fit"
        floor = fl2 or fl3 or floor
        w = 2 * math.pi * fc
        det = math.sqrt(area * mass * w * w / (KB * temperature))
        # what this detection allows: with r = floor / peak height (power), feedback damping
        # x times the gas damping gives T/T0 = (1 + x^2 r) / (1 + x) (the fed-back detector noise
        # heats as x^2 r); the best x = sqrt(1 + 1/r) - 1
        r = max(floor, 1e-30) / max(height, 1e-30)
        best = math.sqrt(1 + 1 / r) - 1
        t_min = temperature * (1 + best * best * r) / (1 + best)
        if floor_from != "near":
            self.log("thermal: the floor is hidden under the peaks' tails near the mode: " +
                     ("taken from above the modes (assumed white)" if floor_from == "far" else "the fit's estimate (rough)"))
        self.log(f"thermal: {fc / 1e3:.2f} kHz, linewidth {g:.0f} Hz, {math.sqrt(area):.1f} LSB rms, "
                 f"sensitivity {det:.3g} LSB/m; peak {10 * math.log10(1 / r):.1f} dB above the floor: best extra "
                 f"damping about {best:.3g} times the gas, lowest about {t_min:.3g} K")
        return dict(f=fc, linewidth=g, gamma=2 * math.pi * g, area=area, det=det, mass=mass,
                    temperature=temperature, floor=floor, height=height, peak_db=10 * math.log10(1 / r),
                    best_extra=best, t_min=t_min, others=[float(c) for c in cen], floor_from=floor_from)

    def loop(self, f0, source=0, gamma=2 * math.pi * 1e3, amplitude=None,
             offsets=(0.05, 0.08, 0.11, 0.14), seconds=0.2, others=(), thermal_rms=None,
             a_max=0.1, a_probe=0.002, snr=60.0, drive_max=2.0):
        """The test tone (on OUT1, or the phase in IQ mode) at frequencies around f0:
        B = R (w0^2 - w^2 + i gamma w) is the actuator-to-detector loop without the
        mechanics (LSB per unit of full scale, times w0^2): |B|, its phase at f0 and delay.

        amplitude None: chosen at each tone, starting small (a_probe), for a lock-in
        signal-to-noise of about `snr`, but never driving the mode at the tone harder than
        drive_max x its thermal motion (thermal_rms, LSB; from the thermal step) nor above
        a_max: a strong tone pushes the particle out of the linear part of the trap, and the
        spectrum then fills with harmonics and mixing products. A given amplitude is used as is."""
        fr, bs, amps = [], [], []
        # tones on the side of f0 away from the other modes (frequencies in others):
        # a tone near another mode excites it too, and only this mode is divided out
        # (thermal motion makes each point scatter, so with no neighbour in the way the
        # tones go on both sides and f0 is interpolated, not extrapolated)
        def clearance(sign):
            return min([abs(f0 * (1 + sign * o) - g) / f0 for o in offsets for g in others] or [1.0])
        both = sorted({-offsets[0], -offsets[2], offsets[0], offsets[2]})
        if clearance(1) >= 0.08 and clearance(-1) >= 0.08:
            plan = both
        else:
            side = 1 if clearance(1) >= clearance(-1) else -1
            plan = [side * o for o in offsets]

        def measure(ft, a, sec):
            """The response to a sin(w t) of amplitude a: per unit amplitude, its standard
            error (from 8 pieces of the capture), and whether the input reached full scale."""
            self.b.set_test_tone(ft, a, free=False)       # restarts with each capture: its phase is known
            x, fs = self.capture(sec, source)
            t = np.arange(len(x)) / fs
            m = len(x) // 8 * 8
            wk = np.hanning(m // 8)                   # windowed, so the mode's own peak nearby does not leak in
            zk = ((2 * x[:m] * np.exp(-2j * math.pi * ft * t[:m])).reshape(8, -1) * wk).sum(axis=1) / wk.sum() / a
            z = 2 * np.mean(x * np.exp(-2j * math.pi * ft * t)) / a
            se = float(np.std(zk, ddof=1) / math.sqrt(8)) or 1e-30
            return z, se, bool(np.max(np.abs(x)) >= 8000), fs

        a = amplitude or a_probe
        try:
            for off in plan:
                ft = f0 * (1 + off)
                if amplitude:
                    z, se, clip, fs = measure(ft, a, seconds)
                else:
                    for it in range(5):
                        am = a                          # the amplitude this measurement used
                        z, se, clip, fs = measure(ft, am, seconds if it else seconds / 2)
                        if clip:                        # the input at full scale: far too strong
                            a = max(am / 8, 1e-5)
                            continue
                        # the noise on z * a does not depend on a, so the S/N grows with a
                        want = snr * se * am / max(abs(z), 1e-30)
                        cap = a_max
                        if thermal_rms:                 # keep the driven motion near the thermal one
                            cap = min(cap, drive_max * thermal_rms / max(abs(z), 1e-30))
                        new = min(want, cap)
                        if 0.5 * am <= new <= 2.0 * am or (new >= am and am >= 0.99 * cap):
                            break                       # this amplitude will do
                        a = new
                    a = am
                    if clip:
                        raise RuntimeError("loop: the input stays at full scale even with a tiny tone: "
                                           "check the detector's level and the input jumper")
                    if abs(z) < 5 * se:
                        self.log(f"loop: the tone at {ft / 1e3:.2f} kHz is hardly seen even at amplitude {a:.3g}: "
                                 "the result may be poor")
                # remove the tone's own path and the capture's timing (raw captures at 125 MHz / dec)
                r = z / -1j * lm.tone_correction(ft, round(lm.FS / fs))
                w0, w = 2 * math.pi * f0, 2 * math.pi * ft
                bs.append(r * (w0 * w0 - w * w + 1j * gamma * w))
                fr.append(ft); amps.append(a)
        finally:
            self.b.set_test_tone(0.0, 0.0)
        fr, bs = np.array(fr), np.array(bs)
        ph = np.unwrap(np.angle(bs))
        slope, inter = np.polyfit(fr, ph, 1)
        b0 = float(np.abs(bs).mean()) * np.exp(1j * (inter + slope * f0))
        tau = -slope / (2 * math.pi)
        self.log(f"loop: |B| {abs(b0):.3g}, phase at f0 {math.degrees(np.angle(b0)):+.1f} deg, delay {tau * 1e9:.0f} ns; "
                 f"tone amplitude {min(amps):.2g}" + (f" to {max(amps):.2g}" if max(amps) > 1.05 * min(amps) else ""))
        return dict(b0=complex(b0), tau=float(tau), f0=f0, amplitude=float(max(amps)), amplitudes=[float(v) for v in amps])

    def damp(self, k, f0, loop, extra_damping, source=0, weight=1.0, q=10.0, order=4):
        """Configure channel k for pure damping at f0, adding extra_damping (rad/s):
        the channel's loop C = B w g e^{i phi} e^{-i w tau_p} must be -i |C|."""
        w = 2 * math.pi * f0
        b0 = loop["b0"]
        phi = -math.pi / 2 - np.angle(b0) + w * FEEDBACK_PATH
        g = extra_damping * w / (abs(b0) * abs(weight))
        phase_deg = (math.degrees(phi) + 180) % 360 - 180
        self.b.configure_channel(k, f0, input=source + 1, q=q, linear_gain=g, phase_deg=phase_deg, order=order)
        self.b.route(k, lin=(weight, 0.0))
        self.b.commit()
        self.log(f"channel {k}: damping at {f0 / 1e3:.2f} kHz, phase {phase_deg:+.1f} deg, gain {g:.3g} FS/LSB")
        return dict(phase_deg=phase_deg, gain=g)


# ---------------------------------------------------------------- in-loop temperatures (squashing)
def _nelder_mead(fun, x0, step, iters=300, tol=1e-7):
    """A small Nelder-Mead minimiser (numpy only: the board has no SciPy)."""
    n = len(x0)
    pts = [np.array(x0, float)] + [np.array(x0, float) + np.eye(n)[i] * step[i] for i in range(n)]
    val = [fun(p) for p in pts]
    for _ in range(iters):
        order = np.argsort(val); pts = [pts[i] for i in order]; val = [val[i] for i in order]
        if abs(val[-1] - val[0]) <= tol * (abs(val[0]) + 1e-12):
            break
        c = np.mean(pts[:-1], axis=0)
        xr = c + (c - pts[-1]); fr = fun(xr)
        if fr < val[0]:
            xe = c + 2 * (c - pts[-1]); fe = fun(xe)
            pts[-1], val[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < val[-2]:
            pts[-1], val[-1] = xr, fr
        else:
            xc = c + 0.5 * (pts[-1] - c); fc = fun(xc)
            if fc < val[-1]:
                pts[-1], val[-1] = xc, fc
            else:
                pts = [pts[0] + 0.5 * (p - pts[0]) for p in pts]; val = [fun(p) for p in pts]
    i = int(np.argmin(val))
    return pts[i], val[i]


def inloop_temperature(f, p, cal, gamma_now, T_now, f_guess, half=None, exclude=(), others=()):
    """The temperature of a mode measured in loop, corrected for squashing.

    With feedback on, the detector's noise S_n (the open-loop floor) is fed back onto the
    particle and also subtracts from what the detector shows. For a mode with force term A
    (open-loop peak height times W0^2 gamma^2), gas damping gamma and feedback that adds
    damping and a little stiffness, the in-loop spectrum is
        S(w) = [A + S_n ((W0^2 - w^2)^2 + w^2 gamma^2)] / [(W^2 - w^2)^2 + w^2 G^2]
    (W, G: the mode's frequency and total damping with feedback; W0: without). S_n and A
    come from the thermal calibration (A scaled to the gas damping and temperature now), so
    W, G and W0 are fitted (Whittle likelihood, robust to the number of averages). The motion
    itself, thermal plus fed-back noise, gives
        T = T_gas (gamma / G) [1 + S_n ((W^2 - W0^2)^2 + W^2 (G - gamma)^2) / A].
    f, p: one-sided PSD (Hz, the calibration's units per Hz); gamma_now in rad/s; exclude:
    (f1, f2) ranges to leave out (other modes, ignored peaks). Returns None without a floor."""
    floor, height = float(cal.get("floor") or 0), float(cal.get("height") or 0)
    if floor <= 0 or height <= 0 or not cal.get("gamma") or not cal.get("f"):
        return None
    g = float(gamma_now)
    A = height * (2 * math.pi * float(cal["f"])) ** 2 * float(cal["gamma"]) ** 2 \
        * (g / float(cal["gamma"])) * (float(T_now) / float(cal.get("temperature", T_now)))
    df = float(f[1] - f[0])
    fmax = float(f[-1])
    excl = list(exclude)
    # the other modes nearby (labelled, and those the calibration found): their shapes now, as
    # a background under the model, and their centres left out
    sh = other_peaks(f, p, [c for c in list(others) + list(cal.get("others") or [])
                            if abs(c - f_guess) > 1.5e3])
    for oc, ow, _ in sh:
        excl.append((oc - max(2 * ow, 3 * df), oc + max(2 * ow, 3 * df)))

    def fit(half, starts):
        m = (np.abs(f - f_guess) <= half) & (p > 0)
        for a, b in excl:
            m &= ~((f >= a) & (f <= b))
        if m.sum() < 12:
            return None
        w = 2 * math.pi * f[m]; y = p[m].astype(float); w2 = w * w
        bgd = sum((peak_shape(f[m], oc, ow, oh) for oc, ow, oh in sh), np.zeros(len(y)))
        kb = -(-len(y) // 1500)                                         # long windows (fine bins): averaged in groups
        if kb > 1:
            nb = len(y) // kb
            w2 = w2[:nb * kb].reshape(nb, kb).mean(axis=1); y = y[:nb * kb].reshape(nb, kb).mean(axis=1)
            bgd = bgd[:nb * kb].reshape(nb, kb).mean(axis=1)
        Wg = 2 * math.pi * f_guess

        def unpack(q):
            G = g * math.exp(min(max(q[0], -3.0), 14.0))               # 0.05 to 1.2 million times the gas damping
            W = Wg + q[1] * g
            return G, W, W + q[2] * g

        def model(q):
            G, W, W0 = unpack(q)
            return (A + floor * ((W0 * W0 - w2) ** 2 + w2 * g * g)) / ((W * W - w2) ** 2 + w2 * G * G) + bgd

        def cost(q):
            M = model(q)
            r = y / M
            # Whittle: sum y/M + ln M, with y/M growing only logarithmically above 10, so a
            # stray line costs little (and the minimum stays at M = y)
            return (float(np.sum(np.where(r > 10.0, 10.0 + 10.0 * np.log(np.maximum(r, 10.0) / 10.0), r) + np.log(M)))
                    + (max(abs(q[0] - 7.0) - 7.0, 0.0)) ** 2 * 1e3)
        best = None
        for q0 in starts:
            q, v = _nelder_mead(cost, q0, [0.7, 1.0, 1.0])
            q, v = _nelder_mead(cost, q, [0.2, 0.3, 0.3])              # restart: Nelder-Mead stalls
            if best is None or v < best[1]:
                best = (q, v)
        G, W, W0 = unpack(best[0])
        return best[0], G, W, W0, float(np.mean(y / model(best[0]))), len(y), kb

    # the window: wide enough for the whole response (a second pass when the fitted damping
    # is wider than the first window), and inside the spectrum
    lim = min(0.4 * f_guess, fmax - f_guess)
    half0 = half or min(max(40 * g / (2 * math.pi), 2e3, 40 * df), lim)
    r = fit(half0, [[lg, 0.0, 0.0] for lg in (0.0, math.log(10), math.log(100), math.log(1e3), math.log(1e4))])
    if r is None:
        return None
    if half is None:
        half1 = min(max(1.5 * r[1] / (2 * math.pi), half0), lim)
        if half1 > 1.3 * half0:
            r2 = fit(half1, [list(r[0])])
            if r2 is not None:
                r = r2
    q, G, W, W0, fitq, npts, kb = r
    gfb = G - g
    T = float(T_now) * g / G * (1 + floor * ((W * W - W0 * W0) ** 2 + W * W * gfb * gfb) / A)
    return dict(T=T, extra=gfb / g, f=W / (2 * math.pi), f_open=W0 / (2 * math.pi),
                linewidth=G / (2 * math.pi), fit=fitq, points=npts,
                # usable: the model fits, and the response spans a few bins (narrower, the window's smear and
                # the bins decide its shape; the peak's area is the better measure there)
                ok=bool(0.5 < fitq < 2.0 and G / (2 * math.pi) >= 4 * df * kb and G / (2 * math.pi) <= 2 * lim),
                why="" if 0.5 < fitq < 2.0 and 4 * df * kb <= G / (2 * math.pi) <= 2 * lim else
                    "the model does not fit" if not 0.5 < fitq < 2.0 else
                    "the response is narrower than a few bins" if G / (2 * math.pi) < 4 * df * kb else
                    "the response is wider than the spectrum around the mode")
