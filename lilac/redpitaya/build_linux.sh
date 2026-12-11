#!/usr/bin/env bash
# Build the levfb bitstream for a STEMlab 125-14, Zynq 7010 (Z10) or 7020 (Z20).
#
#   ./build_linux.sh /path/to/RedPitaya-FPGA Z10
#   ./build_linux.sh /path/to/RedPitaya-FPGA Z20
#   ./build_linux.sh /path/to/RedPitaya-FPGA Z20 6     (6 channels, Z20 only: prj/levfb_Z20_6ch)
#
# Vivado must be on the PATH, or XILINX_VIVADO set to the Vivado folder that
# contains bin/vivado and settings64.sh (e.g. /tools/Xilinx/2025.1/Vivado).
# The project prj/levfb_<chip> is created on first use (needs python3).
# Output: prj/levfb_<chip>/out/red_pitaya.bin, plus the reports beside it.
set -euo pipefail
usage() { echo "Usage: $0 /path/to/RedPitaya-FPGA Z10|Z20 [5|6]" >&2; exit 1; }
[ $# -ge 2 ] && [ $# -le 4 ] || usage
RP=$(cd "$1" && pwd) || usage
CHIP=$(echo "$2" | tr a-z A-Z)
case "$CHIP" in
  Z10) TCL=red_pitaya_vivado_Z10.tcl ;;
  Z20) TCL=red_pitaya_vivado_Z20_14.tcl ;;
  *) usage ;;
esac
NCH=${3:-5}
case "$NCH" in 5) ;; 6) [ "$CHIP" = Z20 ] || { echo "6 channels need the Z20" >&2; exit 1; } ;; *) usage ;; esac
PRJ=levfb_$CHIP
[ "$NCH" = 6 ] && PRJ=levfb_${CHIP}_6ch
HERE=$(cd "$(dirname "$0")" && pwd)

if ! command -v vivado >/dev/null 2>&1; then
  if [ -n "${XILINX_VIVADO:-}" ] && [ -f "$XILINX_VIVADO/settings64.sh" ]; then
    # shellcheck disable=SC1091
    source "$XILINX_VIVADO/settings64.sh"
  else
    echo "Vivado not found: put it on the PATH or set XILINX_VIVADO" >&2
    echo "  e.g. export XILINX_VIVADO=/tools/Xilinx/2025.1/Vivado" >&2
    exit 1
  fi
fi
[ -d "$RP/prj/$PRJ" ] || python3 "$HERE/setup_project.py" "$RP" "$PRJ" "$NCH"
cd "$RP"
# Red Pitaya's script writes the .bin without -force, so it stops if an earlier build's files are
# there (and would leave the old .bin looking new): clear them first
rm -f "prj/$PRJ/out/red_pitaya.bit" "prj/$PRJ/out/red_pitaya.bin" "prj/$PRJ/out/red_pitaya.prm"
vivado -nojournal -mode batch -source "$TCL" -tclargs "$PRJ"
[ -f "prj/$PRJ/out/red_pitaya.bin" ] || { echo "The build did not write red_pitaya.bin: see the Vivado messages above" >&2; exit 1; }
echo
echo "Bitstream ($CHIP): $RP/prj/$PRJ/out/red_pitaya.bin"
