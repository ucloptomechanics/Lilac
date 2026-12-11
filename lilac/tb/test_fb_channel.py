"""fb_channel.v: input select, decimation and engine against the model."""
import math, random, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)


@cocotb.test()
async def select_decimate_engine(dut):
    cocotb.start_soon(Clock(dut.clk, 8, unit="ns").start())
    f0 = 120e3
    secs = [lm.bandpass(f0, 2.0), lm.allpass90(f0), lm.phase_shift(f0, -45), lm.identity()]
    lg, ls = lm.gain_words(2.0 ** 6)
    pg, ps = lm.gain_words(-2.0 ** 6)
    cfg = dict(lsel=3, asel=1, bsel=2, lgain=lg, lshift=ls, llim=(1 << 31) - 1,
               pgain=pg, pshift=ps, plim=(1 << 31) - 1)
    for sel in (1, 0):                                     # IN2 first, then IN1
        for k, v in dict(rst=1, tick=0, adc1=0, adc2=0, sel=sel, coef_we=0, coef_sec=0, coef_idx=0,
                         coef_data=0, commit=0, lgain=M(lg, 25), pgain=M(pg, 25), lshift=ls,
                         pshift=ps, llim=cfg["llim"], plim=cfg["plim"], lsel=3, asel=1, bsel=2).items():
            getattr(dut, k).value = v
        for _ in range(4):
            await FallingEdge(dut.clk)
        dut.rst.value = 0
        for s, c in enumerate(secs):
            for i, v in enumerate(c):
                dut.coef_we.value = 1; dut.coef_sec.value = s; dut.coef_idx.value = i
                dut.coef_data.value = M(v, 35)
                await FallingEdge(dut.clk)
        dut.coef_we.value = 0
        dut.commit.value = 1
        await FallingEdge(dut.clk)
        dut.commit.value = 0
        model = lm.FbChannel(secs, sel=sel, **cfg)
        rng = random.Random(9 + sel)
        exp, got, mism = [], [], 0
        n_clk = 32 * 1500
        for t in range(n_clk):
            a1 = round(3000 * math.sin(2 * math.pi * f0 * t / lm.FS) + rng.gauss(0, 30))
            a2 = round(2500 * math.cos(2 * math.pi * 0.7 * f0 * t / lm.FS) + rng.gauss(0, 30))
            a1, a2 = max(-8192, min(8191, a1)), max(-8192, min(8191, a2))
            tick = (t % 32) == 31
            dut.adc1.value = M(a1, 14); dut.adc2.value = M(a2, 14); dut.tick.value = int(tick)
            r = model.clock(a1, a2, tick)
            if r is not None:
                exp.append(r[:2])
            await FallingEdge(dut.clk)
            if int(dut.done.value):
                got.append((dut.lin.value.to_signed(), dut.par.value.to_signed()))
        n = min(len(exp), len(got))
        mism = sum(1 for a, b in zip(exp[:n], got[:n]) if a != b)
        dut._log.info(f"IN{sel + 1}: {n} samples compared, {mism} mismatches; "
                      f"linear output amplitude {max(abs(g[0]) for g in got[n // 2:n]) / 2**31:.3f} of full scale")
        assert n > 1400 and mism == 0
