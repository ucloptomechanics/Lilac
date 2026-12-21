#!/usr/bin/env python3
"""How long the board's processor takes over the live spectrum: run on the board (the service may
stay running; this only reads, and takes a few seconds of processor time).

  python3 tools/bench_spectrum.py                      the spectrum's own work on random data
  python3 tools/bench_spectrum.py --live --key KEY     also the live view's timings from the
                                                       running service (an API key from Access)

Part 1 times the server's own code (the Welch spectrum, and the anti-alias FIR used from 488 kS/s
down) for each Resolution and a range of Time per spectrum, with SciPy's transforms (as the board
uses them) and NumPy's for comparison, against the time the signal itself takes to record. Part 2
asks the running service for live frames and reports its acquire / compute times, as the page's
frame-rate readout does. Paste the output back: it says whether the spectra are worth moving into
the FPGA, or whether the processor keeps up.
"""
import argparse
import json
import os
import platform
import ssl
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
for d in (os.path.join(HERE, "..", "board"), os.path.join(HERE, "..", "model"), "/root/levfbiq", "/root/levfb"):
    if os.path.isdir(d):
        sys.path.insert(0, d)


def timeit(fn, reps=5):
    fn()                                                  # warm up (imports, plans)
    best = []
    for _ in range(reps):
        t = time.perf_counter()
        fn()
        best.append(time.perf_counter() - t)
    best.sort()
    return 1e3 * best[len(best) // 2]                     # the median, ms


def part1():
    import numpy as np
    import levfb_server as ls
    C = ls.Controller
    print(f"{platform.machine()}, {os.cpu_count()} cores, Python {platform.python_version()}, NumPy {np.__version__}", end="")
    try:
        import scipy
        print(f", SciPy {scipy.__version__}")
    except ImportError:
        print(", no SciPy (NumPy's transforms, in double precision)")
    try:
        cpu = [ln.split(":")[1].strip() for ln in open("/proc/cpuinfo") if ln.lower().startswith(("model name", "processor\t: arm", "hardware"))]
        print("processor:", cpu[0] if cpu else "?")
    except OSError:
        pass
    rng = np.random.default_rng(1)
    print("\nThe spectrum (Welch, Hann) per frame, against the time the signal takes:")
    print(f"{'rate':>10} {'resolution':>10} {'signal ms':>10} {'segments':>8} {'compute ms':>11} {'numpy ms':>9} {'share':>6}")
    for fs, label in ((1.953e6, "1.95 MS/s"), (488e3, "488 kS/s")):
        for res in (4096, 16384, 65536):
            for secs in (0.01, 0.05, 0.2, 1.0):
                n = int(max(secs, 1.05 * res / fs) * fs)
                x = rng.normal(0, 100, n).astype(np.float32)
                t_sc = timeit(lambda: C._psd(x, fs, res))
                # NumPy's transforms instead (the fallback without SciPy)
                import builtins
                real_import = builtins.__import__

                def no_scipy(name, *a, **k):
                    if name == "scipy" or name.startswith("scipy."):
                        raise ImportError
                    return real_import(name, *a, **k)
                builtins.__import__ = no_scipy
                try:
                    t_np = timeit(lambda: C._psd(x, fs, res), reps=3)
                finally:
                    builtins.__import__ = real_import
                nseg = C._psd(x, fs, res)[2]
                sig = 1e3 * n / fs
                print(f"{label:>10} {res:>10} {sig:>10.0f} {nseg:>8} {t_sc:>11.1f} {t_np:>9.1f} {t_sc / sig:>6.0%}")
    print("\nThe anti-alias FIR (from 488 kS/s down: the board filters the capture in software first):")
    print(f"{'rate':>10} {'signal ms':>10} {'FIR ms':>8} {'share':>6}")
    for dec in (256, 1024, 4096):
        fs_out = 125e6 / dec
        hw, M, fs_hw, fs = C._rate_plan(C, "in1", dec)
        for secs in (0.05, 0.2, 1.0):
            x = rng.normal(0, 100, int(secs * fs_hw)).astype(np.float32)
            t = timeit(lambda: C._decimate(x, M), reps=3)
            print(f"{fs_out / 1e3:>7.1f} kS {1e3 * secs:>10.0f} {t:>8.1f} {t / (1e3 * secs):>6.0%}")


def part2(base, key):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                       # the board's own certificate
    print(f"\nLive frames from the service at {base} (the board as it runs now):")
    print(f"{'rate':>10} {'resolution':>10} {'time/spec':>9} {'acquire':>8} {'of signal':>9} {'compute':>8} {'wall':>6}")
    for dec, label in ((64, "1.95 MS/s"), (256, "488 kS/s")):
        for res in (4096, 16384, 65536):
            for secs in (0.05, 0.2):
                url = f"{base}/api/view?src=in1&mode=spectrum&res={res}&seconds={secs}&dec={dec}"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})
                rows = []
                for _ in range(4):
                    t = time.perf_counter()
                    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
                        info = json.loads(r.headers["X-Info"])
                        r.read()
                    rows.append((info["ms"], 1e3 * (time.perf_counter() - t)))
                ms, wall = rows[-1]
                print(f"{label:>10} {res:>10} {1e3 * secs:>7.0f}ms {ms['acquire']:>7.0f}ms {ms['span']:>7.0f}ms {ms['compute']:>7.0f}ms {wall:>5.0f}ms")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--live", action="store_true", help="also time the running service's live view")
    ap.add_argument("--url", default="https://localhost", help="the service (default https://localhost)")
    ap.add_argument("--key", default=os.environ.get("LILAC_KEY", ""), help="an API key (Access panel), if a page password is set")
    a = ap.parse_args()
    part1()
    if a.live:
        part2(a.url.rstrip("/"), a.key)
