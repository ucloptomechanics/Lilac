#!/usr/bin/env python3
"""Build and publish releases for the board's updater (board/updater.py).

Software and bitstreams are published apart: a software release is the board's files only, and
each bitstream is published once, into a list the boards choose from (so most releases need no
new bitstream). Publish to a folder (e.g. on the RDSS, as this computer sees it) with --folder,
and/or to a PUBLIC GitHub repository with --github owner/repo (needs the gh command, signed in).

  software release (raise board/VERSION first: boards install only a newer one)
    python tools/make_release.py release --notes notes.md --folder <dir> --github owner/repo

  a bitstream into the list (the model as the board's `/opt/redpitaya/bin/profiles -f` gives it)
    python tools/make_release.py bitstream --model z20_125 --channels 6 --file <red_pitaya.bin>
                                           --notes "6 channels" --hold --folder <dir>
    (--hold: listed but not offered yet, e.g. until its timing is checked; --notch 0 / --svf 0
     for a build without notches / Butterworth-Bessel filters)

  offer or hold back a listed bitstream; show the list
    python tools/make_release.py offer z20_125-6ch-20261212-ab12cd3 --folder <dir>
    python tools/make_release.py hold  z20_125-6ch-20261212-ab12cd3 --folder <dir>
    python tools/make_release.py list --folder <dir>

Every bitstream and release records the FPGA ID (model/levfb_regs.py ID_VALUE): its bottom half
is the register map's revision. A board keeps its bitstream when the new software has the same ID,
and otherwise is offered only listed bitstreams for its model with that ID. Raise the revision
whenever the registers change, and publish bitstreams built with it.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "board"))
sys.path.insert(0, os.path.join(REPO, "model"))
import updater  # noqa: E402
import levfb_regs as rg  # noqa: E402

APP = updater.APP
FPGA_ID = f"0x{rg.ID_VALUE:08x}"
TAG, TITLE = "lilac-iq", "Lilac IQ"       # releases are tagged lilac-iq-v<version>: both programs share ucloptomechanics/Lilac


def sha(b):
    return hashlib.sha256(b).hexdigest()


def commit():
    try:
        r = subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
        dirty = subprocess.run(["git", "-C", REPO, "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
        return r.stdout.strip() + ("+" if dirty else "")
    except OSError:
        return ""


def gh(*args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        sys.exit(f"gh {' '.join(args[:3])} failed: {(r.stderr or r.stdout).strip()}")
    return r


# ---- the bitstream list, where it is published ------------------------------------------
LIST = f"{APP}-bitstreams.json"


def bits_release_exists(a):
    """Whether the 'bitstreams' release exists, asked through the REST API: `gh release view` can
    fail for other reasons (GraphQL, the gh version) although it exists (ticket #8)."""
    return gh("api", f"repos/{a.github}/releases/tags/bitstreams", "--silent", check=False).returncode == 0


def load_list(a):
    """The list as published (the folder's, else GitHub's), or an empty one."""
    if a.folder and os.path.exists(os.path.join(a.folder, LIST)):
        return json.load(open(os.path.join(a.folder, LIST)))
    if a.github and bits_release_exists(a):
        with tempfile.TemporaryDirectory() as td:
            r = gh("release", "download", "bitstreams", "--repo", a.github, "-p", LIST, "-D", td, "--clobber", check=False)
            if r.returncode == 0 and os.path.exists(os.path.join(td, LIST)):
                return json.load(open(os.path.join(td, LIST)))
            msg = (r.stderr or r.stdout).strip()
            if "no assets match" not in msg.lower():         # it is there but could not be read: never
                sys.exit(f"could not read the published {LIST}: {msg}")   # overwrite it with a shorter one
    if os.path.exists(os.path.join(a.out, LIST)):           # not published yet: the one built here
        return json.load(open(os.path.join(a.out, LIST)))
    return dict(app=APP, bitstreams=[])


def save_list(a, lst, files=()):
    lst["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, LIST)
    json.dump(lst, open(path, "w"), indent=1)
    if a.folder:
        os.makedirs(a.folder, exist_ok=True)
        for f in list(files) + [path]:
            shutil.copy2(f, a.folder)
        print(f"published to {a.folder}")
    if a.github:
        if not bits_release_exists(a):
            r = gh("release", "create", "bitstreams", "--repo", a.github, "--title", "Lilac bitstreams", "--latest=false",
                   "--notes", "The bitstreams the boards choose from, listed for each program in <program>-bitstreams.json. Not a software release.",
                   check=False)
            if r.returncode and "already exists" not in (r.stderr + r.stdout):
                sys.exit(f"gh release create bitstreams failed: {(r.stderr or r.stdout).strip()}")
        gh("release", "upload", "bitstreams", "--repo", a.github, "--clobber", *files, path)
        print(f"published to github.com/{a.github} (release 'bitstreams')")
    if not (a.folder or a.github):
        print(f"written to {a.out} only: give --folder and/or --github to publish")


def show(lst):
    rows = lst.get("bitstreams", [])
    if not rows:
        print("(no bitstreams listed)")
    for e in rows:
        print(f"{'offered' if e.get('offered') else 'HELD   '}  {e['id']:<36} {e['model']:<10} {e['channels']} ch"
              f"  notches {'yes' if e.get('notch') else 'no '}  filters {'yes' if e.get('svf') else 'no '}"
              f"  ID {e['fpga_id']}  {e.get('notes', '')}")


# ---- commands ---------------------------------------------------------------------------
def cmd_release(a):
    ver = open(os.path.join(REPO, "board", "VERSION")).read().strip()
    notes = open(a.notes).read() if a.notes and os.path.isfile(a.notes) else (a.notes or "")
    top = f"{APP}-{ver}"
    files = {f"board/{inst}": open(os.path.join(REPO, rel), "rb").read() for rel, inst in updater.BOARD_FILES}
    files["NOTES.md"] = notes.encode()
    man = dict(app=APP, version=ver, built=time.strftime("%Y-%m-%dT%H:%M:%S"), commit=commit(), fpga_id=FPGA_ID,
               files={k: sha(v) for k, v in files.items()})
    files["manifest.json"] = json.dumps(man, indent=1).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size, ti.mtime, ti.mode = len(data), int(time.time()), 0o755 if name.endswith((".sh", ".py")) else 0o644
            tf.addfile(ti, io.BytesIO(data))
    pkg = buf.getvalue()
    os.makedirs(a.out, exist_ok=True)
    name = f"{top}.tar.gz"
    p_pkg, p_sha, p_meta, p_latest = (os.path.join(a.out, n) for n in (name, name + ".sha256", f"{top}.json", f"{APP}-latest.json"))
    open(p_pkg, "wb").write(pkg)
    open(p_sha, "w").write(f"{sha(pkg)}  {name}\n")
    meta = dict(app=APP, version=ver, file=name, sha256=sha(pkg), size=len(pkg), notes=notes, fpga_id=FPGA_ID,
                published=time.strftime("%Y-%m-%dT%H:%M:%S"), commit=man["commit"])
    json.dump(meta, open(p_meta, "w"), indent=1)
    json.dump(meta, open(p_latest, "w"), indent=1)
    print(f"{name}: {len(pkg) / 1e3:.0f} kB, software only, needs FPGA ID {FPGA_ID}")
    if a.folder:
        os.makedirs(a.folder, exist_ok=True)
        for p in (p_pkg, p_sha, p_meta, p_latest):
            shutil.copy2(p, a.folder)
        print(f"published to {a.folder}")
    if a.github:
        nf = os.path.join(a.out, "notes.tmp.md")
        open(nf, "w").write(notes or f"{APP} {ver}")
        gh("release", "create", f"{TAG}-v{ver}", p_pkg, p_sha, p_meta, "--repo", a.github, "--title", f"{TITLE} {ver}",
           "--notes-file", nf, *(["--prerelease"] if a.prerelease else []))
        os.unlink(nf)
        print(f"published to github.com/{a.github} as {TAG}-v{ver}")
    lst = load_list(a)
    fit = [e for e in lst.get("bitstreams", []) if e.get("offered") and e.get("fpga_id") == FPGA_ID]
    if not fit:
        print(f"NOTE: no offered bitstream has FPGA ID {FPGA_ID}: only boards that already run one can install this")


def cmd_bitstream(a):
    if not os.path.isfile(a.file):
        sys.exit(f"no file {a.file}")
    data = open(a.file, "rb").read()
    c = commit()
    bid = f"{a.model}-{a.channels}ch-{time.strftime('%Y%m%d')}-{(c or sha(data)[:7]).rstrip('+')}"
    fname = f"{APP}-{bid}.bin"
    os.makedirs(a.out, exist_ok=True)
    path = os.path.join(a.out, fname)
    open(path, "wb").write(data)
    lst = load_list(a)
    lst["bitstreams"] = [e for e in lst.get("bitstreams", []) if e["id"] != bid] + [dict(
        id=bid, model=a.model, channels=a.channels, notch=bool(a.notch), svf=bool(a.svf), fpga_id=FPGA_ID,
        built=time.strftime("%Y-%m-%dT%H:%M:%S"), commit=c, file=fname, sha256=sha(data), size=len(data),
        notes=a.notes or "", offered=not a.hold)]
    print(f"{bid}: {'listed, NOT offered yet (offer it when checked)' if a.hold else 'listed and offered'}")
    save_list(a, lst, [path])
    show(lst)


def cmd_flag(a, offered):
    lst = load_list(a)
    hit = [e for e in lst.get("bitstreams", []) if e["id"] == a.id]
    if not hit:
        sys.exit(f"{a.id} is not in the list:\n" + "\n".join(e["id"] for e in lst.get("bitstreams", [])))
    hit[0]["offered"] = offered
    save_list(a, lst)
    show(lst)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def where(p):
        p.add_argument("--folder", help="publish into this folder (e.g. on the RDSS)")
        p.add_argument("--github", metavar="OWNER/REPO", help="publish to this public repository (gh)")
        p.add_argument("--out", default=os.path.join(REPO, "dist"))
    p = sub.add_parser("release", help="a software release (board/VERSION)")
    p.add_argument("--notes", default="", help="release notes: a file, or the text itself")
    p.add_argument("--prerelease", action="store_true")
    where(p)
    p = sub.add_parser("bitstream", help="a bitstream into the list")
    p.add_argument("--model", required=True, help="e.g. z20_125, z10_125 (profiles -f on the board)")
    p.add_argument("--channels", type=int, required=True)
    p.add_argument("--notch", type=int, default=1, help="1: with notches (default), 0: without")
    p.add_argument("--svf", type=int, default=1, help="1: with Butterworth/Bessel filters (default), 0: without")
    p.add_argument("--file", required=True, help="the build's red_pitaya.bin")
    p.add_argument("--notes", default="")
    p.add_argument("--hold", action="store_true", help="list it, but do not offer it yet")
    where(p)
    for name in ("offer", "hold"):
        p = sub.add_parser(name, help=f"{name} a listed bitstream")
        p.add_argument("id")
        where(p)
    p = sub.add_parser("list", help="show the bitstream list")
    where(p)
    a = ap.parse_args()
    if a.cmd == "release":
        cmd_release(a)
    elif a.cmd == "bitstream":
        cmd_bitstream(a)
    elif a.cmd in ("offer", "hold"):
        cmd_flag(a, a.cmd == "offer")
    else:
        show(load_list(a))


if __name__ == "__main__":
    main()
