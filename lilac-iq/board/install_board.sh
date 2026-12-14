#!/bin/bash
# Set up a Red Pitaya (Zynq 7010 or 7020) as a levfbIQ feedback board (levfb with IQ channels). Run ON the board, as root,
# after the files have been copied to /root/levfbiq (redpitaya\deploy.bat on
# the PC does both):
#
#   bash /root/levfbiq/install_board.sh [fixed address, e.g. 192.168.10.12/24]
#
# It installs the bitstream from /root/levfbiq.bit.bin (if that file is
# there), optionally adds a fixed IPv4 address, and installs a service that
# loads the bitstream and starts levfb_server.py at every boot.
set -e
R="${PICTRAP_TEST_ROOT:-}"            # only used by the repository's own test
DIR="$R/root/levfbiq"
BIT="$R/root/levfbiq.bit.bin"
NET="$R/etc/systemd/network/wired.network"
UNIT="$R/etc/systemd/system/levfbiq.service"

# ---- storage: a full card leaves files empty (an empty service file reads as "masked")
AVAIL_KB=$(df -Pk / | awk 'NR == 2 {print $4}')
if [ "${AVAIL_KB:-0}" -lt 20480 ]; then
  echo "ERROR: only ${AVAIL_KB:-0} kB free on the SD card; nothing was installed." >&2
  echo "       Free space first, e.g.  journalctl --vacuum-size=50M  then check  df -h /" >&2
  exit 1
fi
# keep the system log from filling the card (a service that fails and retries logs a lot)
mkdir -p "$R/etc/systemd/journald.conf.d"
printf '[Journal]\nSystemMaxUse=100M\n' > "$R/etc/systemd/journald.conf.d/size.conf"
systemctl restart systemd-journald 2>/dev/null || true
MODEL=$("$R/opt/redpitaya/bin/profiles" -f)
FP="$R/opt/redpitaya/fpga/$MODEL"
echo "Board model: $MODEL"
if [ ! -d "$FP/v0.94" ]; then
  echo "ERROR: $FP/v0.94 not found. Is this Red Pitaya OS 3.00?" >&2
  exit 1
fi
# a board updated from 1.0.x got the files its own (older) updater knew: take the newer ones from the package
# it has just unpacked and checked (the updater keeps it beside the install)
for f in shapes.py; do
  if [ ! -f "$DIR/$f" ]; then
    for s in "$R/root/levfbiq_updates/staged/"*/board/"$f"; do
      [ -f "$s" ] && cp "$s" "$DIR/$f" && echo "$f taken from the update package"
    done
  fi
done
for f in levfb_server.py levfb.html spectrum.js levfb_board.py calibrate.py gauge.py shapes.py drivesave.py tls.py auth.py updater.py VERSION levfb_model.py levfb_regs.py; do
  if [ ! -f "$DIR/$f" ]; then
    echo "ERROR: $DIR/$f is missing. Copy the files first." >&2
    exit 1
  fi
done
if ! head -1 "$DIR/levfb_server.py" | grep -q "levfb board server"; then
  echo "ERROR: $DIR/levfb_server.py is not the GUI server (wrong file copied?)" >&2
  exit 1
fi

# ---- bitstream (the fpga folder is on a partition that is normally read-only)
if [ -f "$BIT" ]; then
  MNT=$(findmnt -n -o TARGET --target "$FP")
  mount -o remount,rw "$MNT"
  trap 'mount -o remount,ro "$MNT" 2>/dev/null || true' EXIT
  mkdir -p "$FP/levfbiq"
  for f in fpga.dtbo git_info.txt; do          # device tree: reuse v0.94's
    [ -f "$FP/levfbiq/$f" ] || cp "$FP/v0.94/$f" "$FP/levfbiq/$f"
  done
  cp "$BIT" "$FP/levfbiq/fpga.bin"
  sync
  mount -o remount,ro "$MNT"
  trap - EXIT
  echo "Bitstream installed in $FP/levfbiq"
elif [ -f "$FP/levfbiq/fpga.bin" ]; then
  echo "No new bitstream in $BIT: keeping the installed one"
else
  echo "ERROR: no bitstream. Copy red_pitaya.bin to $BIT first." >&2
  exit 1
fi

# ---- fixed address, added beside DHCP
ADDR="$1"
if [ -n "$ADDR" ] && echo "$ADDR" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$'; then
  # a bare address: take the prefix of the network the board is on now
  PFX=$(ip -4 -o addr show 2>/dev/null | awk '$4 ~ /^'"$(echo "$ADDR" | cut -d. -f1-2 | sed 's/\./\\./g')"'\./ {split($4, a, "/"); print a[2]; exit}')
  if [ -z "$PFX" ]; then
    echo "ERROR: give the address with its network prefix, e.g. $ADDR/24 (ip -4 addr on the board shows it)" >&2
    exit 1
  fi
  echo "Using $ADDR/$PFX (the prefix of the network the board is on now)"
  ADDR="$ADDR/$PFX"
