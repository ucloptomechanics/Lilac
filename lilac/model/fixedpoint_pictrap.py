"""Cycle-accurate Python models of the RTL blocks.

Each class mirrors the registers of one Verilog module. step() takes the
inputs present before a clock edge and returns the outputs after that edge,
so a model and the RTL give identical sequences, sample for sample.
"""
from __future__ import annotations
from collections import deque

from gen_sin_table import table

ROM = table()
M32 = 0xFFFFFFFF


def sat(x: int, lo: int, hi: int) -> int:
    return lo if x < lo else hi if x > hi else x


def sincos_comb(phase: int) -> tuple[int, int]:
    """sin, cos of a 32-bit phase word, ignoring latency."""
    k = ((phase >> 20) + ((phase >> 19) & 1)) & 0xFFF
    d = phase & 0xFFFFF
    if d >= 1 << 19:
        d -= 1 << 20
    s0, c0 = ROM[k], ROM[(k + 1024) & 0xFFF]
    dd = (d * 102944 + (1 << 21)) >> 22
    s = s0 + ((c0 * dd + (1 << 23)) >> 24)
    c = c0 - ((s0 * dd + (1 << 23)) >> 24)
    return sat(s, -131071, 131071), sat(c, -131071, 131071)


class SinCos:
    """5-clock latency: output after edge n is f(input before edge n-4)."""
    LATENCY = 5

    def __init__(self):
        self.q = deque([(0, 0)] * self.LATENCY, maxlen=self.LATENCY)

    def step(self, phase: int):
        self.q.append(sincos_comb(phase))
        return self.q[0]


class LP1:
    def __init__(self):
        self.acc = self.diff = self.prod = self.y = 0

    def step(self, x: int, alpha: int) -> int:
        y_new = self.acc >> 24
        acc_new = self.acc + self.prod
        prod_new = self.diff * alpha
        diff_new = x - self.y
        self.acc, self.prod, self.diff, self.y = acc_new, prod_new, diff_new, y_new
        return self.y


class Demod:
    """Model of demod.v (all registers update together on each edge)."""

    def __init__(self, H: int, npole: int = 4):
        self.H = H
        self.rp = 0
        # sincos registers, as they stand after a reset held >= 8 clocks with zero inputs
        self.sc_pipe = deque([sincos_comb(0)] * 5, maxlen=5)
        self.xr = self.mi = self.mq = 0
        self.li = [LP1() for _ in range(npole)]
        self.lq = [LP1() for _ in range(npole)]
        self.cnt = 0
        self.sum_i = self.sum_q = self.dump_i = self.dump_q = 0
        self.dumped = self.scaled = 0
        self.zs_i = self.zs_q = 0
        self.zi = self.zq = 0
        self.z_valid = 0

    def step(self, x, dither_phase, ref_phase, alpha, dec_n, dec_shift, dec_mult, sync=0):
        # outputs of current registers (values before the edge)
        rs, rc = self.sc_pipe[0]
        yi, yq = self.li[-1].y, self.lq[-1].y
        # low-pass chain: each section sees the previous section's register
        ins_i = [self.mi] + [l.y for l in self.li[:-1]]
        ins_q = [self.mq] + [l.y for l in self.lq[:-1]]
        for l, v in zip(self.li, ins_i):
            l.step(v, alpha)
        for l, v in zip(self.lq, ins_q):
            l.step(v, alpha)
        # mixer
        mi = (self.xr * rc + 128) >> 8
        mq = (-(self.xr * rs) + 128) >> 8
        self.mi, self.mq, self.xr = mi, mq, x
        # reference
        self.sc_pipe.append(sincos_comb(self.rp))
        self.rp = (dither_phase * self.H + ref_phase) & M32
        # decimator
        zp_i, zp_q = self.zs_i * dec_mult, self.zs_q * dec_mult
        new_z_valid = self.scaled
        if self.scaled:
            self.zi, self.zq = (zp_i + 32768) >> 16, (zp_q + 32768) >> 16
        self.zs_i, self.zs_q = self.dump_i >> dec_shift, self.dump_q >> dec_shift
        self.scaled = self.dumped
        last = (self.cnt == ((dec_n - 1) & 0xFFFF)) or dec_n == 0
        if sync:
            self.cnt = 0; self.sum_i = self.sum_q = 0; self.dumped = 0
        elif last:
            self.cnt = 0
            self.dump_i, self.dump_q = self.sum_i + yi, self.sum_q + yq
            self.sum_i = self.sum_q = 0
            self.dumped = 1
        else:
            self.cnt += 1
            self.sum_i += yi
            self.sum_q += yq
            self.dumped = 0
        self.z_valid = new_z_valid
        return self.li[-1].y, self.lq[-1].y, self.zi, self.zq, self.z_valid


