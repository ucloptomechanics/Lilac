"""Regression tests from the review: a commit must not disturb channels that
were not rewritten; the direct outputs clamp and never wrap."""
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

M = lambda v, b: v & ((1 << b) - 1)


async def start(dut):
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    await ClockCycles(dut.clk_i, 5)
    dut.rstn_i.value = 1
    await ClockCycles(dut.clk_i, 3)
    return bus


async def lin_amplitude(dut, ch, f, amp, n=32 * 1500):
    vals = []
    for t in range(n):
        dut.adc_a_i.value = M(round(amp * math.sin(2 * math.pi * f * t / lm.FS)), 14)
        await FallingEdge(dut.clk_i)
        if t > n // 2 and t % 32 == 0:
            vals.append(dut.g_ch[ch].u_ch.lin.value.to_signed() / 2 ** 31)
    return (max(vals) - min(vals)) / 2


@cocotb.test()
async def commit_leaves_other_channels_alone(dut):
    bus = await start(dut)
    rec = lb.RecordingRegs(); b = lb.LevfbBoard(rec)
    b.set_mode("direct"); b.outputs(True)
    b.configure_channel(0, 120e3, linear_gain=1e-4, phase_deg=0); b.route(0, lin=(1.0, 0.0)); b.commit()
    for off, v in rec.log:
        await bus.write(off, v)
    a_before = await lin_amplitude(dut, 0, 30e3, 2000)        # 30 kHz is far outside the 120 kHz band-pass
    # one commit at a time: an even number of bank swaps would hide a channel
    # that wrongly swaps back to stale coefficients
    for rep in range(3):
        n0 = len(rec.log)
        b.configure_channel(1 + rep, 60e3, linear_gain=1e-4); b.commit()
        for off, v in rec.log[n0:]:
            await bus.write(off, v)
        a_after = await lin_amplitude(dut, 0, 30e3, 2000)
        dut._log.info(f"after configuring channel {1 + rep} and committing: channel 0's response at 30 kHz "
                      f"{a_after:.4f} (was {a_before:.4f}; unfiltered would be 0.2000)")
        assert abs(a_after - a_before) < 0.1 * a_before + 1e-4


@cocotb.test()
async def direct_outputs_clamp(dut):
    bus = await start(dut)
    rec = lb.RecordingRegs(); b = lb.LevfbBoard(rec)
    b.set_mode("direct"); b.outputs(True)
    b.configure_channel(0, 120e3, linear_gain=5e-3, phase_deg=0, linear_limit=0.999)   # saturates the limit
    b.route(0, lin=(1.9, 0.0)); b.set_dc(0.9, 0.0); b.set_test_tone(50e3, 0.9); b.commit()
    for off, v in rec.log:
        await bus.write(off, v)
    # every output sample must equal the clamped sum of S1, the tone and the DC level
    dc = round(0.9 * 8191)
    n, wrong, worst, prev, prev2 = 32 * 1200, 0, None, None, None
    hi = lo = 0
    for t in range(n):
        dut.adc_a_i.value = M(round(4000 * math.sin(2 * math.pi * 120e3 * t / lm.FS)), 14)
        await FallingEdge(dut.clk_i)
        if t > n // 2:
            v = dut.dac_a_o.value.to_signed()
            if prev2 is not None and v != prev2:
                wrong += 1
                worst = worst or (v, prev2)
            hi, lo = max(hi, v), min(lo, v)
        # the output register takes this clock's S1 + tone at the next edge, and the limit stage
        # (LIM1, here the full range) passes it on one edge later
        prev2, prev = prev, lm.direct_out(dut.s1.value.to_signed(), dc, dut.tone.value.to_signed())
    dut._log.info(f"OUT1 overdriven with a +0.9 DC level: range {lo} .. {hi}; {wrong} samples differ from the "
                  f"clamped sum" + (f" (first: got {worst[0]}, expected {worst[1]})" if worst else ""))
    assert wrong == 0 and hi == 8191


@cocotb.test()
async def output_limits(dut):
    """LIM1 = 0 V to +0.5 V: OUT1 never leaves that range, and inside it follows the sum unchanged;
    OUT2, left at the full range, is untouched."""
    bus = await start(dut)
    rec = lb.RecordingRegs(); b = lb.LevfbBoard(rec)
    b.set_mode("direct"); b.outputs(True)
    b.configure_channel(0, 120e3, linear_gain=5e-3, phase_deg=0, linear_limit=0.999)
    b.route(0, lin=(1.0, 1.0)); b.set_dc(0.2, 0.0); b.set_test_tone(50e3, 0.3)
    b.set_limits((0.0, 0.5), (-1.0, 1.0)); b.commit()
    for off, v in rec.log:
        await bus.write(off, v)
    lo_c, hi_c = 0, round(0.5 * 8191)
    dc = round(0.2 * 8191)
    n, wrong, prev, prev2 = 32 * 600, 0, None, None
    seen = []
    for t in range(n):
        dut.adc_a_i.value = M(round(4000 * math.sin(2 * math.pi * 120e3 * t / lm.FS)), 14)
        await FallingEdge(dut.clk_i)
        if t > n // 2:
            v = dut.dac_a_o.value.to_signed(); seen.append(v)
            if prev2 is not None and v != max(lo_c, min(hi_c, prev2)):
                wrong += 1
        prev2, prev = prev, lm.direct_out(dut.s1.value.to_signed(), dc, dut.tone.value.to_signed())
    rd = await bus.read(rg.LIM1)
    dut._log.info(f"OUT1 limited to {lo_c}..{hi_c}: range {min(seen)} .. {max(seen)}; {wrong} samples differ; LIM1 reads {rd:#010x}")
    assert min(seen) == lo_c and max(seen) == hi_c and wrong == 0
    assert (await bus.read(rg.NCH_REG)) >> 10 & 1 == 1
