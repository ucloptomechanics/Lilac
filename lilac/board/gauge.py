"""Vacuum gauges and gauge controllers over a serial port: read-only drivers, and a cautious search.

Everything here only READS. Each family below has a short list of query strings taken from its
manual; no other byte ever leaves the port:

  * every outgoing string must match the family's whitelist (Port.send refuses anything else);
  * before a search, every query that would be sent is run through the command grammar of every
    family known here (not only the ticked ones): if any of them would take it as a command that
    changes something, that query's family is left out of the search (validate());
  * the search listens first: a port on which something is already talking is never written to;
  * nothing is ever sent that sets a baud rate, a mode, units, an address, or switches a gauge.

Families (the name stored in the settings as gas.driver):

  hornet        InstruTech Hornet IGM402 (and IGM401, CCM501, KJLC 354, GP 354), RS485, '#aaRD'
  pfeiffer_tpg  Pfeiffer TPG 261/262, 300, 361/362, 366 (also INFICON VGC40x, Leybold CENTER),
                mnemonics with ACK/ENQ ('PR1')
  pfeiffer_pv   Pfeiffer Vacuum protocol (RS485 telegrams): DigiLine gauges, OmniControl, TPG 36x
  edwards_tic   Edwards TIC instrument controllers ('?V913')
  edwards_adc   Edwards Active Digital Controller, enhanced version ('?GA1')
  edwards_agc   Edwards Active Gauge Controller with the RS232 option ('?GA1', CR LF replies)
  tpg_listen    a Pfeiffer TPG sending its readings by itself (continuous mode): listened to only

Standard library only. Sources: the manufacturers' manuals (Pfeiffer BG 5510 BEN, BG 805 195,
BG 800 300, PT 0820; Edwards D397-30-880, D395-90-880, D386-52-880; InstruTech IGM401/402).
"""
from __future__ import annotations

import glob, os, re, select, termios, time

TORR = 1.333224          # mbar per Torr
BAUDS = {300: termios.B300, 1200: termios.B1200, 2400: termios.B2400, 4800: termios.B4800, 9600: termios.B9600,
         19200: termios.B19200, 38400: termios.B38400, 57600: termios.B57600, 115200: termios.B115200}
ETX, ENQ, ACK, NAK = b"\x03", b"\x05", b"\x06", b"\x15"
LOOP = b"UUUU"           # the adapter loop-back test's bytes: no family acts on them (checked in validate)


class GaugeError(Exception):
    pass


# ============================================================ what may be sent: one whitelist per family
def pv_sum(body: bytes) -> bytes:
    return b"%03d" % (sum(body) % 256)


def pv_query(address: int, param: int) -> bytes:
    """A Pfeiffer Vacuum protocol read: address, action 00, parameter, length 02, '=?', checksum, CR."""
    body = b"%03d00%03d02=?" % (int(address), int(param))
    return body + pv_sum(body) + b"\r"


def _pv_ok(b: bytes) -> bool:
    m = re.fullmatch(rb"(\d{3}00(?:740|349|312|303)02=\?)(\d{3})\r", b)
    return bool(m) and pv_sum(m.group(1)) == m.group(2)


WHITELIST = {
    "hornet": lambda b: bool(re.fullmatch(rb"#[0-9A-F]{2}(RDS|RD|VER)\r", b)),
    "pfeiffer_tpg": lambda b: b in (ETX, ENQ) or bool(re.fullmatch(rb"(PR[1-6]|PRX|PA[12]|PB[12]|TID|PNR|AYT|UNI)\r", b)),
    "pfeiffer_pv": _pv_ok,
    "edwards_tic": lambda b: bool(re.fullmatch(rb"\?(V(913|914|915|934|935|936|940|902)|S(902|929))\r", b)),
    "edwards_adc": lambda b: bool(re.fullmatch(rb"\?(GA[12]|GV[12]|US)\r", b)),
    "edwards_agc": lambda b: b == b"/" or bool(re.fullmatch(rb"\?(GA[1-6]|GV[1-6]|US|VE)\r", b)),
    "tpg_listen": lambda b: False,                      # never sends
    "loopback": lambda b: b == LOOP,
}


# ============================================================ what each family would do with a string
# The command grammar of every family known here, the unsupported ones included: 'read' (answers,
# changes nothing), 'ignored' (not a message for it), 'rejected' (answers with an error),
# 'write' (would change something) or 'unknown' (a message it might act on: treated as unsafe).
_TPG_READS = {"PR1", "PR2", "PR3", "PR4", "PR5", "PR6", "PRX", "PA1", "PA2", "PB1", "PB2", "TID", "PNR", "AYT", "UNI",
              "HDW", "NAD", "PRO", "MAC", "RHR", "TMP", "ERR", "SEN", "DGS", "SC1", "SC2", "BAU", "GAS", "FSR", "OFC",
              "FIL", "SP1", "SP2", "SP3", "SP4", "SPS", "CAL", "CF1", "CF2", "PUC", "PRE", "LNG", "DCD", "OFD"}
_TPG_ACTS = {"COM", "SAV", "ADC", "CDA", "DIS", "EEP", "EPR", "IOT", "TAI", "TKB", "WDT", "LOC", "RES", "RST", "TLC"}


def _g_tpg(b):
    if b in (ETX, ENQ):
        return "read"
    if b"\r" not in b:
        return "ignored"
    worst = "ignored"
    for line in b.replace(ETX, b"\r").replace(ENQ, b"").split(b"\r")[:-1]:
        s = line.decode("latin1").replace(" ", "").replace("\n", "").upper()
        if not s:
            continue
        if "," in s or s[:3] in _TPG_ACTS:
            return "write"
        worst = "read" if s in _TPG_READS else ("rejected" if worst != "read" else worst)
    return worst


def _g_pv(b):
    m = re.fullmatch(rb"(\d{3}(\d\d)\d{3}(\d\d)(.*))(\d{3})\r", b, re.S)
    if not m or pv_sum(m.group(1)) != m.group(5) or int(m.group(3)) != len(m.group(4)):
        return "ignored"
    return "read" if m.group(2) == b"00" and m.group(4) == b"=?" else "write" if m.group(2) == b"10" else "rejected"


def _g_edwards(b):
    """TIC, ADC, AGC, nEXT, nXDS: '!' starts a command, '?' a query, CR ends either."""
    out = "ignored"
    for m in re.finditer(rb"([!?])[^!?\r]*\r", b):
        if m.group(1) == b"!":
            return "write"
        out = "read"
    return out


