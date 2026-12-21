"""levfb board server: the browser page and a JSON API. Standard library only
(runs on the Red Pitaya); --demo runs a simulated particle on a PC (numpy, scipy).

    python3 levfb_server.py [--port 8080] [--demo]
"""
from __future__ import annotations

import argparse, contextlib, json, math, os, shutil, socket, struct, subprocess, sys, tempfile, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import levfb_board as lb  # noqa: E402
import updater  # noqa: E402  (default_state names its default repository)


try:
    import shapes  # noqa: E402  (shape, material, mass, inertia, gas damping per kind of motion)
except ImportError:                               # updated from 1.0.x by its older updater: take it from the package
    import glob
    for _s in glob.glob(os.path.join(HERE.rstrip("/") + "_updates", "staged", "*", "board", "shapes.py")):
        shutil.copy2(_s, os.path.join(HERE, "shapes.py"))
        break
    import shapes  # noqa: E402

DENSITY = shapes.DENSITY
GAS_MASS = shapes.GAS_MASS
KB = 1.380649e-23
LABELS = ["x", "y", "z", "a", "b", "c", "d", "e"]   # default labels (a build may have up to NCH_MAX channels)


_MODELS = {}


def particle_model(p: dict):
    """The particle's shapes.Model (cached by its settings)."""
    key = repr(sorted((k, v) for k, v in p.items() if not isinstance(v, (dict, list))))
    m = _MODELS.get(key)
    if m is None:
        if len(_MODELS) > 8:
            _MODELS.clear()
        m = _MODELS[key] = shapes.Model(p)
    return m


def particle_mass(p: dict) -> float:
    """Mass of the particle from its shape, size and material."""
    return particle_model(p).m


def gas_damping(particle: dict, gas: dict, mode_type="translational", axis="x") -> float:
    """Gas damping rate (rad/s) of one kind of motion in the free-molecular regime (Epstein, diffuse
    reflection; for a sphere the same 15.8 R^2 P / (m v) as before): see shapes.py."""
    md = particle_model(particle).modes(gas)
    if mode_type == "librational":
        if not md["librational"]:
            raise ValueError("the particle as set does not librate")
        return md["librational"]["gamma"]
    if mode_type == "rotational":
        return md["rotational"]["gamma"]
    return md["translational"][axis if axis in ("x", "y", "z") else "x"]["gamma"]


def mode_of(c: dict, k: int = 0):
    """A channel's kind of motion and, for a translation, its axis (from its setting, else from its label)."""
    t = c.get("mode_type") or "translational"
    if t not in shapes.MODE_TYPES:
        t = "translational"
    ax = c.get("mode_axis")
    if ax not in ("x", "y", "z"):
        lab = str(c.get("label") or "").strip().lower()
        ax = lab if lab in ("x", "y", "z") else None
    return t, ax


def mode_mass(particle: dict, c: dict, k: int = 0):
    """The mass (kg) or moment of inertia (kg m^2) that sets a channel's mode's thermal motion, and its unit of motion."""
    t, ax = mode_of(c, k)
    md = particle_model(particle).modes(dict(pressure_mbar=1.0, temperature_K=295.0))
    if t == "librational":
        if not md["librational"]:
            raise ValueError("this channel is marked librational, but the particle as set does not librate "
                             "(a sphere in an optical trap, circular polarisation, or not aligned): change the particle, "
                             "its alignment, or the mode type")
        return md["librational"]["m"], "rad"
    if t == "rotational":
        raise ValueError("this channel is marked as a free rotation: it has no thermal calibration (it is not a trapped, "
                         "thermally driven motion)")
    return md["mass_kg"], "m"


def _order(v, default=4):
    """A channel's low-pass: 4 (two stages), 2 (one stage), "butterworth" or "bessel"."""
    v = default if v in (None, "") else v
    o = str(v).strip().lower()
    return o if o in ("butterworth", "bessel") else int(float(o))


def default_state(nch: int = 5) -> dict:
    return dict(
        output=dict(mode="direct", on=False, dc1=0.0, dc2=0.0, a0=0.7, phase0=0.0, lim1=[-1.0, 1.0], lim2=[-1.0, 1.0]),
        tone=dict(freq=0.0, amplitude=0.0),
        inputs={"1": "LV", "2": "LV"},                 # jumpers: LV +-1 V, HV +-20 V
        particle=dict(shape="sphere", diameter_nm=143.0, material="silica (Stöber)"),
        gas=dict(gas="N2", pressure_mbar=1.0, temperature_K=295.0,
                 live=False, port="/dev/ttyUSB0", address=1, units="mbar", driver="hornet", channel=1, baud=0),   # live: read the Hornet gauge (units: as it is set)
        channels={str(k): dict(label=LABELS[k], configured=False, enabled=False, f0=0.0, input=1, q=10.0, order=4,
                               linear_gain=0.0, phase_deg=-90.0, linear_limit=0.5,
                               parametric_gain=0.0, parametric_limit=0.2, lin=[1.0, 0.0], par=[0.0, 0.0],
                               follow=False, follow_fraction=0.25,
                               notches=[], notch_auto=False, notches_used=[]) for k in range(nch)},
        ignore=dict(peaks=[], ranges=[]),               # peaks: {f, tol}; ranges: [f1, f2] (Hz)
        calibration={},                                 # channel -> thermal and loop results
        ui={},                                          # the page's own settings (axes, sweep and calibration fields...)
        save=dict(on=False, root="", raw=True),         # sweeps saved on a drive mounted on the board (drivesave.py)
        rdss=dict(server="rdp.arc.ucl.ac.uk", share="", domain="ad.ucl.ac.uk", user=""),   # the RDSS's address (never the password)
        update_source=dict(kind="github", repo=updater.DEFAULT_REPO, path="", prerelease=False),          # where updates come from (updater.py)
        version=1)


