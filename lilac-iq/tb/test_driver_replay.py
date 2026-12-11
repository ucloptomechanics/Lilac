"""The board driver's register writes, replayed into fb_core: gains and phase
in physical units come out as specified."""
import cmath, math, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ClockCycles

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "model")); sys.path.insert(0, str(ROOT / "board"))
import levfb_model as lm  # noqa: E402
import levfb_regs as rg  # noqa: E402
import levfb_board as lb  # noqa: E402
from test_fb_core import Bus  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)


@cocotb.test()
async def driver_units(dut):
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    await ClockCycles(dut.clk_i, 5)
    dut.rstn_i.value = 1
    await ClockCycles(dut.clk_i, 3)
    f0, A, g, phi, k = 120e3, 2000, 1.5e-4, -60.0, 4e-8
    rec = lb.RecordingRegs()
    b = lb.LevfbBoard(rec)
    b.set_mode("direct"); b.outputs(True)
    b.configure_channel(0, f0, input=1, q=2.0, linear_gain=g, phase_deg=phi)
    b.configure_channel(1, f0, input=1, q=2.0, parametric_gain=k)
    b.route(0, lin=(1.0, 0.0))
    b.commit()
    for off, v in rec.log:
        await bus.write(off, v)
    n = 32 * 3000
    lin, par, out1, ain = [], [], [], []
    t_done = None
    for t in range(n):
        x = round(A * math.sin(2 * math.pi * f0 * t / lm.FS))
        dut.adc_a_i.value = M(x, 14)
        if int(dut.div.value) == 31:
            t_window = t                          # this clock's sample closes the window
        await FallingEdge(dut.clk_i)
        if int(dut.g_ch[0].u_ch.done.value) and t > n // 3:
            # stamp with the centre of the window the output was computed from
            lin.append(dut.g_ch[0].u_ch.lin.value.to_signed() / 2 ** 31)
            par.append(dut.g_ch[1].u_ch.par.value.to_signed() / 2 ** 31)
            ain.append(t_window - 15.5)
            t_done = t - t_window
        if t > n // 3 and t % 32 == 0:
            out1.append((t, dut.dac_a_o.value.to_signed()))

    def tone(vals, f, times=None):
        times = times or ain
        m = len(vals)
        w = [0.5 - 0.5 * math.cos(2 * math.pi * i / m) for i in range(m)]
        z = sum(v * wi * cmath.exp(-2j * math.pi * f * t / lm.FS) for v, wi, t in zip(vals, w, times))
        return 2 * z / sum(w)
    zl, zp = tone(lin, f0), tone(par, 2 * f0)
    zo = tone([v for _, v in out1], f0, [t for t, _ in out1])
    # phase relative to the input sin(w t) (that tone is -1j in this convention)
    ph = math.degrees(cmath.phase(zl / -1j))
    expected_ph = phi
    latency = 15.5 + t_done + 1
    dut._log.info(f"linear: {abs(zl):.5f} of full scale (expected g A = {g * A:.5f}), phase {ph:+.2f} deg "
                  f"(set {phi:+.0f}); processing delay from the window centre to the output "
                  f"{latency:.1f} clocks ({latency / lm.FS * 1e9:.0f} ns)")
    dut._log.info(f"OUT1: {abs(zo):.1f} LSB (expected {g * A * 8191:.1f})")
    dut._log.info(f"parametric at 2 f0: {abs(zp):.6f} of full scale (expected k A^2 / 2 = {k * A * A / 2:.6f})")
    assert abs(abs(zl) / (g * A) - 1) < 0.02
    assert abs(((ph - expected_ph + 180) % 360) - 180) < 3
    assert abs(abs(zo) / (g * A * 8191) - 1) < 0.02
    assert abs(abs(zp) / (k * A * A / 2) - 1) < 0.03