def _g_mks(b):
    out = "ignored"
    for m in re.finditer(rb"@\d{3}([^;]*);FF", b):
        if b"!" in m.group(1):
            return "write"
        out = "read" if b"?" in m.group(1) else "rejected"
    return out


_HORNET_READS = ("RDS", "RD", "RDCG1", "RDCG2", "RDIG", "RI", "VER", "IGS", "IGM", "RE", "RF", "RS", "DGS", "RU")


def _g_hornet(b):
    out = "ignored"
    for m in re.finditer(rb"#([0-9A-Fa-f]{2})([^\r#]*)\r", b):
        cmd = m.group(2).decode("latin1").upper()
        if cmd in _HORNET_READS:
            out = "read"
        elif re.match(r"(IG[01]|DG[01]|SO|SA|SB|SE|SF|SL|SU|SP|TLC|TZ|TS|FAC|PL|PD|CA|EU|XDL|YU)", cmd):
            return "write"
        elif re.fullmatch(r"[A-Z0-9.+\-]{1,12}", cmd):
            return "unknown"                            # a well-formed command this table does not know
        else:
            out = "rejected" if out == "ignored" else out
    return out


def _g_xgs(b):
    out = "ignored"
    for m in re.finditer(rb"#([0-9A-Fa-f]{2})([^\r#]*)\r", b):
        cmd = m.group(2)[:2].decode("latin1").upper()
        if not re.fullmatch(r"[0-9A-F]{2}", cmd):
            out = "rejected" if out == "ignored" else out
        elif cmd in ("01", "02", "03", "05", "0F", "13", "32", "34"):
            out = "read"
        else:
            return "write"
    return out


def _g_thyracont(b):
    out = "ignored"
    for m in re.finditer(rb"(\d{3}([A-Za-z])[^\r]{0,6})(.)\r", b, re.S):
        if (sum(m.group(1)) % 64) + 64 != m.group(3)[0]:
            continue
        if m.group(2).islower():
            return "write"
        out = "read"
    return out


def _g_gp307(b):
    out = "ignored"
    for line in re.split(rb"[\r\n]+", b):
        s = line.decode("latin1").strip().upper()
        if not s:
            continue
        if re.match(r"(IG[12]|DG|PC|SW)\b.*\b(ON|OFF)\b", s) or s.startswith(("IG1", "IG2", "DG ")):
            return "write"
        out = "read" if s.startswith(("DS ", "PCS", "DGS")) else ("rejected" if out == "ignored" else out)
    return out


def _g_inficon(b):
    """BPG/BCG/CDG gauges: a 5-byte binary command, 3, three data bytes, their sum's low byte."""
    for i in range(len(b) - 4):
        if b[i] == 3 and (b[i + 1] + b[i + 2] + b[i + 3]) & 0xFF == b[i + 4]:
            return "write"
    return "ignored"


GRAMMARS = {
    "Pfeiffer TPG / INFICON VGC / Leybold CENTER (mnemonics)": _g_tpg,
    "Pfeiffer Vacuum protocol (gauges, OmniControl, turbo drive units)": _g_pv,
    "Edwards TIC, ADC, AGC, nEXT and nXDS pumps": _g_edwards,
    "MKS 900 series, Leybold THERMOVAC ('@' protocol)": _g_mks,
    "InstruTech Hornet, Granville-Phillips 354 ('#' protocol)": _g_hornet,
    "Agilent XGS-600": _g_xgs,
    "Thyracont": _g_thyracont,
    "Granville-Phillips 307/350/358": _g_gp307,
    "INFICON gauges with binary output": _g_inficon,
}
_OWN = {"hornet": _g_hornet, "pfeiffer_tpg": _g_tpg, "pfeiffer_pv": _g_pv, "edwards_tic": _g_edwards,
        "edwards_adc": _g_edwards, "edwards_agc": _g_edwards}


def probe_strings(family, opts=None):
    """Every string a search for this family may send (and its drivers afterwards)."""
    o = opts or {}
    if family == "hornet":
        return [b"#%02X%s\r" % (a, c) for a in o.get("hornet_addresses", [1]) for c in (b"VER", b"RDS", b"RD")]
    if family == "pfeiffer_tpg":
        return [ETX, ENQ] + [m + b"\r" for m in (b"PNR", b"AYT", b"TID", b"UNI", b"PRX", b"PR1", b"PR2", b"PR3", b"PR4",
                                                 b"PR5", b"PR6", b"PA1", b"PA2", b"PB1", b"PB2")]
    if family == "pfeiffer_pv":
        return [pv_query(a, p) for a in o.get("pv_addresses", []) for p in (349, 312, 740, 303)]
    if family == "edwards_tic":
        return [b"?S902\r", b"?S929\r", b"?V940\r"] + [b"?V%d\r" % n for n in TIC_OBJ]
    if family == "edwards_adc":
        return [b"?GV1\r", b"?GV2\r", b"?GA1\r", b"?GA2\r", b"?US\r"]
    if family == "edwards_agc":
        return [b"/", b"?VE\r", b"?US\r"] + [b"?G%s%d\r" % (k, n) for k in (b"V", b"A") for n in range(1, 7)]
    if family == "loopback":
        return [LOOP]
    return []


def validate(families, opts=None):
    """Run every query of the given families through every family's command grammar.
    Returns dict(ok=[families safe to search], blocked={family: reason}, checked=n strings, sets=n grammars,
    table=[(family, string, {grammar: verdict})])."""
    ok, blocked, table, n = [], {}, [], 0
    for fam in families:
        bad = None
        for s in probe_strings(fam, opts):
            n += 1
            if not WHITELIST[fam](s):
                bad = f"{s!r} is not on its own list of allowed queries"
                break
            verdicts = {name: g(s) for name, g in GRAMMARS.items()}
            table.append((fam, s.decode("latin1"), verdicts))
            own = _OWN.get(fam)
            for name, v in verdicts.items():
                if v in ("write", "unknown") and not (GRAMMARS[name] is own and v == "unknown"):
                    bad = f"{s!r} would be taken as a command by: {name}"
                    break
            if bad:
                break
        if bad:
            blocked[fam] = bad
        else:
            ok.append(fam)
    return dict(ok=ok, blocked=blocked, checked=n, sets=len(GRAMMARS), table=table)


