"""Software updates from the page: check, download, verify, install, confirm or roll back.

A software release is one package, <app>-<version>.tar.gz (the board's files and manifest.json:
app, version, every file's sha256, and the FPGA ID it needs), with <app>-<version>.tar.gz.sha256
and <app>-<version>.json beside it. Bitstreams are published apart, once each, in a list
(<app>-bitstreams.json: board model, channels, filters, FPGA ID, build date and commit, sha256,
notes, and whether it is offered yet), so most releases are software only. Both come from
  - a public GitHub repository: releases v<version>, and the release tagged "bitstreams"
    (no token: the repository is public), or
  - a folder on a drive or the RDSS, holding the packages, <app>-latest.json, the bitstreams and
    their list.
tools/make_release.py builds and publishes both.

The FPGA ID: its top half names the design (0x4C51: levfbIQ), its bottom half is the register
map's revision, raised only when the registers change. Software and bitstream fit when the IDs are
equal: a software release keeps the installed bitstream if it fits, and otherwise needs one of the
list's (for this board's model, offered, with that ID). A bitstream can also be changed alone (e.g.
for more channels).

Before anything is installed: the package's sha256, every file's sha256, the app's name, the
bitstream's sha256 and that it fits are checked; the outputs must be off and no sweep or
recording running.

Installing keeps the current files (and bitstream) as a backup (the last two), copies the new ones
in, and runs install_board.sh (which installs the bitstream and restarts the service). The settings
(levfb_state.json) and the board's certificate are never touched. Until the new version has run
for a while with its FPGA answering, the update is "pending": if the service fails to start three
times (`updater.py guard`, run by the service before it starts), or the FPGA does not answer, the
backup is put back. Roll back does the same by hand.

    python3 updater.py guard        (the service runs this before it starts)
"""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APP = "levfbiq"                                  # the install folder and service name (/root/levfbiq)
# the board's files: (in the repository, as installed); install_board.sh checks the same set
BOARD_FILES = [("board/levfb_server.py", "levfb_server.py"), ("board/levfb.html", "levfb.html"),
               ("board/spectrum.js", "spectrum.js"), ("board/levfb_board.py", "levfb_board.py"),
               ("board/calibrate.py", "calibrate.py"), ("board/gauge.py", "gauge.py"), ("board/shapes.py", "shapes.py"),
               ("board/drivesave.py", "drivesave.py"), ("board/tls.py", "tls.py"), ("board/auth.py", "auth.py"),
               ("board/updater.py", "updater.py"), ("board/install_board.sh", "install_board.sh"),
               ("board/VERSION", "VERSION"), ("tools/bootstrap.sh", "bootstrap.sh"),
               ("model/levfb_model.py", "levfb_model.py"), ("model/levfb_regs.py", "levfb_regs.py")]
KEEP_BACKUPS = 2
GUARD_TRIES = 3
CONFIRM_S = 30.0


def vtuple(v):
    out = []
    for part in str(v).strip().lstrip("v").split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out + [0] * (3 - len(out)))


def version(root=HERE):
    try:
        return open(os.path.join(root, "VERSION")).read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def work_dir(root=HERE, make=True):
    """Downloads, backups and the pending marker: beside the install, never inside it."""
    d = os.path.join(os.path.dirname(root.rstrip("/")), f"{os.path.basename(root.rstrip('/'))}_updates")
    if make:
        os.makedirs(d, exist_ok=True)
    return d


