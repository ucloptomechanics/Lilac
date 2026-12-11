"""fb_core.v: channels, mixer and outputs through the register bus."""
import math, random, sys, pathlib
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, ClockCycles

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "model"))
import levfb_model as lm  # noqa: E402
import levfb_regs as rg  # noqa: E402

M = lambda v, b: v & ((1 << b) - 1)


class Bus:
    def __init__(self, dut):
        self.d = dut
        dut.sys_wen.value = 0; dut.sys_ren.value = 0; dut.sys_addr.value = 0; dut.sys_wdata.value = 0

    async def write(self, addr, data):
        d = self.d
        d.sys_addr.value = addr; d.sys_wdata.value = data & 0xFFFFFFFF; d.sys_wen.value = 1
        await RisingEdge(d.clk_i); await FallingEdge(d.clk_i)
        d.sys_wen.value = 0

    async def read(self, addr):
        d = self.d
        d.sys_addr.value = addr; d.sys_ren.value = 1
        await RisingEdge(d.clk_i); await FallingEdge(d.clk_i)
        d.sys_ren.value = 0
        await RisingEdge(d.clk_i); await FallingEdge(d.clk_i)
        return int(d.sys_rdata.value)


def signed(v, b):
    v &= (1 << b) - 1
    return v - (1 << b) if v >> (b - 1) else v


