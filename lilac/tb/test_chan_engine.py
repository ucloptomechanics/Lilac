"""chan_engine.v: taps, linear and parametric outputs bit-exact against the
model; latency; clamps."""
import cmath, math, random, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)
NSEC = 4


def signed(v, b):
    v &= (1 << b) - 1
    return v - (1 << b) if v >> (b - 1) else v


async def load(dut, secs, cfg):
    for k, v in dict(rst=1, start=0, x_in=0, coef_we=0, coef_sec=0, coef_idx=0, coef_data=0,
                     commit=0).items():
        getattr(dut, k).value = v
    for k in ("lsel", "asel", "bsel", "lshift", "pshift"):
        getattr(dut, k).value = cfg[k]
    dut.lgain.value = M(cfg["lgain"], 25); dut.pgain.value = M(cfg["pgain"], 25)
    dut.llim.value = cfg["llim"]; dut.plim.value = cfg["plim"]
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


async def run(dut, model, xs):
    mism, outs, lat = 0, [], None
    for n, x in enumerate(xs):
        dut.x_in.value = M(x, 25)
        dut.start.value = 1
        await FallingEdge(dut.clk)
        dut.start.value = 0
        exp = model.step(x)
        for k in range(1, lm.DIV):
            await FallingEdge(dut.clk)
            if int(dut.done.value):
                lat = k
                break
        assert int(dut.done.value), "no done within the sample"
        t = int(dut.taps.value)
        got = ([signed(t >> (25 * k), 25) for k in range(NSEC + 1)],
               dut.lin.value.to_signed(), dut.par.value.to_signed())
        if got != (exp[0], exp[1], exp[2]):
            if mism < 3:
                dut._log.error(f"sample {n}: got {got}, expected {exp}")
            mism += 1
        outs.append(got)
        for _ in range(lm.DIV - 1 - lat):
            await FallingEdge(dut.clk)
    return mism, outs, lat


@cocotb.test()
async def bit_exact_outputs(dut):
    cocotb.start_soon(Clock(dut.clk, 8, unit="ns").start())
    f0 = 100e3
    # band-pass, a second band-pass, the 90-degree all-pass (for the parametric
    # product), and a phase all-pass for the linear path
    secs = [lm.bandpass(f0, 3.0), lm.bandpass(f0, 3.0), lm.allpass90(f0), lm.phase_shift(f0, -60)]
    lg, ls = lm.gain_words(0.7 * 2 ** 7)       # tap (up to ~2^24) -> Q1.31
    pg, ps = lm.gain_words(-3.0 * 2 ** 7)
    cfg = dict(lsel=4, asel=2, bsel=3, lgain=lg, lshift=ls, llim=(1 << 31) - 1,
               pgain=pg, pshift=ps, plim=(1 << 30))
    await load(dut, secs, cfg)
    model = lm.ChanEngine(secs, **cfg)
    rng = random.Random(5)
    xs = [round(4e6 * math.sin(2 * math.pi * f0 * n / lm.FS_CH) + 2e6 * math.sin(2 * math.pi * 37e3 * n / lm.FS_CH)
                + rng.gauss(0, 1e5)) for n in range(3000)]
    mism, outs, lat = await run(dut, model, xs)
    dut._log.info(f"{len(xs)} samples, {mism} mismatches; outputs valid {lat} clocks after start")
    assert mism == 0 and lat <= 22
    # the parametric product of the band-passed signal and its 90-degree copy
    # is a tone at 2 f0 with no mean (its phase sets the sign of the energy change)
    par = [o[2] for o in outs[1500:]]
    n = len(par)
    w = [0.5 - 0.5 * math.cos(2 * math.pi * k / n) for k in range(n)]
    z2 = abs(sum(v * wk * cmath.exp(-4j * math.pi * f0 * k / lm.FS_CH) for k, (v, wk) in enumerate(zip(par, w)))) * 2 / sum(w)
    mean = sum(par) / n
    dut._log.info(f"parametric output: {z2 / 2**31:.4f} of full scale at 2 f0, mean {mean / 2**31:+.5f}")
    assert z2 > 50 * abs(mean)


@cocotb.test()
async def clamps(dut):
    cocotb.start_soon(Clock(dut.clk, 8, unit="ns").start())
    secs = [lm.identity()] * 4
    lg, ls = lm.gain_words(2.0 ** 10)
    cfg = dict(lsel=0, asel=0, bsel=0, lgain=lg, lshift=ls, llim=1 << 28,
               pgain=lg, pshift=ls, plim=1 << 27)
    await load(dut, secs, cfg)
    model = lm.ChanEngine(secs, **cfg)
    xs = [int(8e6 * math.sin(2 * math.pi * n / 40)) for n in range(200)]
    mism, outs, _ = await run(dut, model, xs)
    lins, pars = [o[1] for o in outs], [o[2] for o in outs]
    dut._log.info(f"clamps: lin {min(lins)}..{max(lins)} (limit {1 << 28}), par up to {max(pars)} (limit {1 << 27}); {mism} mismatches")
    assert mism == 0 and max(lins) == 1 << 28 and min(lins) == -(1 << 28) and max(pars) == 1 << 27
