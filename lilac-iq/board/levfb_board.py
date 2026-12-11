"""levfb board driver: registers, channel set-up in physical units, capture.

    b = LevfbBoard()                                   # on the board (root)
    b.set_mode("direct"); b.outputs(True)
    b.configure_channel(0, f0=120e3, input=1, linear_gain=2e-4, phase_deg=-90)
    b.route(0, lin=(1.0, 0.0))                         # channel 0's linear output to OUT1
    b.commit()

Units: linear gain = output (fraction of full scale) per ADC LSB of the input
at f0; parametric gain k = output fraction per LSB^2 (the product of the
band-passed input and its 90-degree copy); limits as fractions of full scale.
In IQ mode "full scale" of S1 is half a turn of phase, and S2 is the
fractional amplitude change.
"""
from __future__ import annotations

import cmath, math, mmap, os, struct, sys, time, pathlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402
import levfb_regs as rg  # noqa: E402

BASE = 0x40300000
CAP_REGION = (0x02000000, 0x02000000)       # reserved DDR: base, size (as pictrap_fpga)


class Regs:
    """32-bit register access through /dev/mem.

    Every access is a single aligned 32-bit load or store. Red Pitaya's bus has
    no byte enables: a byte-wise store (which struct.pack_into into an mmap can
    produce) is answered with a bus error, and Python dies with SIGBUS."""

    def __init__(self, base=BASE, size=0x1000):
        self._fd = os.open("/dev/mem", os.O_RDWR | os.O_SYNC)
        self._mm = mmap.mmap(self._fd, size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE, offset=base)
        self._w = memoryview(self._mm).cast("I")

    def read(self, off):
        return self._w[off >> 2]

    def write(self, off, v):
        self._w[off >> 2] = int(v) & 0xFFFFFFFF


class PhysMem:
    """Read access to physical memory (the capture buffer) through /dev/mem."""

    def read(self, addr, n):
        page = mmap.PAGESIZE
        start = addr - addr % page
        length = (addr + n - start + page - 1) // page * page
        fd = os.open("/dev/mem", os.O_RDONLY | os.O_SYNC)
        try:
            mm = mmap.mmap(fd, length, mmap.MAP_SHARED, mmap.PROT_READ, offset=start)
            try:
                return bytes(mm[addr - start:addr - start + n])
            finally:
                mm.close()
        finally:
            os.close(fd)


class RecordingRegs:
    """Keeps the register image and the sequence of writes (tests, the demo)."""

    def __init__(self):
        self.v = {rg.ID: rg.ID_VALUE, rg.NCH_REG: rg.NCH | 3 << 8 | 1 << 10}
        self.log = []

    def read(self, off):
        return self.v.get(off, 0)

    def write(self, off, v):
        v = int(v) & 0xFFFFFFFF
        self.v[off] = v
        self.log.append((off, v))


def _s(v, bits):
    return int(v) & ((1 << bits) - 1)


