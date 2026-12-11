"""Who may use the board's page, and the network-share passwords kept for them.

One page password for everyone (no user list yet), set when the board is deployed:

    python3 auth.py setup            asks for a password if none is set (deploy runs this)
    python3 auth.py set-password     sets or changes it (the old one is asked for)
    python3 auth.py clear-password   no password: the page is open, the saved connections deleted
    python3 auth.py new-key [label]  an API key for a program (e.g. ptcam): shown once
    python3 auth.py list-keys | revoke-key <id>

What is kept, in a folder beside the install that updates never touch (root only):
  auth.json   the password's scrypt hash and salts (never the password)
  keys.json   the API keys' SHA-256 hashes (never the keys)
  vault.bin   the saved network-share connections (server, share, user, password…), encrypted
              with AES-GCM under a key derived (scrypt) from the page password: readable only
              after someone logs in. Without a page password, nothing is saved: share passwords
              then live in memory only and are gone when the board restarts.
"""
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRYPT = dict(n=2 ** 14, r=8, p=1)                 # about 0.1 s on the board's ARM: slow for guessing
# seconds unused before a login lapses; None: never (ours). Set LEVFB_SESSION_IDLE_S to use one.
SESSION_IDLE_S = float(os.environ["LEVFB_SESSION_IDLE_S"]) if os.environ.get("LEVFB_SESSION_IDLE_S") else None


def secrets_dir(root=HERE):
    d = os.path.join(os.path.dirname(root.rstrip("/")), f"{os.path.basename(root.rstrip('/'))}_secrets")
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _path(name, root=HERE):
    return os.path.join(secrets_dir(root), name)


def _write(path, data):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _b64(b):
    return base64.b64encode(b).decode()


def _unb64(s):
    return base64.b64decode(s)


def _kdf(password, salt, n=SCRYPT["n"], r=SCRYPT["r"], p=SCRYPT["p"]):
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=64 * 2 ** 20, dklen=32)


def _auth(root=HERE):
    try:
        return json.load(open(_path("auth.json", root)))
    except (OSError, ValueError):
        return None


def has_password(root=HERE):
    return _auth(root) is not None


def check(password, root=HERE):
    a = _auth(root)
    if a is None:
        return True
    got = _kdf(password or "", _unb64(a["salt"]), a["n"], a["r"], a["p"])
    return hmac.compare_digest(got, _unb64(a["hash"]))


def vault_key(password, root=HERE):
    """The key to the saved connections (None without a page password)."""
    a = _auth(root)
    if a is None:
        return None
    return _kdf(password, _unb64(a["vault_salt"]), a["n"], a["r"], a["p"])


def set_password(new, old=None, root=HERE):
    """Set (or change: the old one is needed, and the saved connections are kept) the password."""
    if not new:
        raise ValueError("an empty password: use clear_password() for none")
    a = _auth(root)
    data = None
    if a is not None:
        if old is None or not check(old, root):
            raise ValueError("the current password is not right")
        data = vault_load(vault_key(old, root), root)
    salt, vsalt = secrets.token_bytes(16), secrets.token_bytes(16)
    rec = dict(salt=_b64(salt), vault_salt=_b64(vsalt), hash=_b64(_kdf(new, salt)), set=time.strftime("%Y-%m-%dT%H:%M:%S"), **SCRYPT)
    _write(_path("auth.json", root), json.dumps(rec).encode())
    if data is not None:
        vault_save(vault_key(new, root), data, root)
    elif os.path.exists(_path("vault.bin", root)):
        os.unlink(_path("vault.bin", root))


def clear_password(root=HERE):
    for n in ("auth.json", "vault.bin"):
        if os.path.exists(_path(n, root)):
            os.unlink(_path(n, root))


# ---- the saved connections --------------------------------------------------------------
def vault_load(key, root=HERE):
    if key is None:
        return dict(connections=[], auto=[])
    try:
        blob = open(_path("vault.bin", root), "rb").read()
    except OSError:
        return dict(connections=[], auto=[])
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        return json.loads(AESGCM(key).decrypt(blob[:12], blob[12:], b"levfb-vault-1"))
    except Exception:
        raise ValueError("the saved connections could not be opened (another password set by hand?)")


def vault_save(key, data, root=HERE):
    if key is None:
        raise ValueError("no page password: connections cannot be saved")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    _write(_path("vault.bin", root), nonce + AESGCM(key).encrypt(nonce, json.dumps(data).encode(), b"levfb-vault-1"))


def vault_available():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        return True
    except ImportError:
        return False


# ---- API keys (for programs) ------------------------------------------------------------
def _keys(root=HERE):
    try:
        return json.load(open(_path("keys.json", root)))
    except (OSError, ValueError):
        return []