@cocotb.test()
async def mixer_and_outputs(dut):
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    await ClockCycles(dut.clk_i, 5)
    dut.rstn_i.value = 1
    await ClockCycles(dut.clk_i, 3)
    assert await bus.read(rg.ID) == rg.ID_VALUE
    f0, f1 = 120e3, 80e3
    def iqcfg(f, bw, two, phi, psi):
        fc = bw / 2 if not two else bw / (2 * 0.6436)
        return dict(fw=lm.iq_fw(f), phi=lm.iq_phase_word(phi), psi=lm.iq_phase_word(psi),
                    k1=lm.iq_k(fc), k2=lm.iq_k(fc), two=two)
    chans = {
        0: dict(sel=0, iq=iqcfg(f0, f0 / 2, True, -90.0, -90.0),
                lgain=lm.gain_words(2.0 ** 6), pgain=(0, 0), w=(1.0, 0, 0, 0)),
        1: dict(sel=1, iq=iqcfg(f1, f1 / 3, True, 0.0, -90.0),
                lgain=(0, 0), pgain=lm.gain_words(-2.0 ** 7), w=(0, 0, 0, 0.5)),
        2: dict(sel=0, iq=iqcfg(20e3, 8e3, False, 30.0, 0.0),
                lgain=lm.gain_words(2.0 ** 5), pgain=(0, 0), w=(-0.25, 0, 0.75, 0)),
    }
    models, W = {}, {k: [] for k in ("w1l", "w1p", "w2l", "w2p")}
    for k in range(rg.NCH):
        c = chans.get(k, dict(sel=0, iq=iqcfg(50e3, 5e3, True, 0.0, 0.0), lgain=(0, 0), pgain=(0, 0), w=(0, 0, 0, 0)))
        await bus.write(rg.ch(k, rg.CH_CFG), c["sel"])
        await bus.write(rg.ch(k, rg.CH_LGAIN), M(c["lgain"][0], 25)); await bus.write(rg.ch(k, rg.CH_LSHIFT), c["lgain"][1])
        await bus.write(rg.ch(k, rg.CH_LLIM), (1 << 31) - 1)
        await bus.write(rg.ch(k, rg.CH_PGAIN), M(c["pgain"][0], 25)); await bus.write(rg.ch(k, rg.CH_PSHIFT), c["pgain"][1])
        await bus.write(rg.ch(k, rg.CH_PLIM), (1 << 31) - 1)
        for name, off, w in zip(("w1l", "w1p", "w2l", "w2p"), (rg.CH_W1L, rg.CH_W1P, rg.CH_W2L, rg.CH_W2P), c["w"]):
            await bus.write(rg.ch(k, off), rg.weight_word(w))
            W[name].append(signed(rg.weight_word(w), 18))
        q = c["iq"]
        for off, v in ((rg.IQ_FW, q["fw"]), (rg.IQ_PHI, q["phi"]), (rg.IQ_PSI, q["psi"]), (rg.IQ_K1, q["k1"]),
                       (rg.IQ_K2, q["k2"]), (rg.IQ_TWO, int(q["two"]))):
            await bus.write(rg.iq(k, off), v)
        models[k] = lm.IqChannel(sel=c["sel"], lgain=c["lgain"][0], lshift=c["lgain"][1],
                                 pgain=c["pgain"][0], pshift=c["pgain"][1], **q)
    await bus.write(rg.DC1, M(100, 14)); await bus.write(rg.DC2, M(-50, 14))
    # the model starts from the next tick: align to the core's sample counter
    while int(dut.div.value) != 31:
        await FallingEdge(dut.clk_i)
    await bus.write(rg.CTRL, 0b10 | (1 << 8))            # direct mode, outputs on, commit
    await FallingEdge(dut.clk_i)
    rng = random.Random(2)
    mism, s_hist = 0, []
    exp_s = []
    synced = False
    for t in range(32 * 1200):
        a1 = max(-8192, min(8191, round(3000 * math.sin(2 * math.pi * f0 * t / lm.FS)
                                        + 1500 * math.sin(2 * math.pi * 20e3 * t / lm.FS) + rng.gauss(0, 20))))
        a2 = max(-8192, min(8191, round(2500 * math.sin(2 * math.pi * f1 * t / lm.FS) + rng.gauss(0, 20))))
        dut.adc_a_i.value = M(a1, 14); dut.adc_b_i.value = M(a2, 14)
        tick = int(dut.div.value) == 31
        if tick and not synced:                             # the engines' oscillator state, as the run starts
            for k in range(rg.NCH):
                e = dut.g_ch[k].u_ch.u_eng
                models[k].eng.th = int(e.th.value)
                models[k].eng.nx = tuple(int(getattr(e, n).value.to_signed()) for n in
                                         ("nx_c0", "nx_s0", "nx_c1", "nx_s1", "nx_c2", "nx_s2"))
            synced = True
        outs = [models[k].clock(a1, a2, tick) for k in range(rg.NCH)]
        if tick:
            if all(o is not None for o in outs):
                exp_s.append(lm.mix([o[0] for o in outs], [o[1] for o in outs], **W))
        prev = (dut.s1.value.to_signed(), dut.s2.value.to_signed())
        await FallingEdge(dut.clk_i)
        cur = (dut.s1.value.to_signed(), dut.s2.value.to_signed())
        if cur != prev or (t % 32 == 30 and False):
            s_hist.append(cur)
    # compare the sequence of mixer results (skip zero start-up values)
    got, exp_nz = s_hist, exp_s[1:]
    # the model and the core may start one sample apart: find the alignment either way
    pairs = [(g0, e0) for g0 in range(4) for e0 in range(4) if got[g0:g0 + 20] == exp_nz[e0:e0 + 20]]
    assert pairs, f"no alignment: got {got[:3]}, expected {exp_nz[:3]}"
    g0, e0 = pairs[0]
    n = min(len(got) - g0, len(exp_nz) - e0) - 2
    mism = sum(1 for g, e in zip(got[g0:g0 + n], exp_nz[e0:e0 + n]) if g != e)
    dut._log.info(f"mixer: {n} samples, {mism} mismatches")
    assert mism == 0 and n > 1000
    # direct outputs follow S1, S2 exactly
    s1, s2 = dut.s1.value.to_signed(), dut.s2.value.to_signed()
    await ClockCycles(dut.clk_i, 2)
    d1, d2 = dut.dac_a_o.value.to_signed(), dut.dac_b_o.value.to_signed()
    if (dut.s1.value.to_signed(), dut.s2.value.to_signed()) == (s1, s2):
        assert (d1, d2) == (lm.direct_out(s1, 100), lm.direct_out(s2, -50)), ((d1, d2), (s1, s2))
        dut._log.info(f"direct outputs: OUT1 {d1}, OUT2 {d2} from S1 {s1 / 2**31:+.4f}, S2 {s2 / 2**31:+.4f}")

    # IQ mode: theta = phase0 + S1 (+ tone), amplitude = A0 (1 + S2)
    await bus.write(rg.A0, 20000); await bus.write(rg.PHASE0, 1 << 29)
    await bus.write(rg.CTRL, 0b11)
    await ClockCycles(dut.clk_i, 40)
    for _ in range(5):                       # several fresh mixer results, checked every time
        prev = dut.s1.value.to_signed()
        while dut.s1.value.to_signed() == prev:
            await FallingEdge(dut.clk_i)
        s1, s2 = dut.s1.value.to_signed(), dut.s2.value.to_signed()
        await ClockCycles(dut.clk_i, 2)      # theta is registered from S1 (one clock)
        th = int(dut.theta.value)
        await ClockCycles(dut.clk_i, 2)      # amp takes three stages from S2
        amp = int(dut.amp.value)
        exp_th = ((1 << 29) + s1) & 0xFFFFFFFF
        exp_amp = max(0, min(65535, (20000 * (65536 + (s2 >> 15))) >> 16))
        assert th == exp_th and amp == exp_amp, (hex(th), hex(exp_th), amp, exp_amp)
    dut._log.info(f"IQ: theta {th:#010x} (expected {exp_th:#010x}), amplitude {amp} (expected {exp_amp}), "
                  "5 samples checked")

    # test tone on OUT1 in direct mode: amplitude
    for k in range(rg.NCH):
        for off in (rg.CH_W1L, rg.CH_W1P, rg.CH_W2L, rg.CH_W2P):
            await bus.write(rg.ch(k, off), 0)
    await bus.write(rg.DC1, 0)
    await bus.write(rg.TT_FW, rg.freq_word(50e3)); await bus.write(rg.TT_AMP, int(0.25 * 2 ** 24))
    await bus.write(rg.CTRL, 0b10)
    await ClockCycles(dut.clk_i, 200)
    vals = []
    for _ in range(2500):
        await FallingEdge(dut.clk_i)
        vals.append(dut.dac_a_o.value.to_signed())
    amp_tone = (max(vals) - min(vals)) / 2
    dut._log.info(f"test tone on OUT1: amplitude {amp_tone:.0f} LSB (expected {0.25 * 8192:.0f})")
    assert abs(amp_tone - 0.25 * 8192) <= 2



