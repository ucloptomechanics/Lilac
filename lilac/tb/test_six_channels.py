"""A build with 6 channels (Z20): it says so, and the driver drives channel 5 (the sixth) like any other."""
import sys, pathlib, os, math
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge
ROOT = pathlib.Path(__file__).resolve().parent.parent; sys.path.insert(0, str(ROOT / "model")); sys.path.insert(0, str(ROOT / "tb")); sys.path.insert(0, str(ROOT / "board"))
import levfb_regs as rg
import levfb_board as lb
from test_fb_core import Bus

@cocotb.test()
async def nch6(dut):
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0; dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut); await ClockCycles(dut.clk_i, 5); dut.rstn_i.value = 1; await ClockCycles(dut.clk_i, 3)
    v = await bus.read(rg.NCH_REG); dut._log.info(f"NCH_REG {v:#x}"); assert v & 0xF == 6
    # the driver, as on a 6-channel board: channel 5 at 100 kHz, linear gain on OUT1
    regs = lb.RecordingRegs(); regs.v[rg.NCH_REG] = 6
    b = lb.LevfbBoard(regs); assert b.NCH == 6
    b.configure_channel(5, 100e3, linear_gain=1.0, phase_deg=0); b.route(5, lin=(1.0, 0.0)); b.commit(); b.outputs(True)
    for off, val in regs.log:
        await bus.write(off, val)
    # a 100 kHz tone on IN1: OUT1 must follow it through channel 5
    peak = 0
    for n in range(30000):
        dut.adc_a_i.value = int(2000 * math.sin(2 * math.pi * 100e3 * n / 125e6)) & 0x3FFF
        await FallingEdge(dut.clk_i)
        if n > 20000: peak = max(peak, abs(dut.dac_a_o.value.to_signed()))
    dut._log.info(f"OUT1 peak through channel 5: {peak} LSB (IN1 2000 LSB, gain 1)")
    assert peak > 500