def new_key(label="", root=HERE):
    key = "lfb_" + secrets.token_urlsafe(32)
    ks = _keys(root)
    kid = secrets.token_hex(4)
    ks.append(dict(id=kid, label=str(label)[:60], hash=hashlib.sha256(key.encode()).hexdigest(),
                   created=time.strftime("%Y-%m-%dT%H:%M:%S"), used=None))
    _write(_path("keys.json", root), json.dumps(ks, indent=1).encode())
    return kid, key


def list_keys(root=HERE):
    return [{k: v for k, v in e.items() if k != "hash"} for e in _keys(root)]


def revoke_key(kid, root=HERE):
    ks = _keys(root)
    left = [e for e in ks if e["id"] != kid]
    if len(left) == len(ks):
        raise ValueError(f"no key {kid}")
    _write(_path("keys.json", root), json.dumps(left, indent=1).encode())


def check_key(key, root=HERE):
    """The key's id if it is one of ours."""
    if not key:
        return None
    h = hashlib.sha256(key.encode()).hexdigest()
    ks = _keys(root)
    for e in ks:
        if hmac.compare_digest(e["hash"], h):
            if not e.get("used") or time.time() - time.mktime(time.strptime(e["used"], "%Y-%m-%dT%H:%M:%S")) > 3600:
                e["used"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                _write(_path("keys.json", root), json.dumps(ks, indent=1).encode())
            return e["id"]
    return None


# ---- sessions (in memory: a restart logs everyone out) ----------------------------------
class Sessions:
    def __init__(self):
        self.s = {}
        self.fails = {}                               # ip -> (count, until)

    def new(self, ip):
        tok = secrets.token_urlsafe(32)
        self.s[tok] = dict(ip=ip, t=time.time(), since=time.time())
        return tok

    def ok(self, tok):
        e = self.s.get(tok or "")
        if not e:
            return False
        if SESSION_IDLE_S and time.time() - e["t"] > SESSION_IDLE_S:
            del self.s[tok]
            return False
        e["t"] = time.time()
        return True

    def end(self, tok):
        self.s.pop(tok or "", None)

    def end_all(self):
        self.s.clear()

    def wait(self, ip):
        """Seconds to wait before another try from this address (after wrong passwords)."""
        n, until = self.fails.get(ip, (0, 0))
        return max(0.0, until - time.time())

    def failed(self, ip):
        n, _ = self.fails.get(ip, (0, 0))
        n += 1
        self.fails[ip] = (n, time.time() + (0 if n < 4 else min(60, 2 ** (n - 3))))

    def passed(self, ip):
        self.fails.pop(ip, None)


# ---- the command line (deploy runs `setup`) ---------------------------------------------
def _ask_new():
    while True:
        a = getpass.getpass("New page password (empty: none): ")
        if not a:
            return ""
        b = getpass.getpass("Again: ")
        if a == b:
            return a
        print("They differ; once more.")


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "help"
    if cmd == "setup":
        if has_password():
            print("Page password: set (change it with: python3 auth.py set-password).")
            return 0
        if not sys.stdin.isatty():
            print("WARNING: no page password is set and this is not a terminal to ask in. Set one with: "
                  "ssh -t root@<board> python3 " + os.path.join(HERE, "auth.py") + " set-password")
            return 0
        print("The board's page has no password yet: anyone on the network can use it.")
        pw = _ask_new()
        if not pw:
            print("\nWARNING: no page password. Anyone who can reach the board can use the page, and network-share\n"
                  "passwords (RDSS…) cannot be saved: they are kept in memory only and LOST WHEN THE BOARD RESTARTS.\n"
                  "Set one later with: python3 " + os.path.join(HERE, "auth.py") + " set-password")
            return 0
        set_password(pw)
        print("Page password set. Programs (e.g. ptcam) need an API key: python3 auth.py new-key <label>")
        return 0
    if cmd == "set-password":
        old = getpass.getpass("Current page password: ") if has_password() else None
        pw = _ask_new()
        if not pw:
            print("Nothing changed (to remove the password: python3 auth.py clear-password).")
            return 1
        try:
            set_password(pw, old)
        except ValueError as e:
            print(e)
            return 1
        print("Page password set; the saved connections are kept. Restart levfb (or log in again) to use it.")
        return 0
    if cmd == "clear-password":
        if input("Remove the page password and DELETE the saved connections? [y/N] ").strip().lower() != "y":
            return 1
        clear_password()
        print("No page password now; the saved connections are deleted.")
        return 0
    if cmd == "new-key":
        kid, key = new_key(" ".join(argv[2:]))
        print(f"API key {kid}: {key}\n(shown only now: give it to the program, e.g. ptcam's settings; send it as "
              "the header 'Authorization: Bearer <key>')")
        return 0
    if cmd == "list-keys":
        for e in list_keys():
            print(f"{e['id']}  {e['label'] or '-':<24} made {e['created']}  last used {e.get('used') or 'never'}")
        return 0
    if cmd == "revoke-key" and len(argv) > 2:
        revoke_key(argv[2])
        print("revoked")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
