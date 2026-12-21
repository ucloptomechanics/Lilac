"""The live view's frame rate with a capture that takes real time: the driver and the server's
view code against registers that finish a capture n_fast * dec / 125 MHz after it starts.

With the next capture started as soon as the last is read (prefetch), the FPGA records while
the board computes and the page draws, so a frame costs max(capture, the rest) rather than
their sum, for one signal and for two taken together (IN1 and IN2).

    python board/test_live_rate.py
"""
from __future__ import annotations

import os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "model"))

import levfb_board as lb  # noqa: E402
import levfb_regs as rg  # noqa: E402
import levfb_server as ls  # noqa: E402


class TimedRegs(lb.RecordingRegs):
    """Registers whose capture is done n_fast * dec / 125 MHz after CAP_CTRL starts it."""

    def __init__(self):
        super().__init__()
        self.t_done = 0.0
        self.starts = 0

    def write(self, off, v):
        super().write(off, v)
        if off == rg.CAP_CTRL and v & 1:
            self.starts += 1
            self.t_done = time.time() + self.v.get(rg.CAP_NFAST, 0) * max(1, self.v.get(rg.CAP_DEC, 1)) / 125e6

    def read(self, off):
        if off == rg.CAP_STATUS:
            return 2 if time.time() >= self.t_done else 1
        return super().read(off)


class ZeroMem:
    def read(self, addr, n):
        return bytes(n)


def rate(srcs, seconds, dec, other_ms, frames=12, prefetch=True):
    """Frames per second of the server's view of srcs, with other_ms of work (board compute
    beyond the PSD, transfer, the page's drawing) between frames."""
    b = lb.LevfbBoard(TimedRegs(), ZeroMem())
    if not prefetch:
        raw = b.capture_raw
        b.capture_raw = lambda *a, **k: raw(*a, **{**k, "prefetch": False})
    with tempfile.TemporaryDirectory() as d:
        c = ls.Controller(b, None, os.path.join(d, "state.json"))
        c._need_fpga = lambda: None
        c.view(srcs[0], "trace", 4096, seconds, dec, src2=srcs[1] if len(srcs) > 1 else None)   # first: no prefetch yet
        t0 = time.time()
        for _ in range(frames):
            c.view(srcs[0], "trace", 4096, seconds, dec, src2=srcs[1] if len(srcs) > 1 else None)
            time.sleep(other_ms / 1e3)
        return frames / (time.time() - t0), b.r.starts


def main():
    ok = True
    span = 0.067                     # 67 ms of signal per frame
    for srcs in (["in1"], ["in1", "in2"]):
        slow, _ = rate(srcs, span, 248, 40, prefetch=False)
        fast, _ = rate(srcs, span, 248, 40)
        gain = fast / slow
        print(f"{'+'.join(srcs):8s}: {slow:5.1f} -> {fast:5.1f} frames/s (x{gain:.2f}; capture alone {1 / span:.1f})")
        ok &= gain > 1.3 and fast <= 1 / span * 1.15
    # a different capture after a prefetch waits for it, then reads the new one: nothing stale
    b = lb.LevfbBoard(TimedRegs(), ZeroMem())
    b.capture_raw(n_fast=4096, dec=8, sources=(0, 1), prefetch=True)
    b.capture_raw(n_fast=8192, dec=8, sources=(0, 1))
    ok &= b.r.v[rg.CAP_NFAST] == 8192 and b._pre is None
    print("live rate:", "OK" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
