"""HTTPS for the page: the board's own certificate authority and a certificate for its addresses.

The board makes a small certificate authority (CA) of its own the first time, and with it a
certificate for its current addresses (IP, host name, host.local); the certificate is made again
when an address changes or it nears its end. Install the CA once on each computer that opens the
page (https://<board>/levfb_ca.crt; on Windows: Import-Certificate -FilePath levfb_ca.crt
-CertStoreLocation Cert:\\CurrentUser\\Root), and the browser trusts the page: no warning, the
RDSS password goes encrypted, and the page may save into a folder on that computer.

The CA can only vouch for the board's own names and its network (name constraints), so a copy of
its key could not be used to pass as another site. Nothing here needs a password.
"""
import ipaddress
import os
import socket
import subprocess
import tempfile
import time

CA_KEY, CA_CRT, KEY, CRT = "levfb_ca.key", "levfb_ca.crt", "levfb_tls.key", "levfb_tls.crt"


def _addresses():
    ips = set()
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5).stdout.split()
        ips.update(a for a in out if ":" not in a)
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))                      # no packet: just the route's own address
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    ips.add("127.0.0.1")
    host = socket.gethostname()
    return sorted(ips), [host, f"{host}.local", "localhost"]


def _openssl(*args, cfg=None):
    r = subprocess.run(["openssl", *args], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RuntimeError(f"openssl {args[0]}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def _san(path):
    try:
        out = _openssl("x509", "-in", path, "-noout", "-ext", "subjectAltName", "-enddate")
    except Exception:
        return None, 0
    names = set()
    for part in out.replace("\n", ",").split(","):
        part = part.strip()
        if part.startswith("IP Address:"):
            names.add(part.split(":", 1)[1])
        elif part.startswith("DNS:"):
            names.add(part[4:])
    end = 0
    for line in out.splitlines():
        if line.startswith("notAfter="):
            try:
                end = time.mktime(time.strptime(line[9:].strip(), "%b %d %H:%M:%S %Y %Z"))
            except ValueError:
                pass
    return names, end


def ensure(folder):
    """The certificate and key files (made or renewed if needed), and the CA's file."""
    ips, dns = _addresses()
    ca_key, ca_crt, key, crt = (os.path.join(folder, n) for n in (CA_KEY, CA_CRT, KEY, CRT))
    host = socket.gethostname()
    nets_file = os.path.join(folder, "levfb_ca.nets")
    renewed = False
    if os.path.exists(ca_crt) and os.path.exists(nets_file):     # moved to another network: the CA cannot vouch there
        try:
            nets = [ipaddress.ip_network(n) for n in open(nets_file).read().split()]
            if any(not any(ipaddress.ip_address(a) in n for n in nets) for a in ips if not a.startswith("127.")):
                for p in (ca_key, ca_crt):
                    os.unlink(p)
                renewed = True
        except (OSError, ValueError):
            pass
    if not (os.path.exists(ca_key) and os.path.exists(ca_crt)):
        nets = sorted({str(ipaddress.ip_network(f"{a}/16", strict=False)) for a in ips if not a.startswith("127.")})
        perm = [f"IP:{n.split('/')[0]}/255.255.0.0" for n in nets] + ["IP:127.0.0.0/255.0.0.0"] + [f"DNS:{d}" for d in dns]
        with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False) as f:
            f.write("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\n"
                    f"CN=levfb board {host} (local CA)\nO=levfb\n[ext]\nbasicConstraints=critical,CA:TRUE,pathlen:0\n"
                    "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
                    f"nameConstraints=critical,permitted;{',permitted;'.join(perm)}\n")
            cnf = f.name
        try:
            _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", ca_key, "-out", ca_crt,
                     "-days", "3650", "-config", cnf)
        finally:
            os.unlink(cnf)
        os.chmod(ca_key, 0o600)
        with open(nets_file, "w") as f:
            f.write(" ".join(nets) + "\n")
        for p in (key, crt):                                   # a new CA: a new certificate too
            if os.path.exists(p):
                os.unlink(p)
    names, end = _san(crt) if os.path.exists(crt) else (None, 0)
    want = set(ips) | set(dns)
    if not names or not want <= names or end - time.time() < 30 * 86400:
        with tempfile.TemporaryDirectory() as td:
            ext = os.path.join(td, "ext.cnf")
            with open(ext, "w") as f:
                f.write("basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                        "extendedKeyUsage=serverAuth\nsubjectAltName=" +
                        ",".join([f"IP:{a}" for a in ips] + [f"DNS:{d}" for d in dns]) + "\n")
            csr = os.path.join(td, "req.csr")
            _openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", f"/CN={host}/O=levfb")
            _openssl("x509", "-req", "-in", csr, "-CA", ca_crt, "-CAkey", ca_key, "-CAcreateserial", "-out", crt,
                     "-days", "397", "-sha256", "-extfile", ext)
        os.chmod(key, 0o600)
    return crt, key, ca_crt, renewed


def describe(ca_crt):
    """The CA's thumbprint as Windows shows it (SHA-1, hex) and when it was made: to check
    that the copy installed on a computer is this board's current one."""
    try:
        out = _openssl("x509", "-in", ca_crt, "-noout", "-fingerprint", "-sha1", "-startdate")
    except Exception:
        return {}
    info = {}
    for line in out.splitlines():
        if "Fingerprint=" in line:
            info["thumbprint"] = line.split("=", 1)[1].replace(":", "").strip().upper()
        elif line.startswith("notBefore="):
            try:
                info["made"] = time.strftime("%d %b %Y %H:%M UTC", time.strptime(line[10:].strip(), "%b %d %H:%M:%S %Y %Z"))
            except ValueError:
                info["made"] = line[10:].strip()
    return info


def shared_folder(app_folder, shared="/root/levfb_tls"):
    """One folder for the board's CA and certificate, whichever of levfb or levfbIQ runs and
    however often either is installed again: a computer installs the CA once per board. A CA
    already made in the program's own folder (before 11 Dec 2026) is moved there, unchanged."""
    os.makedirs(shared, exist_ok=True)
    os.chmod(shared, 0o700)
    if not os.path.exists(os.path.join(shared, CA_CRT)):
        for n in (CA_KEY, CA_CRT, KEY, CRT, "levfb_ca.nets", "levfb_ca.srl"):
            src = os.path.join(app_folder, n)
            if os.path.exists(src):
                with open(src, "rb") as f, open(os.path.join(shared, n), "wb") as g:
                    g.write(f.read())
                if n.endswith(".key"):
                    os.chmod(os.path.join(shared, n), 0o600)
    return shared


def context(folder):
    import ssl
    crt, key, ca, renewed = ensure(folder)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    return ctx, ca, renewed