@cocotb.test()
async def capture_fast_and_streams(dut):
    """IN1/IN2 traces and channel-output streams reach memory, exactly."""
    import struct
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = M(1000, 14); dut.adc_b_i.value = M(-500, 14)
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    mem = {}

    async def axi():                       # 16-word bursts; the first word carries the address
        beat, addr = 0, 0
        while True:
            await RisingEdge(dut.clk_i)
            if int(dut.m_wvalid.value) and int(dut.m_wrdy.value):
                if beat == 0:
                    addr = int(dut.m_waddr.value)
                mem[addr + 8 * beat] = int(dut.m_wdata.value)
                beat = (beat + 1) % 16
    cocotb.start_soon(axi())
    await ClockCycles(dut.clk_i, 5)
    dut.rstn_i.value = 1
    await ClockCycles(dut.clk_i, 3)
    lg, ls = lm.gain_words(2.0 ** 6)
    await bus.write(rg.ch(0, rg.CH_CFG), 0)                    # IN1; an IQ channel at f0 = 0, low-pass wide open:
    for off, v in ((rg.IQ_FW, 0), (rg.IQ_PHI, 0), (rg.IQ_PSI, 0), (rg.IQ_K1, (1 << 24) - 1), (rg.IQ_TWO, 0)):
        await bus.write(rg.iq(0, off), v)                       # a constant input passes (at a gain the model gives)
    await bus.write(rg.ch(0, rg.CH_LGAIN), M(lg, 25)); await bus.write(rg.ch(0, rg.CH_LSHIFT), ls)
    await bus.write(rg.ch(0, rg.CH_LLIM), (1 << 31) - 1)
    base, nf, ns = 0x02000000, 64, 8
    for addr, v in ((rg.CAP_BASE, base), (rg.CAP_NFAST, nf), (rg.CAP_NSTREAM, ns), (rg.CAP_DEC, 62),
                    (rg.CAP_SHIFT, 4), (rg.CAP_SRC, 0 | 1 << 2 | 0 << 4 | 1 << 8 | 1 << rg.STR_IQ_BIT), (rg.STR_DEC, 2),
                    (rg.TT_FW, rg.freq_word(1e6)), (rg.TT_AMP, 1 << 20)):
        await bus.write(addr, v)
    await ClockCycles(dut.clk_i, 200)
    await bus.write(rg.CAP_CTRL, 1)
    # restarted at the start: 60 clocks later the accumulator holds about 60
    # increments (no wrap within that time at 1 MHz); without a restart it
    # would hold whatever it had reached in the 200+ clocks before
    await ClockCycles(dut.clk_i, 60)
    fw = rg.freq_word(1e6)
    n_inc = int(dut.tt_acc.value) / fw
    tone_restart_seen = 56 <= n_inc <= 64
    dut._log.info(f"test tone: {n_inc:.1f} increments 60 clocks after the capture start")
    for _ in range(5000):
        await ClockCycles(dut.clk_i, 10)
        if (await bus.read(rg.CAP_STATUS)) & 2:
            break
    st = await bus.read(rg.CAP_STATUS)
    nfc, nsc = await bus.read(rg.CAP_FAST_CNT), await bus.read(rg.CAP_STREAM_CNT)
    assert st & 2 and not st & 0b1100, f"status {st:#x}"
    # fast: two (a, b) 16-bit pairs per 64-bit word
    fast = []
    for i in range(nf // 2):
        w = mem.get(base + 8 * i, None)
        assert w is not None, f"fast word {i} missing"
        a0, b0, a1, b1 = struct.unpack("<hhhh", struct.pack("<Q", w))
        fast += [(a0, b0), (a1, b1)]
    exp_a, exp_b = (1000 * 62) >> 4, (-500 * 62) >> 4
    assert all(f == (exp_a, exp_b) for f in fast[1:]), fast[:4]
    # streams: 8 x 32-bit words per sample after the fast traces
    x = (1000 * 32) << 5
    eng = lm.IqEngine(fw=0, phi=0, psi=0, k1=(1 << 24) - 1, k2=0, two=False, lgain=lg, lshift=ls)
    for _ in range(20):                                         # its steady output for this constant input
        lin_exp, _, ui_exp, uq_exp, _ = eng.step(x)
    sbase = base + 4 * nf
    words = []
    for i in range(ns * 4):
        w = mem[sbase + 8 * i]
        words += [w & 0xFFFFFFFF, w >> 32]
    samples = [words[8 * j: 8 * j + 8] for j in range(ns)]
    z1i = [signed(sm[0], 32) for sm in samples]
    z2i = [signed(sm[2], 32) for sm in samples]                 # I, Q of channel 0 (the stream-IQ bit)
    z2q = [signed(sm[3], 32) for sm in samples]
    counts = [sm[5] for sm in samples]
    dut._log.info(f"capture: {nfc} fast samples ({fast[1]}, expected {(exp_a, exp_b)}), {nsc} stream samples; "
                  f"lin_0 >> 8 = {z1i[-1]} (expected {lin_exp >> 8}); stream counts {counts[:4]}; "
                  f"tone restarted: {tone_restart_seen}")
    assert nfc == nf and nsc == ns
    assert all(v == lin_exp >> 8 for v in z1i[1:])
    dut._log.info(f"stream I, Q of channel 0: {z2i[-1]}, {z2q[-1]} (expected {ui_exp >> 1}, {uq_exp >> 1})")
    assert all(v == ui_exp >> 1 for v in z2i[1:]) and all(v == uq_exp >> 1 for v in z2q[1:])
    assert counts == list(range(counts[0], counts[0] + ns))
    assert tone_restart_seen


@cocotb.test()
async def tone_free_through_captures(dut):
    """CTRL bit 2: without it the test tone restarts at phase 0 with each capture (the
    calibration knows its phase); with it the tone runs on smoothly (a tone set by hand)."""
    cocotb.start_soon(Clock(dut.clk_i, 8, unit="ns").start())
    dut.rstn_i.value = 0; dut.adc_a_i.value = 0; dut.adc_b_i.value = 0
    dut.trig_i.value = 0; dut.m_wrdy.value = 1; dut.m_werr.value = 0
    bus = Bus(dut)
    await ClockCycles(dut.clk_i, 5); dut.rstn_i.value = 1; await ClockCycles(dut.clk_i, 3)

    async def largest_step(ctrl):
        await bus.write(rg.CTRL, ctrl)
        await bus.write(rg.TT_FW, rg.freq_word(50e3)); await bus.write(rg.TT_AMP, round(0.5 * 2 ** 24))
        await bus.write(rg.CAP_NFAST, 64); await bus.write(rg.CAP_NSTREAM, 0); await bus.write(rg.CAP_DEC, 1)
        await ClockCycles(dut.clk_i, 700)
        await bus.write(rg.CAP_CTRL, 1)
        v = []
        for _ in range(200):
            await FallingEdge(dut.clk_i); v.append(dut.dac_a_o.value.to_signed())
        return max(abs(b - a) for a, b in zip(v, v[1:]))

    smooth = 2 * math.pi * 50e3 / 125e6 * 0.5 * 8192          # the tone's own largest step, ~10 LSB
    j_restart, j_free = await largest_step(0b010), await largest_step(0b110)
    rd = await bus.read(rg.CTRL)
    dut._log.info(f"tone at a capture start: largest step {j_restart} LSB restarting, {j_free} LSB free "
                  f"(the tone alone {smooth:.0f}); CTRL reads {rd:#x}")
    assert j_restart > 5 * smooth and j_free <= smooth + 2 and rd & 0b111 == 0b110
