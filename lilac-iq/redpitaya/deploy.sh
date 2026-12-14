#!/usr/bin/env bash
# Copy the levfbIQ board software and a bitstream to a Red Pitaya and install them.
#
#   ./deploy.sh <board address> [fixed address/prefix] [path to red_pitaya.bin]
#
#   ./deploy.sh rp-f09c9d.local "" ~/RedPitaya-FPGA/prj/levfbIQ_Z10/out/red_pitaya.bin
#   ./deploy.sh rp-f09c9d.local 192.168.10.12/24      (first time: also set a fixed address)
#
# Give the bitstream built for the board's chip (prj/levfbIQ_Z10 for a Zynq 7010,
# prj/levfbIQ_Z20 for a 7020); it defaults to the Z20 one in RedPitaya-FPGA beside
# this repository. Without one, the bitstream already on the board is kept.
# One ssh connection is shared by all the copies, so a password is asked once.
set -euo pipefail
[ $# -ge 1 ] || { sed -n '2,12p' "$0"; exit 1; }
RP="root@$1"
FIXED="${2:-}"
REPO=$(cd "$(dirname "$0")/.." && pwd)
BIT="${3:-$REPO/../RedPitaya-FPGA/prj/levfbIQ_Z20/out/red_pitaya.bin}"
SOCK=$(mktemp -u /tmp/levfbiq-ssh-XXXXXX)
SSH=(ssh -o ControlMaster=auto -o ControlPath="$SOCK" -o ControlPersist=60)
SCP=(scp -q -o ControlMaster=auto -o ControlPath="$SOCK" -o ControlPersist=60)
trap 'ssh -o ControlPath="$SOCK" -O exit "$RP" >/dev/null 2>&1 || true' EXIT
trap 'echo; echo "FAILED: see the message above." >&2' ERR

echo "Copying to $RP ..."
"${SSH[@]}" "$RP" "mkdir -p /root/levfbiq"
"${SCP[@]}" "$REPO/board/levfb_server.py" "$REPO/board/levfb.html" "$REPO/board/spectrum.js" \
            "$REPO/board/levfb_board.py" "$REPO/board/calibrate.py" "$REPO/board/gauge.py" "$REPO/board/shapes.py" "$REPO/board/drivesave.py" "$REPO/board/tls.py" "$REPO/board/auth.py" "$REPO/board/updater.py" "$REPO/board/VERSION" "$REPO/tools/bootstrap.sh" "$REPO/board/install_board.sh" \
            "$REPO/model/levfb_model.py" "$REPO/model/levfb_regs.py" "$RP:/root/levfbiq/"
if [ -f "$BIT" ]; then
  "${SCP[@]}" "$BIT" "$RP:/root/levfbiq.bit.bin"
else
  echo "No bitstream at $BIT: keeping the one on the board."
fi
"${SSH[@]}" "$RP" "bash /root/levfbiq/install_board.sh $FIXED"
# the page password (asked only if none is set yet)
"${SSH[@]}" -t "$RP" "python3 /root/levfbiq/auth.py setup"
echo
echo "Finished. Open https://$1/ (or http://$1/ to install the board's certificate first)"
