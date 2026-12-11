# Building levfb for the Red Pitaya

One design for both STEMlab 125-14 versions: Zynq 7010 (`Z10`) and 7020
(`Z20`). From cmd.exe, with Vivado and Python installed:

```
set "XILINX_VIVADO=C:\Xilinx\2025.1\Vivado"
build_windows.bat C:\path\to\RedPitaya-FPGA Z10
build_windows.bat C:\path\to\RedPitaya-FPGA Z20
```

Each creates `prj\levfb_Z10` or `prj\levfb_Z20` on first use (a copy of Red
Pitaya's v0.94 project with `fb_core` in the PID slot, base 0x40300000, and
Red Pitaya's signal generator and oscilloscope removed; E1 pins 3 and 4 carry
the sync pulses), builds it, and
leaves `out\red_pitaya.bin` and the reports (send the timing summary). The
board needs the matching overlay folder: `/opt/redpitaya/fpga/z10_125/levfb/`
on a 7010, `z20_125` on a 7020.

## On Linux

```
export XILINX_VIVADO=/tools/Xilinx/2025.1/Vivado        # if vivado is not on the PATH
./build_linux.sh ~/RedPitaya-FPGA Z10                     # or Z20
./deploy.sh rp-xxxxxx.local "" ~/RedPitaya-FPGA/prj/levfb_Z10/out/red_pitaya.bin
```

`deploy.sh` takes the same arguments as `deploy.bat` (board address, an
optional fixed address such as 192.168.10.12/24, the bitstream) and shares one
ssh connection for all its copies, so a password is asked for at most once
(with an ssh key, not at all).

## Rebuilding after a change

The project folder holds a copy of the sources made when it was created, so
after updating levfb delete `prj\levfb_Z10` and `prj\levfb_Z20` before
building again.

## Build history

* 27 November 2026, first Z20 build: failed timing by 0.505 ns on 31 endpoints,
  all in Red Pitaya's oscilloscope (its decimator, the same paths that were
  the tightest in every pictrap build); levfb's own logic met timing. The
  oscilloscope is now removed (levfb has its own capture), which also frees
  block RAM and logic for the Zynq 7010. The edited top level compiles cleanly
  with slang (no errors, no multiple drivers).
* 27 November 2026, second builds (oscilloscope removed): Z20 failed by
  0.382 ns (14 endpoints), Z7010 by 0.535 ns (27), both on the same levfb path:
  the IQ amplitude A0 (1 + S2) computed in one clock (an adder, a multiplier
  without its output register, and the clamp: 8.4 ns). Now three registered
  stages (S2 changes once per 32 clocks; the amplitude follows 2 clocks later).
  Z7010 utilisation: 13,154 LUTs (75 %), 39 DSP (49 %), 10,776 registers (31 %),
  6 block RAM (10 %): the five channels fit.
* 28 November 2026, third builds (amplitude pipelined): both meet timing.
  Z20: setup slack +0.113 ns, hold +0.016 ns. Z7010: setup +0.034 ns, hold
  +0.019 ns. The Z7010's tightest paths are the engines' linear-output shift
  and clamp (60-bit variable shift) and the reset fan-out to the engine
  registers; if a later change needs room, narrow the shifts and replicate the
  reset (or drop it from registers that do not need it).