# ============================================================ the serial port
class Port:
    """A raw 8N1 serial port that only lets whitelisted strings out, and keeps a record of them."""

    def __init__(self, path, baud=9600, family=None):
        self.path, self.family, self.sent, self.rest = path, family, [], b""
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.set_baud(baud)
        self._last = 0.0

    def set_baud(self, baud):
        a = termios.tcgetattr(self.fd)
        a[0] = a[1] = a[3] = 0                              # raw: no XON/XOFF, no CR/LF changes, no echo
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[4] = a[5] = BAUDS[int(baud)]
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)
        self.baud = int(baud)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def flush_in(self):
        termios.tcflush(self.fd, termios.TCIFLUSH)

    def send(self, data: bytes, family=None, gap=0.06):
        fam = family or self.family
        if fam not in WHITELIST or not WHITELIST[fam](data):
            raise GaugeError(f"refused to send {data!r}: not on the list of read-only queries for {fam}")
        wait = gap - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        os.write(self.fd, data)
        self._last = time.monotonic()
        self.sent.append(data)

    def read_for(self, seconds) -> bytes:
        buf, end = b"", time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return buf
            r, _, _ = select.select([self.fd], [], [], left)
            if r:
                try:
                    buf += os.read(self.fd, 256)
                except OSError:
                    return buf

    def read_until(self, term: bytes, timeout, strip_echo=None) -> bytes:
        buf, end = b"", time.monotonic() + timeout
        while True:
            if strip_echo and buf.startswith(strip_echo):   # a 2-wire RS485 adapter that hears itself
                buf = buf[len(strip_echo):]
                strip_echo = None
            if term in buf:
                self.rest = buf[buf.index(term) + len(term):]   # what came after the terminator
                return buf[:buf.index(term)]
            left = end - time.monotonic()
            if left <= 0:
                raise GaugeError("no reply")
            r, _, _ = select.select([self.fd], [], [], left)
            if r:
                buf += os.read(self.fd, 256)

    def ask(self, data: bytes, term=b"\r", timeout=0.5, family=None, gap=0.06) -> str:
        self.flush_in()
        self.send(data, family, gap)
        return self.read_until(term, timeout, strip_echo=data).decode("latin1").strip("\r\n")


# ============================================================ drivers
def _unit_factor(name):
    f = {"mbar": 1.0, "hPa": 1.0, "Torr": TORR, "Pa": 0.01, "micron": TORR * 1e-3}.get(name)
    if f is None:
        raise GaugeError(f"the controller is set to show {name}, not a pressure: set it to mbar, Pa or Torr on its front panel")
    return f


class Driver:
    family = ""
    baud = 9600

    def __init__(self, port, baud=None, channel=1, address=1, units="mbar", **_):
        self.channel, self.address, self.units = int(channel), int(address), units
        self.p = Port(port, baud or self.baud, self.family)

    def close(self):
        self.p.close()

    def identify(self) -> dict:
        return {}

    def pressure_mbar(self) -> float:
        raise NotImplementedError


class Hornet(Driver):
    """InstruTech Hornet over RS485, ASCII protocol. The reply is in the units set on the gauge."""
    family, baud = "hornet", 19200

    def _q(self, cmd):
        r = self.p.ask(b"#%02X%s\r" % (self.address, cmd), timeout=0.5)
        if not r.startswith("*"):
            raise GaugeError(f"the gauge refused the query: {r}" if r.startswith("?") else f"unexpected reply: {r!r}")
        return r[4:].replace(" ", "").lstrip("_")

    def identify(self):
        return dict(model="InstruTech Hornet (or compatible)", firmware=self._q(b"VER"), address=self.address,
                    note="replies in the units set on the gauge: choose them under Gauge units")

    def pressure_mbar(self):
        try:
            v = float(self._q(b"RDS"))
        except ValueError:
            raise GaugeError("cannot read the pressure in the reply")
        if v > 9.0e9 or abs(v - 1.01e3) < 1e-3:
            raise GaugeError("gauge over range or switched off")
        return v * _unit_factor(self.units)


_TPG_STATUS = {1: "under range", 2: "over range", 3: "sensor error", 4: "sensor switched off", 5: "no sensor",
               6: "sensor not identified"}
_TPG_UNITS = {"36x": {0: "mbar", 1: "Torr", 2: "Pa", 3: "micron", 4: "hPa", 5: "volts"},
              "26x": {0: "mbar", 1: "Torr", 2: "Pa"}, "300": {1: "mbar", 2: "Torr", 3: "Pa"}}


class PfeifferTPG(Driver):
    """Pfeiffer TPG 26x / 300 / 36x / 366: a mnemonic, ACK, then ENQ for the data."""
    family = "pfeiffer_tpg"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.gen, self._unit = None, None

    def _q(self, mnem: bytes) -> str:
        self.p.flush_in()
        self.p.send(mnem + b"\r")
        a = self.p.read_until(b"\n", 0.5, strip_echo=mnem + b"\r").strip(b"\r\n")
        if a[-1:] == NAK:
            raise GaugeError(f"the controller does not know {mnem.decode()}")
        if a[-1:] != ACK:
            raise GaugeError(f"unexpected reply to {mnem.decode()}: {a!r}")
        self.p.send(ENQ, gap=0.01)
        return self.p.read_until(b"\n", 0.5, strip_echo=ENQ).decode("latin1").strip("\r\n")

    def identify(self):
        self.p.send(ETX)                                    # clears its input buffer; stops nothing else
        time.sleep(0.05)
        pnr = self._q(b"PNR")
        info = dict(firmware=pnr)
        if pnr.startswith("302-510") or pnr.startswith("302-"):
            self.gen, info["model"] = "26x", "Pfeiffer TPG 261/262"
        elif pnr.upper().startswith("BG"):
            self.gen, info["model"] = "300", "Pfeiffer / Balzers TPG 300"
        else:
            self.gen = "36x"
            try:
                ayt = self._q(b"AYT").split(",")
                info.update(model="Pfeiffer " + ayt[0].strip(), part=ayt[1] if len(ayt) > 1 else "",
                            serial=ayt[2] if len(ayt) > 2 else "")
            except GaugeError:
                info["model"] = "Pfeiffer TPG (or INFICON VGC / Leybold CENTER)"
        try:
            info["gauges"] = self._q(b"TID")
        except GaugeError:
            pass
        info["units"] = self._read_unit()
        n = {"26x": 2, "300": 4}.get(self.gen, 6 if "366" in info.get("model", "") else 2)
        info["channels"] = self._channels(n)
        return info

    def _read_unit(self):
        try:
            self._unit = _TPG_UNITS[self.gen or "36x"].get(int(self._q(b"UNI").strip()), "?")
        except (GaugeError, ValueError):
            self._unit = None
        return self._unit

    def _mnem(self, ch):
        if self.gen == "300":
            return (b"PA1", b"PA2", b"PB1", b"PB2")[ch - 1]
        return b"PR%d" % ch

    def _read(self, ch):
        r = self._q(self._mnem(ch)).replace(" ", "")
        m = re.fullmatch(r"([0-6]),([+-]?\d\.\d+E[+-]?\d+)", r)
        if not m:
            raise GaugeError(f"unexpected reading: {r!r}")
        return int(m.group(1)), float(m.group(2))

    def _channels(self, n):
        out = []
        for ch in range(1, n + 1):
            try:
                st, v = self._read(ch)
                out.append(dict(channel=ch, state="reading" if st == 0 else _TPG_STATUS.get(st, "?"),
                                mbar=v * _unit_factor(self._unit) if st == 0 and self._unit not in (None, "?", "volts") else None))
            except GaugeError as e:
                out.append(dict(channel=ch, state=str(e), mbar=None))
        return out

    def pressure_mbar(self):
        if self.gen is None:
            pnr = self._q(b"PNR")
            self.gen = "26x" if pnr.startswith("302-") else "300" if pnr.upper().startswith("BG") else "36x"
        if self._unit is None:
            self._read_unit()
        if not self._unit or self._unit == "?":
            raise GaugeError("cannot read which units the controller shows")
        st, v = self._read(self.channel)
        if st:
            self._unit = None                               # read the units again next time
            raise GaugeError(f"channel {self.channel}: {_TPG_STATUS.get(st, 'status %d' % st)}")
        return v * _unit_factor(self._unit)


