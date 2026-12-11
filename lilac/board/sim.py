"""Simulated levitated particle for the levfb demo and tests.

Modes: thermally driven damped oscillators (gas damping gamma, temperature T,
mass m). Detection: IN_i = sum_m det[i][m] x_m + white noise (ADC LSB).
Actuation: direct mode, output o moves mode m's equilibrium by act[o][m]
metres per unit of full scale (electrodes) and changes its stiffness by the
fraction stiff[o][m] per unit (a driver's amplitude input); IQ mode, the phase (S1) moves the
fringes by pi / k_fringe metres per unit, and the amplitude (S2) changes the
stiffness by 2 S2 (power goes as amplitude squared).
Linear feedback acts through each mode's closed-loop stiffness and damping, and feeds the
detection noise of the channel's input back onto the mode (so in loop, the spectrum shows the
noise squashed below its floor while the motion is heated by it)
(the loop's complex gain at the mode frequency, from the channel's designed
filters, gain, routing, the 316 ns processing delay and an actuator delay);
parametric feedback through the mode's slow envelope, capped by the limit.
"""
from __future__ import annotations

import math, sys, pathlib
import numpy as np
from scipy import signal, linalg

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402

KB = 1.380649e-23


class SimParticle:
    def __init__(self, modes=None, mass=3.4e-18, temperature=295.0, noise_lsb=(4.0, 4.0),
                 act=None, stiff=None, k_fringe=7.0e6, actuator_delay=0.5e-6, seed=1):
        self.modes = modes or [
            dict(name="x", f=120e3, gamma=2 * math.pi * 800, det=(6.0e9, 1.0e9)),
            dict(name="y", f=110e3, gamma=2 * math.pi * 800, det=(1.0e9, 6.0e9)),
            dict(name="z", f=35e3, gamma=2 * math.pi * 800, det=(3.0e9, 3.0e9)),
        ]
        self.m, self.T = mass, temperature
        self.noise = noise_lsb
        # metres of equilibrium shift per unit of full scale on OUT1, OUT2, for each mode
        self.act = act or [[2e-8, 0.0, 0.0], [0.0, 2e-8, 0.0]]
        # direct mode: fractional stiffness change per unit of full scale on OUT1, OUT2, for
        # each mode (OUT2 on a driver's amplitude input: full scale = 100 % of the trap power)
        self.stiff = stiff or [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]
        self.kf, self.tau_act = k_fringe, actuator_delay
        self.rng = np.random.default_rng(seed)
        self.state = {}
        self.env = {}

    # ---- the board's settings -> each mode's closed loop
    def _loops(self, board):
        """For each mode: (stiffness change, damping change, parametric rate coefficient, cap)."""
        out = []
        mode_iq = board.mode == "iq"
        tau = lm.ADC_TO_SUM_CLOCKS / lm.FS + self.tau_act      # the boards' path, then the actuator
        for mi, md in enumerate(self.modes):
            w = 2 * math.pi * md["f"]
            lam = w * w
            dlam = dgam = 0.0
            per_in = [0j, 0j]                                   # the loop through each input (for its noise)
            prate, cap = 0.0, 0.0
            for k, ch in board.channels.items():
                if not ch.get("enabled", True):
                    continue
                r = board.routes.get(k, dict(lin=(0, 0), par=(0, 0)))
                det = md["det"][ch["input"] - 1]
                h = 1.0 + 0j
                for c in ch["sections"][:ch["taps"][0]]:
                    h *= lm.response(c, md["f"])
                h *= ch["lin_sign"]
                if ch["linear_gain"]:
                    for o in (0, 1):
                        wgt = r["lin"][o]
                        if not wgt:
                            continue
                        if mode_iq:
                            c_out = (math.pi / self.kf) if o == 0 else 0.0
                        else:
                            c_out = self.act[o][mi]
                        loop = lam * c_out * wgt * ch["linear_gain"] * h * det * np.exp(-1j * w * tau)
                        dlam -= loop.real
                        dgam -= loop.imag / w
                        per_in[ch["input"] - 1] += loop
                if ch["parametric_gain"]:
                    ha = hb = 1.0 + 0j
                    for c in ch["sections"][:ch["taps"][1]]:
                        ha *= lm.response(c, md["f"])
                    for c in ch["sections"][:ch["taps"][2]]:
                        hb *= lm.response(c, md["f"])
                    # the product's 2f part is (A^2/2) |Ha| |Hb| cos(2 alpha + pa + pb): its cooling
                    # part, the sin(2 alpha) term, is -|Ha| |Hb| sin(pa + pb) (1 at f0, where
                    # pa = 0 and pb = -90 degrees). Until 1 December 2026 this used sin(pa - pb),
                    # which hid the drive's dependence on the linear phase.
                    quad = -(ha * hb).imag
                    for o in (0, 1):
                        wgt = r["par"][o]
                        if not wgt:
                            continue
                        # IQ: the amplitude (S2) scales the power as (1 + S2)^2; direct: self.stiff
                        frac = (2.0 if o == 1 else 0.0) if mode_iq else self.stiff[o][mi]
                        k_eff = frac * wgt * ch["parametric_gain"]
                        prate += -k_eff * w * quad * det ** 2 / 2
                        cap = max(cap, ch.get("parametric_limit", 0.2) * abs(frac * wgt) * w)
            out.append((dlam, dgam, prate, cap, per_in))
        return out

    def _oscillator(self, key, lam, gam, lam0, gam0, n, fs):
        """Exact discrete oscillator; thermal force set by the gas-only system."""
        def disc(l, g):
            om = math.sqrt(max(l, 1.0))
            a_c = np.array([[0.0, om], [-om, -g]]); b_c = np.array([[0.0], [1.0 / om]])
            return signal.cont2discrete((a_c, b_c, np.array([[1.0, 0.0]]), np.array([[0.0]])), 1.0 / fs)
        a_n, b_n, *_ = disc(lam0, gam0)
        var_unit = linalg.solve_discrete_lyapunov(a_n, b_n @ b_n.T)[0, 0]
        var_q = KB * self.T / (self.m * lam0)
        force = math.sqrt(var_q / var_unit) * self.rng.standard_normal(n)
        a_d, b_d, c_d, d_d, _ = disc(lam, gam)
        b, a = signal.ss2tf(a_d, b_d, c_d, d_d)
        zi = self.state.get(key)
        if zi is None:
            zi = signal.lfiltic(b[0], a, [math.sqrt(var_q) * self.rng.standard_normal()] * 2)
        y, zf = signal.lfilter(b[0], a, force, zi=zi)
        if not (np.all(np.isfinite(zf)) and np.all(np.abs(zf) < 1e-3)):    # ran away (anti-damped): start afresh
            zf = None
        self.state[key] = zf
        return y

    def _envelope(self, key, lam, gam, lam0, gam0, rate, cap, n, fs):
        w = math.sqrt(lam)
        dt = 2.5e-6
        steps = max(2, int(math.ceil(n / fs / dt)) + 1)
        var_eq = 2 * KB * self.T / (self.m * lam0)
        sig = math.sqrt((1 - math.exp(-gam0 * dt)) * var_eq / 2)
        a = self.env.get(key, complex(*(math.sqrt(var_eq / 2) * self.rng.standard_normal(2))))
        noise = sig * (self.rng.standard_normal(steps) + 1j * self.rng.standard_normal(steps))
        lin = math.exp(-gam / 2 * dt)
        env = np.empty(steps, complex)
        for s in range(steps):
            env[s] = a
            eff = max(-cap, min(cap, rate * (a.real ** 2 + a.imag ** 2))) if cap else rate * abs(a) ** 2
            a = a * lin * math.exp(-0.5 * eff * dt) + noise[s]
        self.env[key] = a
        t = np.arange(n) / fs
        te = np.arange(steps) * dt
        e = np.interp(t, te, env.real) + 1j * np.interp(t, te, env.imag)
        return np.real(e * np.exp(1j * w * t))

    def detection_noise(self, n, fs):
        """The white noise on IN1, IN2 (LSB) at sample rate fs."""
        return np.array([self.noise[i] * math.sqrt(fs / 2 / 62.5e6) * self.rng.standard_normal(n) * math.sqrt(62)
                         for i in (0, 1)])

    def motion(self, board, n, fs, noise=None):
        """Each mode's displacement (metres), (n_modes, n), with the board's feedback; with
        noise (the inputs' detection noise, LSB), the part of it fed back onto each mode."""
        loops = self._loops(board)
        xs = []
        for mi, (md, (dlam, dgam, prate, cap, per_in)) in enumerate(zip(self.modes, loops)):
            w0 = 2 * math.pi * md["f"]
            lam0, gam0 = w0 * w0, md["gamma"]
            lam, gam = lam0 + dlam, gam0 + dgam
            if prate:
                xs.append(self._envelope(mi, lam, gam, lam0, gam0, prate, cap, n, fs))
            else:
                self.env.pop(mi, None)
                xs.append(self._oscillator(mi, lam, max(gam, -0.5 * gam0), lam0, gam0, n, fs))
            if noise is not None and any(per_in):
                # the feedback acts on what it measures, x + n / det: with its stiffness and damping
                # (dlam, dgam: from the loop's real and imaginary parts at the mode), the force is
                # -(dlam + i w dgam)(x + n / det), so the noise drives the mode through the closed
                # loop, X_n = -(dlam + i w dgam) N / det / (lam - w^2 + i w gam), and the detector
                # then shows N (lam0 - w^2 + i w gam0) / (lam - w^2 + i w gam): squashed
                om = 2 * math.pi * np.fft.rfftfreq(n, 1.0 / fs)
                den = lam - om * om + 1j * om * max(gam, -0.5 * gam0)
                acc = np.zeros(len(om), complex)
                for i in (0, 1):
                    det = md["det"][i]
                    if per_in[i] and det:
                        dl, dg = -per_in[i].real, -per_in[i].imag / w0
                        acc -= (dl + 1j * om * dg) * np.fft.rfft(noise[i]) / det
                xs[-1] = xs[-1] + np.fft.irfft(acc / den, n)
        return np.array(xs)

    def tone_response(self, board, n, fs):
        """Each mode's steady response to the test tone (starts at the capture start)."""
        f_t, a_t = getattr(board, "tone", (0.0, 0.0))
        out = np.zeros((len(self.modes), n))
        if not a_t:
            return out
        loops = self._loops(board)
        # sample k is the average of a window centred (dec-1)/2 + 1 clocks after its
        # label, and the tone reaches the output 1 + TONE_TO_SUM_CLOCKS clocks after
        # the start: as the board's timing, so the calibration's correction applies
        dec = round(lm.FS / fs)
        t = np.arange(n) / fs + ((dec - 1) / 2 - lm.TONE_TO_SUM_CLOCKS) / lm.FS
        w = 2 * math.pi * f_t
        for mi, (md, (dlam, dgam, _, _, _)) in enumerate(zip(self.modes, loops)):
            w0 = 2 * math.pi * md["f"]
            lam, gam = w0 * w0 + dlam, md["gamma"] + dgam
            c = (math.pi / self.kf) if board.mode == "iq" else self.act[0][mi]   # the tone is on OUT1 / the phase
            chi = w0 * w0 * c / (lam - w * w + 1j * gam * w) * np.exp(-1j * w * self.tau_act)
            out[mi] = np.real(a_t * chi * np.exp(1j * (w * t - math.pi / 2)))   # tone = a sin(w t)
        return out

    def inputs(self, board, n, fs):
        """IN1, IN2 in ADC LSB (floats), at sample rate fs."""
        noise = self.detection_noise(n, fs)
        x = self.motion(board, n, fs, noise) + self.tone_response(board, n, fs)
        ins = []
        for i in (0, 1):
            det = np.array([md["det"][i] for md in self.modes])
            ins.append(det @ x + noise[i])
        return np.clip(np.array(ins), -8192, 8191)

    def temperatures(self, board, fs=2e6, n=400000):
        """Each mode's temperature from its simulated motion, the fed-back detection noise included (for tests)."""
        x = self.motion(board, n, fs, self.detection_noise(n, fs))
        return [self.m * (2 * math.pi * md["f"]) ** 2 * float(np.var(xi)) / KB for md, xi in zip(self.modes, x)]