def _wrap(v: int, bits: int, signed: bool = True) -> int:
    v &= (1 << bits) - 1
    if signed and v >> (bits - 1):
        v -= 1 << bits
    return v


def sat25(v: int) -> int:
    return sat(v, -16777215, 16777215)


class LockCtrl:
    """Model of lock_ctrl.v. Feed it from the start of reset (rst=1 cycles
    included); the RTL's unreset pipeline registers are flushed by then."""

    def __init__(self):
        self.acc_m = 0
        self.mpipe = deque([(0, 0)] * 5, maxlen=5)
        self.mprod = self.mterm = self.phi0 = 0
        self.sppipe = deque([(0, 0)] * 5, maxlen=5)
        self.y1r = self.cg = self.s_r = self.c_r = self.ps = self.pc = self.e_r = 0
        self.ed = 0
        self.pi_p = self.pp_p = self.di = self.pt = self.acc = self.u_o = self.e_o = 0
        self.en_d = self.hist = self.active = 0

    def step(self, rst, sync, lock_en, y1i, y2i, g, off_s, off_c, setpoint,
             sp_mod_fw, sp_amp, ki, ki_shift, kp, kp_shift, init_phase):
        # values before the edge
        ms, _ = self.mpipe[0]
        sin0, cos0 = self.sppipe[0]
        o = self
        # setpoint path (no reset except acc_m)
        acc_m = 0 if (rst or sync) else (o.acc_m + sp_mod_fw) & M32
        self.mpipe.append(sincos_comb(o.acc_m))
        mprod = ms * sp_amp
        mterm = _wrap((o.mprod + 256) >> 9, 32)
        phi0 = (setpoint + o.mterm) & M32
        self.sppipe.append(sincos_comb(o.phi0))
        # error path (no reset)
        y1r, cg = y1i, y2i * g
        s_r = sat25(-o.y1r - off_s)
        c_r = sat25(((o.cg + 1024) >> 11) - off_c)
        ps, pc = o.s_r * cos0, o.c_r * sin0
        ed = (o.ps - o.pc + 65536) >> 17
        e_r = sat25(o.ed)
        o.acc_m, o.mprod, o.mterm, o.phi0 = acc_m, mprod, mterm, phi0
        o.y1r, o.cg = y1r, cg
        # PI (reset)
        if rst:
            o.pi_p = o.pp_p = o.di = o.pt = o.acc = o.u_o = o.e_o = 0
            o.en_d = o.hist = o.active = 0
        else:
            e_o = o.e_r
            pi_p, pp_p = o.e_r * ki, o.e_r * kp
            di = _wrap(o.pi_p << ki_shift, 64)
            pt = _wrap(o.pp_p >> kp_shift, 32)
            en_d = lock_en
            hist = ((o.hist << 1) | lock_en) & 15
            acc = o.acc
            if lock_en and not o.en_d:
                acc = ((init_phase - o.pt) & M32) << 32
            elif lock_en:
                acc = (o.acc + o.di) & ((1 << 64) - 1)
            u_o = o.u_o
            if lock_en and o.en_d:
                u_o = ((o.acc >> 32) + o.pt) & M32
            elif lock_en:
                u_o = init_phase
            active = (o.hist & 1) if lock_en else int(o.hist != 0)
            o.e_o, o.pi_p, o.pp_p, o.di, o.pt = e_o, pi_p, pp_p, di, pt
            o.en_d, o.hist, o.acc, o.u_o, o.active = en_d, hist, acc, u_o, active
        o.s_r, o.c_r, o.ps, o.pc, o.e_r, o.ed = s_r, c_r, ps, pc, e_r, ed
        return o.u_o, o.e_o, o.active


