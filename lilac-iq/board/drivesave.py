"""Sweeps and recordings saved on a drive mounted on the board (a USB stick or disk), or on a
network share reached over SMB without mounting it (the RDSS: the board's kernel has no cifs).

The board writes each sweep as the page's folder saving does: a folder <date>_<measurement>
holding every capture as a .bin trace (int16, 4 per LSB), streaming_parameter.log and
pressure.log, and the results as .npz (experimentcontrol's keys), .json and .csv, rewritten as
they grow, with a .png and .pdf plot when matplotlib is installed. Nothing waits on the page,
and the board's SD card is not used. The writing runs on its own thread, so a slow stick never
holds up the sweep.
"""
import collections
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time

import numpy as np

# filesystems worth offering (the SD card's own partitions are left out)
DRIVE_FS = {"vfat", "exfat", "ntfs", "ntfs3", "fuseblk", "ext2", "ext3", "ext4", "xfs", "btrfs",
            "cifs", "smb3", "nfs", "nfs4", "sshfs", "fuse.sshfs"}
MIN_FREE = 300 * 2 ** 20                 # below this the raw traces stop (the results are still written)
HOLD_MAX = 256 * 2 ** 20                 # files kept in memory while the drive or the RDSS cannot be written
RETRY_S = 10.0
DEMO_DRIVE = "/tmp/levfb_demo_drive"


# ---- the RDSS (or any SMB share), through smbprotocol: smb://server/share/folder... --------
SMB = "smb://"


import ipaddress as _ip
import re as _re

_HOST = _re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_NAME = _re.compile(r'^[^\\/:*?"<>|\x00-\x1f]{1,80}$')       # a share's or a folder's name


def parse_server(server):
    """'host', 'host:port', an IPv4 address, or an IPv6 one (in [] with a port) -> (host, port)."""
    s = str(server or "").strip()
    port = 445
    m = _re.match(r"^\[([0-9A-Fa-f:.]+)\](?::(\d+))?$", s)
    if m:
        host, port = m.group(1), int(m.group(2) or 445)
    elif s.count(":") == 1:
        host, ps = s.split(":")
        if not ps.isdigit():
            raise ValueError(f"server: {s!r} is not host or host:port")
        port = int(ps)
    else:
        host = s
    try:
        _ip.ip_address(host)
    except ValueError:
        if not _HOST.match(host):
            raise ValueError(f"server: {host!r} is not a host name or IP address")
    if not 0 < port < 65536:
        raise ValueError(f"server: port {port}")
    return host, port