class TPGListen(Driver):
    """A TPG sending 'status,value[,status,value]' lines by itself once a second: only listened to.
    The lines do not say the units: choose them under Gauge units."""
    family = "tpg_listen"
    LINE = re.compile(rb"([0-6]),\s?([+-]?\d\.\d+E[+-]\d+)(?:,([0-6]),\s?([+-]?\d\.\d+E[+-]\d+))?\r\n")

    def pressure_mbar(self):
        buf = self.p.read_for(1.3)
        ms = list(self.LINE.finditer(buf))
        if not ms:
            raise GaugeError("the controller is no longer sending readings by itself (choose Pfeiffer TPG as the gauge)")
        g = ms[-1].groups()
        st, v = (g[0], g[1]) if self.channel == 1 else (g[2], g[3])
        if st is None:
            raise GaugeError(f"no channel {self.channel} in the controller's output")
        if int(st):
            raise GaugeError(f"channel {self.channel}: {_TPG_STATUS.get(int(st), '?')}")
        return float(v) * _unit_factor(self.units)


def _pv_expo(s):
    """u_expo_new 'aaaabb': aaaa/1000 x 10^(bb-20), hPa."""
    if not re.fullmatch(r"\d{6}", s):
        raise GaugeError(f"unexpected pressure field {s!r}")
    return int(s[:4]) / 1000.0 * 10.0 ** (int(s[4:]) - 20)


class PfeifferPV(Driver):
    """Pfeiffer Vacuum protocol: read telegrams (action 00) to one address. Parameter 740 is in hPa."""
    family = "pfeiffer_pv"

    def _q(self, param):
        q = pv_query(self.address, param)
        r = self.p.ask(q, timeout=0.5).encode("latin1")
        m = re.fullmatch(rb"(%03d10%03d(\d\d)(.*))(\d{3})" % (self.address, param), r, re.S)
        if not m or pv_sum(m.group(1)) != m.group(4):
            raise GaugeError(f"unexpected reply: {r!r}")
        data = m.group(3).decode("latin1")
        if data in ("NO_DEF", "_RANGE", "_LOGIC"):
            raise GaugeError(f"the unit has no parameter {param}" if data == "NO_DEF" else f"the unit answered {data}")
        return data

    def identify(self):
        info = dict(model="Pfeiffer " + self._q(349).strip(), address=self.address, units="hPa")
        try:
            info["firmware"] = self._q(312).strip()
        except GaugeError:
            pass
        try:
            info["channels"] = [dict(channel=1, state="reading", mbar=_pv_expo(self._q(740)))]
        except GaugeError as e:
            info["channels"] = [dict(channel=1, state=f"no pressure here ({e})", mbar=None)]
        return info

    def pressure_mbar(self):
        return _pv_expo(self._q(740))


TIC_OBJ = (913, 914, 915, 934, 935, 936)
_TIC_STATE = {0: "not connected", 1: "connected", 2: "new gauge", 3: "gauge changed", 4: "in alert", 5: "off", 6: "striking",
              7: "initialising", 8: "calibrating", 9: "zeroing", 10: "degassing", 11: "on", 12: "inhibited"}


class EdwardsTIC(Driver):
    """Edwards TIC: '?V913' gives 'value;units type;state;alert;priority', the value always in pascals."""
    family = "edwards_tic"

    def _q(self, q: bytes):
        r = self.p.ask(q + b"\r", timeout=0.6, gap=0.1)
        key = "=" + q[1:].decode()
        if r.startswith("*"):
            raise GaugeError(f"the controller answered error {r.split()[-1]} to {q.decode()}")
        if not r.startswith(key):
            raise GaugeError(f"unexpected reply: {r!r}")
        return r[len(key):].strip()

    def _read(self, ch):
        if not 1 <= ch <= 6:
            raise GaugeError("gauge 1 to 6")
        f = self._q(b"?V%d" % TIC_OBJ[ch - 1]).split(";")
        v, unit, state = float(f[0]), int(f[1]), int(f[2])
        return v, unit, state

    def identify(self):
        s = self._q(b"?S902").split(";")
        info = dict(model="Edwards " + s[0].strip(), firmware=s[1].strip() if len(s) > 1 else "",
                    serial=s[2].strip() if len(s) > 2 else "", units="Pa (always)")
        chans = []
        for ch in range(1, 7):
            try:
                v, unit, state = self._read(ch)
                chans.append(dict(channel=ch, state=_TIC_STATE.get(state, "?") + ("" if unit == 59 else ", not a pressure"),
                                  mbar=v / 100.0 if unit == 59 and state == 11 else None))
            except (GaugeError, ValueError, IndexError):
                if ch <= 3:
                    chans.append(dict(channel=ch, state="no answer", mbar=None))
        info["channels"] = chans
        return info

    def pressure_mbar(self):
        try:
            v, unit, state = self._read(self.channel)
        except (ValueError, IndexError):
            raise GaugeError("cannot read the controller's reply")
        if unit != 59:
            raise GaugeError(f"gauge {self.channel} does not report a pressure (a voltage or a percentage)")
        if state != 11:
            raise GaugeError(f"gauge {self.channel}: {_TIC_STATE.get(state, 'state %d' % state)}")
        return v / 100.0


