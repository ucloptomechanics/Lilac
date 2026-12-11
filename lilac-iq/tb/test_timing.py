"""Timing of the two paths that meet at the direct output sum o1 = S1 + tone:
from an ADC sample through a channel and the mixer, and from the test tone's
phase accumulator. Measured with pure delays: an IQ channel with its low-pass wide open."""
import cmath, math, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, ClockCycles

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "model")); sys.path.insert(0, str(ROOT / "board"))
import levfb_model as lm  # noqa: E402
import levfb_regs as rg  # noqa: E402
import levfb_board as lb  # noqa: E402
from test_fb_core import Bus  # noqa: E402
from timing_fit import fit_phase, delay_clocks  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)


def fit_delay(times, vals, f, ref_phase_at):
    """Delay (clocks) of a sampled sine of frequency f against a reference whose
    phase at clock t is ref_phase_at(t)."""
    z = sum(v * cmath.exp(-1j * ref_phase_at(t)) for t, v in zip(times, vals))
    return -cmath.phase(z / -1j) / (2 * math.pi * f) * lm.FS


@cocotb.test()
async def path_delays(dut):
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    await ClockCycles(dut.clk_i, 5)
    dut.rstn_i.value = 1
    await ClockCycles(dut.clk_i, 3)
    rec = lb.RecordingRegs(); b = lb.LevfbBoard(rec)
    b.set_mode("direct"); b.outputs(True)
    # an IQ channel with its low-pass wide open passes any signal at gain 2 and zero phase
    # (the 2 f0 products recombine): a pure-delay path, as identity sections were in levfb
    for off, v in ((rg.IQ_FW, lm.iq_fw(61e3)), (rg.IQ_PHI, 0), (rg.IQ_PSI, 0), (rg.IQ_K1, (1 << 24) - 1),
                   (rg.IQ_TWO, 0)):
        rec.write(rg.iq(0, off), v)
    lg, ls = lm.gain_words(2.0 ** -6)                   # tap (LSB * 1024) -> Q1.31, small
    for off, v in ((rg.ch(0, rg.CH_CFG), 0), (rg.ch(0, rg.CH_LGAIN), M(lg, 25)), (rg.ch(0, rg.CH_LSHIFT), ls),
                   (rg.ch(0, rg.CH_LLIM), (1 << 31) - 1)):
        rec.write(off, v)
    b.route(0, lin=(1.0, 0.0)); b.commit()
    for off, v in rec.log:
        await bus.write(off, v)
    # 1. feedback: ADC sine -> o1 (sampled each clock); the sine's phase is known at every clock
    f = 61e3
    times, vals = [], []
    for t in range(32 * 2500):
        dut.adc_a_i.value = M(round(3000 * math.sin(2 * math.pi * f * t / lm.FS)), 14)
        await FallingEdge(dut.clk_i)
        if t > 32 * 500:
            times.append(t); vals.append(dut.o1.value.to_signed())
    d_fb = delay_clocks(times, vals, 2 * math.pi * f / lm.FS)          # least squares: exact for any window
    # 2. tone: its accumulator's phase -> o1 (feedback off)
    b.route(0)
    b.set_test_tone(f, 0.5)
    for off, v in rec.log[-6:]:
        await bus.write(off, v)
    await ClockCycles(dut.clk_i, 100)
    times, vals, accs = [], [], []
    for t in range(4000):
        await FallingEdge(dut.clk_i)
        times.append(t); vals.append(dut.o1.value.to_signed()); accs.append(int(dut.tt_acc.value))
    ph = {t: 2 * math.pi * a / 2 ** 32 for t, a in zip(times, accs)}
    d_tone = fit_delay(times[10:], vals[10:], f * (rg.freq_word(f) * 125e6 / 2 ** 32) / f,
                       lambda t: ph[t] + 2 * math.pi * rg.freq_word(f) / 2 ** 32 * 0)
    # the accumulator advances fw per clock: convert its phase lag to clocks
    w_clk = 2 * math.pi * rg.freq_word(f) / 2 ** 32
    import numpy as np
    phs = np.unwrap([ph[t] for t in times[10:]])
    d_tone = fit_phase(phs, vals[10:])[1] / w_clk
    dut._log.info(f"ADC sample -> o1 through a channel and the mixer: {d_fb:.2f} clocks ({d_fb * 8:.0f} ns)")
    dut._log.info(f"tone accumulator -> o1: {d_tone:.2f} clocks")
