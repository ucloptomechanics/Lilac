"""bq_engine.v: bit-exact against the model, and the designed responses."""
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


@cocotb.test()
async def bit_exact_and_response(dut):
    cocotb.start_soon(Clock(dut.clk, 8, unit="ns").start())
    secs = [lm.bandpass(100e3, 2.0), lm.notch(300e3, 5), lm.allpass(100e3), lm.lowpass(600e3)]
    for k, v in dict(rst=1, start=0, x_in=0, coef_we=0, coef_sec=0, coef_idx=0, coef_data=0, commit=0).items():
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
    model = lm.BqEngine(secs)
    rng = random.Random(3)
    tones = [(100e3, 3e6), (300e3, 3e6), (30e3, 1e6)]
    N, mism, outs = 6000, 0, []
    for n in range(N):
        x = round(sum(a * math.sin(2 * math.pi * f * n / lm.FS_CH) for f, a in tones) + rng.gauss(0, 2e4))
        dut.x_in.value = M(x, 25)
        dut.start.value = 1
        await FallingEdge(dut.clk)
        dut.start.value = 0
        exp = model.step(x)
        for _ in range(lm.DIV - 1):
            await FallingEdge(dut.clk)
            if int(dut.done.value):
                break
        assert int(dut.done.value), "done did not come within the sample"
        t = int(dut.taps.value)
        got = [signed(t >> (25 * k), 25) for k in range(NSEC + 1)]
        if got != exp:
            if mism < 3:
                dut._log.error(f"sample {n}: got {got}, expected {exp}")
            mism += 1
        outs.append(got)
        for _ in range(lm.DIV - 2 - (5 * NSEC + 1)):          # rest of the 32-clock sample
            await FallingEdge(dut.clk)
    dut._log.info(f"{N} samples, {mism} mismatches against the model")
    assert mism == 0

    def amp(seq, f):                  # Hann window: no leakage between the tones
        n = len(seq)
        w = [0.5 - 0.5 * math.cos(2 * math.pi * k / n) for k in range(n)]
        z = sum(v * wk * cmath.exp(-2j * math.pi * f * k / lm.FS_CH) for k, (v, wk) in enumerate(zip(seq, w)))
        return 2 * z / sum(w)
    tail = outs[2000:]
    for f, a in tones:
        h = 1.0
        for c in secs:
            h *= lm.response(c, f)
        z_in = amp([o[0] for o in tail], f)
        z_out = amp([o[4] for o in tail], f)
        dut._log.info(f"{f / 1e3:g} kHz: |out/in| {abs(z_out / z_in):.4f} (design {abs(h):.4f}), "
                      f"phase {math.degrees(cmath.phase(z_out / z_in)):+.2f} deg (design {math.degrees(cmath.phase(h)):+.2f})")
        assert abs(abs(z_out / z_in) - abs(h)) < 0.01 + 0.01 * abs(h)