class EdwardsADC(Driver):
    """Edwards Active Digital Controller (enhanced): '?GA1'; at most 3 messages a second."""
    family, term, gap = "edwards_adc", b"\r", 0.36
    UNITS = {0: "volts", 1: "mbar", 2: "Pa", 3: "Torr"}
    IDS = {0: "none", 4: "APG-M", 5: "APG-L", 6: "APGX-H", 11: "AIM-S", 15: "ASG", 19: "AIM-X", 20: "WRG", 21: "APGX / APG100", 22: "AIGX"}
    NCH = 2

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._unit = None

    def _q(self, q: bytes):
        r = self.p.ask(q + b"\r", term=self.term, timeout=1.0 if self.p.baud < 1200 else 0.6, gap=self.gap).strip()
        if r.upper().startswith("ERR"):
            raise GaugeError(f"the controller answered {r} (gauge off, absent or faulty)")
        return r

    def _read_unit(self):
        try:
            self._unit = self.UNITS.get(int(self._q(b"?US")), "?")
        except (GaugeError, ValueError):
            self._unit = None
        return self._unit

    def _chan(self, ch):
        try:
            gid = int(self._q(b"?GV%d" % ch))
        except (GaugeError, ValueError) as e:
            return dict(channel=ch, state=str(e), mbar=None)
        if gid == 0:
            return dict(channel=ch, state="no gauge", mbar=None)
        try:
            v = float(self._q(b"?GA%d" % ch))
            return dict(channel=ch, state=self.IDS.get(gid, f"gauge type {gid}"),
                        mbar=v * _unit_factor(self._unit) if self._unit not in (None, "?", "volts") else None)
        except (GaugeError, ValueError) as e:
            return dict(channel=ch, state=f"{self.IDS.get(gid, gid)}: {e}", mbar=None)

    def identify(self):
        gid = self._q(b"?GV1")
        if not re.fullmatch(r"\d{1,2}", gid):
            raise GaugeError(f"unexpected reply: {gid!r}")
        if b"\n" in self.p.rest + self.p.read_for(0.08):                   # CR LF replies: that is the AGC's dialect
            raise GaugeError("answers like an AGC, not an ADC")
        info = dict(model="Edwards Active Digital Controller", units=self._read_unit())
        info["channels"] = [self._chan(ch) for ch in range(1, self.NCH + 1)]
        return info

    def pressure_mbar(self):
        if self._unit is None:
            self._read_unit()
        if not self._unit or self._unit == "?":
            raise GaugeError("cannot read which units the controller shows")
        try:
            return float(self._q(b"?GA%d" % self.channel)) * _unit_factor(self._unit)
        except ValueError:
            self._unit = None
            raise GaugeError("cannot read the pressure in the reply")


class EdwardsAGC(EdwardsADC):
    """Edwards Active Gauge Controller, RS232 option, in query mode (MODE 1): replies end CR LF."""
    family, term, gap = "edwards_agc", b"\n", 0.15
    UNITS = {1: "mbar", 2: "Pa", 3: "Torr"}
    NCH = 6

    def identify(self):
        self.p.send(b"/")                                   # empties its input buffer (its manual's advice)
        ve = self._q(b"?VE")
        if not re.fullmatch(r"[0-9A-Z]{7}", ve):
            raise GaugeError(f"unexpected reply: {ve!r}")
        info = dict(model="Edwards Active Gauge Controller", firmware=ve, units=self._read_unit())
        info["channels"] = [c for c in (self._chan(ch) for ch in range(1, 7)) if c["state"] != "no gauge" or c["channel"] <= 3]
        return info


DRIVERS = {"hornet": Hornet, "pfeiffer_tpg": PfeifferTPG, "tpg_listen": TPGListen, "pfeiffer_pv": PfeifferPV,
           "edwards_tic": EdwardsTIC, "edwards_adc": EdwardsADC, "edwards_agc": EdwardsAGC}

# what the page shows: the searchable families, and the rest
FAMILIES = [
    dict(id="pfeiffer_tpg", brand="Pfeiffer", name="TPG controllers",
         models="TPG 261, 262, 300, 361, 362, 366 (also INFICON VGC 401-403 and Leybold CENTER ONE/TWO/THREE, which speak the same)",
         link="RS232 (TPG 26x, 300) or RS485 / USB (TPG 36x)", bauds=[9600, 19200, 38400], channels=6,
         setup="TPG 36x: PROTOCOL set to AUTO or MNEMONICS. No <LF> is ever sent."),
    dict(id="edwards_tic", brand="Edwards", name="TIC instrument controllers",
         models="TIC Instrument Controller 3 and 6 gauge, TIC Turbo & Instrument Controller", link="RS232 (9-way D)",
         bauds=[9600], channels=6, setup="PC comms set to RS232 (its default)."),
    dict(id="edwards_adc", brand="Edwards", name="Active Digital Controller (ADC), enhanced version",
         models="ADC enhanced D395-91-500, ADC Mk II enhanced. The standard version has no serial port.",
         link="RS232, straight-through cable", bauds=[9600], channels=2, setup=""),
    dict(id="edwards_agc", brand="Edwards", name="Active Gauge Controller (AGC) with the RS232 option",
         models="AGC D386-5x / 6x with RS232", link="RS232, a 3-wire lead: its ground is pin 7, not 5",
         bauds=[9600, 300], channels=6, setup="MODE 1 (query); 8 data bits, no parity. In printer mode it is only reported."),
    dict(id="hornet", brand="InstruTech", name="Hornet gauges (ASCII protocol)",
         models="IGM402, IGM401, CCM501; Kurt J. Lesker 354; Granville-Phillips 354 Micro-Ion", link="RS485",
         bauds=[19200, 9600], channels=1, needs="hornet_addresses",
         setup="SETUP COMMS: FORMAT = ASCII. Only the addresses you list are asked."),
    dict(id="pfeiffer_pv", brand="Pfeiffer", name="Vacuum protocol devices (RS485)",
         models="DigiLine gauges (CPT, RPT, PPT, MPT, HPT), OmniControl, DPG 202, TPG 36x set to that protocol",
         link="RS485", bauds=[9600], channels=1, needs="pv_addresses",
         setup="Only the addresses you list are asked (turbo pump drive units share this bus and protocol: they are only ever read)."),
]
ANALOGUE = [
    "Edwards active gauges on their own, with no controller: APG100, APG-M/L, APGX, AIM, WRG, ASG (2 to 10 V signal)",
    "Pfeiffer ActiveLine and compact gauges on their own: TPR, PCR, PKR, IKR, PBR, CMR, APR (0 to 10 V signal)",
    "Edwards ADC, standard version (no serial port) and AGC without the RS232 option: their recorder output",
    "Pfeiffer TPG 261/262/300 where the serial port is in use: the analogue (recorder) output",
    "Any other controller with a 0 to 10 V recorder output (Leybold, MKS, Granville-Phillips, Agilent, INFICON, Thyracont)",
]
NOT_SEARCHED = [
    "Granville-Phillips 307, 350, 358, 360: their read and switch-on commands look alike",
    "INFICON BPG, BCG and CDG gauges: they talk by themselves; a port where they are heard is never written to",
    "Thyracont gauges and controllers (VSP, VSR, VSM, VD): never searched. They change their own baud rate to match "
    "whatever they hear, so even a query meant for another make alters them: keep them off a port being searched",
    "MKS controllers and transducers (900 series, 937, 946, PDR): never searched. Their identity query has the same "
    "form as their setting commands, so it cannot be told apart as read-only",
    "Agilent / Varian XGS-600, Leybold GRAPHIX: no driver yet",
    "Any Pfeiffer TPG 36x on a shared RS485 bus that needs its node address selected first",
]


