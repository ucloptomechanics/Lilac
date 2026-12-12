#!/usr/bin/env python3
"""Build every Lilac bitstream in one go, unattended, and check each build's timing.

    python build_all_bitstreams.py C:\\Users\\<you>\\RedPitaya-FPGA --vivado C:\\Xilinx\\2025.1\\Vivado

Builds, one after another (each takes a while):

    lilac-z10-5ch     Lilac,    Zynq 7010, 5 channels   prj\\levfb_Z10
    lilac-z20-6ch     Lilac,    Zynq 7020, 6 channels   prj\\levfb_Z20_6ch
    lilac-iq-z10-3ch  Lilac IQ, Zynq 7010, 3 channels   prj\\levfbIQ_Z10_3ch
    lilac-iq-z20-6ch  Lilac IQ, Zynq 7020, 6 channels   prj\\levfbIQ_Z20_6ch

Each project folder is deleted first, so the build takes this repository's current FPGA source
(a build copies the source only when it creates its project). A failed build does not stop the
others. Everything lands in bitstreams\\<date-time>\\ beside this script:

    <name>.bin           the bitstream (only from a build that finished)
    <name>.timing.rpt    its timing summary
    <name>.log           everything the build printed
    summary.txt          one line per build: built or not, timing met or not, worst slack

Options:
    --vivado DIR     the Vivado folder holding bin\\vivado.bat (else XILINX_VIVADO must be set)
    --only NAME ...  build only these (names as above)
    --keep           do not delete the project folders first (faster; uses the source they hold)
    --publish OWNER/REPO
                     publish each build that met timing to the repository's bitstream list, held
                     (listed but not offered: offer it with make_release.py offer <id> after a test)
    --dry-run        show what would run, build nothing

A build that stops within a few minutes is started again once, after a minute: on Windows a file
in RedPitaya-FPGA\\ip can be briefly unreadable just after a build ("couldn't read file
../../ip/ip/asg_dat_fifo/asg_dat_fifo.tcl: invalid argument"), and the next try goes through.
Builds are spaced by 30 s for the same reason.

Exit status 0 only if every build finished and met timing.
"""
import argparse, datetime, glob, os, re, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
WIN = os.name == "nt"

# name, folder, chip, channels, project, model for the bitstream list
BUILDS = [
    ("lilac-z10-5ch", "lilac", "Z10", 5, "levfb_Z10", "z10_125"),
    ("lilac-z20-6ch", "lilac", "Z20", 6, "levfb_Z20_6ch", "z20_125"),
    ("lilac-iq-z10-3ch", "lilac-iq", "Z10", 3, "levfbIQ_Z10_3ch", "z10_125"),
    ("lilac-iq-z20-6ch", "lilac-iq", "Z20", 6, "levfbIQ_Z20_6ch", "z20_125"),
]


def build_command(folder, chip, nch, rp):
    """The program's own build script, with the channel count only where it is not the default."""
    d = os.path.join(HERE, folder, "redpitaya")
    args = [rp, chip] + ([str(nch)] if not (folder == "lilac" and nch == 5) else [])
    if WIN:
        return ["cmd", "/c", os.path.join(d, "build_windows.bat")] + args
    return ["bash", os.path.join(d, "build_linux.sh")] + args