def check_names(share, subdir="", user="", domain=""):
    share = str(share or "").strip().strip("/\\")
    if not _NAME.match(share) or share in (".", ".."):
        raise ValueError(f"share: {share!r} is not a share's name (the part after the server, e.g. ritd-ag-project-…)")
    parts = [q for q in _re.split(r"[\\/]+", str(subdir or "").strip()) if q]
    for q in parts:
        if not _NAME.match(q) or q in (".", ".."):
            raise ValueError(f"folder: {q!r} is not a folder's name")
    user, domain = str(user or "").strip(), str(domain or "").strip()
    if not user or len(user) > 104 or any(ord(ch) < 32 for ch in user):
        raise ValueError("user: needed, without control characters")
    if domain and not _re.match(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$", domain):
        raise ValueError(f"domain: {domain!r} is not a domain or workgroup name")
    return share, "/".join(parts), user, domain


class Share:
    """One SMB share, connected with its own user and password (its own connection, so several
    can be open at once, even on the same server). The password stays in this process's memory
    (so a dropped connection can be made again); Disconnect or a restart forgets it."""

    def __init__(self, host, port, share, subdir, user, domain, password, label="", preset="custom", sid=None):
        self.lock = threading.RLock()
        self.cache = {}                                   # this share's own connections (smbclient)
        self.cfg = dict(server=host, port=port, share=share, subdir=subdir, user=user, domain=domain,
                        label=label or f"{share} on {host}", preset=preset, sid=sid, login=None)
        self._pw = password
        self.error = None
        self.readonly = False

    @property
    def cid(self):
        return f"{self.cfg['server'].lower()}/{self.cfg['share'].lower()}"

    def root(self):
        c = self.cfg
        return f"{SMB}{c['server']}/{c['share']}" + (f"/{c['subdir']}" if c["subdir"] else "")

    def _kw(self):
        return dict(port=self.cfg["port"], username=self.cfg["login"], password=self._pw, connection_cache=self.cache)

    def open(self):
        """Sign in (DOMAIN\\user, then user@domain), check the share and its folder, and whether it
        takes writes (a test file, made and removed)."""
        import smbclient
        c = self.cfg
        names = [f"{c['domain']}\\{c['user']}", f"{c['user']}@{c['domain']}"] if c["domain"] and "\\" not in c["user"] \
            and "@" not in c["user"] else [c["user"]]
        last = None
        for name in names:
            try:
                smbclient.register_session(c["server"], username=name, password=self._pw, port=c["port"],
                                           connection_timeout=15, connection_cache=self.cache)
                c["login"] = name
                break
            except Exception as e:
                last = e
                self._reset()
        else:
            self.error = _smb_msg(last)
            raise ValueError(f"could not sign in to {c['server']}: {self.error}")
        try:
            smbclient.listdir(self.unc(f"{SMB}{c['server']}/{c['share']}"), **self._kw())
        except Exception as e:
            self.close()
            self.error = _smb_msg(e)
            raise ValueError(f"\\\\{c['server']}\\{c['share']}: {self.error}")
        if c["subdir"]:
            try:
                smbclient.makedirs(self.unc(self.root()), exist_ok=True, **self._kw())
            except Exception as e:
                self.close()
                raise ValueError(f"the folder {c['subdir']}: {_smb_msg(e)}")
        test = self.unc(self.root()) + f"\\.levfb_write_test_{os.getpid()}"
        try:
            with smbclient.open_file(test, mode="wb", **self._kw()) as f:
                f.write(b"levfb")
            smbclient.remove(test, **self._kw())
            self.readonly = False
        except Exception as e:
            if _hard(e):
                self.readonly = True
                self.error = f"read-only for {c['user']} ({_smb_msg(e)}): nothing can be saved there"
            else:
                raise
        return self.root()

    def _reset(self):
        try:
            import smbclient
            smbclient.reset_connection_cache(connection_cache=self.cache)
        except Exception:
            pass
        self.cache = {}

    def close(self):
        with self.lock:
            self._reset()
            self._pw = None

    def unc(self, path):
        rest = path[len(SMB):].split("/", 2)                # server, share, the rest
        tail = rest[2].replace("/", "\\") if len(rest) > 2 and rest[2] else ""
        return rf"\\{rest[0]}\{rest[1]}" + (("\\" + tail) if tail else "")

    def call(self, fn, path, *a, **k):
        """smbclient.fn on the share, signed in again once if the connection dropped."""
        import smbclient
        with self.lock:
            u = self.unc(path)
            try:
                return fn(smbclient, u, *a, **self._kw(), **k)
            except Exception as e:
                if _hard(e) or type(e).__name__ in ("LogonFailure", "ObjectNameNotFound", "ObjectPathNotFound",
                                                    "FileExistsError", "FileNotFoundError", "NotADirectoryError") \
                        or getattr(e, "errno", None) in (2, 17, 20):
                    raise
                if self._pw is None:
                    raise ValueError(f"{self.cid} is disconnected")
                self._reset()                                  # dropped: once more, signed in again
                c = self.cfg
                smbclient.register_session(c["server"], username=c["login"], password=self._pw, port=c["port"],
                                           connection_timeout=15, connection_cache=self.cache)
                return fn(smbclient, u, *a, **self._kw(), **k)


def _smb_msg(e):
    t = type(e).__name__
    if t == "LogonFailure":
        return "the user name or password was not accepted"
    if t in ("BadNetworkName",):
        return "no such share"
    if t in ("ObjectNameNotFound", "ObjectPathNotFound"):
        return "no such folder"
    if t == "AccessDenied":
        return "access denied"
    if t in ("MediaWriteProtected",):
        return "the share is read-only"
    if isinstance(e, (TimeoutError, ConnectionError)) or t in ("timeout", "gaierror", "SMBConnectionClosed"):
        return f"the server does not answer ({t})"
    return f"{t}: {str(e)[:160]}"


def _hard(e):
    """A failure that trying again will not cure: no permission, read-only, full."""
    t = type(e).__name__
    st = getattr(e, "ntstatus", None) or getattr(getattr(e, "status", None), "value", None)
    return (t in ("AccessDenied", "MediaWriteProtected", "DiskFull", "PermissionError") or isinstance(e, PermissionError)
            or getattr(e, "errno", None) in (13, 28, 30)
            or st in (0xC0000022, 0xC00000A2, 0xC000007F))


SHARES = {}                                               # cid -> Share
_SH_LOCK = threading.Lock()


def connect(server, share, user, domain="", password="", subdir="", label="", preset="custom", sid=None):
    """Connect a share (checked and signed in); one connection per server/share."""
    try:
        import smbclient  # noqa: F401
    except ImportError:
        raise ValueError("the board has no SMB client: install it (the button in the panel)")
    host, port = parse_server(server)
    share, subdir, user, domain = check_names(share, subdir, user, domain)
    if not password:
        raise ValueError("the password is needed")
    sh = Share(host, port, share, subdir, user, domain, password, label, preset, sid)
    with _SH_LOCK:
        old = SHARES.get(sh.cid)
    if old:
        old.close()
    sh.open()
    with _SH_LOCK:
        SHARES[sh.cid] = sh
    return sh


def disconnect(cid):
    with _SH_LOCK:
        sh = SHARES.pop(cid, None)
    if sh:
        sh.close()
    return sh


def share_for(path):
    rest = str(path)[len(SMB):].split("/", 2)
    if len(rest) < 2:
        raise ValueError(f"{path}: not a share's path")
    with _SH_LOCK:
        sh = SHARES.get(f"{rest[0].lower()}/{rest[1].lower()}")
    if sh is None:
        raise ValueError(f"{path}: that share is not connected (connect it again: without a page password, "
                         "share passwords are not kept after a restart)")
    return sh


class _Router:
    """RD.call / RD.unc: to whichever connected share the path is on."""

    def call(self, fn, path, *a, **k):
        return share_for(path).call(fn, path, *a, **k)

    def unc(self, path):
        return share_for(path).unc(path)


RD = _Router()
is_smb = lambda path: str(path).startswith(SMB)


def fs_makedirs(path):
    if is_smb(path):
        RD.call(lambda c, u, **k: c.makedirs(u, exist_ok=True, **k), path)
    else:
        os.makedirs(path, exist_ok=True)


def fs_write(path, data):
    """A whole file, written beside and then put in place (a reader never sees half of it)."""
    tmp = path + ".tmp"
    if is_smb(path):
        def put(c, u, **k):
            with c.open_file(u, mode="wb", **k) as f:
                f.write(data)
        RD.call(put, tmp)
        RD.call(lambda c, u, **k: c.replace(u, RD.unc(path), **k), tmp)
    else:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)