# makes kept out of the search for good (see NOT_SEARCHED): a family for one of these may be added as a
# driver chosen by hand, but detect() refuses it whatever the page or a program asks for
NEVER_SEARCHED = ("thyracont", "mks")


def adapter_id(info):
    """What USB says an adapter is, as one string: it changes when a different adapter takes the port's name."""
    return ":".join(str(info.get(k, "")) for k in ("vendor", "product", "serial"))


def open_driver(gas: dict) -> Driver:
    fam = gas.get("driver") or "hornet"
    if fam not in DRIVERS:
        raise GaugeError(f"unknown gauge type {fam}")
    return DRIVERS[fam](gas.get("port"), baud=gas.get("baud") or None, channel=gas.get("channel", 1),
                        address=gas.get("address", 1), units=gas.get("units", "mbar"))


# ============================================================ the adapter
def list_ports():
    """The serial adapters on the board, with what USB says they are."""
    out = []
    for dev in sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*")):
        info = dict(port=dev, name="", vendor="", product="", serial="", driver="")
        base = os.path.realpath(f"/sys/class/tty/{os.path.basename(dev)}/device")
        try:
            info["driver"] = os.path.basename(os.path.realpath(base + "/driver"))
        except OSError:
            pass
        d = base
        for _ in range(4):                                  # up to the USB device's folder
            if os.path.exists(d + "/idVendor"):
                rd = lambda n: open(f"{d}/{n}").read().strip() if os.path.exists(f"{d}/{n}") else ""
                info.update(vendor=rd("idVendor"), product=rd("idProduct"), serial=rd("serial"),
                            name=(rd("manufacturer") + " " + rd("product")).strip())
                break
            d = os.path.dirname(d)
        info["id"] = adapter_id(info)
        text = (info["name"] + " " + info["driver"]).upper()
        info["kind"] = "RS485" if "485" in text else "RS232" if "232" in text else ""
        out.append(info)
    return out


def check_adapter(path, loopback=False):
    """What can be told about an adapter without a gauge's help. loopback: with nothing but a link
    between its transmit and receive wires, send four bytes and expect them back."""
    steps = []
    def add(ok, what, detail=""):
        steps.append(dict(ok=ok, what=what, detail=detail))
    if not os.path.exists(path):
        add(False, "The port exists", f"no {path}: is the adapter plugged into the board's USB socket (not the power one)?")
        return dict(ok=False, steps=steps)
    add(True, "The port exists", path)
    inf = next((p for p in list_ports() if p["port"] == path), None)
    if inf and inf["vendor"]:
        add(True, "USB reports the adapter", f"{inf['name'] or 'unnamed'} ({inf['vendor']}:{inf['product']}"
            + (f", serial {inf['serial']}" if inf["serial"] else "") + f"), driver {inf['driver'] or '?'}")
    elif inf is not None:
        add(None, "USB reports the adapter", "not a USB adapter, or its details cannot be read")
    try:
        p = Port(path, 9600, "loopback")
    except OSError as e:
        add(False, "The port opens", f"{e.strerror}" + (": another program has it?" if e.errno == 16 else ""))
        return dict(ok=False, steps=steps)
    try:
        add(True, "The port opens", "9600 baud, 8 data bits, no parity, 1 stop bit")
        try:
            import fcntl, struct
            bits = struct.unpack("I", fcntl.ioctl(p.fd, termios.TIOCMGET, b"\0\0\0\0"))[0]
            names = [n for n, b in (("CTS", termios.TIOCM_CTS), ("DSR", termios.TIOCM_DSR), ("DCD", termios.TIOCM_CAR)) if bits & b]
            add(True, "Its control lines can be read", "lines held high by the far end: " + (", ".join(names) or "none"))
        except OSError:
            add(None, "Its control lines can be read", "not supported by this adapter (normal for RS485)")
        heard = p.read_for(0.6)
        add(None, "Listening for 0.6 s", f"{len(heard)} bytes heard: something is sending by itself" if heard else "silent (normal for most controllers)")
        if loopback:
            if heard:
                add(False, "Loop-back test", "not run: something is connected and sending")
            else:
                p.send(LOOP)
                back = p.read_for(0.4)
                add(back == LOOP, "Loop-back test (transmit joined to receive)",
                    "the four test bytes came back: the adapter sends and receives" if back == LOOP else
                    f"sent 4 bytes, got {len(back)} back: check the link between transmit and receive (RS232: pins 2 and 3)")
        else:
            try:
                termios.tcdrain(p.fd)
                add(True, "The adapter accepts settings", "for proof that it sends and receives, run the loop-back test")
            except OSError as e:
                add(False, "The adapter accepts settings", str(e))
    finally:
        p.close()
    return dict(ok=all(s["ok"] is not False for s in steps), steps=steps)


# ============================================================ the search
def _listen(p: Port, seconds=1.5):
    """What is heard without sending anything: None (silence) or a finding dict."""
    buf = p.read_for(seconds)
    if not buf:
        return None
    if TPGListen.LINE.search(buf):
        two = TPGListen.LINE.search(buf).group(3) is not None
        return dict(family="tpg_listen", model="Pfeiffer TPG sending its readings by itself (continuous mode)",
                    channels=[dict(channel=c, state="in its output", mbar=None) for c in ((1, 2) if two else (1,))],
                    note="Lilac can read it by listening only (it will not be asked anything): choose the units it shows.",
                    usable=True)
    if re.search(rb"\d = \S.*RATE = ", buf):
        return dict(family=None, model="Edwards AGC in printer mode", usable=False,
                    note="It prints by itself and takes no queries: set MODE 1 on its front panel, then search again.")
    for i in range(len(buf) - 8):
        if buf[i] == 7 and sum(buf[i + 1:i + 8]) & 0xFF == buf[i + 8]:
            return dict(family=None, model="INFICON gauge with binary output (BPG / BCG / CDG)", usable=False,
                        note="Not supported yet. Nothing was sent to it.")
    return dict(family=None, model="Something is sending by itself", usable=False,
                note=f"{len(buf)} bytes heard that Lilac does not recognise. Nothing was sent.")


