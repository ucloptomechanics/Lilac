"""InstruTech Hornet IGM402 vacuum gauge over RS485 (ASCII protocol), through a
USB-RS485 adapter on the Red Pitaya's USB port. Standard library only.

Gauge set-up (front panel): SETUP COMMS -> FORMAT = ASCII (the factory default is
BINARY), baud 19200 (default), address 1 (default).
Wiring (the gauge's 9-pin RS485 COM connector, DE-9S): pin 6 DATA A (-), pin 9
DATA B (+), pin 4 ground to the adapter's ground. Power the gauge through this
connector or the analog one, never both.

Protocol (manual sections 8.3, 8.4): command "#xxRDS<CR>" reads the combined
ion-gauge and convection-gauge (CG1) pressure, in the units set on the gauge (Torr from
the factory; the lab's is set to mbar: choose to match in the page's Gauge units); the reply is 13
characters, "*xx_y.yyEzpp<CR>"; errors start with "?". At least 50 ms between
commands.
"""
from __future__ import annotations

import os, select, termios, time

TORR_TO_MBAR = 1.333224
BAUDS = {9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400, 57600: termios.B57600}
OVER_RANGE = (9.90e9, 1.01e3)       # IG off (RD), CG over-ranged or unplugged


class GaugeError(Exception):
    pass


class HornetGauge:
    def __init__(self, port: str = "/dev/ttyUSB0", address: int = 1, baud: int = 19200,
                 command: str = "RDS", timeout: float = 0.5, units: str = "mbar"):
        """units: what the gauge is set to show (front panel SETUP -> UNITS): "mbar", "Torr" or "Pa"."""
        self.port, self.address, self.command, self.timeout = port, int(address), command, timeout
        self.units = units
        self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        iflag, oflag, cflag, lflag, ispeed, ospeed, cc = attrs
        iflag = 0
        oflag = 0
        lflag = 0
        cflag = termios.CS8 | termios.CREAD | termios.CLOCAL          # 8 N 1, no flow control
        ispeed = ospeed = BAUDS[int(baud)]
        termios.tcsetattr(self.fd, termios.TCSANOW, [iflag, oflag, cflag, lflag, ispeed, ospeed, cc])
        termios.tcflush(self.fd, termios.TCIOFLUSH)
        self._last = 0.0

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass

    def query(self, cmd: str) -> str:
        """Send '#xx<cmd><CR>' and return the reply without the CR."""
        wait = 0.06 - (time.monotonic() - self._last)                  # >= 50 ms between commands
        if wait > 0:
            time.sleep(wait)
        termios.tcflush(self.fd, termios.TCIFLUSH)
        os.write(self.fd, f"#{self.address:02X}{cmd}\r".encode("ascii"))
        self._last = time.monotonic()
        buf, t_end = b"", time.monotonic() + self.timeout
        while b"\r" not in buf:
            left = t_end - time.monotonic()
            if left <= 0:
                raise GaugeError(f"no reply from the gauge on {self.port} (address {self.address}, ASCII protocol set?)")
            r, _, _ = select.select([self.fd], [], [], left)
            if r:
                buf += os.read(self.fd, 64)
        return buf.split(b"\r")[0].decode("ascii", "replace").strip()

    def pressure_mbar(self) -> float:
        """The gauge's pressure in mbar (it replies in the units set on its front panel)."""
        reply = self.query(self.command)
        if reply.startswith("?"):
            raise GaugeError(f"the gauge refused the command: {reply}")
        if not reply.startswith("*"):
            raise GaugeError(f"unexpected reply: {reply!r}")
        try:
            value = float(reply[4:].replace(" ", "").lstrip("_"))
        except ValueError:
            raise GaugeError(f"cannot read the pressure in {reply!r}")
        if any(abs(value - v) < 1e-6 * v for v in OVER_RANGE):
            raise GaugeError(f"gauge over range or switched off ({reply})")
        return value * {"Torr": TORR_TO_MBAR, "Pa": 0.01}.get(self.units, 1.0)


class FakeHornet:
    """A stand-in gauge on a pseudo-terminal (tests and the demo): answers the
    ASCII commands RDS, RD and RDCG1 with the pressure it is given (Torr)."""

    def __init__(self, torr: float = 0.75, address: int = 1):
        import pty, threading
        self.torr, self.address = torr, address
        self.master, slave = pty.openpty()
        self.port = os.ttyname(slave)
        self._slave = slave
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        buf = b""
        while True:
            try:
                buf += os.read(self.master, 64)
            except OSError:
                return
            while b"\r" in buf:
                line, buf = buf.split(b"\r", 1)
                cmd = line.decode("ascii", "replace")
                addr = f"{self.address:02X}"
                if not cmd.startswith("#" + addr):
                    continue                                    # another address: silent
                body = cmd[3:]
                if body in ("RDS", "RD", "RDCG1"):
                    reply = f"*{addr}_{self.torr:.2E}"
                else:
                    reply = f"?{addr}_INVALID_"
                os.write(self.master, (reply + "\r").encode("ascii"))


def self_test():
    """Read a fake gauge (no hardware): returns the pressure in mbar."""
    fake = FakeHornet(0.75)
    g = HornetGauge(fake.port, 1, units="Torr")
    try:
        return g.pressure_mbar()
    finally:
        g.close()
