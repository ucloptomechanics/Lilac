"""levfb calibration against the simulated particle: the detector sensitivity
and the damping phase, against the simulation's truth (needs numpy, scipy).
Run: python3 board/test_calibrate.py"""
import math, sys, pathlib
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / "model"))
import numpy as np
import levfb_board as lb, sim as S, calibrate as C

FS = 125e6 / 62
for seed, others in ((4, []), (4, [110e3, 35e3]), (5, [110e3, 35e3]), (6, [110e3, 35e3]), (7, [])):
    b = lb.LevfbBoard(lb.RecordingRegs()); b.set_mode("direct"); b.outputs(True)
    p = S.SimParticle(seed=seed)
    cal = C.Calibrator(b, lambda sec, src: (p.inputs(b, int(sec * FS), FS)[src], FS), log=lambda m: None)
    th = cal.thermal(120e3, source=0, mass=p.m, temperature=p.T)
    assert abs(th["det"] / p.modes[0]["det"][0] - 1) < 0.06, th["det"]
    lp = cal.loop(th["f"], source=0, gamma=th["gamma"], others=others)
    d = cal.damp(0, th["f"], lp, extra_damping=4 * th["gamma"])
    best = None
    for ph in np.arange(-180, 180, 1.0):
        b2 = lb.LevfbBoard(lb.RecordingRegs()); b2.set_mode("direct")
        b2.configure_channel(0, th["f"], linear_gain=1e-4, phase_deg=ph); b2.route(0, lin=(1.0, 0.0))
        dg = p._loops(b2)[0][1]
        if best is None or dg > best[0]:
            best = (dg, ph)
    err = (d["phase_deg"] - best[1] + 180) % 360 - 180
    print(f"seed {seed}, neighbours {others or 'none'}: sensitivity {th['det'] / p.modes[0]['det'][0]:.3f} of true; damping phase {d['phase_deg']:+.1f} deg, best {best[1]:+.0f} deg")
    assert abs(err) < 3, err
# the loop step's tone in IQ mode (a fraction of half a turn moves the trap a lot): chosen small
# enough that the mode is driven no harder than its thermal motion, and the phase still right
for seed in (4, 5):
    b = lb.LevfbBoard(lb.RecordingRegs()); b.set_mode("iq"); b.outputs(True)
    p = S.SimParticle(seed=seed)
    cal = C.Calibrator(b, lambda sec, src: (p.inputs(b, int(sec * FS), FS)[src], FS), log=lambda m: None)
    th = cal.thermal(120e3, source=0, mass=p.m, temperature=p.T)
    lp = cal.loop(th["f"], source=0, gamma=th["gamma"], others=[110e3], thermal_rms=math.sqrt(th["area"]))
    b.set_test_tone(th["f"] * 1.05, lp["amplitude"])
    driven = np.max(np.abs(p.tone_response(b, 100000, FS)[0] * p.modes[0]["det"][0])) / math.sqrt(th["area"])
    b.set_test_tone(0, 0)
    d = cal.damp(0, th["f"], lp, extra_damping=4 * th["gamma"])
    best = None
    for ph in np.arange(-180, 180, 1.0):
        b2 = lb.LevfbBoard(lb.RecordingRegs()); b2.set_mode("iq")
        b2.configure_channel(0, th["f"], linear_gain=1e-4, phase_deg=ph); b2.route(0, lin=(1.0, 0.0))
        dg = p._loops(b2)[0][1]
        if best is None or dg > best[0]:
            best = (dg, ph)
    err = (d["phase_deg"] - best[1] + 180) % 360 - 180
    print(f"IQ, seed {seed}: tone amplitude {lp['amplitude']:.2g} (was 0.1), driven {driven:.2f} x thermal; damping phase {d['phase_deg']:+.1f} deg, best {best[1]:+.0f} deg")
    assert driven < 1.0 and abs(err) < 3, (driven, err)
print("all calibration checks passed")