def _targets(fam, opts):
    """(label, driver options) for each thing to ask within a family."""
    f = next(x for x in FAMILIES if x["id"] == fam)
    if fam == "hornet":
        return [(f"address {a}", dict(address=a)) for a in opts.get("hornet_addresses", [1])], f
    if fam == "pfeiffer_pv":
        return [(f"address {a}", dict(address=a)) for a in opts.get("pv_addresses", [])], f
    return [("", {})], f


def plan(ports, families, opts=None):
    """The search's steps, for the progress bar: [(port, kind, family, baud, label, driver options)]."""
    opts, steps = opts or {}, []
    order = [f["id"] for f in FAMILIES if f["id"] in families]
    for port in ports:
        steps.append((port, "listen", None, 9600, "", {}))
        for fam in order:
            targets, f = _targets(fam, opts)
            for baud in f["bauds"]:
                for label, o in targets:
                    steps.append((port, "probe", fam, baud, label, o))
    return steps


def detect(ports, families, opts=None, progress=None, cancelled=None):
    """Search the ports for the ticked families. Listens first; a port where something talks is not
    written to. Goes through every ticked family even after a find. progress(i, n, text) reports;
    cancelled() -> True stops. Returns dict(validation, found=[...], log=[...], sent={port: [strings]})."""
    opts = opts or {}
    progress = progress or (lambda i, n, t: None)
    cancelled = cancelled or (lambda: False)
    log, found, sent = [], [], {}
    known = {f["id"] for f in FAMILIES}
    for fam in families:
        if any(fam.lower().startswith(x) for x in NEVER_SEARCHED) or fam not in known:
            raise GaugeError(f"{fam} is not searched for")
    val = validate(families, opts)
    names = {f["id"]: f"{f['brand']} {f['name']}" for f in FAMILIES}
    log.append(f"Checked {val['checked']} query strings against {val['sets']} command sets: "
               + ("none is a command to any of them." if not val["blocked"] else
                  "left out: " + "; ".join(f"{names.get(k, k)} ({v})" for k, v in val["blocked"].items())))
    steps = plan(ports, val["ok"], opts)
    n, quiet, hit = len(steps), {}, set()
    for i, (port, kind, fam, baud, label, o) in enumerate(steps):
        if cancelled():
            log.append("Stopped.")
            break
        sent.setdefault(port, [])
        if kind == "listen":
            progress(i, n, f"{port}: listening for 1.5 s (nothing is sent)")
            try:
                p = Port(port, 9600)
            except OSError as e:
                quiet[port] = False
                log.append(f"{port}: cannot open it ({e.strerror}).")
                continue
            try:
                heard = _listen(p)
            finally:
                p.close()
            quiet[port] = heard is None
            if heard:
                found.append(dict(heard, port=port, baud=9600, address=None))
                log.append(f"{port}: {heard['model']}. Nothing will be sent on this port.")
            else:
                log.append(f"{port}: silent, so it will be asked.")
            continue
        if not quiet.get(port):
            continue
        if (port, fam, label) in hit:                       # already found at another baud rate
            continue
        what = f"{names[fam]}" + (f", {label}" if label else "")
        progress(i, n, f"{port}: asking for a {what} at {baud} baud")
        drv = None
        try:
            drv = DRIVERS[fam](port, baud=baud, **o)
            info = drv.identify()
            if fam == "pfeiffer_tpg":
                drv.p.send(ETX)
            found.append(dict(info, family=fam, port=port, baud=baud, address=o.get("address"), usable=True))
            hit.add((port, fam, label))
            log.append(f"{port}: {info.get('model', what)} answered at {baud} baud.")
        except GaugeError as e:
            log.append(f"{port}: no {what} at {baud} baud ({e}).")
        except OSError as e:
            log.append(f"{port}: {e.strerror}.")
            quiet[port] = False
        finally:
            if drv is not None:
                sent[port] += [s.decode("latin1") for s in drv.p.sent]
                drv.close()
        time.sleep(0.4)                                     # the slowest family's gap (ADC: 3 messages a second)
    else:
        progress(n, n, "Finished")
    if not found:
        log.append("Nothing answered. Check the cable (RS232: straight or crossed; RS485: A and B swapped), "
                   "the controller's serial settings, and the adapter (Check adapter).")
    return dict(validation=dict(ok=val["ok"], blocked=val["blocked"], checked=val["checked"], sets=val["sets"]),
                found=found, log=log, sent=sent)


# ============================================================ stand-ins on pseudo-terminals (tests, the demo)
class Fake:
    """A pretend device on a pty. Keeps everything it receives (.heard) and counts anything that
    would have changed it (.changed)."""
    term = b"\r"

    def __init__(self):
        import pty, threading
        self.master, self._slave = pty.openpty()
        a = termios.tcgetattr(self._slave)
        a[0] = a[1] = a[3] = 0
        termios.tcsetattr(self._slave, termios.TCSANOW, a)
        self.port = os.ttyname(self._slave)
        self.heard, self.changed, self.alive = b"", [], True
        threading.Thread(target=self._serve, daemon=True).start()

    def out(self, b):
        os.write(self.master, b)

    def _serve(self):
        buf = b""
        while self.alive:
            r, _, _ = select.select([self.master], [], [], 0.2)
            if getattr(self, "unplugged", False):               # demo and tests: the gauge is taken away
                if r:
                    os.read(self.master, 4096)
                continue
            self.tick()
            if not r:
                continue
            try:
                d = os.read(self.master, 256)
            except OSError:
                return
            self.heard += d
            buf = self.feed(buf + d)

    def tick(self):
        pass

    def feed(self, buf):
        while self.term in buf:
            line, buf = buf.split(self.term, 1)
            self.line(line)
        return buf

    def line(self, line):
        pass