class LevfbBoard:
    NCH, NSEC = rg.NCH, rg.NSEC

    def __init__(self, regs=None, mem=None):
        self.r = regs or Regs()
        self.mem = mem
        ident = self.r.read(rg.ID)
        if ident != rg.ID_VALUE:
            raise RuntimeError(f"ID reads 0x{ident:08x}, expected 0x{rg.ID_VALUE:08x}: is the levfbIQ bitstream loaded?")
        v = self.r.read(rg.NCH_REG)                     # [3:0] channels, [8] notches, [9] Butterworth/Bessel
        n = v & 0xF
        self.NCH = n if 1 <= n <= getattr(rg, "NCH_MAX", rg.NCH) else rg.NCH   # 5; 3 (Z10) or 6 (Z20) in other builds
        self.NOTCHES = 2 if v & (1 << 8) else 0
        self.HAS_SVF = bool(v & (1 << 9))
        self.HAS_LIMITS = bool(v & (1 << 10))           # output limits (LIM1, LIM2) in this bitstream
        self._ctrl = self.r.read(rg.CTRL) & 7
        self.channels = {}                      # k -> description, for status and the simulation
        self.routes = {}                        # k -> dict(lin=(w1, w2), par=(w1, w2))

    # ---------------------------------------------------------------- outputs
    @property
    def mode(self) -> str:
        return "iq" if self._ctrl & 1 else "direct"

    def set_mode(self, mode: str) -> None:
        if mode not in ("direct", "iq"):
            raise ValueError("mode is direct or iq")
        self._ctrl = (self._ctrl & ~1) | (1 if mode == "iq" else 0)
        self.r.write(rg.CTRL, self._ctrl)

    def outputs(self, on: bool) -> None:
        self._ctrl = (self._ctrl | 2) if on else (self._ctrl & ~2)
        self.r.write(rg.CTRL, self._ctrl)

    def commit(self) -> None:
        """Make the coefficients written since the last commit active, all channels at once."""
        self.r.write(rg.CTRL, self._ctrl | (1 << 8))

    def set_dc(self, out1: float = 0.0, out2: float = 0.0) -> None:
        """Direct mode DC levels, fractions of full scale."""
        self.r.write(rg.DC1, _s(round(out1 * 8191), 14))
        self.r.write(rg.DC2, _s(round(out2 * 8191), 14))

    def set_limits(self, out1=(-1.0, 1.0), out2=(-1.0, 1.0)) -> None:
        """The lowest and highest level each output may take, fractions of full scale (volts on the
        ±1 V outputs): the FPGA holds every DAC code between them, whatever the feedback, tone or DC
        level ask for. In IQ drive they hold the I and Q codes. (-1, 1) is no limit."""
        def code(v):
            return -8192 if v <= -1.0 else 8191 if v >= 1.0 else round(v * 8191)
        for addr, (lo, hi) in ((rg.LIM1, out1), (rg.LIM2, out2)):
            lo, hi = code(float(lo)), code(float(hi))
            if lo > hi:
                raise ValueError("an output's lowest level is above its highest")
            self.r.write(addr, (_s(hi, 14) << 16) | _s(lo, 14))

    def set_iq(self, amplitude: float = 0.7, phase0: float = 0.0, matrix=((1, 0), (0, 1)),
               offsets=(0.0, 0.0)) -> None:
        self.r.write(rg.A0, max(0, min(65535, round(amplitude * 32768))))
        self.r.write(rg.PHASE0, round(phase0 / (2 * math.pi) * 2 ** 32) & 0xFFFFFFFF)
        for addr, m in zip((rg.M11, rg.M12, rg.M21, rg.M22), (matrix[0][0], matrix[0][1], matrix[1][0], matrix[1][1])):
            self.r.write(addr, _s(round(m * 65536), 18))
        self.r.write(rg.OFF_I, _s(round(offsets[0] * 32768), 16))
        self.r.write(rg.OFF_Q, _s(round(offsets[1] * 32768), 16))

    def set_test_tone(self, freq: float, amplitude: float, free: bool = True) -> None:
        """amplitude: fraction of full scale (direct, on OUT1) or of half a turn (IQ, on the phase).
        free: the tone keeps its phase through capture starts (smooth, for a tone set by hand);
        False: it restarts at phase 0 with each capture, so a measurement knows its phase
        (the calibration's loop step). Bitstreams before 11 Dec 2026 always restart it."""
        self._ctrl = (self._ctrl | 4) if free else (self._ctrl & ~4)
        self.r.write(rg.CTRL, self._ctrl)
        self.r.write(rg.TT_FW, rg.freq_word(freq))
        self.r.write(rg.TT_AMP, max(0, min((1 << 24) - 1, round(amplitude * 2 ** 24))))
        self.tone = (float(freq), float(amplitude))

    # ---------------------------------------------------------------- channels
    NOTCHES = 2                              # envelope notches per IQ channel

    def notch_capacity(self, order=4, phase_deg: float = -90.0, parametric: bool = False) -> int:
        """Every levfbIQ channel has two envelope notches whatever its other settings, or
        none in a build without them."""
        return self.NOTCHES

    @staticmethod
    def lowpass_kind(order) -> str:
        """order 4 (two first-order stages), 2 (one), "butterworth" or "bessel"."""
        o = str(order).lower()
        if o in ("4", "2stages", "two"):
            return "2"
        if o in ("2", "1stage", "one"):
            return "1"
        if o in ("butterworth", "bessel"):
            return o
        raise ValueError("order: 4 (two stages), 2 (one stage), butterworth or bessel")

    def configure_channel(self, k: int, f0: float, input: int = 1, q: float = 2.0,
                          linear_gain: float = 0.0, phase_deg: float = -90.0, linear_limit: float = 0.5,
                          parametric_gain: float = 0.0, parametric_limit: float = 0.2,
                          notches=(), order=4, notch_width=None,
                          parametric_phase_deg: float | None = None) -> dict:
        """One mode on an IQ channel: demodulate at f0, filter the envelope, remodulate.
        Band: -3 dB width f0 / q, with the low-pass given by `order`: 4 (two
        first-order stages, as a 4th-order band-pass), 2 (one stage, a Lorentzian),
        "butterworth" or "bessel" (second-order state-variable low-pass). Up to two
        notches at other modes' frequencies, on the envelope: each removes its mode on
        its own side of f0 only (width notch_width, default max(1 kHz, f / 20)).
        Linear: exactly linear_gain and phase_deg at f0 (the channel's whole response,
        notches and the mirror term included, is compensated). Parametric: the 2 f0
        drive 2 Re[E^2 e^(i psi)] times parametric_gain; psi = -90 degrees by default
        (the signal times its 90-degree-lagging copy, as levfb at phase 0), whatever
        the linear phase. Settings take effect at once."""
        if not 0 <= k < self.NCH:
            raise ValueError(f"channel 0..{self.NCH - 1}")
        kind = self.lowpass_kind(order)
        if kind in ("butterworth", "bessel") and not self.HAS_SVF:
            raise ValueError("this bitstream has no Butterworth or Bessel low-pass (a lean build): use 2 or 4")
        notches = [float(f) for f in notches]
        if len(notches) > self.NOTCHES:
            raise ValueError(f"{len(notches)} notches requested; an IQ channel has {self.NOTCHES}")
        bw = f0 / q
        mode, k1, k2 = lm.iq_design_lowpass(bw, kind)
        nt, widths = [], []
        for fn in notches:
            wn = float(notch_width) if notch_width else max(1e3, fn / 20)
            if abs(fn - f0) < wn:
                raise ValueError(f"a notch at {fn / 1e3:.2f} kHz is too close to the channel's own "
                                 f"{f0 / 1e3:.2f} kHz: it would cut the mode itself")
            nt += lm.iq_notch_words(fn - f0, wn)
            widths.append(wn)
        nt += [0] * (8 - len(nt))
        psi = -90.0 if parametric_phase_deg is None else parametric_phase_deg
        # set phi and divide the gain so that the whole response at f0 is exactly as asked
        phi_w, mag = lm.iq_solve_phase(f0, k1, k2, mode, phase_deg, nt)
        lg, ls = lm.gain_words(linear_gain / mag * 2 ** 21) if linear_gain else (0, 0)
        pg, ps = lm.gain_words(parametric_gain * 2 ** 35) if parametric_gain else (0, 0)
        r = self.r
        r.write(rg.iq(k, rg.IQ_FW), lm.iq_fw(f0))
        r.write(rg.iq(k, rg.IQ_PHI), lm.iq_phase_word(phi_w))
        r.write(rg.iq(k, rg.IQ_PSI), lm.iq_phase_word(psi))
        r.write(rg.iq(k, rg.IQ_K1), k1)
        r.write(rg.iq(k, rg.IQ_K2), k2)
        r.write(rg.iq(k, rg.IQ_MODE), mode)
        for j, v in enumerate(nt):
            r.write(rg.iq(k, rg.IQ_NOTCH + 4 * j), _s(v, 25))
        r.write(rg.ch(k, rg.CH_CFG), 1 if input == 2 else 0)
        r.write(rg.ch(k, rg.CH_LGAIN), _s(lg, 25)); r.write(rg.ch(k, rg.CH_LSHIFT), ls)
        r.write(rg.ch(k, rg.CH_LLIM), min((1 << 31) - 1, round(linear_limit * 2 ** 31)))
        r.write(rg.ch(k, rg.CH_PGAIN), _s(pg, 25)); r.write(rg.ch(k, rg.CH_PSHIFT), ps)
        r.write(rg.ch(k, rg.CH_PLIM), min((1 << 31) - 1, round(parametric_limit * 2 ** 31)))
        d = dict(f0=f0, input=input, q=q, linear_gain=linear_gain, phase_deg=phase_deg,
                 parametric_gain=parametric_gain, linear_limit=linear_limit,
                 parametric_limit=parametric_limit, notches=list(notches), notch_widths=widths, order=order,
                 lowpass=kind, mode=mode, k1=k1, k2=k2, notch_words=nt, phase_word_deg=phi_w, gain_at_f0=mag,
                 parametric_phase_deg=psi, lin_sign=1.0, enabled=True)
        self.channels[k] = d
        return d

    def response(self, k: int, f: float) -> complex:
        """Channel k's linear output per unit input at f, as configured (gain included,
        the fixed latency not)."""
        c = self.channels[k]
        h = lm.iq_response(f, c["f0"], c["k1"], c["k2"], c["mode"], c["phase_word_deg"], c["notch_words"])
        return h / c["gain_at_f0"] * c["linear_gain"]

    def channel_iq(self, k: int) -> tuple[int, int]:
        """Channel k's low-passed quadratures now (25-bit, units of the channel input)."""
        return _s(self.r.read(rg.iq(k, rg.IQ_I)), 25), _s(self.r.read(rg.iq(k, rg.IQ_Q)), 25)

    def route(self, k: int, lin=(0.0, 0.0), par=(0.0, 0.0)) -> None:
        """Weights of channel k's linear and parametric outputs into (S1, S2):
        direct mode OUT1, OUT2; IQ mode phase, amplitude. |w| < 2."""
        for off, w in zip((rg.CH_W1L, rg.CH_W2L, rg.CH_W1P, rg.CH_W2P), (lin[0], lin[1], par[0], par[1])):
            self.r.write(rg.ch(k, off), rg.weight_word(w))
        self.routes[k] = dict(lin=tuple(lin), par=tuple(par))

    def channel_off(self, k: int) -> None:
        """Remove channel k from both outputs (its filters keep running)."""
        self.route(k)
        if k in self.channels:
            self.channels[k]["enabled"] = False

    def channel_outputs(self, k: int) -> tuple[float, float]:
        def sg(v):
            return v - (1 << 32) if v >> 31 else v
        return sg(self.r.read(rg.ch(k, rg.CH_LIN))) / 2 ** 31, sg(self.r.read(rg.ch(k, rg.CH_PAR))) / 2 ** 31

    # ---------------------------------------------------------------- capture
    def capture_raw(self, n_fast: int = 32, n_stream: int = 4, dec: int = 62, sources=(0, 0), stream=(0, 0),
                    str_dec: int = 78, stream_iq: bool = False, timeout: float = 10.0, prefetch: bool = False):
        """As capture(), with numpy and no per-sample Python (fast enough for live views on
        the board): returns (fast, words). fast: (n_fast, 2) int16, the two fast traces raw
        (times 2^shift / dec for ADC or DAC LSB, shift = ceil(log2 dec) - 2); words:
        (n_stream, 8) int32, the stream words (lin_a, par_a, lin_b, par_b, s1, count, mon_a,
        s2 | flags).
        stream_iq: channel stream[0]'s I and Q (halved) in words 2 and 3."""
        import numpy as np
        if stream_iq and not True:
            raise ValueError("the I/Q stream is a levfbIQ feature")
        r = self.r
        shift = max(0, math.ceil(math.log2(dec)) - 2)
        n_fast = max(32, int(n_fast) // 32 * 32)
        n_stream = max(4, int(n_stream) // 4 * 4)
        key = (n_fast, n_stream, dec, tuple(sources), tuple(stream), str_dec, bool(stream_iq))
        ready = getattr(self, "_pre", None) == key          # started right after the last read (prefetch): use it
        base, size = CAP_REGION
        if 4 * n_fast + 32 * n_stream > size:
            raise ValueError("capture too long for the reserved memory")
        if not ready:
            self._wait_prefetch(timeout)
        for addr, v in (() if ready else ((rg.CAP_BASE, base), (rg.CAP_NFAST, n_fast), (rg.CAP_NSTREAM, n_stream),
                        (rg.CAP_DEC, dec), (rg.CAP_SHIFT, shift), (rg.STR_DEC, str_dec),
                        (rg.CAP_SRC, sources[0] | sources[1] << 2 | stream[0] << 4 | stream[1] << 8
                         | int(bool(stream_iq)) << rg.STR_IQ_BIT))):
            r.write(addr, v)
        if not ready:
            r.write(rg.CAP_CTRL, 1)
        self._pre = None
        t0 = time.time()
        while not r.read(rg.CAP_STATUS) & 2:
            if time.time() - t0 > timeout:
                r.write(rg.CAP_CTRL, 4)
                raise TimeoutError("capture did not finish")
            time.sleep(0.002)
        st = r.read(rg.CAP_STATUS)
        if st & 0b1100:
            raise RuntimeError(f"capture error (status 0x{st:x})")
        mem = self.mem or PhysMem()
        fast = np.frombuffer(mem.read(base, 4 * n_fast), dtype="<i2").reshape(-1, 2)
        words = np.frombuffer(mem.read(base + 4 * n_fast, 32 * n_stream), dtype="<i4").reshape(-1, 8)
        if prefetch:                                       # record the next one while this one is processed
            r.write(rg.CAP_CTRL, 1)
            self._pre = key
        return fast, words

    def _wait_prefetch(self, timeout: float = 10.0) -> None:
        """Let a prefetched capture finish before the capture settings change."""
        if getattr(self, "_pre", None) is None:
            return
        t0 = time.time()
        while not self.r.read(rg.CAP_STATUS) & 2 and time.time() - t0 < timeout:
            time.sleep(0.002)
        self._pre = None
        if time.time() - t0 > 2.0:
            print(f"capture: waited {time.time() - t0:.1f} s for the capture started ahead", flush=True)

    def capture(self, seconds: float = 0.5, dec: int = 62, sources=(0, 1), stream=(0, 1), stream_iq: bool = False,
                str_dec: int = 78, armed: bool = False, timeout: float = 30.0) -> dict:
        """Fast traces (sources: 0 IN1, 1 IN2, 2 OUT1, 3 OUT2) at 125 MHz / dec, and
        the stream of channels stream[0], stream[1] every str_dec channel samples.
        stream_iq: channel stream[0]'s low-passed I and Q replace channel stream[1]'s
        lin and par in the stream (z2i, z2q; units of the input / 2).
        Returns dict(fast_a, fast_b, stream, header) with numpy arrays when available."""
        r = self.r
        self._wait_prefetch(timeout)
        fs_fast = 125e6 / dec
        shift = max(0, math.ceil(math.log2(dec)) - 2)
        n_fast = int(seconds * fs_fast) // 32 * 32
        n_stream = int(seconds * lm.FS_CH / str_dec) // 4 * 4
        base, size = CAP_REGION
        if 4 * n_fast + 32 * n_stream > size:
            raise ValueError("capture too long for the reserved memory")
        for addr, v in ((rg.CAP_BASE, base), (rg.CAP_NFAST, n_fast), (rg.CAP_NSTREAM, n_stream),
                        (rg.CAP_DEC, dec), (rg.CAP_SHIFT, shift), (rg.STR_DEC, str_dec),
                        (rg.CAP_SRC, sources[0] | sources[1] << 2 | stream[0] << 4 | stream[1] << 8
                         | int(bool(stream_iq)) << rg.STR_IQ_BIT)):
            r.write(addr, v)
        r.write(rg.CAP_CTRL, 2 if armed else 1)
        t0 = time.time()
        while not r.read(rg.CAP_STATUS) & 2:
            if time.time() - t0 > timeout:
                r.write(rg.CAP_CTRL, 4)
                raise TimeoutError("capture did not finish")
            time.sleep(0.01)
        st = r.read(rg.CAP_STATUS)
        if st & 0b1100:
            raise RuntimeError(f"capture error (status 0x{st:x})")
        raw_f = (self.mem or PhysMem()).read(base, 4 * n_fast)
        raw_s = (self.mem or PhysMem()).read(base + 4 * n_fast, 32 * n_stream)
        fa = list(struct.unpack(f"<{2 * n_fast}h", raw_f))
        words = struct.unpack(f"<{8 * n_stream}I", raw_s)
        sg = lambda v: v - (1 << 32) if v >> 31 else v
        stream_rows = [dict(lin_a=sg(words[8 * j]) / 2 ** 23, par_a=sg(words[8 * j + 1]) / 2 ** 23,
                            lin_b=sg(words[8 * j + 2]) / 2 ** 23, par_b=sg(words[8 * j + 3]) / 2 ** 23,
                            s1=sg(words[8 * j + 4]) / 2 ** 31, count=words[8 * j + 5],
                            mon_a=sg(words[8 * j + 6]) / 1024, s2=sg(words[8 * j + 7] & 0xFFFFFF00) / 2 ** 31)
                       for j in range(n_stream)]
        scale = 2 ** shift / dec
        return dict(fast_a=[v * scale for v in fa[0::2]], fast_b=[v * scale for v in fa[1::2]],
                    stream=stream_rows,
                    header=dict(fs_fast=fs_fast, fs_stream=lm.FS_CH / str_dec, n_fast=n_fast,
                                n_stream=n_stream, sources=list(sources), stream_channels=list(stream),
                                units="fast traces in ADC LSB; lin/par/s1/s2 as fractions of full scale; mon in LSB"))