def fs_put(path, data):
    """A new file (raw traces: no need for the detour)."""
    if is_smb(path):
        def put(c, u, **k):
            with c.open_file(u, mode="wb", **k) as f:
                f.write(data)
        RD.call(put, path)
    else:
        with open(path, "wb") as f:
            f.write(data)


def fs_read(path):
    """A whole file (FileNotFoundError if it is not there)."""
    if is_smb(path):
        def get(c, u, **k):
            with c.open_file(u, mode="rb", **k) as f:
                return f.read()
        try:
            return RD.call(get, path)
        except OSError as e:
            if getattr(e, "errno", None) == 2 or type(e).__name__ == "ObjectNameNotFound":
                raise FileNotFoundError(path) from e
            raise
    with open(path, "rb") as f:
        return f.read()


def fs_append(path, text):
    if is_smb(path):
        def put(c, u, **k):
            with c.open_file(u, mode="ab", **k) as f:
                f.write(text.encode())
        RD.call(put, path)
    else:
        with open(path, "a") as f:
            f.write(text)


def fs_free(path):
    if is_smb(path):
        return RD.call(lambda c, u, **k: c.stat_volume(u, **k), path).caller_available_size
    return shutil.disk_usage(path).free


def fs_join(a, *b):
    return "/".join([a.rstrip("/")] + list(b)) if is_smb(a) else os.path.join(a, *b)


def listdir(path, demo=False):
    """The folders in a folder on a drive or the RDSS (for choosing where to save)."""
    path = str(path or "")
    if is_smb(path):
        names = RD.call(lambda c, u, **k: [e.name for e in c.scandir(u, **k) if e.is_dir()], path)
    else:
        path = os.path.normpath(path)
        if not any(d["mounted"] and (path == d["path"] or path.startswith(d["path"].rstrip("/") + "/")) for d in drives(demo)):
            raise ValueError(f"{path} is not on a drive")
        names = [e.name for e in os.scandir(path) if e.is_dir()]
    return sorted((n for n in names if not n.startswith((".", "$")) and n not in ("System Volume Information",)),
                  key=str.lower)[:500]


def _mounts():
    out = []
    try:
        with open("/proc/mounts") as f:
            for line in f:
                p = line.split()
                if len(p) >= 3:
                    out.append((p[0], p[1].replace("\\040", " "), p[2]))
    except OSError:
        pass
    return out


def _sd_card(dev):
    return dev.startswith("/dev/mmcblk") or dev.startswith("/dev/root")