class FakeHornet(Fake):
    def __init__(self, torr=0.75, address=1):
        self.v, self.address = torr, address
        super().__init__()

    def line(self, line):
        a = b"%02X" % self.address
        if not line.startswith(b"#" + a):
            return
        cmd = line[3:]
        if cmd in (b"RDS", b"RD"):
            self.out(b"*" + a + b"_%.2E\r" % self.v)
        elif cmd == b"VER":
            self.out(b"*" + a + b"_001769-103\r")
        else:
            if _g_hornet(line + b"\r") in ("write", "unknown"):
                self.changed.append(line)
            self.out(b"?" + a + b"_INVALID_\r")


class FakeTPG(Fake):
    """gen '36x' (TPG 362), '26x' (TPG 262) or '300'. continuous: sends readings by itself until spoken to."""

    def __init__(self, gen="36x", mbar=(2.5e-6, 1.0e3), unit=None, continuous=False):
        self.gen, self.v, self.cont, self.pending, self._t = gen, mbar, continuous, None, 0.0
        self.unit = unit if unit is not None else {"36x": 4, "26x": 0, "300": 1}[gen]
        super().__init__()

    def tick(self):
        if self.cont and time.monotonic() - self._t > 0.5:
            self._t = time.monotonic()
            self.out(b"0,%.4E,0,%.4E\r\n" % self.v)

    def feed(self, buf):
        self.cont = False
        out = b""
        for byte in buf:
            c = bytes([byte])
            if c == ETX:
                out = b""
            elif c == ENQ:
                self.out((self.pending if self.pending is not None else b"0001") + b"\r\n")
            elif c == b"\r":
                self.line(out)
                out = b""
            elif c != b"\n":
                out += c
        return out

    def line(self, line):
        s = line.decode("latin1").replace(" ", "").upper()
        if _g_tpg(line + b"\r") == "write":
            self.changed.append(line)
        fmt = (lambda v: b"0,%.4E" % v) if self.gen != "300" else (lambda v: b"0, %.1E" % v)
        table = {"PNR": {"36x": b"010500", "26x": b"302-510-B", "300": b"BG 509729-D"}[self.gen],
                 "TID": {"36x": b"PKR,TPR", "26x": b"PKR,TPR", "300": b"PI 300DL, PE 300-10, IF 300"}[self.gen],
                 "UNI": b"%d" % self.unit}
        if self.gen == "300":
            table.update(PA1=fmt(self.v[0]), PA2=fmt(self.v[1]), PB1=b"5, 2.0E-2", PB2=b"5, 2.0E-2")
        else:
            table.update(PR1=fmt(self.v[0]), PR2=fmt(self.v[1]), PRX=fmt(self.v[0]) + b"," + fmt(self.v[1]))
        if self.gen == "36x":
            table["AYT"] = b"TPG362,PTG28290,44990000,010500,010300"
        if s in table:
            self.pending = table[s]
            self.out(ACK + b"\r\n")
        else:
            self.pending = None
            self.out(NAK + b"\r\n")


class FakeTIC(Fake):
    def __init__(self, pa=(3.2e-4, 101325.0, None)):
        self.pa = pa
        super().__init__()

    def line(self, line):
        i = max(line.rfind(b"?"), line.rfind(b"!"))
        if i < 0:
            return
        msg = line[i:]
        if msg.startswith(b"!"):
            self.changed.append(msg)
            return self.out(b"*" + msg[1:5] + b" 0\r")
        m = re.fullmatch(rb"\?([VS])(\d{3})", msg)
        if not m:
            return self.out(b"*V000 2\r")
        obj = int(m.group(2))
        if m.group(1) == b"S" and obj == 902:
            return self.out(b"=S902 TIC200;D39700640S;123456789;D39700650B\r")
        if m.group(1) == b"V" and obj in TIC_OBJ[:3]:
            v = self.pa[TIC_OBJ.index(obj)]
            return self.out(b"=V%d %.4e;59;%d;0;0\r" % (obj, v if v is not None else 9.9e9, 11 if v is not None else 0))
        self.out(b"*%s%d 1\r" % (m.group(1), obj))


class FakeADC(Fake):
    def __init__(self, mbar=4.5e-3, agc=False):
        self.v, self.agc = mbar, agc
        super().__init__()

    def line(self, line):
        end = b"\r\n" if self.agc else b"\r"
        line = line.split(b"/")[-1]
        i = max(line.rfind(b"?"), line.rfind(b"!"))
        if i < 0:
            return
        msg = line[i:]
        if msg.startswith(b"!"):
            self.changed.append(msg)
            return self.out(b"0" + end)
        table = {b"?GV1": b"21", b"?GA1": b"%.2E" % self.v, b"?US": b"1", b"?GV2": b"00"}
        if self.agc:
            table.update({b"?VE": b"D386520", b"?GV3": b"00"})
        self.out(table.get(msg, b"ERR 1" if self.agc else b"Err1") + end)


class FakePV(Fake):
    def __init__(self, address=1, name=b"RPT200", hpa=b"250014"):
        self.address, self.name, self.hpa = address, name, hpa
        super().__init__()

    def line(self, line):
        if _g_pv(line + b"\r") == "write":
            self.changed.append(line)
        m = re.fullmatch(rb"(\d{3})00(\d{3})02=\?(\d{3})", line)
        if not m or int(m.group(1)) != self.address or pv_sum(line[:-3]) != m.group(3):
            return
        data = {349: self.name, 312: b"010100", 740: self.hpa}.get(int(m.group(2)), b"NO_DEF")
        body = b"%03d10%s%02d%s" % (self.address, m.group(2), len(data), data)
        self.out(body + pv_sum(body) + b"\r")


class FakeInficon(Fake):
    """Streams 9-byte frames by itself; counts anything it is sent as a change."""

    def tick(self):
        f = bytes([5, 0, 0, 0xF2, 0x24, 3, 10])
        self.out(bytes([7]) + f + bytes([sum(f) & 0xFF]))

    def feed(self, buf):
        self.changed.append(buf)
        return b""


class FakeSilent(Fake):
    """A device of another make: it answers nothing, and anything that is a command to ANY family
    known here counts as a change (the test's proof that the search sends only harmless strings)."""

    def feed(self, buf):
        for name, g in GRAMMARS.items():
            if g(buf) == "write":
                self.changed.append((name, buf))
        return b""


DEMO = {"demo:tpg362": lambda: FakeTPG("36x"), "demo:tpg262": lambda: FakeTPG("26x"), "demo:tpg300": lambda: FakeTPG("300"),
        "demo:tpg-talking": lambda: FakeTPG("26x", continuous=True), "demo:tic": FakeTIC, "demo:adc": FakeADC,
        "demo:agc": lambda: FakeADC(agc=True), "demo:hornet": FakeHornet, "demo:digiline": FakePV,
        "demo:inficon": FakeInficon, "demo:other-make": FakeSilent}