def board_model():
    try:
        r = subprocess.run(["/opt/redpitaya/bin/profiles", "-f"], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() or None
    except Exception:
        return None


# ---- where releases come from ------------------------------------------------------------
def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "levfb-updater", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _gh_assets(repo, tag):
    try:
        r = json.loads(_get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        raise
    return {a["name"]: a for a in r.get("assets", [])}


DEFAULT_REPO = "ucloptomechanics/Lilac"     # the public repository (both programs; each picks its own files)


def check(source, app=APP):
    """What the source offers: dict(software=the newest release or None, bitstreams=[the list's
    entries], where). A release: version, notes, published, package, sha256, size, fpga_id.
    A GitHub source with no repository uses DEFAULT_REPO."""
    if (source or {}).get("kind") == "github" and not (source or {}).get("repo"):
        source = dict(source, repo=DEFAULT_REPO)
    kind = (source or {}).get("kind")
    if kind == "github":
        repo = str(source.get("repo") or "").strip().strip("/")
        if repo.count("/") != 1:
            raise ValueError("the GitHub source needs owner/repository (a public one: no token is used)")
        rels = json.loads(_get(f"https://api.github.com/repos/{repo}/releases?per_page=30"))
        best = None
        for r in rels:
            if r.get("draft") or r.get("tag_name") == "bitstreams" or (r.get("prerelease") and not source.get("prerelease")):
                continue
            assets = {a["name"]: a for a in r.get("assets", [])}
            for name, a in assets.items():
                if name.startswith(f"{app}-") and name.endswith(".tar.gz") and name + ".sha256" in assets:
                    v = name[len(app) + 1:-len(".tar.gz")]
                    if best is None or vtuple(v) > vtuple(best["version"]):
                        meta = {}
                        if f"{app}-{v}.json" in assets:
                            meta = json.loads(_get(assets[f"{app}-{v}.json"]["browser_download_url"]))
                        best = dict(version=v, notes=r.get("body") or meta.get("notes", ""), published=r.get("published_at"),
                                    package=a["browser_download_url"], sha256=assets[name + ".sha256"]["browser_download_url"],
                                    size=a.get("size"), name=name, where=f"github.com/{repo}", fpga_id=meta.get("fpga_id"))
        bits = []
        ba = _gh_assets(repo, "bitstreams")
        if f"{app}-bitstreams.json" in ba:
            for e in json.loads(_get(ba[f"{app}-bitstreams.json"]["browser_download_url"])).get("bitstreams", []):
                if e.get("file") in ba:
                    bits.append(dict(e, url=ba[e["file"]]["browser_download_url"]))
        return dict(software=best, bitstreams=bits, where=f"github.com/{repo}")
    if kind == "folder":
        import drivesave
        path = str(source.get("path") or "").rstrip("/")
        if not path:
            raise ValueError("the folder source needs a folder (on a drive or the RDSS)")
        best = None
        try:
            meta = json.loads(drivesave.fs_read(drivesave.fs_join(path, f"{app}-latest.json")))
            best = dict(version=str(meta["version"]), notes=meta.get("notes", ""), published=meta.get("published"),
                        package=drivesave.fs_join(path, meta["file"]), sha256=meta["sha256"], size=meta.get("size"),
                        name=meta["file"], where=path, fpga_id=meta.get("fpga_id"))
        except FileNotFoundError:
            pass
        bits = []
        try:
            cat = json.loads(drivesave.fs_read(drivesave.fs_join(path, f"{app}-bitstreams.json")))
            bits = [dict(e, url=drivesave.fs_join(path, e["file"])) for e in cat.get("bitstreams", [])]
        except FileNotFoundError:
            pass
        return dict(software=best, bitstreams=bits, where=path)
    raise ValueError("choose where updates come from (GitHub releases, or a folder)")


def fits(entry, model, fpga_id):
    """A bitstream from the list for this board and this software: its model, offered, same ID."""
    return (entry.get("model") == model and entry.get("offered", True)
            and str(entry.get("fpga_id", "")).lower() == str(fpga_id or "").lower())


def describe(entry):
    bits = [f"{entry.get('channels')} channels"]
    if entry.get("notch") is not None and not entry.get("notch"):
        bits.append("no notches")
    if entry.get("svf") is not None and not entry.get("svf"):
        bits.append("no Butterworth/Bessel")
    return ", ".join(bits) + f" · built {str(entry.get('built', ''))[:10]}"


def fetch_bitstream(entry):
    """A bitstream's bytes, its sha256 checked."""
    if str(entry["url"]).startswith(("http://", "https://")):
        req = urllib.request.Request(entry["url"], headers={"User-Agent": "levfb-updater"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
    else:
        import drivesave
        data = drivesave.fs_read(entry["url"])
    if hashlib.sha256(data).hexdigest() != str(entry["sha256"]).lower():
        raise ValueError(f"the bitstream {entry.get('id')} is damaged or not the one listed")
    return data


def installed_bitstream_sha(app=APP):
    fb = _fpga_file(app)
    try:
        return hashlib.sha256(open(fb, "rb").read()).hexdigest() if fb else None
    except OSError:
        return None


def package_from_install(root=HERE, app=APP, fpga_id=None, notes=""):
    """This board's installed software as a release package (for another board's bootstrap.sh
    --from): the same layout and manifest as tools/make_release.py makes."""
    ver = version(root)
    top = f"{app}-{ver}"
    files = {}
    for _, inst in BOARD_FILES:
        files[f"board/{inst}"] = open(os.path.join(root, inst), "rb").read()
    files["NOTES.md"] = (notes or f"copied from a running board ({ver})").encode()
    man = dict(app=app, version=ver, built=time.strftime("%Y-%m-%dT%H:%M:%S"), commit="from a board", fpga_id=fpga_id,
               files={k: hashlib.sha256(v).hexdigest() for k, v in files.items()})
    files["manifest.json"] = json.dumps(man, indent=1).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in sorted(files.items()):
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size, ti.mtime, ti.mode = len(data), int(time.time()), 0o755 if name.endswith((".sh", ".py")) else 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue(), man


def fetch(info, progress=lambda f: None):
    """The package's bytes, its sha256 checked."""
    if info["package"].startswith(("http://", "https://")):
        want = _get(info["sha256"]).decode().split()[0].strip().lower()
        req = urllib.request.Request(info["package"], headers={"User-Agent": "levfb-updater"})
        buf = io.BytesIO()
        with urllib.request.urlopen(req, timeout=60) as r:
            total = int(r.headers.get("Content-Length") or info.get("size") or 0)
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                buf.write(chunk)
                if total:
                    progress(min(1.0, buf.tell() / total))
        data = buf.getvalue()
    else:
        import drivesave
        want = str(info["sha256"]).strip().lower()
        data = drivesave.fs_read(info["package"])
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise ValueError(f"the package is damaged or not the one listed (sha256 {got[:12]}…, expected {want[:12]}…)")
    return data


def stage(data, app=APP, root=HERE):
    """Unpack into a fresh folder and check everything: the folder and its manifest."""
    st = os.path.join(work_dir(root), "staged")
    shutil.rmtree(st, ignore_errors=True)
    os.makedirs(st)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        for m in tf.getmembers():
            if m.issym() or m.islnk() or m.name.startswith("/") or ".." in m.name.split("/"):
                raise ValueError(f"the package holds an unsafe path: {m.name}")
        tf.extractall(st)
    tops = [d for d in os.listdir(st) if os.path.isdir(os.path.join(st, d))]
    if len(tops) != 1:
        raise ValueError("the package should hold one folder")
    top = os.path.join(st, tops[0])
    man = json.load(open(os.path.join(top, "manifest.json")))
    if man.get("app") != app:
        raise ValueError(f"this package is for {man.get('app')}, not {app}")
    for rel, h in man["files"].items():
        p = os.path.join(top, rel)
        if not os.path.isfile(p) or hashlib.sha256(open(p, "rb").read()).hexdigest() != h:
            raise ValueError(f"{rel} in the package is missing or damaged")
    for _, inst in BOARD_FILES:
        if not os.path.isfile(os.path.join(top, "board", inst)):
            raise ValueError(f"the package has no {inst}")
    return top, man


# ---- install, confirm, roll back ---------------------------------------------------------
def _fpga_file(app=APP):
    model = board_model()
    return os.path.join("/opt/redpitaya/fpga", model, app, "fpga.bin") if model else None


def backup(root=HERE, app=APP):
    """The installed files (and bitstream) as they are, for rolling back. The last two are kept."""
    wd = work_dir(root)
    b = os.path.join(wd, f"backup-{version(root)}-{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(b)
    for _, inst in BOARD_FILES:
        src = os.path.join(root, inst)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(b, inst))
    fb = _fpga_file(app)
    if fb and os.path.isfile(fb):
        shutil.copy2(fb, os.path.join(b, "fpga.bin"))
    olds = sorted(d for d in os.listdir(wd) if d.startswith("backup-"))
    for d in olds[:-KEEP_BACKUPS]:
        shutil.rmtree(os.path.join(wd, d), ignore_errors=True)
    return b


def backups(root=HERE):
    wd = work_dir(root, make=False)
    out = []
    if not os.path.isdir(wd):
        return out
    for d in sorted(os.listdir(wd), reverse=True):
        if d.startswith("backup-"):
            parts = d.split("-")
            out.append(dict(name=d, version=parts[1] if len(parts) > 1 else "?",
                            t=os.path.getmtime(os.path.join(wd, d))))
    return out


def pending(root=HERE):
    try:
        return json.load(open(os.path.join(work_dir(root, make=False), "pending.json")))
    except (OSError, ValueError):
        return None


def _set_pending(p, root=HERE):
    f = os.path.join(work_dir(root), "pending.json")
    if p is None:
        if os.path.exists(f):
            os.unlink(f)
    else:
        json.dump(p, open(f, "w"))


def install(top, man, bit, root=HERE, app=APP, restart=True):
    """Back up, copy the new files in, mark pending, and restart through install_board.sh."""
    b = backup(root, app)
    for _, inst in BOARD_FILES:
        src = os.path.join(top, "board", inst)
        tmp = os.path.join(root, inst + ".new")
        shutil.copy2(src, tmp)
        os.replace(tmp, os.path.join(root, inst))
    bitpath = os.path.join(os.path.dirname(root.rstrip("/")), f"{app}.bit.bin")
    if bit:
        shutil.copy2(bit, bitpath)
    elif os.path.exists(bitpath) and restart:
        os.unlink(bitpath)                                      # keep the installed bitstream
    _set_pending(dict(frm=man.get("from"), to=man["version"], backup=b, tries=0, t=time.time()), root)
    if restart:
        _run_install(root, app)
    return b


def install_bitstream(bit, entry, root=HERE, app=APP, restart=True):
    """Another bitstream from the list, the software as it is."""
    b = backup(root, app)
    shutil.copy2(bit, os.path.join(os.path.dirname(root.rstrip("/")), f"{app}.bit.bin"))
    _set_pending(dict(frm=version(root), to=f"{version(root)} with bitstream {entry.get('id')}", backup=b, tries=0,
                      t=time.time()), root)
    if restart:
        _run_install(root, app)
    return b


def _run_install(root=HERE, app=APP):
    """install_board.sh in its own unit, so it outlives the service it restarts."""
    cmd = ["systemd-run", f"--unit={app}-update-{int(time.time())}", "--collect", "/bin/bash",
           os.path.join(root, "install_board.sh")]
    subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=True)


def restore(b, root=HERE, app=APP, restart=True):
    """Put a backup back (files, and its bitstream for the next start)."""
    for f in os.listdir(b):
        if f == "fpga.bin":
            shutil.copy2(os.path.join(b, f), os.path.join(os.path.dirname(root.rstrip("/")), f"{app}.bit.bin"))
        else:
            shutil.copy2(os.path.join(b, f), os.path.join(root, f))
    _set_pending(None, root)
    if restart:
        _run_install(root, app)


def _bitstream_now(b, app=APP):
    """In the guard (before the bitstream is loaded): the backup's bitstream straight into place."""
    fb = _fpga_file(app)
    src = os.path.join(b, "fpga.bin")
    if not (fb and os.path.isfile(src)):
        return
    mnt = subprocess.run(["findmnt", "-n", "-o", "TARGET", "--target", os.path.dirname(fb)],
                         capture_output=True, text=True).stdout.strip()
    try:
        subprocess.run(["mount", "-o", "remount,rw", mnt], check=True, timeout=30)
        shutil.copy2(src, fb)
        subprocess.run(["sync"], timeout=60)
    finally:
        subprocess.run(["mount", "-o", "remount,ro", mnt], timeout=30)


def confirm(root=HERE):
    p = pending(root)
    if p:
        _set_pending(None, root)
    return p


def guard(root=HERE, app=APP):
    """Before each start of the service: count the starts of a pending update; at the third
    failed one, put the backup back."""
    p = pending(root)
    if not p:
        return 0
    p["tries"] = int(p.get("tries", 0)) + 1
    if p["tries"] <= GUARD_TRIES:
        _set_pending(p, root)
        print(f"updater: starting {p.get('to')} (try {p['tries']} of {GUARD_TRIES})", flush=True)
        return 0
    print(f"updater: {p.get('to')} did not start {GUARD_TRIES} times: putting {p.get('backup')} back", flush=True)
    try:
        restore(p["backup"], root, app, restart=False)
        _bitstream_now(p["backup"], app)
        with open(os.path.join(work_dir(root), "rolled_back.json"), "w") as f:
            json.dump(dict(p, rolled_back=time.time(), why="the service did not start"), f)
    except Exception as e:
        print(f"updater: rolling back failed: {e}", flush=True)
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "guard":
        sys.exit(guard())
    print(__doc__)
