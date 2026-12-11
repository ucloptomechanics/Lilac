"""Run the cocotb tests with Icarus. Usage: python3 tb/run_tests.py [name ...]"""
import os, sys, pathlib, subprocess
ROOT = pathlib.Path(__file__).resolve().parent.parent
TESTS = {"bq_engine": ("bq_engine", "test_bq_engine", ["bq_engine.v"], {}),
         "chan_engine": ("chan_engine", "test_chan_engine", ["chan_engine.v"], {}),
         "fb_channel": ("fb_channel", "test_fb_channel", ["fb_channel.v", "chan_engine.v"], {}),
         "fb_core": ("fb_core", "test_fb_core", ["fb_core.v", "fb_channel.v", "chan_engine.v", "iq_out.v",
                                                  "sincos.v", "sin_rom.v", "capture.v", "sfifo.v",
                                                  "sync_unit.v"], {}),
         "review": ("fb_core", "test_review", ["fb_core.v", "fb_channel.v", "chan_engine.v",
                    "iq_out.v", "sincos.v", "sin_rom.v", "capture.v", "sfifo.v", "sync_unit.v"], {}),
         "timing": ("fb_core", "test_timing", ["fb_core.v", "fb_channel.v", "chan_engine.v",
                    "iq_out.v", "sincos.v", "sin_rom.v", "capture.v", "sfifo.v", "sync_unit.v"], {}),
         "driver_replay": ("fb_core", "test_driver_replay", ["fb_core.v", "fb_channel.v", "chan_engine.v",
                           "iq_out.v", "sincos.v", "sin_rom.v", "capture.v", "sfifo.v", "sync_unit.v"], {}),
         "six_channels": ("fb_core", "test_six_channels", ["fb_core.v", "fb_channel.v", "chan_engine.v",
                           "iq_out.v", "sincos.v", "sin_rom.v", "capture.v", "sfifo.v", "sync_unit.v"], {"NCH": 6})}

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
