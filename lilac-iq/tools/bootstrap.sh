#!/bin/bash
# Lilac IQ (levfbIQ): a guided install on a Red Pitaya, run ON the board (nothing needed on the PC but ssh).
#
# From the public repository's releases (the newest software, and a bitstream for this board):
#   ssh -t root@<board> "curl -fsSL https://raw.githubusercontent.com/ucloptomechanics/Lilac/main/lilac-iq/tools/bootstrap.sh -o /tmp/b.sh && bash /tmp/b.sh"
#
# Or copied from a board that already runs it (its software, and its bitstream if the model matches):
#   ssh -t root@<board> "curl -fsSL http://<running board>/bootstrap.sh -o /tmp/b.sh && bash /tmp/b.sh --from <running board>"
#
# It finds the board's model, offers the bitstreams that fit it, asks for a fixed address (optional)
# and the page password, checks every download (sha256), installs (install_board.sh), and can install
# the SMB client for the RDSS. Run it again to reinstall or repair: the settings, the page password
# and the saved connections are kept.
#
# Options: --repo owner/repo | --from <board>   --prerelease (offer pre-releases too)   --yes (defaults)
# (LEVFB_SOURCE_KEY=<API key> answers the other board's password question, for scripts)
set -euo pipefail

APP=levfbiq
TITLE="Lilac IQ"
REPO_DEFAULT="ucloptomechanics/Lilac"   # the public repository (--repo for another)
GH_API="${LEVFB_GH_API:-https://api.github.com}"
TEST="${LEVFB_BOOTSTRAP_TEST:-}"     # the repository's own test: no root, no install_board.sh
ROOT="${LEVFB_BOOTSTRAP_ROOT:-/root}"

REPO="$REPO_DEFAULT"; FROM=""; PRE=0; YES=0; CA=(); AUTH=(); BASE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="$2"; shift 2 ;;
    --from) FROM="$2"; shift 2 ;;
    --prerelease) PRE=1; shift ;;
    --yes|-y) YES=1; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option $1 (see --help)"; exit 1 ;;
  esac
done

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }
ask()  { local q="$1" d="${2:-}" a; if [ "$YES" = 1 ] || [ ! -t 0 ]; then echo "$d"; return; fi
         read -r -p "$q${d:+ [$d]}: " a </dev/tty || true; echo "${a:-$d}"; }
yesno(){ local a; a=$(ask "$1 (y/n)" "$2"); case "$a" in y|Y|yes) return 0 ;; *) return 1 ;; esac; }

say "$TITLE guided install"
if [ -z "$TEST" ]; then
  [ "$(id -u)" = 0 ] || die "run it as root (ssh root@<board>)"
  [ -d /opt/redpitaya ] || die "this does not look like a Red Pitaya (no /opt/redpitaya)"
fi
command -v python3 >/dev/null || die "python3 is missing"
command -v curl >/dev/null || die "curl is missing"
MODEL="${LEVFB_MODEL:-$( /opt/redpitaya/bin/profiles -f 2>/dev/null || true )}"
[ -n "$MODEL" ] || die "the board's model is unknown (/opt/redpitaya/bin/profiles -f gave nothing)"
echo "Board model: $MODEL"
DEST="$ROOT/$APP"; BIT="$ROOT/$APP.bit.bin"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
if [ -f "$DEST/VERSION" ]; then echo "Installed now: $TITLE $(cat "$DEST/VERSION") (settings, password and saved connections are kept)"; fi