def timing(report):
    """(met, worst setup slack in ns, worst hold slack in ns) from a Vivado timing summary."""
    text = open(report, errors="replace").read()
    met = "All user specified timing constraints are met." in text
    m = re.search(r"Design Timing Summary.*?\n\s*-+\s+-+.*?\n\s*([-\d.]+)\s+[-\d.]+\s+\d+\s+\d+\s+([-\d.]+)", text, re.S)
    wns, whs = (float(m.group(1)), float(m.group(2))) if m else (None, None)
    return met, wns, whs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("redpitaya_fpga", help="the RedPitaya-FPGA folder (holding prj\\v0.94)")
    ap.add_argument("--vivado")
    ap.add_argument("--only", nargs="+", choices=[b[0] for b in BUILDS])
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--publish", metavar="OWNER/REPO")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    rp = os.path.abspath(a.redpitaya_fpga)
    if not os.path.isdir(os.path.join(rp, "prj", "v0.94")):
        sys.exit(f"{rp}\\prj\\v0.94 not found: give the RedPitaya-FPGA folder")
    env = dict(os.environ)
    if a.vivado:
        env["XILINX_VIVADO"] = os.path.abspath(a.vivado)
    viv = env.get("XILINX_VIVADO", "")
    if WIN and not os.path.exists(os.path.join(viv, "bin", "vivado.bat")):
        sys.exit("Vivado not found: give --vivado C:\\Xilinx\\<version>\\Vivado (the folder holding bin\\vivado.bat)")

    todo = [b for b in BUILDS if not a.only or b[0] in a.only]
    out = os.path.join(HERE, "bitstreams", datetime.datetime.now().strftime("%Y%m%d-%H%M"))
    if not a.dry_run:
        os.makedirs(out, exist_ok=True)
    print(f"{len(todo)} builds into {out}\n")
    rows, ok_all = [], True
    for name, folder, chip, nch, prj, model in todo:
        cmd = build_command(folder, chip, nch, rp)
        pdir = os.path.join(rp, "prj", prj)
        print(f"== {name}: {folder}, {chip}, {nch} channels ({prj})")
        if a.dry_run:
            print(("   (keep) " if a.keep else f"   delete {pdir}\n   ") + " ".join(cmd) + "\n")
            continue
        log = os.path.join(out, name + ".log")
        t0 = time.time()
        for attempt in (1, 2):
            if not a.keep and os.path.isdir(pdir):
                shutil.rmtree(pdir)
            ta = time.time()
            with open(log, "a" if attempt == 2 else "w", errors="replace") as f:
                if attempt == 2:
                    f.write("\n\n===== second try =====\n\n")
                rc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env, cwd=HERE).returncode
            if rc == 0 or time.time() - ta > 300:          # built, or failed in the build itself: no retry
                break
            print(f"   stopped after {time.time() - ta:.0f} s (exit {rc}): trying once more in a minute")
            time.sleep(60)
        mins = (time.time() - t0) / 60
        binf = os.path.join(pdir, "out", "red_pitaya.bin")
        built = rc == 0 and os.path.exists(binf)
        reps = sorted(glob.glob(os.path.join(pdir, "**", "*timing_summary_routed.rpt"), recursive=True), key=os.path.getmtime)
        met = wns = whs = None
        if reps:
            shutil.copy2(reps[-1], os.path.join(out, name + ".timing.rpt"))
            met, wns, whs = timing(reps[-1])
        if built:
            shutil.copy2(binf, os.path.join(out, name + ".bin"))
        good = built and bool(met)
        ok_all &= good
        state = ("built" if built else f"FAILED (exit {rc}: see {name}.log)") + \
                ("" if met is None else ", timing met" if met else ", TIMING NOT MET")
        slack = "" if wns is None else f", worst setup slack {wns:+.3f} ns, hold {whs:+.3f} ns"
        line = f"{name:18s} {state}{slack} ({mins:.0f} min)"
        rows.append(line)
        print("   " + line + "\n")
        time.sleep(30)                                     # let Vivado's files go before the next build
        if good and a.publish:
            pub = [sys.executable, os.path.join(HERE, folder, "tools", "make_release.py"), "bitstream",
                   "--model", model, "--channels", str(nch), "--file", os.path.join(out, name + ".bin"),
                   "--notes", f"{nch} channels; worst setup slack {wns:+.3f} ns", "--hold", "--github", a.publish]
            r = subprocess.run(pub, cwd=os.path.join(HERE, folder), capture_output=True, text=True)
            print("   published (held): " + (r.stdout.strip().splitlines() or ["?"])[-1] if r.returncode == 0
                  else "   publishing failed: " + (r.stderr or r.stdout).strip()[-300:])
            print()
    if a.dry_run:
        return
    with open(os.path.join(out, "summary.txt"), "w") as f:
        f.write("\n".join(rows) + "\n")
    print("Summary (also in summary.txt):\n" + "\n".join(rows))
    if not a.publish and ok_all:
        print("\nTo publish one (held until offered):\n  cd lilac-iq  (or lilac)\n  python tools\\make_release.py bitstream "
              "--model z20_125 --channels 6 --file <the .bin above> --hold --github ucloptomechanics/Lilac")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