class Biquad:
    """Model of biquad.v at the sample level (one step per ce)."""
    ROUND = 1 << 30

    def __init__(self):
        self.x1 = self.x2 = self.y1 = self.y2 = 0

    def step(self, x, b0, b1, b2, a1, a2):
        acc = b0 * x + b1 * self.x1 + b2 * self.x2 + self.ROUND - a2 * self.y2 - a1 * self.y1
        y = sat(acc >> 31, -(1 << 24), (1 << 24) - 1)
        self.x2, self.x1 = self.x1, x
        self.y2, self.y1 = self.y1, y
        return y


class FbPath:
    """Model of fb_path.v, one step per clock, from a reset with adc = 0.

    Coefficients must be committed while the input is still zero (the test
    does this), so the transition itself is not modelled."""

    def __init__(self, coefs, nsec=8, delay=0, gain=0, gshift=0, limit=0, en=1,
                 mon_tap=None, aa_coefs=None):
        self.coefs, self.nsec = coefs, nsec
        # monitor: chain tapped after mon_tap sections, then two anti-alias sections
        self.mon_tap = nsec if mon_tap is None else min(mon_tap, nsec)
        ident = [1 << 31, 0, 0, 0, 0]
        self.aa_coefs = aa_coefs or [ident, ident]
        self.aa = [Biquad(), Biquad()]
        self.hist = deque([[0] * (nsec + 1)] * (nsec + 1), maxlen=nsec + 1)   # stage values per sample
        self.tapq = 0
        self.aa_pipe = deque([0, 0], maxlen=2)
        self.delay, self.gain, self.gshift, self.limit, self.en = delay, gain, gshift, limit, en
        self.cnt = self.s4 = 0
        self.secs = [Biquad() for _ in range(nsec)]
        self.pipe = deque([0] * nsec, maxlen=nsec)    # one sample per section
        self.dmem = [0] * 64
        self.wp = self.dl = self.gp = self.gs = self.theta = 0
        self.mon = self.ylr = self.ce_d = 0

    def step(self, adc):
        ce = self.cnt == 3
        s4_n = self.s4 + adc
        # values before the edge
        gp_new = self.dl * self.gain
        gs_new = self.gp >> self.gshift
        lim = self.limit
        th_new = 0 if not self.en else (lim if self.gs > lim else -lim if self.gs < -lim
                                         else _wrap(self.gs, 32))
        if self.ce_d:                              # monitor: registered, one clock later
            self.mon = sat((self.ylr + 128) >> 8, -8192, 8191)
        if ce:
            yl = self.pipe[0]                      # last section's y_comb
            # y[k] now is stage k of the sample k steps ago (one sample per section)
            ytap = s4_n * 64 if self.mon_tap == 0 else self.hist[-self.mon_tap][self.mon_tap]
            self.ylr = self.aa_pipe[0]             # anti-alias output, two samples late
            a = self.tapq
            for sec, c in zip(self.aa, self.aa_coefs):
                a = sec.step(a, *c)
            self.aa_pipe.append(a)
            self.tapq = ytap
            dl_new = yl if self.delay == 0 else self.dmem[(self.wp - self.delay) % 64]
            self.dmem[self.wp] = yl
            self.wp = (self.wp + 1) % 64
            self.dl = dl_new
            # the chain: x0 enters section 0; each section adds one sample
            v = s4_n * 64
            stages = [v]
            for sec, c in zip(self.secs, self.coefs):
                v = sec.step(v, *c)
                stages.append(v)
            self.pipe.append(v)
            self.hist.append(stages)
        self.gp, self.gs, self.theta = gp_new, gs_new, th_new
        self.ce_d = int(ce)
        self.cnt = (self.cnt + 1) % 4
        self.s4 = 0 if ce else _wrap(s4_n, 16)
        return self.theta, self.mon