fi
set -- "$ADDR"
if [ -n "$1" ]; then
  if ! echo "$1" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$'; then
    echo "ERROR: the address must look like 192.168.10.12/24, or just 192.168.10.12 on the network it is already on" >&2
    exit 1
  fi
  if grep -q "^Address=$1\$" "$NET"; then
    echo "Fixed address $1 already set"
  elif grep -q '^\[Network\]' "$NET"; then
    sed -i '/^Address=/d' "$NET"
    sed -i "/^\[Network\]/a Address=$1" "$NET"
    echo "Fixed address $1 set: it takes effect at the next reboot"
  else
    echo "WARNING: no [Network] section in $NET: address not set" >&2
  fi
fi

# ---- service: bitstream and GUI server at every boot
# a masked unit is a link to /dev/null: writing to it would install nothing
systemctl unmask levfbiq.service >/dev/null 2>&1 || true
rm -f "$UNIT"
# other services that load a bitstream at boot would race levfbIQ for the FPGA
OTHERS=$(grep -l "overlay.sh" /etc/systemd/system/*.service 2>/dev/null | xargs -r -n1 basename | grep -v "^levfbiq.service$" || true)
for svc in $OTHERS; do
  if systemctl is-enabled --quiet "$svc" 2>/dev/null; then
    echo "NOTE: $svc also loads a bitstream at boot; it is being disabled so that levfbIQ owns the FPGA."
    echo "      To go back: systemctl disable --now levfbiq; systemctl enable --now $svc"
    systemctl disable --now "$svc" 2>/dev/null || true
  fi
done
# Red Pitaya's own web server (its app launcher on port 80) and Jupyter load their own FPGA
# images when someone opens them, which stops the feedback and switches the outputs off. They are
# stopped, and the GUI also answers on port 80, so http://<board>/ opens it.
# KEEP_RP_WEB=1 bash install_board.sh  keeps them (the GUI is then at https://<board>/, and http://<board>:8080 for the certificate).
if [ "${KEEP_RP_WEB:-0}" != "1" ]; then
  for svc in redpitaya_nginx jupyter redpitaya_jupyter; do
    if systemctl list-unit-files "$svc.service" 2>/dev/null | grep -q "^$svc.service"; then
      if systemctl is-enabled --quiet "$svc" 2>/dev/null || systemctl is-active --quiet "$svc" 2>/dev/null; then
        echo "NOTE: stopping Red Pitaya's $svc (it loads its own FPGA image when opened)."
        echo "      To bring it back: systemctl enable --now $svc  (and use the GUI on port 8080)"
        systemctl disable --now "$svc" 2>/dev/null || true
      fi
    fi
  done
fi
cat > "$UNIT" << 'UNITEOF'
[Unit]
Description=Lilac IQ (levfbIQ) board: load the bitstream and start the GUI server
After=network.target

[Service]
Type=simple
WorkingDirectory=/root/levfbiq
# a pending update that fails to start three times is rolled back (updater.py)
ExecStartPre=-/usr/bin/python3 /root/levfbiq/updater.py guard
# wait for Red Pitaya's own start-up to finish loading its default image
ExecStartPre=/bin/sleep 15
ExecStartPre=/bin/bash -lc 'overlay.sh levfbiq'
# Ethernet LEDs off: they add 15-20 % to the input noise (measured; Red Pitaya documents it).
# A leading '-' lets the service start even if the tool is missing. led_control -e=On restores them.
ExecStartPre=-/bin/bash -lc 'led_control -e=Off'
ExecStart=/usr/bin/python3 -u -X faulthandler /root/levfbiq/levfb_server.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNITEOF
if [ ! -s "$UNIT" ]; then
  echo "ERROR: the service file $UNIT is empty: the SD card is probably full (df -h /)." >&2
  exit 1
fi
systemctl daemon-reload
# only one of pictrap, levfb and levfbIQ can run on a board (both use port 8080 and the FPGA)
systemctl disable --now pictrap.service 2>/dev/null || true
systemctl enable levfbiq.service
pkill -f levfb_server.py || true
echo "Starting the service: about 20 s (a pause, then the bitstream is loaded) ..."
systemctl restart --no-block levfbiq.service
ok=0
for i in $(seq 1 60); do
  sleep 1
  printf "."
  if systemctl is-active --quiet levfbiq.service && \
     journalctl -u levfbiq.service -b --no-pager 2>/dev/null | grep -q "levfbIQ on port"; then
    ok=1; break
  fi
  if systemctl is-failed --quiet levfbiq.service; then
    break
  fi
done
echo
if [ "$ok" = 1 ]; then
  ID=$(bash -lc 'monitor 0x40300000' 2>/dev/null || true)
  if [ "$ID" = "0x4c510001" ] || [ "$ID" = "0x4C510001" ]; then
    echo "Done. Service running, FPGA ID $ID (Lilac IQ). GUI at https://<board>/ (the first time on each computer open http://<board>/: it shows how to install the board's certificate)."
  else
    echo "WARNING: the service runs but the FPGA ID reads '$ID', not 0x4c510001: is the levfbIQ bitstream loaded?"
  fi
else
  echo "The service did not come up within 60 s. Its state and log:" >&2
  systemctl status levfbiq.service --no-pager -l 2>&1 | head -15 >&2
  echo "----" >&2
  journalctl -u levfbiq.service -b --no-pager 2>&1 | tail -30 >&2
  exit 1
fi
echo "Useful: systemctl status levfbiq | journalctl -u levfbiq -n 30 | systemctl stop levfbiq"