# ---- where from ---------------------------------------------------------------------------
if [ -z "$FROM" ] && [ -z "$REPO" ]; then
  echo "Install from the public repository's releases, or copy from a board that already runs $TITLE."
  src=$(ask "owner/repository, or 'from' to copy from a board" "")
  case "$src" in from|FROM) FROM=$(ask "That board's address" "") ;; */*) REPO="$src" ;; *) die "give owner/repository, or 'from'" ;; esac
fi

CURL=(curl -fsSL --retry 2 --connect-timeout 15)
if [ -n "$FROM" ]; then
  # ---- from a running board: its software, and its bitstream ------------------------------
  say "Copying from $FROM"
  "${CURL[@]}" "http://$FROM/levfb_ca.crt" -o "$WORK/ca.crt" 2>/dev/null || true
  if [ -s "$WORK/ca.crt" ] && "${CURL[@]}" --cacert "$WORK/ca.crt" "https://$FROM/api/ping" >/dev/null 2>&1; then
    BASE="https://$FROM"; CA=(--cacert "$WORK/ca.crt")
  else
    BASE="http://$FROM"; CA=(); echo "(that board has no https: copying over plain http)"
  fi
  AUTH=()
  if ! "${CURL[@]}" "${CA[@]}" "$BASE/api/bootstrap/info" -o "$WORK/info.json" 2>/dev/null; then
    echo "That board has a page password: give it, or an API key (lfb_...), to copy from it."
    PW="${LEVFB_SOURCE_KEY:-}"
    if [ -z "$PW" ]; then read -r -s -p "Password or API key: " PW </dev/tty; echo; fi
    if [ "${PW#lfb_}" != "$PW" ]; then AUTH=(-H "Authorization: Bearer $PW")
    else
      [ "$BASE" = "https://$FROM" ] || die "that board has no https: use an API key (made in its Access panel)"
      python3 -c 'import json,sys; print(json.dumps({"password": sys.argv[1]}))' "$PW" > "$WORK/login.json"
      "${CURL[@]}" "${CA[@]}" -c "$WORK/cookies" -H "Content-Type: application/json" --data @"$WORK/login.json" \
        "$BASE/api/login" >/dev/null || die "that password was not accepted"
      rm -f "$WORK/login.json"; AUTH=(-b "$WORK/cookies")
    fi
    unset PW
    "${CURL[@]}" "${CA[@]}" "${AUTH[@]}" "$BASE/api/bootstrap/info" -o "$WORK/info.json" || die "could not read $FROM's software"
  fi
  "${CURL[@]}" "${CA[@]}" "${AUTH[@]}" "$BASE/api/bootstrap/package" -o "$WORK/pkg.tar.gz" || die "could not copy the software"
  PKG_SHA=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["sha256"])' "$WORK/info.json")
  SRC_MODEL=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("model") or "")' "$WORK/info.json")
  BITS_JSON="$WORK/bits.json"
  python3 - "$WORK/info.json" "$MODEL" > "$BITS_JSON" <<'PY'
import json, sys
i = json.load(open(sys.argv[1])); model = sys.argv[2]
b = i.get("bitstream")
out = []
if b and i.get("model") == model:
    out.append(dict(id=f"{model}-from-board", model=model, channels=b.get("channels"), fpga_id=b.get("fpga_id"),
                    sha256=b["sha256"], url="BOARD", offered=True, notes=f"as on {i.get('host')}", label=f"{b.get('channels')} channels, as on the other board"))
print(json.dumps(dict(fpga_id=i.get("fpga_id"), version=i.get("version"), bitstreams=out)))
PY
  [ "$SRC_MODEL" = "$MODEL" ] || echo "(that board is a $SRC_MODEL: its bitstream does not fit this $MODEL; only the software is copied)"
else
  # ---- from the public repository's releases -------------------------------------------------
  say "Looking at github.com/$REPO"
  "${CURL[@]}" -H "Accept: application/vnd.github+json" "$GH_API/repos/$REPO/releases?per_page=30" -o "$WORK/rels.json" \
    || die "could not read github.com/$REPO's releases (a public repository? the board on the internet?)"
  BITS_JSON="$WORK/bits.json"
  python3 - "$WORK/rels.json" "$APP" "$PRE" "$MODEL" "$GH_API" "$REPO" "$WORK" > "$WORK/pick.json" <<'PY'
import json, sys, urllib.request
rels, app, pre, model, api, repo, work = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3] == "1", sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7]
def get(u):
    return urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "levfb-bootstrap"}), timeout=60).read()
vt = lambda v: tuple(int("".join(c for c in p if c.isdigit()) or 0) for p in v.lstrip("v").split("."))
best = None
for r in rels:
    if r.get("draft") or r.get("tag_name") == "bitstreams" or (r.get("prerelease") and not pre):
        continue
    a = {x["name"]: x for x in r.get("assets", [])}
    for n in a:
        if n.startswith(app + "-") and n.endswith(".tar.gz") and n + ".sha256" in a:
            v = n[len(app) + 1:-7]
            if best is None or vt(v) > vt(best["version"]):
                meta = json.loads(get(a[f"{app}-{v}.json"]["browser_download_url"])) if f"{app}-{v}.json" in a else {}
                best = dict(version=v, url=a[n]["browser_download_url"], sha_url=a[n + ".sha256"]["browser_download_url"],
                            fpga_id=meta.get("fpga_id"), notes=r.get("body") or "")
if not best:
    sys.exit(f"no {app} release at github.com/{repo}")
bits = []
try:
    rb = json.loads(get(f"{api}/repos/{repo}/releases/tags/bitstreams"))
    a = {x["name"]: x for x in rb.get("assets", [])}
    if f"{app}-bitstreams.json" in a:
        for e in json.loads(get(a[f"{app}-bitstreams.json"]["browser_download_url"])).get("bitstreams", []):
            if e.get("model") == model and e.get("offered") and str(e.get("fpga_id")).lower() == str(best["fpga_id"]).lower() and e.get("file") in a:
                e["url"] = a[e["file"]]["browser_download_url"]
                e["label"] = f"{e.get('channels')} channels" + ("" if e.get("notch", True) else ", no notches") + \
                             ("" if e.get("svf", True) else ", no Butterworth/Bessel") + f", built {str(e.get('built', ''))[:10]}"
                bits.append(e)
except Exception as x:
    print(f"(no bitstream list: {x})", file=sys.stderr)
json.dump(dict(fpga_id=best["fpga_id"], version=best["version"], bitstreams=bits), open(f"{work}/bits.json", "w"))
print(json.dumps(best))
PY
  [ -s "$WORK/pick.json" ] || die "nothing to install"
  read -r VER PKG_URL SHA_URL < <(python3 -c 'import json,sys; b=json.load(open(sys.argv[1])); print(b["version"], b["url"], b["sha_url"])' "$WORK/pick.json")
  echo "Newest release: $TITLE $VER"
  "${CURL[@]}" "$PKG_URL" -o "$WORK/pkg.tar.gz" || die "could not download the software"
  PKG_SHA=$("${CURL[@]}" "$SHA_URL" | awk '{print $1}')
fi

# ---- check the software ------------------------------------------------------------------------
GOT=$(sha256sum "$WORK/pkg.tar.gz" | awk '{print $1}')
[ "$GOT" = "$PKG_SHA" ] || die "the software download is damaged (sha256 $GOT, expected $PKG_SHA)"
mkdir -p "$WORK/x"
python3 - "$WORK/pkg.tar.gz" "$WORK/x" "$APP" <<'PY' || die "the software package did not check out"
import hashlib, json, os, sys, tarfile
pkg, out, app = sys.argv[1:4]
with tarfile.open(pkg) as tf:
    for m in tf.getmembers():
        if m.issym() or m.islnk() or m.name.startswith("/") or ".." in m.name.split("/"):
            sys.exit(f"unsafe path in the package: {m.name}")
    tf.extractall(out)
top = os.path.join(out, os.listdir(out)[0])
man = json.load(open(os.path.join(top, "manifest.json")))
if man.get("app") != app:
    sys.exit(f"this package is for {man.get('app')}, not {app}")
for rel, h in man["files"].items():
    if hashlib.sha256(open(os.path.join(top, rel), "rb").read()).hexdigest() != h:
        sys.exit(f"{rel} is damaged")
os.symlink(top, os.path.join(out, "top"))
print(f"software {man['version']} checked ({len(man['files'])} files)")
PY
TOP="$WORK/x/top"

# ---- the bitstream ---------------------------------------------------------------------------------
NEED=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("fpga_id") or "")' "$BITS_JSON")
HAVE=""; if [ -f "/opt/redpitaya/fpga/$MODEL/$APP/fpga.bin" ]; then HAVE="installed"; fi
mapfile -t OPTS < <(python3 - "$BITS_JSON" <<'PY'
import json, sys
for i, e in enumerate(json.load(open(sys.argv[1]))["bitstreams"]):
    lab, notes = e.get("label") or e.get("id"), e.get("notes") or ""
    print(f"{i}\t{lab}\t{notes}")
PY
)
say "Bitstream (the FPGA image) for this $MODEL"
CHOICE=""
if [ "${#OPTS[@]}" -eq 0 ]; then
  if [ -n "$HAVE" ]; then echo "None offered for this model: keeping the installed one (it must match FPGA ID $NEED)."; CHOICE="keep"
  else die "no bitstream is offered for a $MODEL, and none is installed: publish one (tools/make_release.py bitstream)"; fi
else
  n=1
  for o in "${OPTS[@]}"; do IFS=$'\t' read -r i lab notes <<<"$o"; echo "  $n) $lab${notes:+  ($notes)}"; n=$((n+1)); done
  [ -n "$HAVE" ] && echo "  k) keep the installed one (only if it matches FPGA ID $NEED)"
  pick=$(ask "Which" "1")
  if [ "$pick" = "k" ] && [ -n "$HAVE" ]; then CHOICE="keep"; else CHOICE=$((pick-1)); fi
fi
if [ "$CHOICE" != "keep" ]; then
  read -r BURL BSHA BID < <(python3 -c 'import json,sys; e=json.load(open(sys.argv[1]))["bitstreams"][int(sys.argv[2])]; print(e["url"], e["sha256"], e["id"])' "$BITS_JSON" "$CHOICE")
  if [ "$BURL" = "BOARD" ]; then "${CURL[@]}" "${CA[@]}" "${AUTH[@]}" "$BASE/api/bootstrap/bitstream" -o "$WORK/fpga.bin" || die "could not copy the bitstream"
  else "${CURL[@]}" "$BURL" -o "$WORK/fpga.bin" || die "could not download the bitstream"; fi
  [ "$(sha256sum "$WORK/fpga.bin" | awk '{print $1}')" = "$BSHA" ] || die "the bitstream download is damaged"
  echo "bitstream $BID checked"
fi

# ---- settings --------------------------------------------------------------------------------------
say "Network"
FIXED=$(ask "A fixed address as well (e.g. 192.168.10.12/24; empty: none)" "")

say "Installing"
mkdir -p "$DEST"
cp "$TOP"/board/* "$DEST"/
[ "$CHOICE" != "keep" ] && cp "$WORK/fpga.bin" "$BIT"
echo "files in $DEST"
if [ -z "$TEST" ]; then bash "$DEST/install_board.sh" $FIXED; else echo "(test: install_board.sh $FIXED not run)"; fi

say "Page password"
if [ -z "$TEST" ]; then python3 "$DEST/auth.py" setup </dev/tty; else echo "(test: auth.py setup not run)"; fi

if ! python3 -c "import smbclient" 2>/dev/null; then
  say "SMB client (for the RDSS and other network shares, and to save connections encrypted)"
  if yesno "Install it now (needs the internet; a minute or two)" "y"; then
    if [ -z "$TEST" ]; then
      DEBIAN_FRONTEND=noninteractive apt-get install -y python3-cryptography >/dev/null 2>&1 \
        || { apt-get update >/dev/null 2>&1; DEBIAN_FRONTEND=noninteractive apt-get install -y python3-cryptography >/dev/null; }
      pip3 install --break-system-packages --no-deps smbprotocol pyspnego >/dev/null && echo "installed"
    else echo "(test: not installed)"; fi
  else echo "Later: the Install button in the page's network-share panel."; fi
fi

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say "Done: $TITLE $(cat "$DEST/VERSION")"
echo "Open https://${IP:-<board>}/ in a browser. The first time on each computer, open http://${IP:-<board>}/ instead:"
echo "it shows how to install the board's certificate, then moves on to https by itself."
