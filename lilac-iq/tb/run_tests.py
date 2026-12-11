"""Run the cocotb tests with Icarus. Usage: python3 tb/run_tests.py [name ...]"""
import os, sys, pathlib, subprocess
ROOT = pathlib.Path(__file__).resolve().parent.parent
CORE = ["fb_core.v", "iq_channel.v", "iq_engine.v", "iq_out.v", "sincos.v", "sin_rom.v", "capture.v",
        "sfifo.v", "sync_unit.v"]
TESTS = {"iq_channel": ("iq_channel", "test_iq_channel", ["iq_channel.v", "iq_engine.v", "sincos.v", "sin_rom.v"], {}),
         "iq_channel_lean": ("iq_channel", "test_iq_channel", ["iq_channel.v", "iq_engine.v", "sincos.v", "sin_rom.v"],
                             {"NOTCH": 0, "SVF": 0}),
         "fb_core": ("fb_core", "test_fb_core", CORE, {}),
         "review": ("fb_core", "test_review", CORE, {}),
         "timing": ("fb_core", "test_timing", CORE, {}),
         "driver_replay": ("fb_core", "test_driver_replay", CORE, {}),
         "six_channels": ("fb_core", "test_six_channels", CORE, {"NCH": 6})}

def main(names):
    from cocotb_tools.runner import get_runner
    ok = True
    for name in names or TESTS:
        top, module, srcs, params = TESTS[name]
        r = get_runner("icarus")
        r.build(sources=[ROOT / "rtl" / s for s in srcs], hdl_toplevel=top, parameters=params,
                build_dir=ROOT / "sim_build" / name, always=True, timescale=("1ns", "1ps"))
        res = r.test(hdl_toplevel=top, test_module=module, test_dir=ROOT / "tb",
                     build_dir=ROOT / "sim_build" / name)
        import xml.etree.ElementTree as ET
        t = ET.parse(res); fails = len(t.findall(".//failure")) + len(t.findall(".//error"))
        cases = len(t.findall(".//testcase"))
        print(f"{name:14s} {cases - fails}/{cases} passed"); ok &= fails == 0
    sys.exit(0 if ok else 1)

if __name__ == "__main__":
    sys.path.insert(0, str(ROOT / "tb"))
    main(sys.argv[1:])