class Controller:
    def __init__(self, board, sim=None, state_file=None):
        self.b, self.sim = board, sim
        self.lock = threading.Lock()
        self.cap_lock = threading.Lock()                # one hardware capture at a time (not the whole server)
        self.log = []
        self.state_file = state_file
        self.state = default_state(getattr(board, "NCH", 5))
        self.rev = 0                                    # bumped on every change (for Sync)
        # live views: the pages viewing (by the id each sends), stopped from another page, and
        # frames shared between pages showing the same thing (one capture serves them all)
        self._viewers = {}
        self._vcond = threading.Condition()
        self._vshare, self._vbusy, self._vseen, self._vseq = {}, set(), {}, 0
        self.gauge_job = dict(running=False)                # the gauge search (Find gauge)
        self.shape_job = dict(running=False)                # Fit shape (a spheroid's aspect ratio from its damping)
        self.gauge = dict(mbar=None, t=0.0, error=None)  # the live reading (not saved: spares the SD card)
        self._fpga = dict(ok=True, id=None, t=0.0)
        self._load()
        import auth
        self.auth_root = HERE if sim is None else os.path.join(tempfile.gettempdir(), "levfb_demo_auth", "levfb")
        os.makedirs(self.auth_root, exist_ok=True)
        self.sessions = auth.Sessions()
        self.vkey = None                                   # the saved connections' key, after a login
        threading.Thread(target=self._upd_confirm, daemon=True).start()
        import drivesave
        self.writer = drivesave.DriveWriter(self.say, software="Lilac IQ (board)")
        threading.Thread(target=self._poll_gauge, daemon=True).start()
        threading.Thread(target=self._pressure_follow, daemon=True).start()
        self._pf_started = True

    # ---- the vacuum gauge ---------------------------------------------------------
    def _poll_gauge(self):
        import gauge as gmod
        dev, opened_for = None, None
        self._fakes = getattr(self, "_fakes", {})
        while True:
            g = self.state["gas"]
            want = (g.get("port"), int(g.get("address", 1)), g.get("units", "mbar"), g.get("driver") or "hornet",
                    int(g.get("channel", 1) or 1), int(g.get("baud", 0) or 0)) if g.get("live") else None
            if getattr(self, "_gauge_pause", False):            # a search has the ports
                want = None
            if want != opened_for and dev is not None:
                dev.close(); dev = None
            if want is None:
                opened_for = None
                self._gauge_idle = True
                time.sleep(0.3)
                continue
            self._gauge_idle = False
            try:
                if dev is None:
                    dev = gmod.open_driver(dict(g, port=self.gauge_port(want[0])))
                    opened_for = want
                p = dev.pressure_mbar()
                self.gauge = dict(mbar=p, t=time.time(), error=None)
                time.sleep(1.0)
            except Exception as e:                              # unplugged, off, wrong set-up: retry
                msg = str(e)
                if isinstance(e, FileNotFoundError):
                    msg = (f"no adapter at {want[0]}: is the USB serial adapter plugged in? "
                           "(Find gauge lists the ports)")
                elif isinstance(e, PermissionError):
                    msg = f"no permission to open {want[0]}"
                self.gauge = dict(mbar=self.gauge.get("mbar"), t=self.gauge.get("t", 0.0), error=msg)
                if dev is not None:
                    dev.close()
                dev, opened_for = None, None
                time.sleep(2.0)

    def gauge_port(self, port):
        """The device behind a port name: the demo's pretend controllers live on pseudo-terminals."""
        import gauge as gmod
        if self.sim is None or not str(port).startswith("demo"):
            return port
        key = "demo:hornet" if port == "demo" else port
        if key not in gmod.DEMO:
            raise gmod.GaugeError(f"no pretend gauge called {port}")
        self._fakes = getattr(self, "_fakes", {})
        if key not in self._fakes:
            self._fakes[key] = gmod.DEMO[key]()
        return self._fakes[key].port

    # ---- finding a gauge: adapters, their check, and the search (read-only: see gauge.py) ----
    def gauge_ports(self):
        import gauge as gmod
        ports = gmod.list_ports()
        if self.sim is not None:
            ids = getattr(self, "_demo_adapter", {})
            ports += [dict(port=k, name="pretend " + k[5:], vendor="", product="", serial=ids.get(k, ""), driver="demo", kind="",
                           id="demo::" + ids.get(k, "")) for k in gmod.DEMO]
        return dict(ports=ports, families=gmod.FAMILIES, analogue=gmod.ANALOGUE, not_searched=gmod.NOT_SEARCHED,
                    last=self.state["gas"].get("last_find"), locked=self._gauge_locked(),
                    in_use=self.state["gas"].get("port") if self.state["gas"].get("live") else None)

    def _gauge_locked(self):
        """A search or an adapter check takes the port from the live reading. Refused while a channel that
        is on has its gain following that reading. Returns the reason, or None."""
        if not self.state["gas"].get("live"):
            return None
        ks = [k for k, c in sorted(self.state["channels"].items(), key=lambda kc: int(kc[0]))
              if c.get("pfollow") and c.get("configured") and c.get("enabled")]
        if not ks:
            return None
        return (f"channel{'s' if len(ks) > 1 else ''} {', '.join(str(k) for k in ks)}: the gain is following the live "
                "pressure, which this would interrupt. Switch the channel off, or untick Gain follows pressure "
                "or live from the gauge, first")

    def _gauge_hold(self):
        """Take the ports from the live reading while a search or a check runs."""
        self._gauge_pause = True
        t0 = time.time()
        while not getattr(self, "_gauge_idle", True) and time.time() - t0 < 4:
            time.sleep(0.05)

    def gauge_check(self, p):
        import gauge as gmod
        if self.gauge_job.get("running"):
            raise ValueError("a search is running")
        if self._gauge_locked():
            raise ValueError(self._gauge_locked())
        self._gauge_hold()
        try:
            return gmod.check_adapter(self.gauge_port(str(p.get("port", ""))), loopback=bool(p.get("loopback")))
        finally:
            self._gauge_pause = False

    def gauge_detect(self, p):
        import gauge as gmod
        if self.gauge_job.get("running"):
            raise ValueError("a search is already running")
        known = [f["id"] for f in gmod.FAMILIES]
        fams = [f for f in p.get("families", []) if f in known]
        ports = [str(x) for x in p.get("ports", [])][:8]
        if not fams or not ports:
            raise ValueError("tick at least one port and one kind of controller")
        if any(str(f).lower().startswith(x) for f in p.get("families", []) for x in gmod.NEVER_SEARCHED):
            raise ValueError("Thyracont and MKS devices are never searched for")
        if self._gauge_locked():
            raise ValueError(self._gauge_locked())
        if not p.get("confirm"):
            raise ValueError("confirm that only the ticked makes are connected to these ports")
        # the adapters as the page showed them when the confirmation was ticked: a different adapter on
        # the same port name since then means different wiring, so the confirmation no longer holds
        now = {x["port"]: x.get("id", "") for x in self.gauge_ports()["ports"]}
        seen = p.get("adapters") if isinstance(p.get("adapters"), dict) else None
        if seen is None:
            raise ValueError("send the adapters as listed (adapters: {port: id}) with the confirmation")
        for x in ports:
            if x not in now:
                raise ValueError(f"adapter changed: {x} is no longer there. Check what is connected and confirm again")
            if seen.get(x) != now[x]:
                raise ValueError(f"adapter changed: {x} is not the adapter that was listed "
                                 f"(USB {seen.get(x) or 'none'} then, {now[x] or 'none'} now). Check what is connected and confirm again")
        addr = lambda key, hi: sorted({int(a) for a in p.get(key, []) if 0 <= int(a) <= hi})[:8]
        opts = dict(hornet_addresses=addr("hornet_addresses", 255) or [1], pv_addresses=addr("pv_addresses", 255))
        if "pfeiffer_pv" in fams and not opts["pv_addresses"]:
            raise ValueError("Pfeiffer Vacuum protocol: give the addresses to ask (they are never swept)")
        job = dict(running=True, cancel=False, i=0, n=1, text="Checking the query strings", log=[], found=[],
                   validation=None, started=time.time(), ports=ports, families=fams)
        self.gauge_job = job

        def run():
            self._gauge_hold()
            names = {self.gauge_port(x) if x.startswith("demo") else x: x for x in ports}
            try:
                def progress(i, n, text):
                    for real, shown in names.items():
                        text = text.replace(real, shown)
                    job.update(i=i, n=max(n, 1), text=text)
                res = gmod.detect(list(names), fams, opts, progress, lambda: job["cancel"])
                for f in res["found"]:
                    f["port"] = names.get(f["port"], f["port"])
                log = res["log"]
                for real, shown in names.items():
                    log = [l.replace(real, shown) for l in log]
                job.update(found=res["found"], log=log, validation=res["validation"],
                           sent={names.get(k, k): v for k, v in res["sent"].items()})
                self.say("gauge search: " + (", ".join(f"{f.get('model', '?')} on {f['port']}" for f in res["found"]) or "nothing answered"))
                if res["found"]:                                # remembered, to tick the same boxes next time
                    hit = sorted({f["port"] for f in res["found"]})
                    self.state["gas"]["last_find"] = dict(
                        ports=hit, families=sorted({f["family"] for f in res["found"]}),
                        hornet_addresses=opts["hornet_addresses"], pv_addresses=opts["pv_addresses"],
                        adapters={x: now.get(x, "") for x in hit}, t=time.time())
                    self._save()
            except Exception as e:
                job["log"] = job.get("log", []) + [f"The search stopped: {e}"]
            finally:
                job.update(running=False, text="Finished" if not job["cancel"] else "Stopped")
                self._gauge_pause = False

        threading.Thread(target=run, daemon=True).start()
        return dict(started=True)

    GAUGE_STALE_S = 5.0

    def pressure_info(self):
        """The pressure in use and where it is from: dict(mbar, source, follow, since).
        source  gauge  the live gauge's reading, less than GAUGE_STALE_S old
                held   the gauge's last reading, kept since the gauge stopped answering
                typed  the typed pressure (the gauge not live, never read, or away and the value typed since)
        follow: whether gain-follows-pressure may use it (a gauge reading, or its stand-in while it is away)."""
        g = self.state["gas"]
        typed = float(g["pressure_mbar"])
        if not g.get("live"):
            return dict(mbar=typed, source="typed", follow=False, since=None)
        gg = self.gauge
        if gg.get("mbar") is not None and time.time() - gg.get("t", 0.0) < self.GAUGE_STALE_S:
            return dict(mbar=float(gg["mbar"]), source="gauge", follow=True, since=None)
        h = g.get("hold")
        if h:
            return dict(mbar=typed, source="typed" if h.get("typed") else "held", follow=True, since=h.get("t"))
        if gg.get("mbar") is not None:                      # just lost, or a search has the port
            return dict(mbar=float(gg["mbar"]), source="held", follow=True, since=gg.get("t"))
        return dict(mbar=typed, source="typed", follow=False, since=None)

    def pressure_now(self):
        return self.pressure_info()["mbar"]

    def gauge_desc(self):
        g = self.state["gas"]
        return f"{g.get('driver') or 'hornet'} on {g.get('port')}, gauge {g.get('channel', 1)}" if g.get("live") else None

    def _gauge_watch(self):
        """Once a second. A live gauge that stops answering: its last reading becomes the typed pressure and
        is held (gas.hold), with a note to update it by hand; typing a pressure then replaces it. The gauge
        answering again takes over (gain following the pressure ramps to it)."""
        g, gg = self.state["gas"], self.gauge
        if not g.get("live"):
            if g.pop("hold", None) is not None:
                self.rev += 1
            return
        fresh = gg.get("mbar") is not None and time.time() - gg.get("t", 0.0) < self.GAUGE_STALE_S
        if fresh:
            h = g.pop("hold", None)
            if h is not None:
                self.say(f"the gauge is back: {float(gg['mbar']):.3g} mbar (was using {float(g['pressure_mbar']):.3g} mbar, "
                         f"{'typed' if h.get('typed') else 'its last reading'})")
                self.rev += 1
                with self.lock:
                    self._save()
            return
        if g.get("hold") or gg.get("mbar") is None or getattr(self, "_gauge_pause", False):
            return
        with self.lock:
            g["pressure_mbar"] = float(gg["mbar"])
            g["hold"] = dict(t=gg.get("t"), mbar=float(gg["mbar"]), typed=False, why=gg.get("error") or "no reading")
            self._save()
        self.rev += 1
        self.say(f"the gauge stopped answering ({g['hold']['why']}): holding its last reading, {float(gg['mbar']):.3g} mbar. "
                 "Type the pressure under Particle and gas to update it by hand")

    # ---- the saved state ------------------------------------------------------
    def _load(self):
        """Restore the saved settings. If the FPGA is still running (the server
        restarted, the board did not), adopt it as it is; after a reboot the
        settings are restored with the outputs off."""
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file) as f:
                saved = json.load(f)
        except Exception as e:
            self.say(f"could not read the saved settings: {e}")
            return
        nch = getattr(self.b, "NCH", 5)
        st = default_state(nch)
        for key, val in saved.items():
            if isinstance(val, dict) and isinstance(st.get(key), dict) and key != "calibration":
                for k2, v2 in val.items():
                    if isinstance(v2, dict) and isinstance(st[key].get(k2), dict):
                        st[key][k2].update(v2)
                    else:
                        st[key][k2] = v2
            else:
                st[key] = val
        for k in [k for k in st["channels"] if not k.isdigit() or int(k) >= nch]:
            st["channels"].pop(k)                         # saved with a bitstream with more channels
        self.state = st
        if (st.get("sweep") or {}).get("running"):                # interrupted by a restart: not running now
            st["sweep"].update(running=False, done=False)
        running = bool(self.b.r.read(0x004) & 2)        # CTRL bit1: outputs on now
        o = st["output"]
        o["on"] = running
        try:
            self._apply_limits(); self.b.set_mode(o["mode"]); self.b.set_dc(o["dc1"], o["dc2"]); self.b.set_iq(o["a0"], o["phase0"])
            for k, c in st["channels"].items():
                if c.get("configured"):
                    self._program(int(k), c)
            self.b.commit()
            self.b.outputs(running)
        except Exception as e:
            self.say(f"could not restore the saved settings: {e}")
            return
        self.say("settings restored" + (" (feedback was running: kept on)" if running else
                                         " with the outputs off"))

    def _save(self):
        self.rev += 1
        if not self.state_file:
            return
        tmp = self.state_file + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.state, f, indent=1)
            os.replace(tmp, self.state_file)
        except Exception as e:
            self.say(f"could not save the settings: {e}")

    def say(self, msg):
        self.log.append(f"{time.strftime('%H:%M:%S')}  {msg}")
        del self.log[:-100]

    # ---- the FPGA image: another program (Red Pitaya's web apps, Jupyter) can replace it
    OVERLAY = "levfbiq"

    def fpga_ok(self, max_age=2.0):
        """True if the FPGA still holds this project's image (its ID register), checked
        at most every max_age seconds."""
        if self.sim is not None:
            return True
        now = time.time()
        if now - self._fpga["t"] > max_age:
            try:
                ident = self.b.r.read(lb.rg.ID)
            except Exception:
                ident = None
            ok = ident == lb.rg.ID_VALUE
            if not ok and self._fpga["ok"]:
                self.say(f"the FPGA no longer holds Lilac IQ (ID 0x{(ident or 0):08x}): another program loaded "
                         f"its own image (Red Pitaya's web apps or Jupyter?). Reload it from the page.")
            self._fpga = dict(ok=ok, id=ident, t=now)
        return self._fpga["ok"]

    def _need_fpga(self):
        if not self.fpga_ok(max_age=0.0):
            raise RuntimeError(f"the FPGA does not hold Lilac IQ (another program replaced it): use Reload on the page")

    def reload_fpga(self):
        """Load this project's image again (overlay.sh), then re-apply every setting,
        with the outputs as they were."""
        if self.sim is not None:
            return
        r = subprocess.run(["/bin/bash", "-lc", f"overlay.sh {self.OVERLAY}"], capture_output=True, text=True, timeout=60)
        self._fpga["t"] = 0.0
        if not self.fpga_ok(max_age=0.0):
            raise RuntimeError(f"reloading did not work (overlay.sh {self.OVERLAY}: {(r.stderr or r.stdout).strip()[-200:]})")
        with self.lock:
            st, o = self.state, self.state["output"]
            self._apply_limits(); self.b.set_mode(o["mode"]); self.b.set_dc(o["dc1"], o["dc2"]); self.b.set_iq(o["a0"], o["phase0"])
            for k, c in st["channels"].items():
                if c.get("configured"):
                    self._program(int(k), c)
            t = st.get("tone") or {}
            if t.get("freq") and t.get("amplitude"):
                self.b.set_test_tone(t["freq"], t["amplitude"])
            self.b.commit()
            self.b.outputs(bool(o["on"]))
            self.b._pre = None                                  # no capture is pending in the new image
        self.rev += 1
        self.say(f"Lilac IQ reloaded into the FPGA; settings re-applied" + (", outputs on" if o["on"] else ""))

    def viewer(self, page, fresh=False, addr="", agent="", what=""):
        """A page asking for a live frame: noted (who, from where, showing what). True if another
        page has stopped its live view (until it is started again there: fresh)."""
        now = time.time()
        with self._vcond:
            v = self._viewers.setdefault(page, dict(stopped=False, since=now))
            if fresh:
                v["stopped"] = False
            v.update(t=now, addr=addr, agent=agent, what=what)
            for k in [k for k, x in self._viewers.items() if now - x["t"] > 120]:
                self._viewers.pop(k, None)
                self._vseen.pop(k, None)
            return v["stopped"]

    def viewers(self, p):
        """POST /api/viewers {"stop_others": <this page's id>} stops every other page's live view
        (they say so, and Start there resumes it); {"stop": <id>} stops one."""
        now = time.time()
        with self._vcond:
            ids = ([k for k, v in self._viewers.items() if k != p["stop_others"] and now - v["t"] < 10]
                   if p.get("stop_others") else [p["stop"]] if p.get("stop") in self._viewers else [])
            for k in ids:
                self._viewers[k]["stopped"] = True
        if ids:
            self.say(f"live view stopped on {len(ids)} other page{'s' if len(ids) > 1 else ''} (to spare the board)")
        return len(ids)

    def _viewers_now(self):
        now = time.time()
        with self._vcond:
            return [dict(id=k, addr=v.get("addr", ""), agent=v.get("agent", ""), what=v.get("what", ""), since=v.get("since"))
                    for k, v in self._viewers.items() if now - v["t"] < 4 and not v["stopped"]]

    def view_shared(self, page, *args):
        """view(), shared between pages: a page gets a frame of these settings that it has not had
        yet if one was made in the last moment (or is being made), else one is made for it."""
        key = tuple(args)
        while True:
            with self._vcond:
                seen = self._vseen.get(page, 0)
                sh = self._vshare.get(key)
                if sh and sh["seq"] > seen and time.time() - sh["t"] < max(1.0, 2 * float(args[3])):
                    self._vseen[page] = sh["seq"]
                    return sh["data"], dict(sh["info"], shared=True)
                if key in self._vbusy:                   # being made for another page: wait for it
                    self._vcond.wait(timeout=10)
                    continue
                self._vbusy.add(key)
            try:
                data, info = self.view(*args)
            except BaseException:
                with self._vcond:
                    self._vbusy.discard(key)
                    self._vcond.notify_all()
                raise
            with self._vcond:
                self._vbusy.discard(key)
                self._vseq += 1
                self._vshare[key] = dict(seq=self._vseq, t=time.time(), data=data, info=info)
                for k in sorted(self._vshare, key=lambda q: self._vshare[q]["t"])[:-4]:
                    self._vshare.pop(k, None)            # the latest few settings only
                self._vseen[page] = self._vseq
                self._vcond.notify_all()
            return data, info

    def full_state(self):
        t_state = time.perf_counter()
        ok = self.fpga_ok()
        st = json.loads(json.dumps({k: ({kk: vv for kk, vv in v.items() if kk != "sweeps"} if k.endswith("_plan") and isinstance(v, dict) else v)
                                    for k, v in self.state.items() if k != "sweep_history"}))
        for k, v in self.state.items():                  # how many of a plan's sweeps are finished
            if k.endswith("_plan") and isinstance(v, dict):
                st[k]["n_sweeps"] = len(v.get("sweeps", []))
        st["fpga"] = dict(ok=ok, id=None if self._fpga["id"] is None else f"0x{self._fpga['id']:08x}")
        st["save_status"] = dict(self.writer.status)
        st["viewers"] = self._viewers_now()
        st["state_ms"] = round(1e3 * (time.perf_counter() - t_state), 1)   # the board's time to make this (so far)
        import drivesave
        import importlib.util
        import auth
        conn = [dict(cid=sh.cid, root=sh.root(), error=sh.error, readonly=sh.readonly, saved=sh.cfg.get("sid"),
                     **{k: sh.cfg[k] for k in ("server", "port", "share", "subdir", "user", "domain", "label", "preset")})
                for sh in list(drivesave.SHARES.values())]
        vault = ("none" if not auth.has_password(self.auth_root) else "unavailable" if not auth.vault_available()
                 else "open" if self.vkey is not None else "locked")
        saved = []
        if self.vkey is not None:
            try:
                saved = [{k: v for k, v in e.items() if k != "password"}
                         for e in auth.vault_load(self.vkey, self.auth_root).get("connections", [])]
            except Exception:
                vault = "damaged"
        st["shares"] = dict(connected=conn, saved=saved, vault=vault, error=getattr(self, "_share_err", None),
                            client=importlib.util.find_spec("smbclient") is not None,
                            installing=bool(getattr(self, "_smb_installing", False)))
        st["access"] = dict(password=auth.has_password(self.auth_root), keys=auth.list_keys(self.auth_root)
                            if auth.has_password(self.auth_root) else [])
        st["https_port"] = getattr(self, "https_port", None)
        st["has_limits"] = bool(getattr(self.b, "HAS_LIMITS", False))   # the bitstream holds the output limits
        st["tls"] = dict(getattr(self, "tls_info", None) or {})
        st["software"] = self.software()
        st["record"] = dict(getattr(self, "rec", None) or {})
        st["rev"] = self.rev
        st["demo"] = self.sim is not None
        st["log"] = self.log[-20:]
        st["gauge"] = dict(self.gauge, age=(time.time() - self.gauge["t"]) if self.gauge["t"] else None)
        st["pressure"] = dict(self.pressure_info(), gauge=self.gauge_desc())
        st["gauge_job"] = {k: v for k, v in self.gauge_job.items() if k != "cancel"}
        st["shape_job"] = {k: v for k, v in self.shape_job.items() if k != "cancel"}
        try:
            gas_now = dict(st["gas"], pressure_mbar=self.pressure_now())
            mdl = particle_model(st["particle"])
            md = mdl.modes(gas_now)
            chans = {}
            for kk, cc in st["channels"].items():
                t, ax = mode_of(cc, int(kk))
                d = md["translational"][ax or "x"] if t == "translational" else md[t]
                chans[kk] = dict(type=t, axis=ax, m=d["m"] if d else None, gamma=d["gamma"] if d else None,
                                 unit="rad" if t != "translational" else "m",
                                 drift=self._drift_slope(kk))
            st["derived"] = dict(mass_kg=mdl.m, pressure_mbar=gas_now["pressure_mbar"],
                                 gas_damping=md["translational"]["x"]["gamma"], modes=md, channels=chans,
                                 volume_m3=shapes.volume(mdl.p), extents_nm=list(shapes.extents(mdl.p)),
                                 density=shapes.density(mdl.p))
        except Exception as e:
            st["derived"] = dict(error=str(e))
        return st

    def status(self):                                   # kept for older pages and scripts
        return self.full_state()

    def update(self, p):
        """Merge settings that need no hardware change: particle, gas, input
        jumpers, ignored peaks and ranges, channel labels and tracking."""
        st = self.state
        with self.lock:
            if "particle" in p:
                new = dict(st["particle"], **p["particle"])
                new = shapes.normalise(new)              # checks the values, fills in the new shape's defaults
                particle_model(new)                      # and that the model can be built (numpy for non-spheres)
                st["particle"] = new
            if "gas" in p:
                for k, v in p["gas"].items():
                    if k in ("pressure_mbar", "temperature_K"):
                        if k == "pressure_mbar" and not float(v) > 0:
                            raise ValueError("the pressure must be above zero")
                        if k == "pressure_mbar" and st["gas"].get("hold") and float(v) != float(st["gas"][k]):
                            st["gas"]["hold"].update(typed=True, typed_t=time.time())    # updated by hand while the gauge is away
                            self.say(f"pressure typed while the gauge is away: {float(v):.3g} mbar")
                        st["gas"][k] = float(v)
                    elif k == "live":
                        if bool(v) != bool(st["gas"].get("live")):   # a new start: no reading yet, nothing held
                            self.gauge = dict(mbar=None, t=0.0, error=None)
                            st["gas"].pop("hold", None)
                        st["gas"][k] = bool(v)
                    elif k == "port":
                        st["gas"][k] = str(v)
                    elif k in ("address", "channel", "baud"):
                        st["gas"][k] = int(v or 0)
                    elif k == "driver":
                        import gauge as gmod
                        if v not in gmod.DRIVERS:
                            raise ValueError("unknown gauge type")
                        st["gas"][k] = v
                    elif k == "units":
                        if v not in ("mbar", "Torr", "Pa"):
                            raise ValueError("gauge units: mbar, Torr or Pa")
                        st["gas"][k] = v
            if "inputs" in p:
                for k, v in p["inputs"].items():
                    if v not in ("LV", "HV"):
                        raise ValueError("jumper setting is LV or HV")
                    st["inputs"][str(k)] = v
            if "ui" in p:                               # the page's settings, so every window shows the same
                u = p["ui"]
                if not isinstance(u, dict) or len(json.dumps(u)) > 8000:
                    raise ValueError("ui: a small object")
                st.setdefault("ui", {}).update({str(k)[:40]: v for k, v in u.items()
                                                if isinstance(v, (str, bool, int, float, list)) or v is None})
            if "ignore" in p:
                st["ignore"] = dict(peaks=list(p["ignore"].get("peaks", [])),
                                    ranges=list(p["ignore"].get("ranges", [])))
            for k, meta in p.get("channels", {}).items():
                c = st["channels"][str(k)]
                if meta.get("clear"):                   # remove the channel's peak (mislabelled)
                    if c.get("configured"):
                        self.b.channel_off(int(k))
                    c.update(configured=False, enabled=False, f0=0.0, notches_used=[])
                    st["calibration"].pop(str(k), None)  # it belonged to the wrong peak
                    self._refresh_auto_notches(int(k))
                    self.b.commit()
                    self.say(f"channel {k} ({c['label']}): peak removed")
                for key in ("label", "follow", "follow_fraction"):
                    if key in meta:
                        c[key] = meta[key]
                if "mode_type" in meta:
                    if meta["mode_type"] not in shapes.MODE_TYPES:
                        raise ValueError(f"mode type is one of {', '.join(shapes.MODE_TYPES)}")
                    if meta["mode_type"] != c.get("mode_type", "translational"):
                        self.say(f"channel {k} ({c.get('label')}): marked {meta['mode_type']}")
                    c["mode_type"] = meta["mode_type"]
                if "mode_axis" in meta:
                    if meta["mode_axis"] not in ("x", "y", "z", None, ""):
                        raise ValueError("the axis is x, y or z")
                    c["mode_axis"] = meta["mode_axis"] or None
            self._save()

    # ---- hardware ---------------------------------------------------------------
    def set_output(self, p, who=None):
        """Change the outputs' settings sent (the rest stay as the board has them)."""
        b, o = self.b, self.state["output"]
        was = bool(o["on"])
        with self.lock:
            for k in ("lim1", "lim2"):                    # [lowest, highest], volts on the ±1 V outputs
                if k in p:
                    lo, hi = (max(-1.0, min(1.0, float(x))) for x in p[k])
                    if lo >= hi:
                        raise ValueError(f"OUT{k[-1]}: the lowest level must be below the highest")
                    o[k] = [lo, hi]
            limited = any(list(o.get(k, [-1.0, 1.0])) != [-1.0, 1.0] for k in ("lim1", "lim2"))
            if p.get("on", o["on"]) and limited and not getattr(b, "HAS_LIMITS", False):
                raise ValueError("this bitstream cannot hold the outputs to their limits: install the new "
                                 "bitstream (Software), or set the limits back to -1 to +1 V")
            o.update({k: p[k] for k in ("mode", "on", "dc1", "dc2", "a0", "phase0") if k in p})
            self._apply_limits()
            b.set_mode(o["mode"])
            b.set_dc(float(o["dc1"]), float(o["dc2"]))
            b.set_iq(float(o["a0"]), float(o["phase0"]))
            b.outputs(bool(o["on"]))
            self._save()
        changed = ", ".join(f"{k} {p[k]}" for k in ("mode", "dc1", "dc2", "a0", "phase0", "lim1", "lim2") if k in p)
        turned = "" if bool(o["on"]) == was else ("outputs switched ON" if o["on"] else "outputs switched OFF")
        self.say("output: " + "; ".join(x for x in (turned, changed) if x) + (f" (from {who})" if who else ""))

    def _apply_limits(self):
        """The outputs' limits to the FPGA (a bitstream without them ignores the registers)."""
        o = self.state["output"]
        self.b.set_limits(tuple(o.get("lim1") or (-1.0, 1.0)), tuple(o.get("lim2") or (-1.0, 1.0)))

    def _notches(self, k, c):
        """The channel's notches: those typed, then (with auto) the other labelled
        modes on the same input, nearest first, as many as fit."""
        manual = [float(f) for f in c.get("notches", []) if float(f) > 0]
        room = self.b.notch_capacity(_order(c.get("order")), float(c.get("phase_deg", -90.0)),
                                     bool(float(c.get("parametric_gain", 0.0))))
        out = list(manual)
        if c.get("notch_auto"):
            f0 = float(c["f0"])
            others = sorted((float(o["f0"]) for kk, o in self.state["channels"].items()
                             if int(kk) != k and o.get("configured") and float(o.get("f0", 0)) > 0
                             and int(o.get("input", 1)) == int(c.get("input", 1))
                             and abs(float(o["f0"]) - f0) > max(1e3, float(o["f0"]) / 20)),
                            key=lambda f: abs(f - f0))
            for f in others:
                if len(out) >= room:
                    break
                if all(abs(f - m) > 1e3 for m in out):
                    out.append(f)
        return out

    def _program(self, k, c):
        c["notches_used"] = self._notches(k, c)
        self.b.configure_channel(
            k, float(c["f0"]), input=int(c.get("input", 1)), q=float(c.get("q", 2.0)),
            linear_gain=float(c.get("linear_gain", 0.0)), phase_deg=float(c.get("phase_deg", -90.0)),
            linear_limit=float(c.get("linear_limit", 0.5)),
            parametric_gain=float(c.get("parametric_gain", 0.0)),
            parametric_limit=float(c.get("parametric_limit", 0.2)), order=_order(c.get("order")),
            notches=c["notches_used"])
        if c.get("enabled", True):
            self.b.route(k, lin=tuple(c.get("lin", (0, 0))), par=tuple(c.get("par", (0, 0))))
        else:
            self.b.channel_off(k)

    def _refresh_auto_notches(self, changed):
        """Channels with automatic notches follow the other channels' frequencies."""
        for kk, o in self.state["channels"].items():
            if int(kk) != changed and o.get("configured") and o.get("notch_auto"):
                if self._notches(int(kk), o) != o.get("notches_used"):
                    try:
                        self._program(int(kk), o)
                    except ValueError as e:
                        self.say(f"channel {kk}: automatic notches not updated: {e}")

    def set_channel(self, p):
        """Configure channel k and switch it on (enable: false keeps it off)."""
        k = int(p["k"])
        c = self.state["channels"][str(k)]
        if not float(p.get("f0", c["f0"]) or 0) > 0:
            raise ValueError("set the channel's frequency first")
        with self.lock:
            backup = json.loads(json.dumps(c))
            try:
                self._apply_channel(k, c, p)
            except Exception:
                c.clear(); c.update(backup)              # the board refused: keep what it runs
                raise
            self._save()
        self.say(f"channel {k} ({c['label']}): {float(c['f0']) / 1e3:.2f} kHz on IN{c['input']}, "
                 f"{'on' if c['enabled'] else 'off'}"
                 + (f", notches {', '.join(f'{f / 1e3:.1f}' for f in c['notches_used'])} kHz" if c.get('notches_used') else ""))

    def _apply_channel(self, k, c, p):
        if p.get("from_follow") and not (c.get("configured") and c.get("enabled")):
            raise ValueError(f"channel {k} is off: follow does not switch it on")
        if not p.get("from_follow"):                     # the frequency the user set: follow's anchor
            c["f0_anchor"] = float(p.get("f0", c.get("f0", 0.0)))
        pf_was, g_was = bool(c.get("pfollow")), float(c.get("linear_gain", 0.0))
        for key in ("f0", "input", "q", "order", "notches", "notch_auto", "linear_gain", "phase_deg",
                    "linear_limit", "parametric_gain",
                    "parametric_limit", "lin", "par", "label", "follow", "follow_fraction",
                    "pfollow", "pf_min", "pf_max"):
            if key in p:
                c[key] = p[key]
        # gain following the pressure: a gain set by hand (or Apply best) becomes the new
        # reference, at the pressure of the next fresh reading; switching it on anchors there too
        g_new = float(c.get("linear_gain", 0.0))
        if not c.get("pfollow"):
            c.pop("pf_ref_gain", None); c.pop("pf_ref_mbar", None); c.pop("pf_status", None)
        elif not pf_was or abs(g_new - g_was) > 0.01 * abs(g_was) + 1e-30:
            c["pf_ref_gain"], c["pf_ref_mbar"] = None, None
            c["pf_status"] = "waiting for a fresh gauge reading to set the reference"
        c["configured"] = True
        c["enabled"] = bool(p.get("enable", True))
        self._program(k, c)
        self._refresh_auto_notches(k)
        self.b.commit()

    def channel_off(self, k):
        with self.lock:
            self.b.channel_off(int(k))
            self.state["channels"][str(k)]["enabled"] = False
            self._save()
        self.say(f"channel {k} off")

    CAP_CHUNK_S = 1.0          # longest single capture (the capture memory holds about 4 s)

    def _capture(self, seconds, source):
        """IN1/IN2 (source 0, 1) for `seconds` at 2 MS/s, LSB. Long ones are taken in chunks of
        at most CAP_CHUNK_S, joined: between them the page's spectrum gets its turn, and a sweep
        being stopped stops after the chunk."""
        fs = 125e6 / 62
        n = int(seconds * fs)
        if self.sim is not None:
            return self.sim.inputs(self.b, n, fs)[source], fs
        import numpy as np
        self._need_fpga()
        dec = 62
        shift = max(0, math.ceil(math.log2(dec)) - 2)
        parts, left, step = [], n, int(self.CAP_CHUNK_S * fs)
        sweeping = threading.current_thread() is getattr(self, "_sweep_thread", None)
        while left > 0:
            if parts and sweeping and self._sweep_stop:
                break
            m = min(left, step)
            with self.cap_lock:
                fast, _ = self.b.capture_raw(n_fast=m, n_stream=4, dec=dec, sources=(source, source))
            parts.append(fast[:, 0].astype(float) * (2 ** shift / dec))
            left -= len(parts[-1]) if len(parts[-1]) else m
        return (parts[0] if len(parts) == 1 else np.concatenate(parts)), fs

    class Busy(Exception):
        """The capture is in use by a sweep: the page tries again shortly."""

    @contextlib.contextmanager
    def _view_lock(self):
        """The capture for the page's view: while a sweep is running the page does not wait
        behind it (it gets Busy and asks again); otherwise it waits its turn."""
        if not self.cap_lock.acquire(timeout=0.3 if (self._sweep_running() or self._recording()) else 20.0):
            raise self.Busy("the sweep is measuring: the spectrum carries on between its captures")
        try:
            yield
        finally:
            self.cap_lock.release()

    def calibrate(self, p):
        try:
            import numpy  # noqa: F401
        except ImportError:
            raise RuntimeError("the calibration needs numpy on the board: "
                               "apt install python3-numpy (or pip install numpy)")
        import calibrate
        step = p["step"]
        cal = calibrate.Calibrator(self.b, self._capture, log=self.say)
        res = self.__dict__.setdefault("cal", {})
        with self.lock:
            if step == "thermal":
                if p.get("mass"):
                    mass = float(p["mass"])
                elif "k" in p:                          # the channel's mode: a mass, or for a libration a moment of inertia
                    mass, _ = mode_mass(self.state["particle"], self.state["channels"][str(int(p["k"]))], int(p["k"]))
                else:
                    mass = particle_mass(self.state["particle"])
                res["thermal"] = cal.thermal(float(p["f0"]), int(p.get("source", 0)), mass,
                                             float(p.get("temperature", self.state["gas"]["temperature_K"])),
                                             others=[f for f in self._others(int(p.get("k", -1)))
                                                     if abs(f - float(p["f0"])) > 1.5e3])
            elif step == "loop":
                th = res.get("thermal")
                if not th:
                    raise ValueError("run the thermal step first")
                others = [float(f) for f in p.get("others", [])] + \
                         [float(c["f0"]) for c in self.state["channels"].values()
                          if c.get("configured") and abs(float(c["f0"]) - th["f"]) > 0.02 * th["f"]]
                try:
                    res["loop"] = cal.loop(th["f"], int(p.get("source", 0)), th["gamma"], others=others,
                                           thermal_rms=math.sqrt(th["area"]) if th.get("area") else None)
                finally:                                # the tone set by hand, if any, back as it was
                    t = self.state.get("tone") or {}
                    self.b.set_test_tone(t.get("freq", 0.0), t.get("amplitude", 0.0))
            elif step == "damp":
                th, lp = res.get("thermal"), res.get("loop")
                if not (th and lp):
                    raise ValueError("run the thermal and loop steps first")
                ch = self.state["channels"][str(int(p["k"]))]
                res["damp"] = cal.damp(int(p["k"]), th["f"], lp, float(p.get("factor", 4)) * th["gamma"],
                                       int(p.get("source", 0)), q=float(p.get("q", ch.get("q", 10.0))),
                                       order=_order(p.get("order", ch.get("order", 4))))
            else:
                raise ValueError("step is thermal, loop or damp")
        out = {k: {kk: (str(vv) if isinstance(vv, complex) else vv) for kk, vv in v.items()} for k, v in res.items()}
        if "k" in p and step == "thermal":                # keep the calibration with its channel
            rec = dict(out["thermal"], input=int(p.get("source", 0)) + 1)
            try:                                          # for scaling to the gas damping at a later pressure
                pi = self.pressure_info()
                rec["pressure_mbar"], rec["pressure_source"] = pi["mbar"], pi["source"]
                t, ax = mode_of(self.state["channels"][str(int(p["k"]))], int(p["k"]))
                rec["mode_type"], rec["mode_axis"], rec["unit"] = t, ax, ("rad" if t == "librational" else "m")
                rec["gas_damping"] = gas_damping(self.state["particle"], dict(self.state["gas"], pressure_mbar=rec["pressure_mbar"]), t, ax)
            except Exception:
                pass
            self.state["calibration"][str(int(p["k"]))] = rec
            self._save()
        if step == "damp":
            k = str(int(p["k"]))
            c = self.state["channels"][k]
            c.update(dict(q=float(p.get("q", c.get("q", 10.0))), order=_order(p.get("order", c.get("order", 4)))))
            c.update(dict(configured=True, enabled=True, f0=res["thermal"]["f"], input=int(p.get("source", 0)) + 1,
                          linear_gain=res["damp"]["gain"], phase_deg=res["damp"]["phase_deg"], lin=[1.0, 0.0]))
            rec = self.state["calibration"].get(k)
            if rec is not None:                           # what the gain gives: extra damping per unit gain
                rec["damp"] = dict(gain=res["damp"]["gain"], phase_deg=res["damp"]["phase_deg"],
                                   extra=float(p.get("factor", 4)) * res["thermal"]["gamma"], gamma=res["thermal"]["gamma"])
            self._save()
        return out

    def shutdown(self):
        """Switch the outputs off, then power the board down cleanly, so the SD
        card is not damaged (unplugging a running board can corrupt it)."""
        with self.lock:
            try:
                self.b.set_test_tone(0.0, 0.0)
                self.b.outputs(False)
                self.state["output"]["on"] = False
                self.state["tone"] = dict(freq=0.0, amplitude=0.0)
                self._save()
            except Exception as e:                 # still shut down
                self.say(f"could not switch the outputs off: {e}")
        if self.sim is not None:
            self.say("demo: shut-down requested (outputs off; nothing else done)")
            return
        self.say("shutting down: outputs off; wait until the green LED stops, about 15 s, before removing power")
        threading.Timer(1.0, lambda: subprocess.run(["systemctl", "poweroff"])).start()

    def set_tone(self, p):
        t = self.state["tone"]
        t.update({k: float(p[k]) for k in ("freq", "amplitude") if k in p})   # what was sent; the rest as it is
        with self.lock:
            self.b.set_test_tone(t["freq"], t["amplitude"])
            self._save()

    # ---------------------------------------------------------------- sweeps: phase or gain
    SWEEP_KEY = {"phase": "sweep", "gain": "gsweep"}
    RAW_KEEP_BYTES = 96 * 2 ** 20   # raw traces kept for the page to fetch (then dropped, oldest first)
    PS_RANGE = {1: 6, 20: 10}       # PicoScope 5000 range codes for +-1 V and +-20 V (the lab's .bin format)

    def _sweep_running(self):
        t = getattr(self, "_sweep_thread", None)
        return t is not None and t.is_alive()

    def _sweep_channel(self):
        """The channel a running sweep is on, or None."""
        if not self._sweep_running():
            return None
        sw = self.state.get(self.SWEEP_KEY.get(getattr(self, "_sweep_kind", "phase"), "sweep")) or {}
        return int(sw["k"]) if "k" in sw else None

    def sweep(self, p):
        """Sweep the phase or the gain of one channel, or of several one after another.

        kind "phase" (default): the linear phase from `start` to `stop` degrees, evenly; with
        `relative`, `start` and `stop` are offsets from each channel's phase when its turn comes
        (e.g. -90 and 90: ± 90° about it, whatever phase each channel of a plan runs at).
        kind "gain": the linear gain from `start` to `stop` times its present value, evenly
        on a log scale. `channels` (a list; default [k]): swept in turn, each held at its best
        while the next is swept; `passes` times over the list, from the second pass only
        within `refine` around the best (degrees; for gain a factor: best / refine to best x
        refine). At each step, after `settle` s, the mode is measured `avg` times for `measure`
        s each (mean and spread): the peak's area above the background, over +-5 of its widths
        (as the page's temperature column), as a temperature when thermally calibrated (in
        loop, corrected for squashing), else in LSB^2; also the lab's window metric (the area
        under the spectrum over f0 +- `window` Hz, V^2) and every labelled mode on the same
        input. `ref`: "current" (default, the channel as it is) or "off" (its gain at 0) is
        measured first. Gains change in ramps (`ramp`, default on). A point with the input at
        full scale is not used. `raw`: keep each capture for the page to save (GET
        /api/sweep_raw). It stops by itself if the mode grows `limit` times (default 20) above
        the lowest seen. Afterwards the channels go back to their settings before the sweep, or
        to the best with `at_end` "best" (end_at_best). POST abort: true to stop after the
        current step, resume: true to carry on, reset: true to clear, apply: true to set the
        best. Background thread; one sweep at a time."""
        kind = p.get("kind", "phase")
        if kind not in self.SWEEP_KEY:
            raise ValueError(f"unknown sweep kind {kind}: phase or gain")
        key = self.SWEEP_KEY[kind]
        pkey = key + "_plan"
        running = self._sweep_running()
        for kk in self.SWEEP_KEY.values():                    # a stale flag (interrupted): not running
            for s in (self.state.get(kk), self.state.get(kk + "_plan")):
                if s and s.get("running") and not running:
                    s["running"] = False
        if p.get("abort"):                                # stops after the capture in hand (the page is not kept waiting)
            if running:
                self._sweep_stop = True
                self.say(f"{getattr(self, '_sweep_kind', 'phase')} sweep: stopping…")
            return
        if running:
            raise ValueError(f"a {getattr(self, '_sweep_kind', 'phase')} sweep is already running")
        if self._recording() and not p.get("reset"):
            raise ValueError("recording: start the sweep after it (or stop it)")
        plan = self.state.get(pkey) or {}
        if p.get("reset"):
            self.state[key] = None
            self.state[pkey] = None
            self.rev += 1
            self._save()
            return
        if p.get("resume"):
            if not plan or plan.get("done") or plan.get("index", 0) >= len(plan.get("order", [])):
                raise ValueError(f"no unfinished {kind} sweep to resume")
            for k in plan["channels"]:
                c = self.state["channels"][str(k)]
                if not (c.get("configured") and c.get("enabled")):
                    raise ValueError(f"channel {k} is off: switch it on first")
            plan.update(running=True)
            self.say(f"{kind} sweep resumed")
        else:
            chans = [int(x) for x in (p.get("channels") or [p["k"]])]
            if not chans or len(set(chans)) != len(chans):
                raise ValueError("channels: one or more different channels")
            for k in chans:
                c = self.state["channels"][str(k)]
                if not (c.get("configured") and c.get("enabled")):
                    raise ValueError(f"channel {k} is off: set it up with some gain and switch it on first")
                if float(c.get("linear_gain", 0.0)) == 0:
                    raise ValueError(f"channel {k} has no gain: set a starting gain first" +
                                     (" (the sweep scales it)" if kind == "gain" else " (a phase sweep needs some gain)"))
            if kind == "gain":
                a, b = float(p.get("start", 0.25)), float(p.get("stop", 4.0))
                if not (a > 0 and b > 0):
                    raise ValueError("a gain sweep's From and To are multiples of the present gain: both above 0")
            else:
                a, b = float(p.get("start", -180.0)), float(p.get("stop", 180.0))
            relative = kind == "phase" and bool(p.get("relative"))
            meas = int(p.get("meas", 0) or 0)
            if meas not in (0, 1, 2):
                raise ValueError("measure on IN1 or IN2 (or 0: each channel's own input)")
            passes = max(1, min(5, int(p.get("passes", 1) or 1)))
            refine = float(p.get("refine") or 0)
            ref = p.get("ref", "current")
            if ref not in ("current", "off"):
                raise ValueError("ref: current or off")
            name = "".join(ch for ch in str(p.get("name") or "") if ch.isalnum() or ch in "-_")[:60] or \
                "_".join(self.state["channels"][str(k)].get("label", str(k)) for k in chans)
            t0 = time.time()
            measurement = f"levfbFeedback{kind.capitalize()}Sweep_{name}"
            plan = dict(kind=kind, gid=f"{kind}-plan-{int(t0 * 1000)}", channels=chans, passes=passes,
                        refine=refine, name=name, measurement=measurement, t0=t0,
                        date=time.strftime("%Y%m%d", time.localtime(t0)),
                        stamp=time.strftime("%Y%m%d_%H%M%S", time.localtime(t0)),
                        order=[[q, k] for q in range(passes) for k in chans], index=0,
                        best={}, sweeps=[], running=True, done=False, aborted=None,
                        apply="best" if (p.get("at_end") == "best" or p.get("end_at_best")) else "restore",
                        particle=dict(self.state["particle"]),
                        snapshot={str(k): dict(phase_deg=float(self.state["channels"][str(k)].get("phase_deg", 0.0)),
                                               linear_gain=float(self.state["channels"][str(k)].get("linear_gain", 0.0)))
                                  for k in chans},
                        settings=dict(start=a, stop=b, steps=max(2, min(73, int(p.get("steps", 13)))),
                                      settle=float(p.get("settle", 1.0)), measure=float(p.get("measure", 0.5)),
                                      avg=max(1, min(20, int(p.get("avg", 1) or 1))),
                                      window=float(p.get("window", 2000.0) or 2000.0),
                                      limit=float(p.get("limit", 20.0)), meas=meas, ref=ref,
                                      ramp=bool(p.get("ramp", True)), raw=bool(p.get("raw", False)),
                                      relative=relative))
            sv = self.state.get("save") or {}
            if sv.get("on"):
                import drivesave
                try:
                    root = drivesave.check_root(sv.get("root"), demo=self.sim is not None)
                except Exception as e:
                    raise ValueError(f"saving on the board's drive: {e} (untick it to sweep without saving there)")
                plan["save_dir"] = os.path.join(root, f"{plan['date']}_{plan['measurement']}")
                plan["settings"]["raw"] = plan["settings"]["raw"] or bool(sv.get("raw", True))
            self.state[pkey] = plan
            self.state[key] = None
            rng = (f"{a:+.0f} to {b:+.0f} degrees about each channel's phase" if relative else
                   f"{a:+.0f} to {b:+.0f} degrees" if kind == "phase" else f"{a:g} to {b:g} times the gain")
            who = ", ".join(f"{k} ({self.state['channels'][str(k)].get('label', '')})" for k in chans)
            self.say(f"{kind} sweep on channel{'s' if len(chans) > 1 else ''} {who}: {rng} in "
                     f"{plan['settings']['steps']} steps" + (f", {passes} passes" if passes > 1 else "") +
                     f", reference {'with the feedback off' if ref == 'off' else 'as it is'}")
        self._sweep_stop = False
        self._sweep_kind = kind
        self.rev += 1
        self._sweep_thread = threading.Thread(target=self._plan_run, args=(key,), daemon=True)
        self._sweep_thread.start()

    def _new_subsweep(self, plan, q, k):
        """The sweep of one channel in a plan (pass q): its own record, as the page shows it."""
        s = plan["settings"]
        kind = plan["kind"]
        c = self.state["channels"][str(k)]
        meas = int(s["meas"] or c.get("input", 1))
        before = float(c.get("phase_deg" if kind == "phase" else "linear_gain", 0.0))
        a, b = s["start"], s["stop"]
        if kind == "phase" and s.get("relative"):
            a, b = before + a, before + b                      # about this channel's phase, as it is now
        if q > 0 and plan.get("refine") and plan["best"].get(str(k)) is not None:
            r = plan["refine"]
            if kind == "phase":
                a, b = before - r / 2, before + r / 2           # (the channel is held at its best)
            else:
                a, b = 1.0 / max(r, 1.0001), max(r, 1.0001)
        cal = self._cal_for(k, meas, float(c["f0"]))
        sw = dict(kind=kind, k=k, label=c.get("label", ""), f=float(c["f0"]), input=int(c.get("input", 1)), meas=meas,
                  start=a, stop=b, steps=s["steps"], settle=s["settle"], measure=s["measure"], avg=s["avg"],
                  window=s["window"], limit=s["limit"], ref_mode=s["ref"], ramp=s["ramp"], raw=s["raw"],
                  before=before, points=[], next=0, unit="K" if cal else "LSB^2", running=True, best=None,
                  done=False, ref=None, best_edge=False, gid=plan["gid"], pass_=q,
                  measurement=plan["measurement"])
        sw["phase_before" if kind == "phase" else "gain_before"] = before
        sw["hid"] = f"{kind}-{k}-{int(time.time() * 1000)}"
        sw["save_dir"] = plan.get("save_dir")
        sw["phase_deg"], sw["gain_at"] = float(c.get("phase_deg", 0.0)), float(c.get("linear_gain", 0.0))
        return sw

    def _set_param(self, k, c, param, value, ramp=True):
        """Set a channel's phase, or its gain: in steps of at most 25 % (from or to 0: 8 even
        steps), 30 ms apart, so the loop never jumps."""
        cur = float(c.get(param, 0.0))
        value = float(value)
        if param == "linear_gain" and ramp and cur != value:
            if cur == 0 or value == 0:
                steps = [cur + (value - cur) * i / 8 for i in range(1, 9)]
            else:
                n = max(1, int(math.ceil(abs(math.log(value / cur)) / math.log(1.25))))
                steps = [cur * (value / cur) ** (i / n) for i in range(1, n + 1)]
        else:
            steps = [value]
        for i, v in enumerate(steps):
            with self.lock:
                c[param] = v
                self._program(k, c)
                self.b.commit()
            if i < len(steps) - 1:
                time.sleep(0.03)

    def _keep_raw(self, item, data):
        """A capture for the page to fetch and save (kept until RAW_KEEP_BYTES is passed)."""
        import collections
        if not hasattr(self, "_raw"):
            self._raw, self._raw_seq, self._raw_bytes = collections.OrderedDict(), 0, 0
        self._raw_seq += 1
        item["seq"] = self._raw_seq
        self._raw[self._raw_seq] = (item, data)
        self._raw_bytes += len(data)
        while self._raw_bytes > self.RAW_KEEP_BYTES and len(self._raw) > 1:
            _, (_, d) = self._raw.popitem(last=False)
            self._raw_bytes -= len(d)
        return self._raw_seq

    def sweep_raw(self, after):
        """The first kept capture after seq `after`: (info, bytes), or (status, None)."""
        raw = getattr(self, "_raw", None) or {}
        for seq in raw:
            if seq > after:
                return raw[seq]
        return dict(last=getattr(self, "_raw_seq", 0), oldest=next(iter(raw), None)), None

    def _sweep_measure(self, sw, k, c, cal, x, in_loop):
        """The mode now, `avg` captures: mean and spread of its area (and temperature), the
        lab's window metric, every labelled mode on the input, and full scale."""
        import numpy as np
        import calibrate
        kb = 1.380649e-23
        kind = sw["kind"]
        meas = int(sw["meas"])
        f0 = float(c["f0"])
        lsb_v = (20.0 if self.state["inputs"].get(str(meas)) == "HV" else 1.0) / 8192
        others = {kk: cc for kk, cc in self.state["channels"].items()
                  if cc.get("configured") and cc.get("f0") and int(cc.get("input", 1)) == meas}
        try:
            mass = mode_mass(self.state["particle"], c, k)[0]       # a moment of inertia for a libration
        except Exception:
            mass = float((cal or {}).get("mass", 3.4e-18))

        def peak(f, pxx, fc, bw):
            df = f[1] - f[0]
            win = np.flatnonzero(np.abs(f - fc) <= max(bw / 2, 3 * df))
            if not len(win):
                return None
            ic = int(win[np.argmax(pxx[win])])
            top, a, b = pxx[ic], ic, ic
            while a > 1 and pxx[a] > top / 2:
                a -= 1
            while b < len(pxx) - 2 and pxx[b] > top / 2:
                b += 1
            half = max(5 * (b - a) * df, 5 * df)
            fp = f[ic]
            side = np.concatenate([pxx[(f >= fp - 2 * half) & (f <= fp - half)], pxx[(f >= fp + half) & (f <= fp + 2 * half)]])
            fl = float(np.median(side)) if len(side) else 0.0
            area = float(max(0.0, np.sum(pxx[np.abs(f - fp) <= half] - fl) * df))
            return dict(area=area, fp=float(fp), fw=max((b - a) * df, df))

        caps = []
        for j in range(int(sw.get("avg", 1))):
            if j and self._sweep_stop:
                break
            xs, fs = self._capture(sw["measure"], meas - 1)
            xs = np.asarray(xs, float)
            one = dict(t=time.time(), saturated=bool(np.mean(np.abs(xs) >= 0.98 * 8192) > 1e-3))
            try:
                pi = self.pressure_info()
                one["mbar"], one["mbar_source"] = float(pi["mbar"]), pi["source"]
            except Exception:
                one["mbar"], one["mbar_source"] = None, None
            if sw.get("raw"):
                stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(one["t"]))
                vr = 20 if lsb_v > 1.5 / 8192 else 1
                info = dict(fs=float(fs), n=len(xs), vrange=vr, range_code=self.PS_RANGE[vr], maxadc=32768,
                            t=one["t"], mbar=one["mbar"], source=one["mbar_source"], hid=sw["hid"], gid=sw.get("gid"),
                            measurement=sw.get("measurement"))
                data = np.clip(np.round(xs * 4), -32768, 32767).astype("<i2").tobytes()
                seq = self._keep_raw(info, data)
                info["name"] = f"{stamp}{sw.get('measurement', 'levfbSweep')}_{seq:05d}.bin"
                one["file"] = info["name"]
                if sw.get("save_dir"):                       # and on the board's drive (its own thread)
                    self.writer.raw(sw["save_dir"], dict(info), data)
            f, pxx = calibrate.psd(xs, fs, nper=min(16384, len(xs)))
            df = f[1] - f[0]
            pk = peak(f, pxx, f0, f0 / float(c.get("q", 10.0) or 10.0))
            if pk is None or not np.isfinite(pk["area"]) or pk["area"] <= 0:
                # no peak above its surroundings: in loop with a stored floor the closed-loop fit
                # can still say how hot it is (strong feedback spreads the response wide)
                if not (in_loop and cal and cal.get("floor") and cal.get("height") and cal.get("det")):
                    continue
                pk = dict(area=0.0, fp=f0, fw=df)
            one.update(area=pk["area"], f=pk["fp"])
            w = float(sw.get("window", 2000.0))
            one["window"] = float(np.sum(pxx[(f >= f0 - w) & (f <= f0 + w)]) * df * lsb_v * lsb_v)   # V^2
            if in_loop:                                       # squashing: the floor beside the peak pushed down
                bw = f0 / float(c.get("q", 10.0) or 10.0)
                fw, fp = pk["fw"], pk["fp"]
                W = max(bw, 4 * fw)
                near = pxx[(np.abs(f - fp) >= 2 * fw) & (np.abs(f - fp) <= W)]
                ref = float(cal["floor"]) if cal and cal.get("floor") else None
                if ref is None:
                    far = pxx[(np.abs(f - fp) >= 3 * W) & (np.abs(f - fp) <= 6 * W)]
                    ref = float(np.median(far)) if len(far) else None
                if len(near) and ref and float(np.median(near)) < 0.5 * ref:
                    one["squashed"] = round(ref / float(np.median(near)), 2)
            if cal and cal.get("det"):
                one["T"] = mass * (2 * np.pi * pk["fp"]) ** 2 * pk["area"] / float(cal["det"]) ** 2 / kb
                if in_loop and cal.get("floor") and cal.get("height"):
                    try:
                        est = calibrate.inloop_temperature(
                            f, pxx, cal, self._gamma_now(cal), float(self.state["gas"]["temperature_K"]),
                            f0 if one.get("squashed") else pk["fp"], exclude=self._inloop_exclude(k), others=self._others(k))
                    except Exception as e:
                        est = None
                        self.say(f"{kind} sweep: in-loop fit failed: {e}")
                    if est:
                        one.update(T_inloop=one["T"], T=est["T"], extra_fit=est["extra"])
                        one["corrected" if est["ok"] else "unsure"] = True if est["ok"] else est["why"]
            if pk["area"] == 0 and one.get("T_inloop") is None:
                continue                                  # no peak, and the fit could not say
            # every labelled mode on this input, for cross-coupling
            modes = {}
            for kk, cc in others.items():
                q = pk if int(kk) == int(k) else peak(f, pxx, float(cc["f0"]), float(cc["f0"]) / float(cc.get("q", 10.0) or 10.0))
                if q is None:
                    continue
                m = dict(area=q["area"], window=float(np.sum(pxx[(f >= float(cc["f0"]) - w) & (f <= float(cc["f0"]) + w)]) * df * lsb_v * lsb_v))
                ck = self._cal_for(int(kk), meas, float(cc["f0"]))
                if ck and ck.get("det"):
                    m["T"] = mass * (2 * np.pi * q["fp"]) ** 2 * q["area"] / float(ck["det"]) ** 2 / kb
                modes[cc.get("label") or kk] = m
            one["modes"] = modes
            caps.append(one)
        if not caps:
            return None

        def stat(key, src=caps):
            v = [z[key] for z in src if z.get(key) is not None]
            if not v:
                return None, None
            return float(np.mean(v)), (float(np.std(v)) if len(v) > 1 else 0.0)
        pt = dict(x=x, n=len(caps), t=caps[0]["t"], files=[z["file"] for z in caps if z.get("file")])
        pt["area"], pt["area_std"] = stat("area")
        pt["areas"] = [z["area"] for z in caps]
        pt["f"] = stat("f")[0]
        pt["window"], pt["window_std"] = stat("window")
        pt["windows"] = [z["window"] for z in caps]
        mb = [z["mbar"] for z in caps if z.get("mbar") is not None]
        pt["mbar"] = float(np.mean(mb)) if mb else None
        pt["mbar_source"] = "+".join(sorted({z["mbar_source"] for z in caps if z.get("mbar_source")})) or None   # e.g. gauge, or gauge+held
        if any(z["saturated"] for z in caps):
            pt["saturated"] = True
        sq = [z["squashed"] for z in caps if z.get("squashed")]
        if sq:
            pt["squashed"] = round(float(np.mean(sq)), 2)
        if all(z.get("T") is not None for z in caps):
            pt["T"], pt["T_std"] = stat("T")
            pt["Ts"] = [z["T"] for z in caps]
            if any(z.get("T_inloop") is not None for z in caps):
                pt["T_inloop"] = stat("T_inloop")[0]
                pt["extra_fit"] = round(stat("extra_fit")[0], 3)
                bad = [z["unsure"] for z in caps if z.get("unsure")]
                if bad:
                    pt["unsure"] = bad[0]
                else:
                    pt["corrected"] = True
        labels = sorted({lab for z in caps for lab in z["modes"]})
        pt["modes"] = {}
        for lab in labels:
            vals = [z["modes"][lab] for z in caps if lab in z["modes"]]
            pt["modes"][lab] = {key: float(np.mean([v[key] for v in vals]))
                                for key in ("area", "window", "T") if all(key in v for v in vals)}
        if kind == "phase":
            pt["phase"] = x
            pt["gain_set"] = float(c.get("linear_gain", 0.0))
        else:
            pt["gain"], pt["factor"] = x, (x / sw["before"] if sw["before"] else None)
            pt["phase_set"] = float(c.get("phase_deg", 0.0))
        if cal:
            xg = self._extra_from_gain(c, cal)
            if xg is not None:
                pt["extra_gain"] = round(xg, 3)
        return pt

    def _plan_run(self, key="sweep"):
        """Run a plan: its channel sweeps in turn, holding each at its best for the next."""
        pkey = key + "_plan"
        plan = self.state[pkey]
        kind = plan["kind"]
        param = "phase_deg" if kind == "phase" else "linear_gain"
        ramp = plan["settings"].get("ramp", True)
        if plan.get("save_dir"):
            try:
                self.writer.start(plan["save_dir"])
                self.say(f"{kind} sweep: saving on the board's drive in {plan['save_dir']}")
            except Exception as e:
                self.say(f"{kind} sweep: cannot write to {plan['save_dir']} ({e}): not saved on the board's drive")
                plan["save_dir"] = None
        try:
            if plan["index"] > 0 and plan["index"] < len(plan["order"]):    # resuming: the channels already swept at their best
                now_k = int(plan["order"][plan["index"]][1])
                for k, v in plan["best"].items():
                    if int(k) != now_k:
                        self._set_param(int(k), self.state["channels"][str(k)], param, v, ramp)
            while plan["index"] < len(plan["order"]) and not self._sweep_stop:
                q, k = plan["order"][plan["index"]]
                sw = self.state.get(key)
                if not (sw and sw.get("gid") == plan["gid"] and int(sw["k"]) == int(k) and sw.get("pass_") == q
                        and sw.get("next", 0) < sw.get("steps", 0)):
                    sw = self._new_subsweep(plan, q, k)       # (else: resuming this one)
                    self.state[key] = sw
                sw.update(running=True, done=False)
                self.rev += 1
                self._sweep_run(key)
                if sw.get("next", 0) < sw["steps"] and not sw.get("stopped_by_limit"):
                    break                                     # stopped: resumable from here
                plan["sweeps"] = [z for z in plan["sweeps"] if z.get("hid") != sw["hid"]] + [self._sweep_record(sw)]
                self._drive_results(key, plots=True)
                if sw.get("best") is not None:
                    plan["best"][str(k)] = sw["best"]
                    c = self.state["channels"][str(k)]
                    if plan["index"] < len(plan["order"]) - 1:   # held at its best for the rest
                        self._set_param(k, c, param, sw["best"], ramp)
                plan["index"] += 1
                self.rev += 1
            if plan["index"] >= len(plan["order"]):
                plan["done"] = True
                for k in plan["channels"]:                    # the end: back as before, or at the best
                    c = self.state["channels"][str(k)]
                    snap = plan["snapshot"][str(k)]
                    best = plan["best"].get(str(k)) if plan["apply"] == "best" else None
                    if kind == "phase":
                        self._set_param(k, c, "phase_deg", best if best is not None else snap["phase_deg"], ramp)
                    else:
                        self._set_param(k, c, "linear_gain", best if best is not None else snap["linear_gain"], ramp)
                bests = ", ".join(f"{self.state['channels'][k].get('label', k)} {v:+.0f} deg" if kind == "phase" else
                                  f"{self.state['channels'][k].get('label', k)} "
                                  f"{v * (409.6 if self.state['inputs'].get(str(self.state['channels'][k].get('input', 1))) == 'HV' else 8192):.3g} V/V"
                                  for k, v in plan["best"].items())
                self.say(f"{kind} sweep finished: lowest at {bests or '(none)'}; "
                         + ("the best applied" if plan["apply"] == "best" else "settings restored"))
        except Exception as e:
            plan["aborted"] = repr(e)
            self.say(f"{kind} sweep failed: {e}")
            for k in plan["channels"]:                        # back as before
                try:
                    c = self.state["channels"][str(k)]
                    self._set_param(k, c, param, plan["snapshot"][str(k)][param], ramp)
                except Exception as e2:
                    self.say(f"{kind} sweep: could not restore channel {k}: {e2}")
        finally:
            if not plan.get("done") and plan["index"] < len(plan["order"]):
                # stopped part-way: the channels already swept go back as they were (the one
                # being swept was put back by its own sweep), so Resume starts from the same state
                for k in plan["channels"]:
                    try:
                        c = self.state["channels"][str(k)]
                        self._set_param(k, c, param, plan["snapshot"][str(k)][param], ramp)
                    except Exception:
                        pass
            plan["running"] = False
            self._drive_results(key, plots=True)
            self._save()
            self.rev += 1

    def _drive_results(self, key, plots=False):
        """The plan's results on the board's drive (if it is being saved there)."""
        plan = self.state.get(key + "_plan")
        if not (plan and plan.get("save_dir")):
            return
        cur = self.state.get(key)
        self.writer.results(plan["save_dir"], plan, cur if cur and cur.get("gid") == plan["gid"] else None,
                            self.state["channels"], self.state["inputs"], plots)

    def set_save(self, p):
        """Saving sweeps on a drive mounted on the board: on, root (a folder on the drive), raw."""
        import drivesave
        sv = self.state.setdefault("save", dict(on=False, root="", raw=True))
        new = dict(sv)
        for k in ("on", "raw"):
            if k in p:
                new[k] = bool(p[k])
        if "root" in p:
            new["root"] = str(p["root"] or "")
        if new["on"]:
            new["root"] = drivesave.check_root(new["root"], demo=self.sim is not None)
        if new != sv:
            sv.update(new)
            self.say(("sweeps saved on the board's drive in " + sv["root"] + ("" if sv["raw"] else " (without the raw traces)"))
                      if sv["on"] else "sweeps no longer saved on the board's drive")
            self._save()

    def mkdir(self, p):
        """Make a folder to save in (the Save to window): on a mounted drive or a connected share,
        never the board's SD card. path: the new folder's full path."""
        import drivesave
        path = str(p.get("path") or "").strip().rstrip("/")
        if any(part in (".", "..") for part in path.split("/")[1:]) or "\\" in path:
            raise ValueError("a folder's path, without . or .. parts")
        return drivesave.check_root(path, demo=self.sim is not None)

    def _recording(self):
        t = getattr(self, "_rec_thread", None)
        return t is not None and t.is_alive()

    def shares(self, p):
        """Network shares (SMB: the RDSS or any other), several at once, each with its own sign-in.
        connect: preset (rdss/custom), server (host, IP, host:port), share, subdir, domain, user,
        password, remember (kept in the board's encrypted store: needs a page password);
        connect_saved: id; disconnect: cid (force: drop files still waiting); forget: id; install."""
        import drivesave
        import auth
        if p.get("install"):                             # the SMB client (smbprotocol), once, without SSH
            return self.install_smb()
        if p.get("forget"):
            v = auth.vault_load(self._need_vault(), self.auth_root)
            v["connections"] = [e for e in v["connections"] if e["id"] != p["forget"]]
            v["auto"] = [i for i in v.get("auto", []) if i != p["forget"]]
            auth.vault_save(self.vkey, v, self.auth_root)
            self.say("a saved connection was deleted")
            return None
        if p.get("disconnect"):
            cid = p["disconnect"]
            sh = drivesave.SHARES.get(cid)
            if not sh:
                return None
            root = f"smb://{sh.cfg['server']}/{sh.cfg['share']}"
            n = self.writer.holding(root)
            if n and not p.get("force"):
                raise ValueError(f"{n} files are still waiting to be written to {cid} (it has not answered): "
                                 "wait for them, or disconnect anyway to drop them")
            if self._recording() or (self._sweep_running() and any(
                    str((self.state.get(k + "_plan") or {}).get("save_dir") or "").lower().startswith(root.lower())
                    for k in self.SWEEP_KEY.values())):
                raise ValueError(f"a sweep or recording is saving on {cid}: stop it first")
            if n:
                self.writer.drop(root)
            self.writer.idle(60)
            drivesave.disconnect(cid)
            sv = self.state.get("save") or {}
            if sv.get("on") and str(sv.get("root") or "").lower().startswith(root.lower()):
                sv["on"] = False
            self._auto(sh.cfg.get("sid"), False)
            self.say(f"{sh.cfg['label']} disconnected")
            self._save()
            return None
        if p.get("connect_saved"):
            v = auth.vault_load(self._need_vault(), self.auth_root)
            e = next((x for x in v["connections"] if x["id"] == p["connect_saved"]), None)
            if not e:
                raise ValueError("no such saved connection")
            sh = drivesave.connect(f"{e['server']}:{e['port']}" if e.get("port", 445) != 445 else e["server"], e["share"],
                                   e["user"], e.get("domain", ""), e["password"], e.get("subdir", ""), e.get("label", ""),
                                   e.get("preset", "custom"), e["id"])
            self._auto(e["id"], True)
            self.say(f"{sh.cfg['label']} connected as {sh.cfg['user']}" + (" (READ-ONLY)" if sh.readonly else ""))
            return sh.root()
        pre = p.get("preset", "custom")
        server, domain = p.get("server"), p.get("domain", "")
        if pre == "rdss":
            server, domain = "rdp.arc.ucl.ac.uk", p.get("domain") or "ad.ucl.ac.uk"
        label = str(p.get("label") or "").strip()[:60] or ("UCL RDSS " if pre == "rdss" else "") + str(p.get("share") or "")
        sid = None
        if p.get("remember"):
            self._need_vault()
            sid = "c" + os.urandom(4).hex()
        sh = drivesave.connect(server, p.get("share"), p.get("user"), domain, p.get("password"), p.get("subdir", ""),
                               label, pre, sid)
        if sid:                                          # kept, encrypted, with the password
            v = auth.vault_load(self.vkey, self.auth_root)
            c = sh.cfg
            v["connections"] = [e for e in v["connections"] if not (e["server"].lower() == c["server"].lower() and
                                e["share"].lower() == c["share"].lower() and e["user"] == c["user"])]
            v["connections"].append(dict(id=sid, preset=pre, server=c["server"], port=c["port"], share=c["share"],
                                         subdir=c["subdir"], domain=c["domain"], user=c["user"], label=c["label"],
                                         password=p.get("password"), saved=time.strftime("%Y-%m-%dT%H:%M:%S")))
            auth.vault_save(self.vkey, v, self.auth_root)
            self._auto(sid, True)
        self.state["rdss"] = dict(server=str(p.get("server") or "").strip(), share=sh.cfg["share"], domain=sh.cfg["domain"],
                                  user=sh.cfg["user"], subdir=sh.cfg["subdir"], preset=pre)
        self.say(f"{sh.cfg['label']} connected as {sh.cfg['user']}" + (" (READ-ONLY)" if sh.readonly else "") +
                 (" and saved (encrypted)" if sid else ""))
        self._save()
        return sh.root()

    def _need_vault(self):
        import auth
        if not auth.has_password(self.auth_root):
            raise ValueError("no page password is set, so connections cannot be saved (deploy, or auth.py set-password)")
        if not auth.vault_available():
            raise ValueError("the board cannot encrypt (no python3-cryptography): install the SMB client first")
        if self.vkey is None:
            raise ValueError("log in again to open the saved connections")
        return self.vkey

    def _auto(self, sid, on):
        """Which saved connections to make again after a restart (at the first login)."""
        import auth
        if not sid or self.vkey is None:
            return
        try:
            v = auth.vault_load(self.vkey, self.auth_root)
            a = [i for i in v.get("auto", []) if i != sid] + ([sid] if on else [])
            if a != v.get("auto", []):
                v["auto"] = a
                auth.vault_save(self.vkey, v, self.auth_root)
        except Exception as e:
            self.say(f"the saved connections could not be updated: {e}")

    def unlock(self, password):
        """At a login: open the saved connections; after a restart, connect those that were."""
        import auth
        import drivesave
        if self.vkey is not None or not auth.vault_available():
            return
        self.vkey = auth.vault_key(password, self.auth_root)
        try:
            v = auth.vault_load(self.vkey, self.auth_root)
        except Exception as e:
            self._share_err = str(e)
            return
        todo = [e for e in v.get("connections", []) if e["id"] in v.get("auto", [])]

        def run():
            for e in todo:
                try:
                    drivesave.connect(f"{e['server']}:{e['port']}" if e.get("port", 445) != 445 else e["server"], e["share"],
                                      e["user"], e.get("domain", ""), e["password"], e.get("subdir", ""), e.get("label", ""),
                                      e.get("preset", "custom"), e["id"])
                    self.say(f"{e.get('label') or e['share']} connected again (saved connection)")
                except Exception as x:
                    self.say(f"{e.get('label') or e['share']} could not be connected again: {x}")
            self.rev += 1
        if todo:
            threading.Thread(target=run, daemon=True).start()

    def access(self, p):
        """The page password (change: old, new) and API keys (new: label; revoke: id)."""
        import auth
        if "new_password" in p:
            if not auth.has_password(self.auth_root):
                raise ValueError("no page password is set yet: set the first one on the board (auth.py set-password)")
            auth.set_password(str(p["new_password"]), str(p.get("old_password") or ""), self.auth_root)
            self.vkey = auth.vault_key(str(p["new_password"]), self.auth_root)
            self.say("the page password was changed (other browsers must log in again)")
            return dict(changed=True)
        if "new_key" in p:
            if not auth.has_password(self.auth_root):
                raise ValueError("API keys need a page password (without one, the board is open anyway)")
            kid, key = auth.new_key(str(p.get("new_key") or ""), self.auth_root)
            self.say(f"API key {kid} made ({p.get('new_key') or 'no label'})")
            return dict(id=kid, key=key)
        if "revoke_key" in p:
            auth.revoke_key(str(p["revoke_key"]), self.auth_root)
            self.say(f"API key {p['revoke_key']} revoked")
            return None
        raise ValueError("nothing to do")

    # ---- software updates (updater.py) ---------------------------------------------------
    def _upd_root(self):
        """Where an update installs: here on the board; a copy in /tmp in the demo."""
        import updater
        if self.sim is None:
            return HERE
        root = os.path.join(tempfile.gettempdir(), f"{updater.APP}_demo_install", updater.APP)
        if not os.path.exists(os.path.join(root, "VERSION")):
            os.makedirs(root, exist_ok=True)
            for _, inst in updater.BOARD_FILES:
                for src in (os.path.join(HERE, inst), os.path.join(HERE, "..", "model", inst), os.path.join(HERE, "..", "tools", inst)):
                    if os.path.isfile(src):
                        shutil.copy2(src, os.path.join(root, inst))
                        break
        return root

    def software(self):
        import updater
        root = self._upd_root() if self.sim is not None else HERE
        u = dict(getattr(self, "upd", None) or dict(state="idle"))
        rb = None
        try:
            rb = json.load(open(os.path.join(updater.work_dir(root, make=False), "rolled_back.json")))
        except (OSError, ValueError):
            pass
        return dict(app=updater.APP, version=updater.version(root), source=self.state.get("update_source"),
                    model=self._model(), job=u, pending=updater.pending(root), backups=updater.backups(root),
                    rolled_back=rb, demo=self.sim is not None, bitstream=self._bit_now())

    def _bit_now(self):
        """The bitstream running now: what the FPGA reports, and which of the list it is (by sha256)."""
        import updater
        if not hasattr(self, "_bit_sha"):
            self._bit_sha = None if self.sim is not None else updater.installed_bitstream_sha()
        listed = next((e for e in ((getattr(self, "upd", None) or {}).get("bitstreams") or [])
                       if self._bit_sha and e.get("sha256") == self._bit_sha), None)
        return dict(channels=getattr(self.b, "NCH", None), notches=getattr(self.b, "NOTCHES", None),
                    svf=getattr(self.b, "HAS_SVF", None), fpga_id=f"0x{lb.rg.ID_VALUE:08x}",
                    id=listed.get("id") if listed else None, sha256=self._bit_sha)

    def _model(self):
        if not hasattr(self, "_board_model"):
            import updater
            self._board_model = "demo" if self.sim is not None else updater.board_model()
        return self._board_model

    def sw_update(self, p):
        """check: the newest release at the source; install: download, verify, install (outputs
        off, no sweep or recording); rollback: put the last backup back; source: where from."""
        import updater
        if "source" in p:
            src = dict(self.state.get("update_source") or {})
            for k in ("kind", "repo", "path", "prerelease"):
                if k in p["source"]:
                    src[k] = p["source"][k]
            self.state["update_source"] = src
            self._save()
        if getattr(self, "_upd_thread", None) and self._upd_thread.is_alive():
            raise ValueError("an update step is already running")
        if p.get("check"):
            self.upd = dict(state="checking", msg="looking for a newer version…")
            self._upd_thread = threading.Thread(target=self._upd_check, daemon=True)
            self._upd_thread.start()
        elif p.get("install"):
            job = getattr(self, "upd", None) or {}
            av = job.get("available")
            choice = p.get("bitstream") or "keep"
            if not av and choice == "keep":
                raise ValueError("check for updates first (nothing newer to install, and no other bitstream chosen)")
            if self.state["output"].get("on"):
                raise ValueError("switch the outputs off first: the board restarts while it updates")
            if self._sweep_running() or self._recording():
                raise ValueError("a sweep or recording is running: update after it")
            self.upd = dict(self.upd, state="downloading", msg=f"downloading {av['version'] if av else choice}…", pct=0)
            self._upd_thread = threading.Thread(target=self._upd_install, args=(av, choice), daemon=True)
            self._upd_thread.start()
        elif p.get("rollback"):
            if self.state["output"].get("on"):
                raise ValueError("switch the outputs off first: the board restarts")
            root = self._upd_root()
            b = updater.backups(root)
            if not b:
                raise ValueError("no earlier version is kept")
            path = os.path.join(updater.work_dir(root), b[0]["name"])
            self.say(f"rolling back to {b[0]['version']} (the board restarts)")
            updater.restore(path, root, restart=self.sim is None)
            self.upd = dict(state="restarting" if self.sim is None else "done", msg=f"rolled back to {b[0]['version']}" +
                            ("" if self.sim is None else " (demo: into a copy; nothing restarts)"))
        return None

    def _upd_check(self):
        import updater
        try:
            got = updater.check(self.state.get("update_source"), updater.APP)
            now = updater.version(self._upd_root())
            info = got.get("software")
            newer = info if info and updater.vtuple(info["version"]) > updater.vtuple(now) else None
            need = (newer or {}).get("fpga_id") or f"0x{lb.rg.ID_VALUE:08x}"
            model = self._model()
            bits = [dict(e, fits=updater.fits(e, model, need), label=updater.describe(e))
                    for e in got.get("bitstreams", []) if e.get("model") == model and e.get("offered", True)]
            others = sum(1 for e in got.get("bitstreams", []) if e.get("model") == model and not e.get("offered", True))
            msg = (f"{newer['version']} is available (this is {now})" if newer else
                   f"{now} is the newest" + (f" ({info['version']} at the source)" if info else " (no software release at the source)"))
            nb = sum(1 for e in bits if e["fits"])
            msg += f"; {nb} bitstream{'s' if nb != 1 else ''} for this board ({model})" + (f", {others} not offered yet" if others else "")
            self.upd = dict(state="available" if (newer or nb) else "current", available=newer, bitstreams=bits,
                            need=need, where=got.get("where"), msg=msg)
        except Exception as e:
            self.upd = dict(state="failed", msg=f"checking failed: {e}")
        self.rev += 1

    def _upd_install(self, info, choice="keep"):
        import updater
        root = self._upd_root()
        job = dict(self.upd)
        try:
            def prog(f):
                self.upd["pct"] = round(100 * f)
            top = man = None
            if info:
                data = updater.fetch(info, prog)
                self.upd.update(state="verifying", msg="checking the package…", pct=None)
                top, man = updater.stage(data, updater.APP, root)
                man["from"] = updater.version(root)
            need = ((man or {}).get("fpga_id") or (info or {}).get("fpga_id") or f"0x{lb.rg.ID_VALUE:08x}").lower()
            now_id = f"0x{lb.rg.ID_VALUE:08x}" if (self.sim is not None or self.fpga_ok(0)) else None
            bit, entry = None, None
            if choice in (None, "", "keep"):
                if now_id != need:
                    raise ValueError(f"this version needs a bitstream with FPGA ID {need} (the board's: {now_id}): choose one")
            else:
                entry = next((e for e in job.get("bitstreams") or [] if e.get("id") == choice), None)
                if not entry or not updater.fits(entry, self._model(), need):
                    raise ValueError(f"the bitstream {choice} does not fit this board ({self._model()}) and version ({need})")
                self.upd.update(state="downloading", msg=f"downloading the bitstream {choice}…", pct=None)
                raw = updater.fetch_bitstream(entry)
                bit = os.path.join(updater.work_dir(root), "bitstream.bin")
                open(bit, "wb").write(raw)
            if self.state["output"].get("on") or self._sweep_running() or self._recording():
                raise ValueError("the outputs were switched on (or a sweep started) meanwhile: not installed")
            what = (f"{man['from']} → {man['version']}" if man else f"the bitstream {choice}") + \
                   (f" with the bitstream {choice}" if man and bit else "")
            self.upd.update(state="installing", msg=f"installing {what}…")
            self.say(f"updating: {what}" + ("" if self.sim is None else " (demo: into a copy in /tmp; nothing restarts)"))
            self._save()
            if man:
                updater.install(top, man, bit, root, restart=self.sim is None)
            else:
                updater.install_bitstream(bit, entry, root, restart=self.sim is None)
            if self.sim is None:
                self.upd.update(state="restarting", msg=f"installed {what}: the board restarts (about a minute); "
                                                        "this page reconnects by itself")
            else:
                updater.confirm(root)
                self.upd.update(state="done", msg=f"installed {what} (demo: into {root})")
        except Exception as e:
            self.upd = dict(job, state="failed", msg=f"updating failed, nothing changed: {e}")
            self.say(f"updating failed: {e}")
        self.rev += 1

    def _upd_confirm(self):
        """A pending update: after a while, with the FPGA answering, it stays; else it is rolled back."""
        import updater
        p = updater.pending(HERE)
        if not p or self.sim is not None:
            return
        time.sleep(updater.CONFIRM_S)
        if self.fpga_ok(0):
            updater.confirm(HERE)
            self.say(f"updated to {p.get('to')} (was {p.get('frm')}): running, FPGA answering")
        else:
            self.say(f"{p.get('to')} runs but the FPGA does not answer: rolling back to {p.get('frm')}")
            try:
                json.dump(dict(p, rolled_back=time.time(), why="the FPGA did not answer"),
                          open(os.path.join(updater.work_dir(HERE), "rolled_back.json"), "w"))
                updater.restore(p["backup"], HERE)
            except Exception as e:
                self.say(f"rolling back failed: {e}")

    def bootstrap_part(self, what, host=""):
        """For another board's bootstrap.sh --from: info, package (this board's software), bitstream."""
        import hashlib
        import updater
        root = self._upd_root() if self.sim is not None else HERE
        if what in ("info", "package"):
            if getattr(self, "_boot_pkg", None) is None or self._boot_pkg[0] != updater.version(root):
                pkg, man = updater.package_from_install(root, fpga_id=f"0x{lb.rg.ID_VALUE:08x}")
                self._boot_pkg = (updater.version(root), pkg, hashlib.sha256(pkg).hexdigest())
            ver, pkg, sha = self._boot_pkg
            if what == "package":
                return 200, pkg, "application/gzip"
            bit = None
            fb = updater._fpga_file() if self.sim is None else None
            if fb and os.path.isfile(fb):
                data = open(fb, "rb").read()
                bit = dict(sha256=hashlib.sha256(data).hexdigest(), channels=getattr(self.b, "NCH", None),
                           fpga_id=f"0x{lb.rg.ID_VALUE:08x}")
            return 200, dict(app=updater.APP, version=ver, sha256=sha, fpga_id=f"0x{lb.rg.ID_VALUE:08x}",
                             model=self._model(), host=host or socket.gethostname(), bitstream=bit)
        if what == "bitstream":
            fb = updater._fpga_file() if self.sim is None else None
            if not (fb and os.path.isfile(fb)):
                return 404, {"error": "no installed bitstream here"}
            return 200, open(fb, "rb").read(), "application/octet-stream"
        return 404, {"error": "no such part"}

    def install_smb(self):
        """apt-get install python3-cryptography, then pip3 install --no-deps smbprotocol pyspnego
        (pure Python; --no-deps leaves the system's packages alone). Needs the internet."""
        if getattr(self, "_smb_installing", False):
            raise ValueError("already installing")
        self._smb_installing = True

        def run():
            import importlib
            env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
            steps = [["apt-get", "install", "-y", "python3-cryptography"],
                     ["pip3", "install", "--break-system-packages", "--no-deps", "smbprotocol", "pyspnego"]]
            try:
                self.say("installing the SMB client (a minute or two)…")
                for cmd in steps:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env)
                    if r.returncode and cmd[0] == "apt-get":     # an old package list: once more after updating it
                        subprocess.run(["apt-get", "update"], capture_output=True, text=True, timeout=600, env=env)
                        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env)
                    if r.returncode:
                        raise RuntimeError(f"{' '.join(cmd[:2])}: {(r.stderr or r.stdout).strip().splitlines()[-1:]}")
                importlib.invalidate_caches()
                self.say("SMB client installed: the RDSS can be connected")
            except Exception as e:
                self.say(f"installing the SMB client failed: {e}")
            finally:
                self._smb_installing = False
                self.rev += 1
        threading.Thread(target=run, daemon=True).start()
        return None

    def record(self, p):
        """Record raw data to the board's drive or the RDSS: `seconds` of one or two of IN1, IN2,
        OUT1, OUT2 (`srcs`, taken together) at the sample rate 125 MHz / `dec`, as int16 .bin files
        (4 per LSB) of up to a second each, listed in streaming_parameter.log with their rate,
        range and maxADC (as the sweeps' raw traces: value x range / maxADC = volts), with
        pressure.log and a .json of the settings. Each file is continuous; between files there
        is a short gap (the capture is set up again). stop: true ends it after the file in hand."""
        import drivesave
        if p.get("stop"):
            self._rec_stop = True
            return None
        if self._recording():
            raise ValueError("already recording")
        if self._sweep_running():
            raise ValueError("a sweep is running: record after it")
        srcs = []
        for q in (p.get("srcs") or ["in1"]):
            if q in self.FAST and q not in srcs:
                srcs.append(q)
        if not srcs:
            raise ValueError("record takes IN1, IN2, OUT1 or OUT2: choose one as the Signal")
        srcs = srcs[:2]
        if self.sim is not None and any(q.startswith("out") for q in srcs):
            raise ValueError("the demo simulates the inputs only")
        seconds = float(p.get("seconds", 10))
        if not 0 < seconds <= 3600:
            raise ValueError("seconds: more than 0, at most 3600")
        dec = int(p.get("dec", 62))
        root = drivesave.check_root(p.get("root") or (self.state.get("save") or {}).get("root"), demo=self.sim is not None)
        name = "".join(ch for ch in str(p.get("name") or "") if ch.isalnum() or ch in "-_")[:60] or "_".join(q.upper() for q in srcs)
        t0 = time.time()
        measurement = f"levfbCapture_{name}"
        folder = drivesave.fs_join(root, f"{time.strftime('%Y%m%d', time.localtime(t0))}_{measurement}")
        self.writer.start(folder)
        self.rec = dict(running=True, folder=folder, seconds=seconds, done=0.0, files=0, srcs=srcs, error=None, t0=t0,
                        stamp=time.strftime("%Y%m%d_%H%M%S", time.localtime(t0)), measurement=measurement, dec=dec)
        self._rec_stop = False
        self._rec_thread = threading.Thread(target=self._rec_run, daemon=True)
        self._rec_thread.start()
        self.say(f"recording {seconds:g} s of {', '.join(q.upper() for q in srcs)} to {folder}")
        return folder

    def _rec_run(self):
        import numpy as np
        import drivesave
        r = self.rec
        srcs, dec = r["srcs"], r["dec"]
        try:
            if self.sim is not None:
                hw, M, fs_hw, fs = dec, 1, 125e6 / dec, 125e6 / dec
            else:
                self._need_fpga()
                hw, M, fs_hw, fs = self._rate_plan(srcs[0], dec)
            shift = max(0, math.ceil(math.log2(hw)) - 2)
            per = min(1.0, 3_800_000 / fs_hw)                    # seconds per file (the capture memory)
            seq = 0
            while r["seconds"] - r["done"] > 2.0 / fs_hw and not self._rec_stop:
                while self.writer.q.unfinished_tasks > 6 and not self._rec_stop:   # the drive is slower: wait for it
                    time.sleep(0.05)
                span = min(per, r["seconds"] - r["done"])
                n = max(1024, int(round(span * fs_hw)))
                t = time.time()
                if self.sim is not None:
                    both = self.sim.inputs(self.b, n, fs_hw)
                    cols = [np.asarray(both[int(q[-1]) - 1], float) for q in srcs]
                else:
                    with self.cap_lock:
                        fast, _ = self.b.capture_raw(n_fast=n, n_stream=4, dec=hw,
                                                     sources=tuple(self.FAST[q] for q in (srcs * 2)[:2]), prefetch=False)
                    cols = [fast[:, i].astype(float) * (2 ** shift / hw) for i in range(len(srcs))]
                try:
                    pi = self.pressure_info()
                    mbar, psrc = float(pi["mbar"]), pi["source"]
                except Exception:
                    mbar, psrc = None, None
                stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(t))
                seq += 1
                for q, x in zip(srcs, cols):
                    if M > 1:
                        x = self._decimate(x - float(np.mean(x)), M) + float(np.mean(x))
                    vr = 20 if q.startswith("in") and self.state["inputs"].get(q[-1]) == "HV" else 1
                    name = f"{stamp}{r['measurement']}_{seq:05d}_{q.upper()}.bin"
                    info = dict(name=name, fs=float(fs), range_code=self.PS_RANGE[vr], maxadc=32768, t=t, mbar=mbar, source=psrc)
                    self.writer.raw(r["folder"], info, np.clip(np.round(x * 4), -32768, 32767).astype("<i2").tobytes())
                    r["files"] += 1
                r["done"] += n / fs_hw
            meta = dict(measurement=r["measurement"], gas=dict(self.state["gas"]), gauge=self.gauge_desc(),
                        particle=dict(self.state["particle"]),
                        modes={cc.get("label") or kk: dict(zip(("type", "axis"), mode_of(cc, int(kk))), f0=cc.get("f0"))
                               for kk, cc in self.state["channels"].items() if cc.get("configured")},
                        pressure_log="time, 0, 0, pressure (mbar), source (gauge: live reading; held: the gauge's last reading, gauge lost; typed)",
                        signals=[q.upper() for q in srcs], sample_rate=fs, dec=dec,
                        seconds_asked=r["seconds"], seconds_recorded=round(r["done"], 6), files=r["files"],
                        seconds_per_file=per, inputs=self.state["inputs"], channels=self.state["channels"],
                        output=self.state["output"], software="Lilac IQ (board)",
                        format="int16 little-endian, 4 per ADC/DAC LSB; volts = value x range / maxADC (range: +-1 V, or "
                               "+-20 V for an input on HV; see streaming_parameter.log); each file is continuous, with a "
                               "short gap between files", stopped=bool(self._rec_stop))
            self.writer.text(drivesave.fs_join(r["folder"], f"{r['stamp']}{r['measurement']}.json"), json.dumps(meta, indent=1))
            self.say(f"recording {'stopped' if self._rec_stop else 'finished'}: {r['done']:.1f} s, {r['files']} files in {r['folder']}")
        except Exception as e:
            r["error"] = str(e)
            self.say(f"recording failed: {e}")
        finally:
            r["running"] = False
            self.rev += 1

    def drive(self, p):
        """Mount a USB drive, or eject one (written out first)."""
        import drivesave
        if p.get("mount"):
            path = drivesave.mount(p["mount"])
            self.say(f"{p['mount']} mounted at {path}")
            return path
        if drivesave.is_smb(str(p.get("unmount") or "")):
            return self.shares(dict(disconnect=drivesave.share_for(p["unmount"]).cid, force=p.get("force")))
        path = os.path.normpath(str(p.get("unmount") or ""))
        under = lambda d: bool(d) and (d == path or d.startswith(path.rstrip("/") + "/"))
        if self._sweep_running() and any(under((self.state.get(k + "_plan") or {}).get("save_dir")) for k in self.SWEEP_KEY.values()):
            raise ValueError("a sweep is saving on this drive: stop it first")
        self.writer.idle(60)
        sv = self.state.get("save") or {}
        if sv.get("on") and under(sv.get("root")):
            sv["on"] = False
            self._save()
        if self.sim is not None and path == drivesave.DEMO_DRIVE:
            self.say("demo: the demo drive cannot be ejected")
            return None
        drivesave.unmount(path)
        self.say(f"{path} written out and unmounted: the drive can be taken out")

    def _sweep_wait(self, seconds):
        t1 = time.time() + float(seconds)
        while not self._sweep_stop and time.time() < t1:
            time.sleep(min(0.05, max(0.0, t1 - time.time())))

    def _sweep_record(self, sw):
        return json.loads(json.dumps({key: sw.get(key) for key in (
            "kind", "k", "label", "f", "input", "meas", "start", "stop", "steps", "unit", "before", "best",
            "best_edge", "ref", "ref_mode", "points", "next", "limit", "hid", "gid", "pass_", "avg", "window",
            "phase_deg", "gain_at", "measurement")}))

    def _sweep_run(self, key="sweep"):
        """One channel's sweep (sw in state[key]), in the plan's thread."""
        sw = self.state[key]
        kind = sw.get("kind", "phase")
        param = "phase_deg" if kind == "phase" else "linear_gain"
        before = float(sw.get("before", sw.get("phase_before", 0.0)))
        k = int(sw["k"])
        c = self.state["channels"][str(k)]
        meas = int(sw.get("meas") or c.get("input", 1))
        in_loop = meas == int(c.get("input", 1))
        cal = self._cal_for(k, meas, float(c["f0"]))
        ramp = sw.get("ramp", True)
        sw["stopped_by_limit"] = False

        def value(i):
            t = i / (sw["steps"] - 1)
            if kind == "phase":
                return sw["start"] + (sw["stop"] - sw["start"]) * t
            return before * math.exp(math.log(sw["start"]) + (math.log(sw["stop"]) - math.log(sw["start"])) * t)

        def name(x):
            return f"{x:+.0f} degrees" if kind == "phase" else f"{x / before:.3g} times the gain"

        def bad(q):                                       # not used for the best
            return bool(q.get("saturated") or q.get("unsure") or (q.get("squashed") and not q.get("corrected")))

        def heat(q, pts):                                 # what the heating limit compares
            if all(z.get("T") is not None for z in pts) and (not in_loop or all(z.get("corrected") or z.get("unsure") for z in pts)):
                return q["T"]
            return q["area"]

        try:
            if sw.get("ref") is None:
                if sw.get("ref_mode") == "off":           # the reference with this channel's feedback off
                    self._set_param(k, c, "linear_gain", 0.0, ramp)
                    self._sweep_wait(sw["settle"])
                    sw["ref"] = self._sweep_measure(sw, k, c, cal, 0.0 if kind == "gain" else before, in_loop)
                    if kind == "phase":
                        self._set_param(k, c, "phase_deg", value(sw.get("next", 0)), ramp)
                    self._set_param(k, c, "linear_gain", float(sw.get("gain_at", before)) if kind == "phase" else before, ramp)
                else:
                    sw["ref"] = self._sweep_measure(sw, k, c, cal, before, in_loop)
                if sw["ref"] is not None:
                    sw["ref"]["mode"] = sw.get("ref_mode", "current")
                self.rev += 1
            for i in range(int(sw.get("next", 0)), int(sw["steps"])):
                if self._sweep_stop:
                    self.say(f"{kind} sweep stopped after step {i} of {sw['steps']} (Resume carries on)")
                    break
                x = value(i)
                self._set_param(k, c, param, x, ramp)
                self._sweep_wait(sw["settle"])
                if self._sweep_stop:
                    self.say(f"{kind} sweep stopped at step {i + 1} of {sw['steps']} (Resume carries on)")
                    break
                pt = self._sweep_measure(sw, k, c, cal, x, in_loop)
                sw["next"] = i + 1
                if pt is None:
                    self.say(f"{kind} sweep: no clear peak at {name(x)}"); continue
                if pt.get("saturated"):
                    self.say(f"{kind} sweep: the input is at full scale at {name(x)}: point not used")
                sw["points"].append(pt)
                self._drive_results(key)
                self.rev += 1
                pts = [z for z in sw["points"] + ([sw["ref"]] if sw.get("ref") else []) if not z.get("saturated")]
                if not pt.get("saturated") and pts:
                    low = min(heat(z, pts) for z in pts)
                    # heating: protect the particle (in loop, by the corrected temperature: the
                    # in-loop peak shrinks while squashing heats it)
                    if heat(pt, pts) > sw["limit"] * low:
                        hint = ("lower the gain to sweep further" if kind == "phase" else
                                "start from a higher gain" if i == 0 and sw["stop"] > sw["start"] else
                                "this is past the useful gain")
                        self.say(f"{kind} sweep stopped at {name(x)}: the mode grew {heat(pt, pts) / low:.0f} times "
                                 f"above its lowest (limit {sw['limit']:g}); {hint}")
                        sw["stopped_by_limit"] = True
                        break
            if sw["points"]:
                tk = "T" if all(q.get("T") is not None for q in sw["points"]) else "area"
                fair = [q for q in sw["points"] if not bad(q)]
                if fair:
                    bq = min(fair, key=lambda q: q[tk])
                    sw["best"] = bq["x"]
                    xs = [q["x"] for q in sw["points"]]
                    if kind == "phase":
                        span = abs(sw["stop"] - sw["start"]) * sw["steps"] / max(1, sw["steps"] - 1)
                        edge = span < 359 and bq["x"] in (xs[0], xs[-1])
                    else:
                        edge = bq["x"] in (min(xs), max(xs))
                    sw["best_edge"] = bool(edge and len(xs) > 2)
                    if sw["best_edge"]:
                        self.say(f"{kind} sweep: the lowest is at the edge of the range ({name(bq['x'])}): extend it")
                else:
                    sw["best"] = None
                ncor = sum(1 for q in sw["points"] if q.get("corrected"))
                nbad = sum(1 for q in sw["points"] if bad(q))
                if ncor:
                    self.say(f"{kind} sweep: in-loop temperatures corrected for squashing at {ncor} of {len(sw['points'])} points")
                if nbad:
                    self.say(f"{kind} sweep: {nbad} of {len(sw['points'])} points not used for the best "
                             f"(full scale, or in loop and not corrected)")
        except Exception as e:
            self.say(f"{kind} sweep failed: {e}")
            raise
        finally:
            try:
                self._set_param(k, c, param, before, ramp)  # this channel back as before (the plan decides the rest)
            except Exception as e:
                self.say(f"{kind} sweep: could not restore the setting: {e}")
            sw.update(running=False, done=sw.get("next", 0) >= sw["steps"] or sw.get("stopped_by_limit", False))
            self._sweep_history_add(sw)
            self._save()
            self.rev += 1
            if sw.get("best") is not None:
                self.say(f"{kind} sweep, channel {k}: lowest at {name(sw['best'])}")

    def _gamma_now(self, cal):
        """The gas damping (rad/s) now: the calibration's, scaled by the gas model to the pressure now."""
        g = float(cal["gamma"])
        try:
            if cal.get("gas_damping"):
                gn = gas_damping(self.state["particle"], dict(self.state["gas"], pressure_mbar=self.pressure_now()),
                                 cal.get("mode_type", "translational"), cal.get("mode_axis") or "x")
                return g * gn / float(cal["gas_damping"])
        except Exception:
            pass
        return g

    def _extra_from_gain(self, c, cal):
        """The extra damping (times the gas damping now) that the channel's gain and phase give,
        from the Damp step (None without one): proportional to the gain and the cosine of the
        phase away from the damping phase."""
        d = (cal or {}).get("damp")
        if not d or not d.get("gain"):
            return None
        lin = c.get("lin") or [1.0, 0.0]
        x = d["extra"] * float(c.get("linear_gain", 0.0)) / d["gain"] * math.hypot(lin[0], lin[1]) \
            * math.cos(math.radians(float(c.get("phase_deg", 0.0)) - d["phase_deg"]))
        return x / self._gamma_now(cal)

    def _others(self, k):
        """The other labelled modes' frequencies (their shapes are fitted under a mode's)."""
        return [float(cc["f0"]) for kk, cc in self.state["channels"].items()
                if int(kk) != int(k) and cc.get("configured") and cc.get("f0")]

    def _inloop_exclude(self, k):
        """Frequency ranges to leave out of an in-loop fit: the ignored peaks and ranges."""
        ex = []
        ig = self.state.get("ignore", {})
        for pk in ig.get("peaks", []):
            try:
                ex.append((float(pk["f"]) - float(pk.get("tol", 200)), float(pk["f"]) + float(pk.get("tol", 200))))
            except Exception:
                pass
        for r in ig.get("ranges", []):
            try:
                ex.append((float(r[0]), float(r[1])))
            except Exception:
                pass
        return ex

    def _cal_for(self, k, inp, f0):
        """The thermal calibration that turns a peak on input inp at f0 into a temperature:
        channel k's own if it was made on inp, else any made on inp within 5 % of f0
        (calibrate the mode on the other detector, e.g. with a spare channel, to sweep out of loop)."""
        cals = self.state.get("calibration", {})
        own = cals.get(str(k))
        if own and int(own.get("input", 0)) == inp:
            return own
        for cc in cals.values():
            if cc and int(cc.get("input", 0)) == inp and abs(float(cc.get("f", 0)) - f0) < 0.05 * f0:
                return cc
        return None

    HISTORY_N = 6               # sweeps kept per channel and kind

    def _sweep_history_add(self, sw):
        """Keep a copy of a sweep with its time and pressure: the last HISTORY_N per channel
        and kind. Served by GET /api/sweeps only (not in the state the page polls)."""
        if not sw.get("points"):
            return
        h = self.state.setdefault("sweep_history", [])
        e = {key: sw.get(key) for key in ("kind", "k", "label", "f", "input", "start", "stop", "steps", "unit",
                                          "before", "best", "ref", "points", "next", "limit", "hid", "meas",
                                          "phase_deg", "gain_at", "gid", "pass_", "ref_mode", "avg", "window",
                                          "best_edge", "measurement")}
        e["kind"] = e["kind"] or "phase"
        e["hid"] = e["hid"] or f"{e['kind']}-{e['k']}-{int(time.time() * 1000)}"
        try:
            e["mode_type"], e["mode_axis"] = mode_of(self.state["channels"][str(e["k"])], int(e["k"]))
        except Exception:
            pass
        e["t"] = time.time()
        try:
            pi = self.pressure_info()
            e["mbar"], e["mbar_source"] = float(pi["mbar"]), pi["source"]
        except Exception:
            e["mbar"], e["mbar_source"] = None, None
        e = json.loads(json.dumps(e))
        h[:] = [x for x in h if x.get("hid") != e["hid"]] + [e]
        same = [x for x in h if x["k"] == e["k"] and x["kind"] == e["kind"]]
        for x in same[:-self.HISTORY_N]:
            h.remove(x)

    def sweep_history(self, p=None):
        p = p or {}
        h = self.state.setdefault("sweep_history", [])
        if p.get("delete"):
            h[:] = [x for x in h if x.get("hid") != p["delete"]]
        elif p.get("clear_history"):
            h[:] = [x for x in h if not (x["k"] == int(p["k"]) and x["kind"] == p.get("kind", "phase"))]
        else:
            return h
        self._save()
        return h

    def apply_sweep_best(self, kind="phase"):
        """Set the best found for every channel of the last sweep (of a plan: each channel's)."""
        key = self.SWEEP_KEY.get(kind, "sweep")
        plan = self.state.get(key + "_plan") or {}
        sw = self.state.get(key) or {}
        if self._sweep_running() or plan.get("running") or sw.get("running"):
            raise ValueError(f"the {kind} sweep is still running")
        best = dict(plan.get("best") or {})
        if sw.get("best") is not None:
            best.setdefault(str(sw["k"]), sw["best"])
        if not best:
            raise ValueError(f"no finished {kind} sweep")
        for k, v in best.items():
            c = self.state["channels"][str(k)]
            self._set_param(int(k), c, "phase_deg" if kind == "phase" else "linear_gain", v, True)
        self._save()
        self.rev += 1
        self.say(f"{kind} sweep: best applied to channel{'s' if len(best) > 1 else ''} {', '.join(best)}")

    # ---------------------------------------------------------------- gain following the pressure
    PF_STEP = 1.10              # the gain moves at most 10 % per second
    PF_SAVE_S = 60.0            # it is saved at most once a minute (spares the SD card)

    def _pressure_follow(self):
        """Background: channels with pfollow scale their linear gain as sqrt(p / p_ref) from
        the reference gain set at p_ref (the optimum gain against detector-noise heating goes
        as sqrt of the gas damping), clamped to [pf_min, pf_max] times the reference, moving
        at most PF_STEP per second; only on fresh, error-free readings of the live gauge."""
        self._pf_saved, self._pf_logged, self._pf_cat = time.time(), {}, {}
        while True:
            time.sleep(1.0)
            try:
                self._gauge_watch()
                self._drift_tick()
                self._pf_tick()
            except Exception as e:                           # never let it die
                self.say(f"gain following the pressure: {e}")
                time.sleep(10.0)

    def _drift_tick(self):
        """Each labelled mode's frequency against the pressure, kept when the pressure has moved 5 % since the
        last point (for telling a free rotation, whose frequency goes as 1/p, from a trapped motion)."""
        p = float(self.pressure_now())
        dr = self.__dict__.setdefault("drift", {})
        for kk, c in self.state["channels"].items():
            if not (c.get("configured") and c.get("f0")):
                dr.pop(kk, None)
                continue
            h = dr.setdefault(kk, [])
            f = float(c["f0"])
            if h and abs(f / h[-1][1] - 1) > 0.5 and abs(p / h[-1][0] - 1) < 0.05:
                h.clear()                                   # relabelled onto another peak
            if not h or abs(math.log(p / h[-1][0])) > 0.05:
                h.append((p, f))
                del h[:-60]

    def _drift_slope(self, kk):
        h = getattr(self, "drift", {}).get(str(kk)) or []
        s, span = shapes.drift_slope(h)
        return dict(slope=s, span=span, points=len(h))

    def modes_check(self, p):
        """Suggestions and the damping check for the labelled modes. p: widths {k: FWHM Hz} measured on the
        page (feedback off), and optionally peak {f, width_hz} for a peak about to be labelled."""
        st = self.state
        gas_now = dict(st["gas"], pressure_mbar=self.pressure_now())
        md = particle_model(st["particle"]).modes(gas_now)
        on = bool(st["output"].get("on"))
        widths = {str(k): v for k, v in (p.get("widths") or {}).items()}
        trans_f = [float(c["f0"]) for kk, c in st["channels"].items()
                   if c.get("configured") and c.get("f0") and mode_of(c, int(kk))[0] == "translational"]
        out = dict(pressure_mbar=gas_now["pressure_mbar"], pressure_source=self.pressure_info()["source"], suggestions={}, items=[])
        for kk, c in st["channels"].items():
            if not (c.get("configured") and c.get("f0")):
                continue
            fb = on and bool(c.get("enabled"))
            w = widths.get(kk)
            w = float(w) if w not in (None, "") else None
            dr = self._drift_slope(kk)
            out["suggestions"][kk] = shapes.suggest(md, float(c["f0"]), w, dr["slope"], fb,
                                                    [f for f in trans_f if abs(f - float(c["f0"])) > 1.0])
            t, ax = mode_of(c, int(kk))
            out["items"].append(dict(k=int(kk), label=c.get("label") or kk, type=t, axis=ax, width_hz=w, feedback=fb))
        out["check"] = shapes.check(md, out["items"])
        if p.get("peak"):
            pk = p["peak"]
            out["peak"] = shapes.suggest(md, float(pk.get("f") or 0) or None, pk.get("width_hz"), None, False, trans_f)
        return out

    def shape_fit(self, p):
        """Fit shape: with the feedback off, capture the held axis's translational mode and the modes across it
        for p['seconds'], fit a Lorentzian to each mode in every chunk, and turn the ratio of the mean linewidths
        into the spheroid's aspect ratio (prolate and oblate), and the linewidth along into its size."""
        st = self.state
        if self.shape_job.get("running"):
            raise ValueError("a shape fit is running")
        part = shapes.normalise(st["particle"])
        if part["shape"] != "spheroid":
            raise ValueError("Fit shape is for a spheroid: choose spheroid as the shape first")
        held, across = shapes._aligned_axes(part)
        if held is None:
            raise ValueError("the particle must be held (optical, linear; or by another field) for its shape to show in its damping")
        modes = {}
        for kk, c in st["channels"].items():
            if not (c.get("configured") and c.get("f0")):
                continue
            t, ax = mode_of(c, int(kk))
            if t == "translational" and ax in "xyz" and ax not in modes:
                modes[ax] = (int(kk), c)
        if held not in modes or not any(b in modes for b in across):
            raise ValueError(f"label the translational mode along {held} (the held axis) and at least one across it "
                             f"({' or '.join(across)}), and mark them under each channel's Motion")
        on = bool(st["output"].get("on"))
        busy = [modes[a][1].get("label") or a for a in modes if on and modes[a][1].get("enabled")]
        if busy:
            raise ValueError(f"switch the feedback off on {', '.join(busy)} first: the fit needs the gas damping alone")
        if self._sweep_running() or self._recording():
            raise ValueError("a sweep or a recording is running: let it finish first")
        seconds = min(600.0, max(10.0, float(p.get("seconds", 60))))
        use = {a: modes[a] for a in [held] + [b for b in across if b in modes]}
        job = dict(running=True, cancel=False, i=0, n=1, text="starting", started=time.time(), held=held, seconds=seconds,
                   result=None, error=None)
        self.shape_job = job
        threading.Thread(target=self._shape_fit_run, args=(job, part, held, use, seconds), daemon=True).start()
        return {k: v for k, v in job.items() if k != "cancel"}

    def _shape_fit_run(self, job, part, held, use, seconds):
        import numpy as np
        import calibrate
        try:
            gas0 = dict(self.state["gas"], pressure_mbar=self.pressure_now()); src0 = self.pressure_info()["source"]
            pred = particle_model(part).modes(gas0)["translational"]
            by_src = {}
            for a, (k, c) in use.items():
                by_src.setdefault(int(c.get("input", 1)) - 1, []).append(a)
            # resolution well below the narrowest expected linewidth; chunks of several such segments
            lw_min = min(pred[a]["gamma"] / 2 / math.pi for a in use)
            fs = 125e6 / 62
            nper = 1 << max(14, min(21, math.ceil(math.log2(20 * fs / max(lw_min, 1.0)))))
            chunk = max(0.5, 6 * nper / fs)
            n = max(1, int(round(seconds / chunk / len(by_src))))
            job.update(n=n * len(by_src), resolution_hz=fs / nper, chunk_s=chunk)
            fits = {a: [] for a in use}
            freq = {a: float(c["f0"]) for a, (k, c) in use.items()}
            i = 0
            for rep in range(n):
                for src, axes in by_src.items():
                    if job["cancel"]:
                        raise RuntimeError("stopped")
                    job.update(i=i, text=f"chunk {rep + 1} of {n} on IN{src + 1}: " + ", ".join(
                        f"{a} {np.mean(fits[a]):.4g} Hz" if fits[a] else a for a in axes))
                    x, fs = self._capture(chunk, src)
                    f, pxx = calibrate.psd(x, fs, nper)
                    # modes within 40 linewidths of each other on this input are fitted together
                    groups = []
                    for a in sorted(axes, key=lambda b: freq[b]):
                        g0 = pred[a]["gamma"] / 2 / math.pi
                        if groups and freq[a] - freq[groups[-1][-1]] < 40 * g0:
                            groups[-1].append(a)
                        else:
                            groups.append([a])
                    for grp in groups:
                        g0 = max(pred[a]["gamma"] for a in grp) / 2 / math.pi
                        half = max(min(12 * g0 + 5 * fs / nper, 0.3 * min(freq[a] for a in grp)), 4 * fs / nper)
                        try:
                            got = calibrate.fit_peaks(f, pxx, [freq[a] for a in grp], half)
                        except Exception:
                            continue
                        for a, (fc, g, _) in zip(grp, got):
                            ga = pred[a]["gamma"] / 2 / math.pi
                            if 0.2 * ga < g < 5 * ga and abs(fc - freq[a]) < half:
                                fits[a].append(g); freq[a] = 0.8 * freq[a] + 0.2 * fc     # follow a slow drift
                    i += 1
            gas1 = dict(self.state["gas"], pressure_mbar=self.pressure_now())
            res = dict(modes=[], pressure_mbar=gas0["pressure_mbar"], pressure_end=gas1["pressure_mbar"],
                       pressure_source=src0, notes=[], held=held, resolution_hz=fs / nper)
            stat = {}
            for a, gs in fits.items():
                if len(gs) < 3:
                    raise RuntimeError(f"the {a} mode could not be fitted often enough ({len(gs)} of {n} chunks): "
                                       "check that it is labelled on its peak and that the feedback is off")
                arr = np.asarray(gs); m, e = float(arr.mean()), float(arr.std(ddof=1) / math.sqrt(len(arr)))
                stat[a] = (m, e)
                res["modes"].append(dict(axis=a, k=use[a][0], label=use[a][1].get("label") or a, f=freq[a], linewidth_hz=m,
                                         err_hz=e, n=len(arr), predicted_hz=pred[a]["gamma"] / 2 / math.pi))
            acr = [b for b in stat if b != held]
            num = sum(stat[b][0] for b in acr) / len(acr); num_e = math.sqrt(sum(stat[b][1] ** 2 for b in acr)) / len(acr)
            den, den_e = stat[held]
            r = num / den; r_e = r * math.hypot(num_e / num, den_e / den)
            res.update(ratio=r, ratio_err=r_e)
            pol = part.get("polarisation", "x")
            sol = shapes.aspect_from_ratio(r, pol)
            lo, hi = shapes.aspect_from_ratio(max(1.0, r - r_e), pol), shapes.aspect_from_ratio(r + r_e, pol)
            for side in ("prolate", "oblate"):
                ar = sol[side]
                if ar is None:
                    res[side] = None
                    continue
                band = sorted(x for x in (lo[side], hi[side], ar) if x is not None)
                d = shapes.spheroid_size(ar, 2 * math.pi * den, gas0, part)
                res[side] = dict(aspect=ar, aspect_lo=band[0], aspect_hi=band[-1], diameter_nm=d, length_nm=d * ar)
            if r < 1 - 2 * r_e:
                res["notes"].append(f"the modes across the held axis are narrower than the one along it (ratio {r:.3f}): "
                                    "no aligned spheroid does that; check which mode is which, and the alignment")
            if r_e > 0.01:
                res["notes"].append(f"the ratio is only known to ±{r_e:.3f}: measure for longer for a tighter aspect ratio")
            if abs(gas1["pressure_mbar"] / gas0["pressure_mbar"] - 1) > 0.05:
                res["notes"].append(f"the pressure moved during the fit ({gas0['pressure_mbar']:.3g} to {gas1['pressure_mbar']:.3g} mbar): "
                                    "the ratio holds, the size is less certain")
            if gas0["pressure_mbar"] > 20 or gas0["pressure_mbar"] < 0.05:
                res["notes"].append("best between about 0.1 and 10 mbar: above, the gas is no longer free-molecular; "
                                    "below, the lines are narrow and other damping and drifts matter more")
            if src0 != "gauge":
                res["notes"].append(f"the pressure is {src0}, not read from the gauge: the size follows it directly")
            job.update(result=res, text="done")
            self.say("Fit shape: ratio %.4f ± %.4f; " % (r, r_e) + ", ".join(
                f"{s} {res[s]['aspect']:.3f}" for s in ("prolate", "oblate") if res.get(s)))
        except Exception as e:
            job.update(error=str(e), text="stopped" if str(e) == "stopped" else "failed")
            if str(e) != "stopped":
                self.say(f"Fit shape: {e}")
        finally:
            job.update(running=False, i=job.get("n", 1))
            self.rev += 1

    def _pf_tick(self):
        g = self.state["gas"]
        gg = self.gauge
        pi = self.pressure_info()                           # the gauge, or (while it is away) its last reading or the typed value
        p = float(pi["mbar"]) if pi["follow"] else None
        away = {"held": " (the gauge's last reading: it is away)", "typed": " (typed: the gauge is away)"}.get(pi["source"], "")
        changed = False
        for ks, c in self.state["channels"].items():
            k = int(ks)
            if not c.get("pfollow"):
                continue
            if not (c.get("configured") and c.get("enabled")):
                self._pf_status(k, c, "off", "holding: the channel is off"); continue
            if self._sweep_channel() == k:
                self._pf_status(k, c, "sweep", "paused while a sweep runs on this channel"); continue
            if p is None or not p > 0:
                why = ("tick 'live from the gauge' under Particle and gas" if not g.get("live") else
                       f"the gauge reports: {gg.get('error')}" if gg.get("error") else "no gauge reading yet")
                self._pf_status(k, c, "hold", f"holding: {why}"); continue
            if not c.get("pf_ref_gain") or not c.get("pf_ref_mbar"):
                if float(c.get("linear_gain", 0.0)) == 0:
                    self._pf_status(k, c, "nogain", "set a gain first: it becomes the reference"); continue
                c["pf_ref_gain"], c["pf_ref_mbar"] = float(c["linear_gain"]), p
                self.say(f"channel {k} ({c.get('label', '')}): gain follows the pressure from {p:.3g} mbar")
                changed = True
            gr, pr = float(c["pf_ref_gain"]), float(c["pf_ref_mbar"])
            lo, hi = float(c.get("pf_min", 0.05)), float(c.get("pf_max", 2.0))
            f = math.sqrt(p / pr)
            fc = min(hi, max(lo, f))
            target = gr * fc
            cur = float(c["linear_gain"])
            if cur == 0 or (cur > 0) != (target > 0):
                new = target
            else:
                new = math.copysign(min(abs(cur) * self.PF_STEP, max(abs(cur) / self.PF_STEP, abs(target))), target)
            cat = "min" if f < lo else "max" if f > hi else "follow"
            self._pf_status(k, c, cat, f"{fc:.3g} times the reference" + (" (at the minimum)" if cat == "min" else
                                                                           " (at the maximum)" if cat == "max" else "") + away)
            if cur != 0 and abs(new / cur - 1) < 0.002:
                continue
            with self.lock:
                c["linear_gain"] = new
                self._program(k, c)
                self.b.commit()
            changed = True
            last = self._pf_logged.get(k)
            if last is None or abs(new / last - 1) > 0.25:
                self._pf_logged[k] = new
                self.say(f"channel {k} ({c.get('label', '')}): gain {new / gr:.3g} times the reference at {p:.3g} mbar")
        if changed:
            self.rev += 1
            if time.time() - self._pf_saved > self.PF_SAVE_S:
                self._pf_saved = time.time()
                with self.lock:
                    self._save()

    def _pf_status(self, k, c, cat, text):
        c["pf_status"] = text
        if self._pf_cat.get(k) != cat:
            self._pf_cat[k] = cat
            if cat in ("hold", "min", "max", "sweep") and getattr(self, "_pf_started", False):
                self.say(f"channel {k} ({c.get('label', '')}): gain following the pressure: {text}")

    # ---------------------------------------------------------------- live views of any stage
    FAST = {"in1": 0, "in2": 1, "out1": 2, "out2": 3}

    # ---- the sample rate of the live views: the capture's averaging, then (below 2 MS/s) a FIR
    FIR_M = 8                                   # software decimation below 2 MS/s
    _fir_cache = {}

    @classmethod
    def _fir(cls, M, ntap=221):
        """Windowed-sinc low-pass for decimating by M (Blackman: about 74 dB down in the stop
        band): flat to 0.8 of the new Nyquist, and stopping from 1.2 of it, so whatever folds
        back lands above 0.8 of Nyquist, which the spectrum leaves out."""
        import numpy as np
        h = cls._fir_cache.get((M, ntap))
        if h is None:
            fc = 1.0 / (2 * M)                                          # -6 dB at the new Nyquist (cycles per input sample)
            n = np.arange(ntap) - (ntap - 1) / 2
            h = 2 * fc * np.sinc(2 * fc * n) * np.blackman(ntap)
            h = (h / h.sum()).astype(np.float32)
            cls._fir_cache[(M, ntap)] = h
        return h

    @classmethod
    def _decimate(cls, x, M):
        """FIR low-pass and keep every M-th sample, computed at the kept samples only, in chunks
        (memory stays small on the board)."""
        import numpy as np
        from numpy.lib.stride_tricks import as_strided
        h = cls._fir(M)
        x = np.ascontiguousarray(x, np.float32)
        L = len(h)
        nout = (len(x) - L) // M + 1
        if nout < 1:
            return x[::M].copy()
        out = np.empty(nout, np.float32)
        for a in range(0, nout, 8192):
            b = min(nout, a + 8192)
            win = as_strided(x[a * M:], shape=(b - a, L), strides=(M * x.strides[0], x.strides[0]), writeable=False)
            out[a:b] = win @ h
        return out

    def _rate_plan(self, src, dec):
        """How a stage is captured at the rate 125 MHz / dec: (hw, M, fs_hw, fs) with hw the
        hardware decimation (fast: capture averaging; stream: channel samples per stream
        sample), M the software FIR factor (1: none)."""
        dec = max(1, min(65535 * 8, int(dec)))
        fs_req = 125e6 / dec
        if src in self.FAST:
            # multiples of 8 from 256 up (488 kS/s and below): the capture averages dec / 8 samples,
            # then the FIR (flat to 0.8 of Nyquist, everything above filtered out before it can fold
            # back). Faster rates: the capture's averaging only, as before (a white floor stays flat,
            # but strong signals above the span fold back into it); the FIR would cost the board too
            # much time there
            if dec >= 32 * self.FIR_M and dec % self.FIR_M == 0 and dec // self.FIR_M <= 65535:
                hw = dec // self.FIR_M
                return hw, self.FIR_M, 125e6 / hw, 125e6 / dec
            hw = min(dec, 65535)
            return hw, 1, 125e6 / hw, 125e6 / hw
        base = 125e6 / 32                                               # channel samples per second
        if fs_req >= base / 2:                                         # the stream's own top rate
            return 2, 1, base / 2, base / 2
        hw = max(1, min(65535, round(base / (fs_req * self.FIR_M))))
        return hw, self.FIR_M, base / hw, base / hw / self.FIR_M

    def _view_signal(self, src, seconds, dec=62):
        """Capture `seconds` of one stage at 125 MHz / dec. Returns (x, fs, unit, corr): unit
        "in1"/"in2" (that input's ADC LSB) or "V" (the outputs' scale); corr(f, n) gives the
        power response to divide a spectrum by (None: none), with the top of the span it is
        valid to. Stages: in1 in2 out1 out2 (the fast capture), s1 s2 (the mixer sums),
        chK.in chK.lin chK.par chK.i chK.q (channel K, through the stream)."""
        import numpy as np
        if self.sim is not None:
            if src in ("in1", "in2"):
                fs = 125e6 / max(1, int(dec))
                n = max(1024, int(seconds * fs))
                return np.asarray(self.sim.inputs(self.b, n, fs)[int(src[-1]) - 1], float), fs, src, None
            raise ValueError("the demo simulates the inputs only: the other stages are on the board")
        self._need_fpga()
        hw, M, fs_hw, fs = self._rate_plan(src, dec)
        if src in self.FAST:
            n = min(int(seconds * fs_hw) + 200, 4_000_000)
            with self._view_lock():                       # (no capture armed ahead while a sweep needs the capture)
                fast, _ = self.b.capture_raw(n_fast=n, n_stream=4, dec=hw, sources=(self.FAST[src],) * 2,
                                             prefetch=not self._sweep_running())
            shift = max(0, math.ceil(math.log2(hw)) - 2)
            x = fast[:, 0].astype(np.float32) * (2 ** shift / hw)       # ADC or DAC LSB
            unit = "V" if src.startswith("out") else src
            if unit == "V":
                x = x / 8192.0
        else:
            if src in ("s1", "s2"):
                k, kind = 0, src
            elif src.startswith("ch") and "." in src:
                k, kind = int(src[2:src.index(".")]), src[src.index(".") + 1:]
            else:
                raise ValueError(f"unknown stage {src}")
            if not 0 <= k < getattr(self.b, "NCH", 5):
                raise ValueError(f"no channel {k}")
            n = min(int(seconds * fs_hw) + 200, 900_000)              # the capture memory holds about 1 M
            with self._view_lock():
                _, w = self.b.capture_raw(n_fast=32, n_stream=n, str_dec=hw, stream=(k, k),
                                          stream_iq=kind in ("i", "q"), prefetch=not self._sweep_running())
            inp = "in" + str(self.state["channels"][str(k)].get("input", 1))
            conv = {"in": (6, 1 / 1024, inp), "lin": (0, 2.0 ** -23, "V"), "par": (1, 2.0 ** -23, "V"),
                    "i": (2, 2 / 1024, inp), "q": (3, 2 / 1024, inp), "s1": (4, 2.0 ** -31, "V")}
            if kind == "s2":
                x, unit = np.bitwise_and(w[:, 7], -256).astype(np.float32) * 2.0 ** -31, "V"
            elif kind in conv:
                col, scale, unit = conv[kind]
                x = w[:, col].astype(np.float32) * scale
            else:
                raise ValueError(f"unknown stage {src}")
        return self._view_finish(x, src, hw, M, fs, unit)

    def _view_finish(self, x, src, hw, M, fs, unit):
        """After the capture: the FIR decimation (M > 1) and the response to correct a spectrum by."""
        import numpy as np
        if M > 1:
            x = self._decimate(x - float(np.mean(x)), M) + float(np.mean(x))
        else:
            return x, fs, unit, None                            # no FIR: nothing to correct (see _rate_plan)

        def corr(f, nper):
            # the power response of what the samples went through: the capture's averaging of
            # hw samples (fast only) and the FIR; valid to 0.8 of Nyquist after a FIR
            g = np.ones_like(f)
            if src in self.FAST and M > 1:                 # with the FIR the averaging's droop is in band only
                g = g * np.sinc(f * hw / 125e6) ** 2
            if M > 1:
                H = np.fft.rfft(self._fir(M).astype(np.float64), n=nper * M)[:len(f)]
                g = g * np.abs(H) ** 2
            return np.maximum(g, 1e-6), (0.8 if M > 1 else 1.0) * fs / 2
        return x, fs, unit, corr

    def _view_signals(self, srcs, seconds, dec=62):
        """One or two stages, as _view_signal. Two inputs or outputs (IN1, IN2, OUT1, OUT2) come
        from one capture, so they show the same moment; other pairs are captured in turn."""
        import numpy as np
        if len(srcs) == 2 and all(q in self.FAST for q in srcs):
            if self.sim is not None:
                if all(q in ("in1", "in2") for q in srcs):
                    fs = 125e6 / max(1, int(dec))
                    n = max(1024, int(seconds * fs))
                    both = self.sim.inputs(self.b, n, fs)
                    return [(np.asarray(both[int(q[-1]) - 1], float), fs, q, None) for q in srcs]
            else:
                self._need_fpga()
                hw, M, fs_hw, fs = self._rate_plan(srcs[0], dec)
                n = min(int(seconds * fs_hw) + 200, 4_000_000)
                with self._view_lock():
                    fast, _ = self.b.capture_raw(n_fast=n, n_stream=4, dec=hw, sources=tuple(self.FAST[q] for q in srcs),
                                                 prefetch=not self._sweep_running())   # the next one records meanwhile
                shift = max(0, math.ceil(math.log2(hw)) - 2)
                out = []
                for i, q in enumerate(srcs):
                    x = fast[:, i].astype(np.float32) * (2 ** shift / hw)
                    unit = "V" if q.startswith("out") else q
                    if unit == "V":
                        x = x / 8192.0
                    out.append(self._view_finish(x, q, hw, M, fs, unit))
                return out
        return [self._view_signal(q, seconds, dec) for q in srcs]

    @staticmethod
    def _psd(x, fs, nper):
        """One-sided PSD (Welch, Hann window), in single precision on views of the data. With
        eight or more segments they do not overlap (half the work; the page's rolling average
        smooths instead); with fewer, 50 % overlap."""
        import numpy as np
        from numpy.lib.stride_tricks import as_strided
        x = np.asarray(x, np.float32)
        x = x - x.mean()
        n = int(min(nper, len(x)))
        step = n // 2 if (len(x) - n) // max(1, n // 2) + 1 < 8 else n
        # only the segments used, by explicit strides: a sliding-window view of every position
        # has a nominal size of len(x) * n, which overflows the board's 32-bit address space
        nseg = (len(x) - n) // step + 1
        segs = as_strided(x, shape=(nseg, n), strides=(step * x.strides[0], x.strides[0]), writeable=False)
        w = np.hanning(n).astype(np.float32)
        acc = np.zeros(n // 2 + 1)
        try:                                           # SciPy can share the transforms over both cores
            from scipy import fft as fftmod
            kw = dict(workers=2)
        except ImportError:
            fftmod, kw = np.fft, {}
        for c0 in range(0, nseg, 16):
            X = fftmod.rfft(segs[c0:c0 + 16] * w, axis=1, **kw)
            acc += (X.real * X.real + X.imag * X.imag).sum(axis=0)
        p = acc / nseg / (fs * float(np.sum(w.astype(float) ** 2)))
        p[1:-1] *= 2
        return p, n, nseg

    def view(self, src, mode, res, seconds, dec=62, src2=None):
        """A spectrum (float32 PSD, unit^2 / Hz, corrected for the capture's filters), a time
        trace (float32, at most 8192 points), or both ("both": from the same capture), of one
        stage, or two (src2: drawn over it), at the sample rate 125 MHz / dec, with timings for
        the page's frame-rate readout. A spectrum gets at least one segment of `res` points
        whatever `seconds` asks. The data are the parts one after the other (info["parts"]:
        kind, src, n and their scale); the first part's fields are also at the top (as before)."""
        import numpy as np
        t0 = time.time()
        if mode not in ("spectrum", "trace", "both"):
            raise ValueError("mode: spectrum, trace or both")
        srcs = [src] + ([src2] if src2 and src2 not in ("none", src) else [])
        if mode != "trace":
            for q in srcs:
                fs_out = 125e6 / max(1, int(dec)) if (self.sim is not None or q in self.FAST) else self._rate_plan(q, dec)[3]
                seconds = max(float(seconds), 1.05 * res / fs_out)
        sigs = self._view_signals(srcs, seconds, dec)
        t1 = time.time()
        parts, blobs = [], []
        for q, (x, fs, unit, corr) in zip(srcs, sigs):
            if mode in ("trace", "both"):
                stride = max(1, -(-len(x) // 8192))
                y = x[::stride].astype("<f4")
                parts.append(dict(kind="trace", fs=fs, dt=stride / fs, n=len(y), unit=unit, src=q))
                blobs.append(y)
            if mode in ("spectrum", "both"):
                p, n, nseg = self._psd(x, fs, res)
                fmax = fs / 2
                if corr is not None:
                    f = np.arange(len(p)) * fs / n
                    g, fmax = corr(f, n)
                    p = p / g
                    p = p[: int(fmax / (fs / n)) + 1]                     # above: the filter's edge, not data
                y = p.astype("<f4")
                parts.append(dict(kind="spectrum", fs=fs, df=fs / n, n=len(y), nseg=nseg, unit=unit, src=q, fmax=fmax,
                                  filtered=corr is not None, seconds=len(x) / fs,
                                  peak=float(np.max(np.abs(x))) if q in ("in1", "in2") and len(x) else None))   # LSB: for the clipping warning
                blobs.append(y)
        off = 0
        for pt in parts:
            pt["offset"] = off
            off += pt["n"]
        y = np.concatenate(blobs) if len(blobs) > 1 else blobs[0]
        info = dict(parts[0], mode=mode if mode != "both" else "both", parts=parts)
        info["dec"] = int(dec)
        info["ms"] = dict(acquire=round(1e3 * (t1 - t0), 1), compute=round(1e3 * (time.time() - t1), 1),
                          span=round(1e3 * len(x) / fs, 1))
        return y.tobytes(), info

    def block(self, source, seconds, dec):
        """IN1 or IN2 (or OUT1/OUT2) for the live spectrum: int16 samples and the scale to LSB."""
        fs = 125e6 / dec
        n = max(1024, int(seconds * fs))
        if self.sim is not None:
            import numpy as np
            x = self.sim.inputs(self.b, n, fs)[source if source < 2 else 0]
            if source >= 2:
                x = np.zeros(n)
            return np.round(np.clip(x * 4, -32768, 32767)).astype("<i2").tobytes(), dict(fs=fs, scale=0.25, n=n)
        import numpy as np
        with self.cap_lock:
            fast, _ = self.b.capture_raw(n_fast=n, n_stream=4, dec=dec, sources=(source, source))
        shift = max(0, math.ceil(math.log2(dec)) - 2)
        x = fast[:, 0].astype(float) * (2 ** shift / dec)                # LSB
        return np.round(np.clip(x * 4, -32768, 32767)).astype("<i2").tobytes(), dict(fs=fs, scale=0.25, n=len(x))


LOGIN_PAGE = b"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lilac IQ log in</title>
<style>body{font-family:system-ui,sans-serif;background:#111418;color:#e6e6e6;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#1b1f25;padding:28px 32px;border-radius:10px;min-width:280px;display:flex;flex-direction:column;gap:12px}
h1{font-size:18px;font-weight:600;margin:0}input,button{font:inherit;padding:8px 10px;border-radius:6px;border:1px solid #3a414b;background:#0f1216;color:inherit}
button{background:#2f6fd1;border-color:#2f6fd1;cursor:pointer}#e{color:#ff8a80;min-height:1.2em;font-size:13px}small{color:#9aa3ad}</style>
<form id="f"><h1>Lilac IQ</h1><small id="h"></small><input id="p" type="password" placeholder="Page password" autocomplete="current-password" autofocus>
<button>Log in</button><div id="e"></div><small>The password is set when the board is deployed (ask whoever looks after it).</small></form>
<script>
document.getElementById("h").textContent = location.host;
document.getElementById("f").onsubmit = async (ev) => {
  ev.preventDefault();
  const r = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password: document.getElementById("p").value }) });
  if (r.ok) location.href = "/"; else { const d = await r.json().catch(() => ({})); document.getElementById("e").textContent = d.error || r.statusText; document.getElementById("p").select(); }
};
</script></html>"""

CERT_PAGE = b"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lilac IQ: secure connection</title>
<style>body{font-family:system-ui,sans-serif;background:#111418;color:#e6e6e6;display:grid;place-items:center;min-height:100vh;margin:0}
main{background:#1b1f25;padding:26px 30px;border-radius:10px;max-width:560px;line-height:1.5}h1{font-size:18px;font-weight:600;margin:0 0 8px}
a{color:#7fb0ff}code{background:#0f1216;padding:1px 5px;border-radius:4px}#s{color:#9aa3ad;font-size:13px}ol{padding-left:20px}</style>
<main><h1>Lilac IQ opens over https</h1>
<p>So that passwords cross the network encrypted, the page is served at <a id="u" href="__HTTPS__/">__HTTPS__</a>.
Your browser needs the board's certificate once:</p>
<ol><li>Download <a href="/levfb_ca.crt" download>levfb_ca.crt</a> and open it.</li>
<li>Install certificate &rarr; <b>Current user</b> &rarr; Place all certificates in: <b>Trusted Root Certification Authorities</b> &rarr; Finish.
(Or in PowerShell: <code>Import-Certificate -FilePath levfb_ca.crt -CertStoreLocation Cert:\\CurrentUser\\Root</code>.)</li>
<li>Close <b>every</b> browser window (or open <code>chrome://restart</code>), and come back here.</li></ol>
<p style="font-size:13px;color:#9aa3ad">Still <b>Not secure</b> after that? Check that this board's certificate authority is the one installed
(made __MADE__; thumbprint <code>__THUMB__</code>). In PowerShell:
<code>Get-ChildItem Cert:\\CurrentUser\\Root, Cert:\\CurrentUser\\CA | ? Subject -like '*levfb*' | fl PSParentPath, Thumbprint, NotBefore</code>.
It must be listed under <b>Root</b> with this thumbprint: one under <b>CA</b> (intermediate) or with another thumbprint
(an older one, or another board's) does not count; delete it and install again. On a computer managed by UCL, the browser may be
set to ignore certificates added by users: then accept the warning.</p>
<p id="s">Waiting for the browser to trust the board&hellip; this page goes on by itself.</p>
<p style="font-size:13px;color:#9aa3ad">Firefox keeps its own list: Settings &rarr; Certificates &rarr; Import, or set <code>security.enterprise_roots.enabled</code>.
Can't install it here? <a href="__HTTPS__/">Open the https page anyway</a> and accept the browser's warning.</p></main>
<script>
const go = "__HTTPS__" + location.pathname + location.search;
async function tryIt() {
  try { await fetch("__HTTPS__/api/ping", { mode: "no-cors", cache: "no-store" }); location.replace(go); }
  catch (e) { setTimeout(tryIt, 2000); }
}
tryIt();
</script></html>"""


def make_handler(ctl):
    class H(BaseHTTPRequestHandler):
        # connections kept open between requests (each frame and sync used to open a new one, with
        # a whole TLS handshake on the board's processor); an idle one is closed after a minute
        protocol_version = "HTTP/1.1"
        timeout = 60
        disable_nagle_algorithm = True                  # headers and body leave at once (no 40 ms stall per request)

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        # ---- https first (browsers), then the login (or an API key) ----------------------------
        def _secure(self):
            import ssl
            return isinstance(self.connection, ssl.SSLSocket)

        def _https_url(self):
            host = (self.headers.get("Host") or "").split(":")[0] if not (self.headers.get("Host") or "").startswith("[") \
                else (self.headers.get("Host") or "").split("]")[0] + "]"
            hp = getattr(ctl, "https_port", None)
            return f"https://{host}{'' if hp == 443 else f':{hp}'}" if hp and host else None

        def _token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "levfb_session":
                    return v
            return None

        def _api_key(self):
            a = self.headers.get("Authorization") or ""
            return a[7:].strip() if a.lower().startswith("bearer ") else (self.headers.get("X-API-Key") or "").strip()

        OPEN = ("/levfb_ca.crt", "/api/ping", "/login", "/api/login", "/bootstrap.sh")

        def _gate(self, u):
            """True if answered here: plain http sent to https (with the certificate's page), or no login."""
            import auth
            key = self._api_key()
            if not self._secure() and not key and self._https_url() and u.path not in ("/levfb_ca.crt", "/api/ping", "/bootstrap.sh"):
                if u.path.startswith("/api/") or self.command != "GET":
                    self._send(403, {"error": "use https", "https": self._https_url() + u.path})
                else:
                    ti = getattr(ctl, "tls_info", None) or {}
                    page = CERT_PAGE.replace(b"__HTTPS__", self._https_url().encode())
                    page = page.replace(b"__THUMB__", ti.get("thumbprint", "?").encode()).replace(b"__MADE__", ti.get("made", "?").encode())
                    self._send(200, page, "text/html; charset=utf-8")
                return True
            if not auth.has_password(ctl.auth_root) or u.path in self.OPEN:
                return False
            if key:
                if auth.check_key(key, ctl.auth_root):
                    return False
                self._send(401, {"error": "this API key is not valid"})
                return True
            if ctl.sessions.ok(self._token()):
                return False
            if u.path.startswith("/api/") or self.command != "GET":
                self._send(401, {"error": "log in first", "login": "/login"})
            else:
                self._send(302, b"", "text/plain", {"Location": "/login"})
            return True

        def do_GET(self):
            u = urlparse(self.path)
            if self._gate(u):
                return
            try:
                if u.path == "/bootstrap.sh":                   # the guided install, for another board (no secrets in it)
                    f = os.path.join(HERE, "bootstrap.sh")
                    if not os.path.isfile(f):
                        f = os.path.join(HERE, "..", "tools", "bootstrap.sh")
                    return self._send(200, open(f, "rb").read(), "text/x-shellscript")
                if u.path.startswith("/api/bootstrap/"):        # this board's software and bitstream, for bootstrap.sh --from
                    return self._send(*ctl.bootstrap_part(u.path.rsplit("/", 1)[1], self.headers.get("Host", "")))
                if u.path == "/api/ping":
                    return self._send(200, {"ok": True}, extra={"Access-Control-Allow-Origin": "*"})
                if u.path == "/login":
                    import auth
                    if not auth.has_password(ctl.auth_root):
                        return self._send(302, b"", "text/plain", {"Location": "/"})
                    return self._send(200, LOGIN_PAGE, "text/html; charset=utf-8")
                if u.path in ("/", "/index.html"):
                    page = open(os.path.join(HERE, "levfb.html"), "rb").read()
                    # the page sizes its table from this: the board's own channel count (5, or 3)
                    page = page.replace(b"const NCH = 5,", f"const NCH = {int(getattr(ctl.b, 'NCH', 5))},".encode(), 1)
                    return self._send(200, page, "text/html; charset=utf-8")
                if u.path == "/levfb_ca.crt" and getattr(ctl, "tls_ca", None):   # the board's CA, to install once
                    return self._send(200, open(ctl.tls_ca, "rb").read(), "application/x-x509-ca-cert",
                                      {"Content-Disposition": "attachment; filename=levfb_ca.crt"})
                if u.path == "/api/ls":                         # folders on a drive or the RDSS (to choose where to save)
                    import drivesave
                    q = parse_qs(u.query)
                    return self._send(200, {"dirs": drivesave.listdir(q.get("path", [""])[0], ctl.sim is not None)})
                if u.path == "/spectrum.js":
                    return self._send(200, open(os.path.join(HERE, "spectrum.js"), "rb").read(), "text/javascript")
                if u.path == "/api/drives":                     # drives on the board to save sweeps on
                    import drivesave
                    return self._send(200, {"drives": drivesave.drives(ctl.sim is not None), "save": ctl.state.get("save"),
                                            "status": ctl.writer.status})
                if u.path == "/api/particle_meta":              # shapes, materials, polarisations for the page
                    return self._send(200, dict(shapes=shapes.SHAPES, materials=shapes.MATERIALS, density=shapes.DENSITY,
                                                polarisations=shapes.POLARISATIONS, mode_types=list(shapes.MODE_TYPES)))
                if u.path == "/api/sweeps":
                    return self._send(200, {"history": ctl.sweep_history()})
                if u.path == "/api/sweep_plan":                 # a plan with its finished sweeps (for saving)
                    q = parse_qs(u.query)
                    key = ctl.SWEEP_KEY.get(q.get("kind", ["phase"])[0], "sweep")
                    return self._send(200, {"plan": ctl.state.get(key + "_plan"), "current": ctl.state.get(key)})
                if u.path == "/api/sweep_raw":                  # the next kept capture after seq `after`
                    q = parse_qs(u.query)
                    info, data = ctl.sweep_raw(int(q.get("after", ["0"])[0]))
                    if data is None:
                        return self._send(200, {"none": True, **info})
                    return self._send(200, data, "application/octet-stream",
                                      {"X-Info": json.dumps(info), "Access-Control-Expose-Headers": "X-Info"})
                if u.path == "/api/view":
                    q = parse_qs(u.query)
                    args = (q.get("src", ["in1"])[0], q.get("mode", ["spectrum"])[0],
                            int(q.get("res", ["16384"])[0]), float(q.get("seconds", ["0.05"])[0]),
                            int(q.get("dec", ["62"])[0]), q.get("src2", [None])[0])
                    page = "".join(ch for ch in q.get("page", [""])[0] if ch.isalnum())[:40]
                    if not page:                         # a program: a frame of its own
                        data, info = ctl.view(*args)
                    else:
                        ua = self.headers.get("User-Agent", "")
                        agent = next((b for b in ("Edg", "Firefox", "Chrome", "Safari") if b in ua), "a browser")
                        agent = {"Edg": "Edge"}.get(agent, agent) + (" (phone)" if "Mobi" in ua else "")
                        if ctl.viewer(page, q.get("fresh", [""])[0] == "1", self.client_address[0], agent,
                                      f"{args[1]} of {args[0]}" + (f" and {args[5]}" if args[5] and args[5] != "none" else "")):
                            return self._send(409, {"error": "live view stopped from another page, to spare the board: Start to resume", "stopped": True})
                        data, info = ctl.view_shared(page, *args)
                        info = dict(info, viewers=len(ctl._viewers_now()))
                    return self._send(200, data, "application/octet-stream", {"X-Info": json.dumps(info)})
                if u.path in ("/api/status", "/api/state"):
                    return self._send(200, ctl.full_state())
                if u.path == "/api/block":
                    q = parse_qs(u.query)
                    data, info = ctl.block(int(q.get("source", ["0"])[0]), float(q.get("seconds", ["0.05"])[0]),
                                           int(q.get("dec", ["62"])[0]))
                    return self._send(200, data, "application/octet-stream", {"X-Info": json.dumps(info)})
                self._send(404, {"error": "not found"})
            except Controller.Busy as e:
                self._send(503, {"error": str(e), "busy": True})
            except Exception as e:
                self._send(500, {"error": str(e)})

        def do_POST(self):
            u = urlparse(self.path)
            # the body read first, whatever the answer: on a kept-open connection an unread body
            # would be taken for the next request
            body = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
            if self._gate(u):
                return
            try:
                p = json.loads(body or b"{}")
                if u.path == "/api/login":
                    import auth
                    ip = self.client_address[0]
                    w = ctl.sessions.wait(ip)
                    if w > 0:
                        return self._send(429, {"error": f"too many wrong passwords: wait {w:.0f} s"})
                    if not auth.check(str(p.get("password") or ""), ctl.auth_root):
                        ctl.sessions.failed(ip)
                        time.sleep(0.5)
                        return self._send(401, {"error": "that is not the password"})
                    ctl.sessions.passed(ip)
                    tok = ctl.sessions.new(ip)
                    ctl.unlock(str(p.get("password") or ""))
                    ck = f"levfb_session={tok}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self._secure() else "")
                    return self._send(200, {"ok": True}, extra={"Set-Cookie": ck})
                if u.path == "/api/logout":
                    ctl.sessions.end(self._token())
                    return self._send(200, {"ok": True}, extra={"Set-Cookie": "levfb_session=; Path=/; Max-Age=0"})
                if u.path == "/api/access":
                    r = ctl.access(p)
                    if r and r.get("changed"):                # everyone else logs in again
                        ctl.sessions.end_all()
                        tok = ctl.sessions.new(self.client_address[0])
                        ck = f"levfb_session={tok}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self._secure() else "")
                        return self._send(200, {"ok": True}, extra={"Set-Cookie": ck})
                    return self._send(200, {"ok": True, "result": r})
                if u.path == "/api/output":
                    ctl.set_output(p, who=self.client_address[0])
                elif u.path == "/api/channel":
                    ctl.set_channel(p)
                elif u.path == "/api/channel_off":
                    ctl.channel_off(p["k"])
                elif u.path == "/api/tone":
                    ctl.set_tone(p)
                elif u.path == "/api/gauge/detect":
                    return self._send(200, ctl.gauge_detect(p))
                elif u.path == "/api/gauge/cancel":
                    ctl.gauge_job["cancel"] = True
                elif u.path == "/api/shape/fit":
                    return self._send(200, dict(ok=True, job=ctl.shape_fit(p)))
                elif u.path == "/api/shape/cancel":
                    ctl.shape_job["cancel"] = True
                elif u.path == "/api/modes/check":
                    return self._send(200, dict(ctl.modes_check(p), ok=True))
                elif u.path == "/api/gauge/check":
                    return self._send(200, ctl.gauge_check(p))
                elif u.path == "/api/gauge/ports":
                    return self._send(200, ctl.gauge_ports())
                elif u.path == "/api/state":
                    ctl.update(p)
                    return self._send(200, {"ok": True, "rev": ctl.rev})
                elif u.path == "/api/shutdown":
                    if not p.get("confirm"):
                        raise ValueError("shut-down needs confirm: true")
                    ctl.shutdown()
                elif u.path == "/api/demo":                     # demo only: move a simulated mode, set the gauge
                    if ctl.sim is None:
                        raise ValueError("only in demo mode")
                    if "noise" in p:                        # the detectors' noise (LSB), e.g. to see squashing
                        ctl.sim.noise = (float(p["noise"]),) * 2
                        ctl.say(f"demo: detector noise {float(p['noise']):g} LSB")
                        return self._send(200, {"ok": True})
                    if "true_particle" in p:                    # what the simulated particle really is: its modes' damping
                        md = shapes.Model(dict(ctl.state["particle"], **p["true_particle"])).modes(
                            dict(ctl.state["gas"], pressure_mbar=ctl.pressure_now()))["translational"]
                        for m in ctl.sim.modes:
                            if m["name"] in md:
                                m["gamma"] = md[m["name"]]["gamma"]
                        ctl.say("demo: simulated linewidths " + ", ".join(f"{m['name']} {m['gamma'] / 2 / math.pi:.1f} Hz" for m in ctl.sim.modes))
                        return self._send(200, {"ok": True})
                    if "gauge_adapter" in p:                    # a different adapter takes this pretend port
                        ctl._demo_adapter = dict(getattr(ctl, "_demo_adapter", {}), **{str(p["gauge_adapter"]): f"{time.time():.0f}"})
                    if "gauge_unplugged" in p:                  # take the pretend gauge away, or put it back
                        for fg in getattr(ctl, "_fakes", {}).values():
                            fg.unplugged = bool(p["gauge_unplugged"])
                        return self._send(200, {"ok": True})
                    if "mbar" in p:
                        fg = getattr(ctl, "_fakes", {}).get("demo:hornet")
                        if fg is None:
                            raise ValueError("the demo gauge is not running: tick 'live from the gauge' with port demo")
                        fg.v = float(p["mbar"]) / {"Torr": 1.33322, "Pa": 0.01}.get(ctl.state["gas"].get("units", "mbar"), 1.0)
                        ctl.say(f"demo: gauge set to {float(p['mbar']):.3g} mbar")
                        return self._send(200, {"ok": True})
                    m = ctl.sim.modes[int(p.get("mode", 0))]
                    m["f"] = float(p["f"])
                    ctl.sim.state.pop(int(p.get("mode", 0)), None)
                    ctl.say(f"demo: mode {p.get('mode', 0)} moved to {m['f'] / 1e3:.2f} kHz")
                elif u.path == "/api/reload_fpga":
                    ctl.reload_fpga()
                elif u.path == "/api/sweep":
                    if p.get("delete") or p.get("clear_history"):
                        return self._send(200, {"ok": True, "history": ctl.sweep_history(p)})
                    if p.get("apply"):
                        ctl.apply_sweep_best(p.get("kind", "phase"))
                    else:
                        ctl.sweep(p)
                elif u.path == "/api/save":
                    ctl.set_save(p)
                elif u.path == "/api/update":
                    return self._send(200, {"ok": True, "result": ctl.sw_update(p)})
                elif u.path in ("/api/shares", "/api/rdss"):
                    return self._send(200, {"ok": True, "root": ctl.shares(p)})
                elif u.path == "/api/record":
                    return self._send(200, {"ok": True, "folder": ctl.record(p)})
                elif u.path == "/api/drive":
                    return self._send(200, {"ok": True, "path": ctl.drive(p)})
                elif u.path == "/api/viewers":
                    return self._send(200, {"ok": True, "stopped": ctl.viewers(p)})
                elif u.path == "/api/mkdir":
                    return self._send(200, {"ok": True, "path": ctl.mkdir(p)})
                elif u.path == "/api/calibrate":
                    return self._send(200, {"ok": True, "result": ctl.calibrate(p)})
                else:
                    return self._send(404, {"error": "not found"})
                self._send(200, {"ok": True})
            except Exception as e:
                self._send(400, {"error": str(e)})
    return H


class DualStackServer(ThreadingHTTPServer):
    """IPv6 and IPv4 on one socket: a board name (rp-xxxxxx.local) can resolve to an
    IPv6 address first, which an IPv4-only server would not answer."""
    address_family = socket.AF_INET6

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (AttributeError, OSError):
            pass
        super().server_bind()


def make_server(port, handler):
    try:
        return DualStackServer(("::", port), handler)
    except OSError:                                    # no IPv6 on this system
        return ThreadingHTTPServer(("0.0.0.0", port), handler)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--demo", action="store_true", help="simulated board and particle (needs numpy, scipy)")
    ap.add_argument("--channels", type=int, default=None, help="demo: the simulated build's channels (e.g. 6)")
    ap.add_argument("--https-port", type=int, default=None, help="HTTPS port (default 443 on the board, none in "
                    "demo mode unless given; 0: none)")
    ap.add_argument("--state", default=None, help="settings file (default levfb_state.json beside the "
                    "server; none in demo mode unless given)")
    a = ap.parse_args()
    if a.demo:
        import sim
        regs = lb.RecordingRegs()
        if a.channels:
            regs.v[lb.rg.NCH_REG] = (regs.v.get(lb.rg.NCH_REG, 0) & ~0xF) | a.channels
        board = lb.LevfbBoard(regs)
        ctl = Controller(board, sim.SimParticle(), state_file=a.state)
    else:
        ctl = Controller(lb.LevfbBoard(), state_file=a.state or os.path.join(HERE, "levfb_state.json"))
    srv = make_server(a.port, make_handler(ctl))
    if not a.demo and a.port != 80:
        try:                                          # http://<board>/ too, so its own web apps are not opened by mistake
            s80 = make_server(80, make_handler(ctl))
            threading.Thread(target=s80.serve_forever, daemon=True).start()
            print("also on port 80", flush=True)
        except OSError:
            pass                                       # Red Pitaya's web server has it
    hp = a.https_port if a.https_port is not None else (0 if a.demo else 443)
    if hp:
        try:                                          # https: the board's own certificate (tls.py)
            import tls
            folder = os.path.join(tempfile.gettempdir(), "levfb_tls_demo") if a.demo else tls.shared_folder(HERE)
            os.makedirs(folder, exist_ok=True)
            tctx, ctl.tls_ca, renewed = tls.context(folder)
            ctl.tls_info = tls.describe(ctl.tls_ca)
            s443 = make_server(hp, make_handler(ctl))
            s443.socket = tctx.wrap_socket(s443.socket, server_side=True, do_handshake_on_connect=False)
            s443.handle_error = lambda request, address: None        # a client that does not speak TLS, or gives up
            threading.Thread(target=s443.serve_forever, daemon=True).start()
            ctl.https_port = hp
            print(f"also https on port {hp}", flush=True)
            if renewed:
                ctl.say("the board moved to another network: its certificate authority was made again; install "
                        "levfb_ca.crt again on each computer (see the README)")
        except Exception as e:
            print(f"no https: {e}", flush=True)
    print(f"Lilac IQ on port {a.port}{' (demo)' if a.demo else ''}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
