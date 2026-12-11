"""iq_channel.v (front end + iq_engine.v) against the bit-exact model IqEngine:
every sample's lin, par, I and Q, for one and two low-pass stages, both inputs,
linear and parametric gains, and a case driven into saturation."""
import math, random, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)


NT_NAMES = ("z1r", "z1i", "w1r", "w1i", "z2r", "z2i", "w2r", "w2i")


async def run_case(dut, name, sel, f0, bw, kind, phi, psi, lgain, pgain, amp, n_samp, seed, notches=()):
    lg, ls = lm.gain_words(lgain)
    pg, ps = lm.gain_words(pgain) if pgain else (0, 0)
    mode, k1, k2 = lm.iq_design_lowpass(bw, kind)
    nt = []
    for fn in notches:
        nt += lm.iq_notch_words(fn - f0, 2e3)
    nt += [0] * (8 - len(nt))
    cfg = dict(fw=lm.iq_fw(f0), phi=lm.iq_phase_word(phi), psi=lm.iq_phase_word(psi), k1=k1, k2=k2, mode=mode,
               notches=tuple(nt), lgain=lg, lshift=ls, llim=(1 << 30), pgain=pg, pshift=ps, plim=(1 << 29))
    for k, v in dict(rst=1, tick=0, adc1=0, adc2=0, sel=sel, fw=cfg["fw"], phi=cfg["phi"], psi=cfg["psi"],
                     k1=k1, k2=k2, mode=mode, lgain=M(lg, 25), pgain=M(pg, 25),
                     lshift=ls, pshift=ps, llim=cfg["llim"], plim=cfg["plim"]).items():
        getattr(dut, k).value = v
    for nm, v in zip(NT_NAMES, nt):
        getattr(dut, nm).value = M(v, 25)
    for _ in range(4):
        await FallingEdge(dut.clk)
    dut.rst.value = 0
    eng = lm.IqEngine(**cfg)
    rng = random.Random(seed)
    acc, exp, got = 0, [], []
    for t in range(32 * n_samp):
        a1 = round(amp * math.sin(2 * math.pi * f0 * t / lm.FS) + 0.3 * amp * math.sin(2 * math.pi * 1.3 * f0 * t / lm.FS)
                   + rng.gauss(0, 40))
        a2 = round(0.8 * amp * math.cos(2 * math.pi * 1.02 * f0 * t / lm.FS) + rng.gauss(0, 40))
        a1, a2 = max(-8192, min(8191, a1)), max(-8192, min(8191, a2))
        tick = (t % 32) == 31
        dut.adc1.value = M(a1, 14); dut.adc2.value = M(a2, 14); dut.tick.value = int(tick)
        a = a2 if sel else a1
        if tick:
            x = (acc + a) << 5
            acc = 0
            lin, par, ui, uq, _ = eng.step(x)
            exp.append((lin, par, ui, uq))
        else:
            acc += a
        await FallingEdge(dut.clk)
        if int(dut.done.value):
            got.append((dut.lin.value.to_signed(), dut.par.value.to_signed(),
                        dut.i_o.value.to_signed(), dut.q_o.value.to_signed()))
    n = min(len(exp), len(got))
    mism = [i for i in range(n) if exp[i] != got[i]]
    sat_l = sum(1 for g in got if abs(g[0]) == cfg["llim"])
    dut._log.info(f"{name}: {n} samples, {len(mism)} mismatches; |lin| max {max(abs(g[0]) for g in got) / 2**31:.3f}, "
                  f"|par| max {max(abs(g[1]) for g in got) / 2**31:.3f} of full scale; {sat_l} at the linear limit")
    if mism:
        i = mism[0]
        dut._log.info(f"   first at sample {i}: model {exp[i]}, RTL {got[i]}")
    assert n >= n_samp - 2 and not mism


@cocotb.test()
async def iq_channel_vs_model(dut):
    cocotb.start_soon(Clock(dut.clk, 8, unit="ns").start())
    await run_case(dut, "IN1, two stages, phase -60, parametric", 0, 120e3, 12e3, "2", -60.0, -90.0, 2.0 ** 5, 2.0 ** 4, 3000, 1500, 1)
    await run_case(dut, "IN2, one stage, phase +150", 1, 80e3, 6e3, "1", 150.0, 30.0, -2.0 ** 6, -2.0 ** 3, 3500, 1500, 2)
    if int(dut.NOTCH.value) == 0 or int(dut.SVF.value) == 0:
        dut._log.info("a lean build (no notches or no Butterworth/Bessel): the cases using them are skipped")
        return
    await run_case(dut, "IN1, Butterworth, notches at 156 and 84 kHz, parametric", 0, 120e3, 12e3, "butterworth",
                   20.0, -90.0, 2.0 ** 5, 2.0 ** 4, 3000, 1500, 4, notches=(156e3, 84e3))
    await run_case(dut, "IN2, Bessel, one notch at 95 kHz", 1, 80e3, 8e3, "bessel", -100.0, 0.0, 2.0 ** 6, 0, 3500, 1500, 5,
                   notches=(95e3,))
    await run_case(dut, "IN1, two stages and two notches, driven into the limits", 0, 35e3, 20e3, "2", 10.0, -90.0,
                   2.0 ** 9, 2.0 ** 9, 7000, 1200, 3, notches=(50e3, 20e3))
