# Lilac

**Lilac** (Live Interface for Levitation and Active Cooling) is feedback-cooling software for
levitated particles on a Red Pitaya STEMlab 125-14 (Zynq 7010 or 7020). The board detects
the particle's motion and runs the feedback in its FPGA. A web page served by the board
shows the spectra and temperatures and sets everything: finding the modes, calibrating each
one, switching the feedback on, and phase and gain sweeps. It also saves data to a USB
drive or a network share.

There are two versions. They share the board server, the page, the calibration and the tools,
and differ in how each channel isolates its mode:

| | Folder | Each channel's filter | FPGA ID |
|---|---|---|---|
| **Lilac** | [`lilac/`](lilac/) | biquad sections (band-pass, notches) | `0x4C460001` |
| **Lilac IQ** | [`lilac-iq/`](lilac-iq/) | IQ: demodulated at f0, low-passed as an envelope, remodulated at the phase set | `0x4C510001` |

Each handles up to 5 modes; a Z20 build takes 6 (and Lilac IQ has a 3-channel build for the Z10).

## Install on a board

Run this on the Red Pitaya. Nothing is needed on the PC but ssh.

```
ssh -t root@<board> "curl -fsSL https://raw.githubusercontent.com/ucloptomechanics/Lilac/main/lilac-iq/tools/bootstrap.sh -o /tmp/b.sh && bash /tmp/b.sh"
```

For Lilac, use `lilac/` in place of `lilac-iq/`. The installer:

- finds the board model and the newest release;
- checks every download;
- offers the bitstreams built for that model;
- installs, and asks for the page password.

Then open `https://<board>/`. The first time on each computer, open `http://<board>/`, which
shows how to install the board's certificate.

Updates come from this repository's releases. Each board picks its own program's files.
Software releases are tagged `lilac-v…` and `lilac-iq-v…`, and the bitstreams are in the
release tagged `bitstreams`. To build from source (Vivado, Red Pitaya's FPGA project), see
each folder's README.

## Building the bitstreams

All four published builds in one unattended run (each takes a while), with each one's timing
checked:

```
python build_all_bitstreams.py C:\Users\<you>\RedPitaya-FPGA --vivado C:\Xilinx\<version>\Vivado
```

It builds Lilac 5 channels (Z10) and 6 channels (Z20), and Lilac IQ 3 channels (Z10) and
6 channels (Z20), each from a fresh project. The bitstreams, timing reports and logs go in
`bitstreams\<date-time>\`, with `summary.txt` giving the result and worst slack of each.
`--publish ucloptomechanics/Lilac` also lists each build that met timing as held, and
`--only lilac-iq-z20-6ch` builds just one. See `python build_all_bitstreams.py --help`.

Inside each version, the install folder, service and file names keep their earlier names:
`levfb` for Lilac and `levfbiq` for Lilac IQ.

## Licence

BSD 3-Clause: see [`LICENSE`](LICENSE). Copyright (c) 2026, University College London (UCL optomechanics).
