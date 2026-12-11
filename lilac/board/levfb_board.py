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
        self.v = {rg.ID: rg.ID_VALUE, rg.NCH_REG: rg.NCH | 1 << 10}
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
            raise RuntimeError(f"ID reads 0x{ident:08x}, expected 0x{rg.ID_VALUE:08x}: is the levfb bitstream loaded?")
        v = self.r.read(rg.NCH_REG)
        n = v & 0xF                                     # the build's channels: 5, or 6 on a Z20 build
        self.NCH = n if 1 <= n <= rg.NCH_MAX else rg.NCH    # (older bitstreams read 0: 5)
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
    def write_sections(self, k: int, sections) -> None:
        sections = list(sections) + [lm.identity()] * (self.NSEC - len(sections))
        if len(sections) > self.NSEC:
            raise ValueError(f"at most {self.NSEC} sections")
        for s, c in enumerate(sections):
            for i, v in enumerate(c):
                w = v & ((1 << 35) - 1)
                self.r.write(rg.coef(k, s, i), w & 0xFFFFFFFF)
                self.r.write(rg.coef(k, s, i) + 4, w >> 32)

    @staticmethod
    def notch_capacity(order: int = 4, phase_deg: float = -90.0, parametric: bool = False) -> int:
        """How many notches fit beside the band-pass, the phase shifter (needed
        unless the phase is 0 or 180 degrees) and the 90-degree copy (needed for
        parametric feedback only), in the four sections."""
        phi = ((phase_deg + 180.0) % 360.0) - 180.0
        needs_phase = not (abs(phi) < 0.05 or abs(abs(phi) - 180.0) < 0.05)
        return 4 - order // 2 - int(needs_phase) - int(bool(parametric))

    def configure_channel(self, k: int, f0: float, input: int = 1, q: float = 2.0,
                          linear_gain: float = 0.0, phase_deg: float = -90.0, linear_limit: float = 0.5,
                          parametric_gain: float = 0.0, parametric_limit: float = 0.2,
                          notches=(), order: int = 4, notch_width=None) -> dict:
        """One mode. Sections, in order: notches (to reject other modes), the
        band-pass at f0 (2nd order, or 4th: two sections with the same overall
        -3 dB bandwidth f0 / q), a phase shifter (unless the phase is 0 or 180
        degrees) and a 90-degree all-pass (for parametric feedback only).
        Linear: the band-passed, phase-shifted signal times the gain, exactly
        phase_deg and the gain at f0: the notches' own phase and gain at f0 are
        measured from their design and compensated. Parametric: that signal
        times its 90-degree copy, times k (compensated likewise).
        notch_width: each notch's -3 dB width in Hz (default max(1 kHz, f / 20)).
        Call commit() afterwards."""
        if not 0 <= k < self.NCH:
            raise ValueError(f"channel 0..{self.NCH - 1}")
        if order not in (2, 4):
            raise ValueError("the band-pass order is 2 or 4")
        notches = [float(f) for f in notches]
        room = self.notch_capacity(order, phase_deg, bool(parametric_gain))
        if len(notches) > room:
            raise ValueError(
                f"{len(notches)} notch(es) requested, {max(room, 0)} fit with a {order}th-order band-pass"
                f"{', a phase shift' if self.notch_capacity(2, phase_deg) < 3 else ''}"
                f"{' and parametric feedback' if parametric_gain else ''}: use 2nd order, a phase of 0 or 180 "
                f"degrees, or no parametric feedback to free sections")
        widths = []
        for fn in notches:
            wn = float(notch_width) if notch_width else max(1e3, fn / 20)
            if abs(fn - f0) < wn:                      # f0 inside the notch's own -3 dB width
                raise ValueError(f"a notch at {fn / 1e3:.2f} kHz is too close to the channel's own "
                                 f"{f0 / 1e3:.2f} kHz: it would cut the mode itself")
            widths.append(wn)
        secs = [lm.notch(fn, fn / wn) for fn, wn in zip(notches, widths)]
        # the notches' response at f0, to be compensated below (the band-pass has
        # unit gain and zero phase at f0)
        h_pre = 1.0 + 0j
        for c in secs:
            h_pre *= lm.response(c, f0)
        if order == 4:
            secs += [lm.bandpass(f0, 0.6436 * q), lm.bandpass(f0, 0.6436 * q)]
        else:
            secs.append(lm.bandpass(f0, q))
        y_tap = len(secs)                          # band-passed: the parametric product's first factor
        # parametric: the band-passed signal times its 90-degree copy, taken BEFORE the
        # phase section, so its phase does not depend on the linear phase (until
        # 1 December 2026 it was taken after it: at phase_deg -90 the drive heated)
        if parametric_gain:
            secs.append(lm.allpass90(f0))
            q_tap = len(secs)                      # its 90-degree copy (exactly -90 degrees at f0)
            pre = -90.0                            # the linear path continues after it
        else:
            q_tap = y_tap                          # unused: the parametric gain is 0
            pre = 0.0
        # linear phase: -180..0 from a first-order all-pass; 0..180 by flipping the
        # sign; less the notches' phase (and the 90-degree copy's) at f0
        want = phase_deg - math.degrees(cmath.phase(h_pre)) - pre
        phi = ((want + 180.0) % 360.0) - 180.0              # (-180, 180]
        sign = 1.0
        if phi > 0:
            phi, sign = phi - 180.0, -1.0
        if phi < -179.95:
            phi, sign = 0.0, -sign
        l_tap = q_tap if parametric_gain else y_tap
        if phi < -0.05:
            secs.append(lm.phase_shift(f0, phi))
            l_tap = len(secs)                      # (90-degree copy and) phase-shifted
        if len(secs) > self.NSEC:
            raise ValueError("too many sections for the four available")
        mag = abs(h_pre)
        linear_gain_hw, parametric_gain_hw = linear_gain / mag, parametric_gain / mag ** 2
        self.write_sections(k, secs)
        lg, ls = lm.gain_words(sign * linear_gain_hw * 2 ** 21) if linear_gain else (0, 0)
        pg, ps = lm.gain_words(parametric_gain_hw * 2 ** 35) if parametric_gain else (0, 0)
        cfg = (1 if input == 2 else 0) | l_tap << 4 | y_tap << 8 | q_tap << 12
        r = self.r
        r.write(rg.ch(k, rg.CH_CFG), cfg)
        r.write(rg.ch(k, rg.CH_LGAIN), _s(lg, 25)); r.write(rg.ch(k, rg.CH_LSHIFT), ls)
        r.write(rg.ch(k, rg.CH_LLIM), min((1 << 31) - 1, round(linear_limit * 2 ** 31)))
        r.write(rg.ch(k, rg.CH_PGAIN), _s(pg, 25)); r.write(rg.ch(k, rg.CH_PSHIFT), ps)
        r.write(rg.ch(k, rg.CH_PLIM), min((1 << 31) - 1, round(parametric_limit * 2 ** 31)))
        d = dict(f0=f0, input=input, q=q, linear_gain=linear_gain, phase_deg=phase_deg,
                 parametric_gain=parametric_gain, linear_limit=linear_limit,
                 parametric_limit=parametric_limit, notches=list(notches), notch_widths=widths, order=order,
                 taps=(l_tap, y_tap, q_tap), sections=secs, lin_sign=sign, enabled=True)
        self.channels[k] = d
        return d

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
        (stream_iq: levfbIQ only.)"""
        import numpy as np
        if stream_iq and not False:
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
                         ))):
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

    def capture(self, seconds: float = 0.5, dec: int = 62, sources=(0, 1), stream=(0, 1),
                str_dec: int = 78, armed: bool = False, timeout: float = 30.0) -> dict:
        """Fast traces (sources: 0 IN1, 1 IN2, 2 OUT1, 3 OUT2) at 125 MHz / dec, and
        the stream of channels stream[0], stream[1] every str_dec channel samples.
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
                        (rg.CAP_SRC, sources[0] | sources[1] << 2 | stream[0] << 4 | stream[1] << 8)):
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