def drives(demo=False):
    """The drives a sweep can be saved to: mounted ones (path, free space) and USB partitions
    not mounted yet (dev), to mount."""
    out, mounted_devs = [], set()
    for dev, path, fs in _mounts():
        mounted_devs.add(dev)
        if fs not in DRIVE_FS or _sd_card(dev) or path in ("/", "/boot") or path.startswith("/boot/"):
            continue
        try:
            u = shutil.disk_usage(path)
            out.append(dict(path=path, dev=dev, fs=fs, free=u.free, total=u.total, mounted=True))
        except OSError:
            continue
    if demo:
        os.makedirs(DEMO_DRIVE, exist_ok=True)
        u = shutil.disk_usage(DEMO_DRIVE)
        out.append(dict(path=DEMO_DRIVE, dev="demo", fs="(a folder in /tmp)", free=u.free, total=u.total, mounted=True))
    for sh in list(SHARES.values()):
        try:
            v = sh.call(lambda c, u, **k: c.stat_volume(u, **k), sh.root())
            free, total = v.caller_available_size, v.total_size
        except Exception:
            free = total = None
        out.append(dict(path=sh.root(), dev=sh.cid, fs=f"SMB, {sh.cfg['label']}, as {sh.cfg['user']}" +
                        (", READ-ONLY" if sh.readonly else ""), free=free, total=total, mounted=True, smb=True,
                        readonly=sh.readonly))
    try:                                                  # USB disks: /sys/block/sdX (and its partitions)
        for d in sorted(os.listdir("/sys/block")):
            if not d.startswith("sd"):
                continue
            parts = sorted(p for p in os.listdir(f"/sys/block/{d}") if p.startswith(d))
            for p in parts or [d]:
                dev = f"/dev/{p}"
                if dev in mounted_devs:
                    continue
                try:
                    size = int(open(f"/sys/class/block/{p}/size").read()) * 512
                except (OSError, ValueError):
                    size = 0
                if size:
                    out.append(dict(path=None, dev=dev, fs="", free=None, total=size, mounted=False))
    except OSError:
        pass
    return out


def mount(dev):
    """Mount a USB partition at /media/<name> (as the board's root)."""
    if not re.fullmatch(r"/dev/sd[a-z][0-9]*", str(dev)):
        raise ValueError("only USB drives (/dev/sdXN) are mounted here; mount a network share by hand")
    target = f"/media/{os.path.basename(dev)}"
    os.makedirs(target, exist_ok=True)
    r = subprocess.run(["mount", dev, target], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise ValueError(f"could not mount {dev}: {(r.stderr or r.stdout).strip()}")
    return target


def unmount(path):
    """Write out what is pending and unmount, so the drive can be pulled out."""
    if not any(p == path for _, p, _ in _mounts()):
        raise ValueError(f"{path} is not mounted")
    subprocess.run(["sync"], timeout=120)
    r = subprocess.run(["umount", path], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise ValueError(f"could not unmount {path}: {(r.stderr or r.stdout).strip()}")
    if path.startswith("/media/"):
        try:
            os.rmdir(path)
        except OSError:
            pass


def check_root(root, demo=False):
    """A folder to save into: on a mounted drive, not the SD card. Made if missing."""
    root = str(root or "").strip()
    if is_smb(root):
        root = root.rstrip("/")
        if share_for(root).readonly:                       # connected, this share, and it takes writes
            raise ValueError(f"{share_for(root).cid} is read-only for this user: nothing can be saved there")
        fs_makedirs(root)
        return root
    root = os.path.normpath(root)
    if not root.startswith("/"):
        raise ValueError("choose a drive on the board first")
    base = None
    for d in drives(demo):
        if d["mounted"] and (root == d["path"] or root.startswith(d["path"].rstrip("/") + "/")):
            if base is None or len(d["path"]) > len(base):
                base = d["path"]
    if base is None:
        raise ValueError(f"{root} is not on a mounted drive (the board's SD card is not used for sweeps)")
    os.makedirs(root, exist_ok=True)
    return root


# ---- the results, as the page writes them -----------------------------------------------
def _f(v):
    return np.nan if v is None or v == "" else float(v)


def _F(vals, shape=None):
    a = np.array([_f(v) for v in vals], dtype="<f8")
    return a.reshape(shape) if shape is not None else a


def _U(vals, shape=None):
    vals = [str(v) for v in vals]
    n = max([1] + [len(s) for s in vals])
    a = np.array(vals, dtype=f"<U{n}") if vals else np.zeros(0, dtype=f"<U{n}")
    return a.reshape(shape) if shape is not None else a


def _num(v):
    """A number in a .csv cell, as the page writes it (JavaScript's String(number))."""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v in (float("inf"), float("-inf")):
            return "Infinity" if v > 0 else "-Infinity"
        if v == int(v) and abs(v) < 1e21:
            return str(int(v))
        s = repr(v)
        if "e" in s:
            m, e = s.split("e")
            e = int(e)
            if -7 < e < 21:
                return np.format_float_positional(v, trim="-")
            return f"{m}e{'+' if e > 0 else '-'}{abs(e)}"
        return s
    return None


def _cell(v):
    if v is None:
        return ""
    n = _num(v)
    if n is not None:
        return n
    return '"' + str(v).replace('"', '""') + '"'


def results(plan, cur, channels, inputs, software="levfb"):
    """The plan's sweeps as the lab's results (and levfb's): arrays for the .npz, the metadata,
    the .csv text and the sweeps (as the page's swResults)."""
    sweeps = list(plan.get("sweeps") or [])
    if cur and not any(z.get("hid") == cur.get("hid") for z in sweeps):
        sweeps.append(cur)
    kind = plan["kind"]
    nch = len(channels)

    def vv(g, inp):
        if g is None:
            return None
        return float(g) * (8192 / 20 if inputs.get(str(inp or 1)) == "HV" else 8192)

    labs = [channels[str(k)].get("label") or f"ch{k}" for k in range(nch) if channels[str(k)].get("configured")]
    arrays, best, best_metric, windows, modules, rows = {}, {}, {}, {}, {}, []
    for z in sweeps:
        lab = z.get("label") or f"ch{z['k']}"
        p = z.get("pass_") or 0
        pre = f"pass{p}_{lab}_"
        pts = z.get("points") or []
        ref = z.get("ref") or None
        ref_w = ref["window"] if ref and (ref.get("window") or 0) > 0 else None
        inp = z.get("input")
        navg = max([1] + [len(q.get("windows") or []) for q in pts])

        def pad(a, v=None):
            a = a or []
            return [a[i] if i < len(a) else v for i in range(navg)]

        def rel(w):
            return None if w is None else (w / ref_w if ref_w else w)

        modes = lambda q, l, key: (q.get("modes") or {}).get(l, {}).get(key) if (q.get("modes") or {}).get(l) else None
        arrays[pre + "requested"] = _F([q["x"] if kind == "phase" else vv(q["x"], inp) for q in pts])
        arrays[pre + "phases"] = _F([q["x"] if kind == "phase" else q.get("phase_set") for q in pts])
        arrays[pre + "gains"] = _F([vv(q["x"], inp) if kind == "gain" else vv(q.get("gain_set"), inp) for q in pts])
        arrays[pre + "metric"] = _F([rel(q.get("window")) for q in pts])
        arrays[pre + "metric_std"] = _F([(q.get("window_std") or 0) / ref_w if ref_w else (q.get("window_std") or 0) for q in pts])
        arrays[pre + "raw_metric"] = _F([q.get("window") for q in pts])
        arrays[pre + "raw_areas"] = _F([v for q in pts for v in pad(q.get("windows"))], (len(pts), navg))
        arrays[pre + "all_axes_metric"] = _F([modes(q, l, "window") for q in pts for l in labs], (len(pts), len(labs)))
        arrays[pre + "saturated"] = np.array([bool(q.get("saturated")) for q in pts], dtype="|b1")
        arrays[pre + "files"] = _U([v for q in pts for v in pad(q.get("files"), "")], (len(pts), navg))
        arrays[pre + "reference"] = np.array(_f(ref_w), dtype="<f8")
        arrays[pre + "T"] = _F([q.get("T") for q in pts])
        arrays[pre + "T_std"] = _F([q.get("T_std") for q in pts])
        arrays[pre + "T_inloop"] = _F([q.get("T_inloop") for q in pts])
        arrays[pre + "corrected"] = np.array([bool(q.get("corrected")) for q in pts], dtype="|b1")
        arrays[pre + "extra_damping_fit"] = _F([q.get("extra_fit") for q in pts])
        arrays[pre + "extra_damping_from_gain"] = _F([q.get("extra_gain") for q in pts])
        arrays[pre + "peak_area_LSB2"] = _F([q.get("area") for q in pts])
        arrays[pre + "peak_area_std"] = _F([q.get("area_std") for q in pts])
        arrays[pre + "all_axes_T"] = _F([modes(q, l, "T") for q in pts for l in labs], (len(pts), len(labs)))
        arrays[pre + "pressure_mbar"] = _F([q.get("mbar") for q in pts])
        arrays[pre + "pressure_source"] = _U([q.get("mbar_source") or "" for q in pts])
        arrays[pre + "time"] = _F([q.get("t") for q in pts])
        arrays[pre + "reference_T"] = np.array(_f(ref.get("T") if ref else None), dtype="<f8")
        if z.get("best") is not None:
            best[lab] = z["best"] if kind == "phase" else vv(z["best"], inp)
            bq = next((q for q in pts if q["x"] == z["best"]), None)
            best_metric[lab] = rel(bq.get("window")) if bq else None
        w = z.get("window") or 2000
        windows[lab] = [z["f"] - w, z["f"] + w]
        modules[lab] = ["levfb", f"channel {z['k']}"]

        def add(q, what):
            un = q.get("unsure")
            rows.append([p, lab, z["k"], what,
                         q.get("x") if kind == "phase" else (q.get("phase_set") if q.get("phase_set") is not None else ""),
                         vv(q.get("x"), inp) if kind == "gain" else (vv(q.get("gain_set"), inp) if q.get("gain_set") is not None else ""),
                         rel(q.get("window")), q.get("window"), q.get("window_std", ""), q.get("T", ""), q.get("T_std", ""),
                         q.get("T_inloop", ""), 1 if q.get("corrected") else (f"unsure: {un}" if un else 0),
                         q.get("area"), q.get("area_std", ""), q.get("f"), q.get("n", 1), 1 if q.get("saturated") else 0,
                         q.get("mbar", ""), " ".join(q.get("files") or []), q.get("mbar_source") or ""])
        if ref:
            add(ref, "reference (feedback off)" if ref.get("mode") == "off" else "reference (as it was)")
        for q in pts:
            add(q, "step")
    st = plan.get("settings") or {}
    meta = dict(
        kind=kind, axes=[channels[str(k)].get("label") or f"ch{k}" for k in plan["channels"]], passes=plan.get("passes"),
        refine_span=plan.get("refine") or None, optimum=best, optimum_metric=best_metric,
        applied=list(best) if plan.get("done") and plan.get("apply") == "best" else [], aborted=plan.get("aborted"),
        iq_modules=modules, psd_windows=windows, board=socket.gethostname(), initial_state=plan.get("snapshot"),
        particle=plan.get("particle"),
        mode_types={channels[str(k)].get("label") or f"ch{k}": channels[str(k)].get("mode_type") or "translational" for k in plan["channels"]},
        n_averages=st.get("avg"), normalised_by_no_fb=st.get("ref") == "off",
        reference="feedback off" if st.get("ref") == "off" else "the channel as it was",
        metric_description="Relative cooling metric as experimentcontrol's: the area under the PSD (V^2, the input's range) within the channel's "
        "frequency +- window, divided by the reference's (with that channel's feedback off when normalised_by_no_fb). levfb also gives the "
        "temperature (K, thermal calibration; in loop corrected for squashing with the closed-loop model) and the peak area above the local floor.",
        units=dict(phases="degrees", gains="V/V (levfb linear gain)", metric="relative", raw_metric="V^2", T="K", peak_area="LSB^2", pressure="mbar"),
        pressure_source="per point: gauge (a live reading), held (the gauge's last reading, kept while the gauge is away) or typed; joined with + when a point's captures differ",
        settings=st, all_axes=labs, datafile=f"{plan['date']}_{plan['measurement']}/{plan['stamp']}{plan['measurement']}.npz",
        done=bool(plan.get("done")), software=software)
    arrays["metadata"] = np.array(json.dumps(meta, separators=(",", ":"), ensure_ascii=False))
    head = ["pass", "axis", "channel", "point", "phase_deg", "gain_VV", "metric", "window_area_V2", "window_area_std", "T_K", "T_std",
            "T_inloop_K", "corrected", "peak_area_LSB2", "peak_area_std", "f_peak_Hz", "averages", "saturated", "pressure_mbar", "files", "pressure_source"]
    text = "".join(",".join(_cell(v) for v in r) + "\r\n" for r in [head] + rows)
    return arrays, meta, text, sweeps


def plot(plan, sweeps, inputs, png, pdf, title):
    """One panel per channel, passes overlaid (as the page's plot). Needs matplotlib."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    kind = plan["kind"]
    chans = plan["channels"]
    fig, axs = plt.subplots(1, len(chans), figsize=(6.4 * len(chans), 4.8), squeeze=False)
    for ax, k in zip(axs[0], chans):
        mine = [z for z in sweeps if int(z["k"]) == int(k)]
        lab = (mine[0].get("label") if mine else None) or f"ch{k}"
        unit = None
        for j, z in enumerate(mine):
            key = "T" if z.get("unit") == "K" else "area"
            unit = "Temperature (K)" if key == "T" else "Peak area (LSB²)"
            s = 8192 / 20 if inputs.get(str(z.get("input") or 1)) == "HV" else 8192
            pts = sorted((q for q in z.get("points") or [] if (q.get(key) or 0) > 0), key=lambda q: q["x"])
            xs = [q["x"] * (1 if kind == "phase" else s) for q in pts]
            ys = [q[key] for q in pts]
            es = [q.get(key + "_std") or 0 for q in pts]
            b = z.get("best")
            bl = "n/a" if b is None else (f"{b:.0f}°" if kind == "phase" else f"{b * s:.3g} V/V")
            line = ax.errorbar(xs, ys, yerr=es, marker="o", ms=3, lw=1.2, capsize=2, label=f"pass {(z.get('pass_') or 0) + 1}, opt: {bl}")
            ref = z.get("ref")
            if ref and (ref.get(key) or 0) > 0 and j == 0:
                ax.axhline(ref[key], ls="--", lw=1, color="0.5",
                           label="feedback off" if ref.get("mode") == "off" else "before")
            del line
        ax.set_yscale("log")
        if kind == "gain":
            ax.set_xscale("log")
        ax.set_xlabel("Phase (°)" if kind == "phase" else "Gain (V/V)")
        ax.set_ylabel(unit or "")
        ax.set_title(f"{lab} (channel {k})", fontsize=10)
        ax.grid(alpha=0.3, which="both")
        if mine:
            ax.legend(fontsize=8)
    fig.suptitle(title, fontsize=10)
    fig.tight_layout()
    fig.savefig(png, dpi=110, format="png")
    fig.savefig(pdf, format="pdf")
    plt.close(fig)


class DriveWriter:
    """Writes on its own thread: raw traces in order, the results (only the newest of those
    waiting), with a status for the page. When a write fails (the RDSS's connection lost, the
    stick pulled out), the files are kept in memory, in order, and written again every 10 s
    until they go (up to HOLD_MAX; beyond that the oldest raw traces are dropped, and counted)."""

    def __init__(self, say, software="levfb"):
        self.say, self.software = say, software
        self.q = queue.Queue()
        self.status = dict(folder=None, nraw=0, bytes=0, results=None, error=None, low=False, plots=None,
                           held=0, held_bytes=0, lost=0, failed=0)
        self._res = {}                                    # folder -> newest results waiting
        self._lock = threading.Lock()
        self._said = set()
        self.held = collections.deque()                    # jobs not written yet (in order)
        self._res_due = set()                              # results to write again once the drive answers
        threading.Thread(target=self._run, daemon=True).start()
        threading.Thread(target=self._retry, daemon=True).start()

    def start(self, folder):
        fs_makedirs(folder)
        if self.status.get("folder") != folder:
            self.status.update(folder=folder, nraw=0, bytes=0, results=None, error=None, low=False, plots=None)
            self._said = set()

    def raw(self, folder, info, data):
        self.q.put(("raw", folder, info, data))

    def text(self, path, text):
        self.q.put(("text", path, text))

    def results(self, folder, plan, cur, channels, inputs, plots=False):
        snap = json.loads(json.dumps(dict(plan=plan, cur=cur, channels=channels, inputs=inputs)))
        with self._lock:
            old = self._res.get(folder)
            self._res[folder] = (snap, plots or (old[1] if old else False))
        self.q.put(("results", folder))

    def idle(self, timeout=60.0):
        t1 = time.time() + timeout
        while (self.q.unfinished_tasks or self._res) and time.time() < t1:
            time.sleep(0.05)
        return not (self.q.unfinished_tasks or self._res)

    def holding(self, under=None):
        """Files still waiting (under a folder, if given)."""
        with self._lock:
            return sum(1 for j in self.held if under is None or str(j[1]).startswith(under))

    def drop(self, under=None):
        with self._lock:
            keep = collections.deque(j for j in self.held if under is not None and not str(j[1]).startswith(under))
            n = len(self.held) - len(keep)
            self.held = keep
            self._count()
        if n:
            self.status["lost"] += n
            self.say(f"{n} files that could not be written were dropped")
        return n

    def _size(self, job):
        return len(job[3]) if job[0] == "raw" else len(job[2]) if job[0] == "text" else 0

    def _count(self):
        self.status["held"] = len(self.held)
        self.status["held_bytes"] = sum(self._size(j) for j in self.held)

    def _hold(self, job, e):
        with self._lock:
            self.held.append(job)
            total = sum(self._size(j) for j in self.held)
            while total > HOLD_MAX and len(self.held) > 1:
                old = self.held.popleft()
                total -= self._size(old)
                self.status["lost"] += 1
                self._once("lost", "the drive has not answered for long: the oldest waiting raw traces are being dropped")
            self._count()
        self.status["error"] = str(e)
        self._once(("hold", type(e).__name__), f"saving on the board's drive failed ({e}): the files are kept and written "
                                               f"again every {RETRY_S:.0f} s")

    def _fail(self, job, e):
        """Not written, and trying again will not help (no permission, read-only, full): counted and
        said, never passed off as saved."""
        self.status["failed"] += 1
        self.status["error"] = f"{_smb_msg(e)}: {self.status['failed']} files NOT written"
        self._once(("fail", type(e).__name__), f"saving on the board's drive failed and cannot be retried ({_smb_msg(e)}): "
                                               "files are not being written")

    def _do(self, job):
        if job[0] == "raw":
            self._raw(*job[1:])
        elif job[0] == "text":
            fs_write(job[1], job[2].encode())

    def _retry(self):
        while True:
            time.sleep(RETRY_S)
            while True:
                with self._lock:
                    job = self.held[0] if self.held else None
                if job is None:
                    break
                try:
                    self._do(job)
                except Exception as e:
                    if _hard(e):                                 # will never go: counted as not written
                        with self._lock:
                            if self.held and self.held[0] is job:
                                self.held.popleft()
                            self._count()
                        self._fail(job, e)
                        continue
                    self.status["error"] = str(e)
                    break
                with self._lock:
                    if self.held and self.held[0] is job:
                        self.held.popleft()
                    self._count()
                    empty = not self.held
                if empty:
                    self.status["error"] = None
                    self.say("the board's drive answers again: the waiting files are written")
                    self._said = {w for w in self._said if not (isinstance(w, tuple) and w[0] == "hold")}
            if not self.held and self._res_due:                 # and the results, as they are now
                with self._lock:
                    due, self._res_due = self._res_due, set()
                for folder in due:
                    with self._lock:
                        if folder not in self._res and folder in getattr(self, "_last_res", {}):
                            self._res[folder] = self._last_res[folder]
                    self.q.put(("results", folder))

    def _once(self, what, msg):
        if what not in self._said:
            self._said.add(what)
            self.say(msg)

    def _run(self):
        while True:
            job = self.q.get()
            try:
                if job[0] in ("raw", "text"):
                    if self.held:                              # the drive is not answering: in line behind the others
                        self._hold(job, self.status.get("error") or "waiting")
                    else:
                        try:
                            self._do(job)
                        except Exception as e:
                            if _hard(e):
                                self._fail(job, e)
                            else:
                                self._hold(job, e)
                else:
                    with self._lock:
                        got = self._res.pop(job[1], None)
                    if got:
                        if not hasattr(self, "_last_res"):
                            self._last_res = {}
                        self._last_res[job[1]] = got
                        try:
                            self._results(job[1], *got)
                        except Exception as e:
                            self.status["error"] = str(e)
                            self._res_due.add(job[1])
                            self._once(("hold", type(e).__name__), f"saving on the board's drive failed ({e}): "
                                                                   f"written again every {RETRY_S:.0f} s")
            except Exception as e:
                self.status["error"] = str(e)
                self._once(("err", type(e).__name__), f"saving on the board's drive failed: {e}")
            finally:
                self.q.task_done()

    def _raw(self, folder, info, data):
        free = fs_free(folder)
        if free < MIN_FREE:
            self.status["low"] = True
            self._once("low", f"the board's drive is nearly full ({free / 2 ** 20:.0f} MB free): raw traces stopped, results still written")
            return
        fs_put(fs_join(folder, info["name"]), data)
        fs_append(fs_join(folder, "streaming_parameter.log"),
                  f"{info['name']};{_num(float(info['fs']))};1;[{info['range_code']}];{info['maxadc']}\n")
        mbar = info.get("mbar")
        fs_append(fs_join(folder, "pressure.log"),
                  f"{time.strftime('%Y-%m-%d_%H-%M-%S', time.localtime(info['t']))},0,0,{'' if mbar is None else _num(float(mbar))},{info.get('source') or ''}\n")
        self.status["nraw"] += 1
        self.status["bytes"] += len(data)

    def _results(self, folder, snap, plots):
        plan = snap["plan"]
        arrays, meta, text, sweeps = results(plan, snap["cur"], snap["channels"], snap["inputs"], self.software)
        import io
        base = fs_join(folder, f"{plan['stamp']}{plan['measurement']}")
        npz = io.BytesIO()
        np.savez(npz, **arrays)
        fs_write(base + ".npz", npz.getvalue())
        fs_write(base + ".json", json.dumps(dict(meta, sweeps=sweeps), indent=1, ensure_ascii=False).encode())
        fs_write(base + ".csv", text.encode())
        self.status["results"] = time.time()
        if plots and any(z.get("points") for z in sweeps):
            try:
                png, pdf = io.BytesIO(), io.BytesIO()
                plot(plan, sweeps, snap["inputs"], png, pdf, f"{self.software} · {plan['measurement']} · {plan['stamp']}")
                fs_write(base + ".png", png.getvalue())
                fs_write(base + ".pdf", pdf.getvalue())
                self.status["plots"] = time.time()
            except ImportError:
                self._once("mpl", "the board has no matplotlib: the sweep's .png and .pdf are not written on its drive "
                                  "(pip3 install matplotlib); the .npz, .json, .csv and raw traces are")
