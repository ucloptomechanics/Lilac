"""Create prj/levfbIQ in a RedPitaya-FPGA checkout (Windows, Linux or macOS).

A copy of the standard v0.94 project with fb_core (levfbIQ) in the PID slot
(system-bus slot 3, base address 0x40300000) driving OUT1 and OUT2, Red
Pitaya's signal generator removed, and its HP2 memory port given to the
capture, on the ADC clock; E1 pins 3 and 4 carry fb_core's sync pulses.

    python setup_project.py C:\\path\\to\\RedPitaya-FPGA [project name, default levfbIQ] [channels: 5 or 3] [full|lean|nonotch]
    full: notches and the Butterworth/Bessel low-pass; lean: neither (one or two stages only);
    nonotch: the Butterworth/Bessel low-pass but no notches
    (build_windows.bat runs this itself, as levfbIQ_Z10 or levfbIQ_Z20, or ..._3ch)
"""
import pathlib, shutil, sys

HERE = pathlib.Path(__file__).resolve().parent.parent

PID_OLD = """red_pitaya_pid i_pid (
   // signals
  .clk_i           (adc_clk   ),  // clock
  .rstn_i          (adc_rstn  ),  // reset - active low
  .dat_a_i         (adc_dat[0]),  // in 1
  .dat_b_i         (adc_dat[1]),  // in 2
  .dat_a_o         (pid_dat[0]),  // out 1
  .dat_b_o         (pid_dat[1]),  // out 2
"""
PID_NEW = """// levfbIQ feedback logic in the PID slot (sys[3], base 0x40300000).
// pid_dat now carries OUT1 and OUT2 (direct or I/Q).
fb_core i_lf (
  .clk_i           (adc_clk     ),  // 125 MHz ADC clock
  .rstn_i          (adc_rstn    ),  // reset - active low
  .trig_i          (trig_ext    ),  // E1 pin 3 (DIO0_P): sync pulses in
  .trig_o          (lf_trig_o  ),  // E1 pin 4 (DIO0_N): sync pulses out
  .trig_oe         (lf_trig_oe ),
  .adc_a_i         (adc_dat[0]  ),  // IN1: return signal
  .adc_b_i         (adc_dat[1]  ),  // IN2: phase photodiode
  .dac_a_o         (pid_dat[0]  ),  // OUT1: I
  .dac_b_o         (pid_dat[1]  ),  // OUT2: Q
  // capture to DDR through the HP2 port (freed by removing the generator)
  .m_waddr         (axi2_sys.waddr ),
  .m_wdata         (axi2_sys.wdata ),
  .m_wsel          (axi2_sys.wsel  ),
  .m_wvalid        (axi2_sys.wvalid),
  .m_wlen          (axi2_sys.wlen  ),
  .m_wfixed        (axi2_sys.wfixed),
  .m_wrdy          (axi2_sys.wrdy  ),
  .m_werr          (axi2_sys.werr  ),
"""
ASG_START = "red_pitaya_asg i_asg ("
ASG_NEW = """// levfb: Red Pitaya's signal generator is removed (its DAC outputs were
// unused, and its DMA logic failed timing). Its bus slot (0x40200000) answers
// reads with 0 and ignores writes. Its HP2 port now carries fb_core's capture
// writes (connected at i_lf); the read side and HP3 stay idle.
assign asg_dat[0]   = '0;
assign asg_dat[1]   = '0;
assign trig_asg_out = 1'b0;
assign sys[2].ack   = 1'b1;
assign sys[2].err   = 1'b0;
assign sys[2].rdata = 32'd0;
assign axi2_sys.wsize = 3'd3;
assign axi2_sys.raddr = '0; assign axi2_sys.rsel = '0; assign axi2_sys.rsize = '0;
assign axi2_sys.rvalid = 1'b0; assign axi2_sys.rlen = '0; assign axi2_sys.rfixed = 1'b0;
assign axi2_sys.rrdys = 1'b0;
assign axi3_sys.waddr = '0; assign axi3_sys.wdata = '0; assign axi3_sys.wsel = '0;
assign axi3_sys.wsize = '0; assign axi3_sys.wvalid = 1'b0; assign axi3_sys.wlen = '0;
assign axi3_sys.wfixed = 1'b0;
assign axi3_sys.raddr = '0; assign axi3_sys.rsel = '0; assign axi3_sys.rsize = '0;
assign axi3_sys.rvalid = 1'b0; assign axi3_sys.rlen = '0; assign axi3_sys.rfixed = 1'b0;
assign axi3_sys.rrdys = 1'b0;"""

TRIGDECL_OLD = "logic          trig_output_sel;"
TRIGDECL_NEW = ("logic          trig_output_sel;\n"
                "logic          lf_trig_o, lf_trig_oe;   // levfb: sync pulses on E1 pin 4")
TRIGSEL_OLD = "assign trig_output_sel = daisy_mode[2] ? trig_asg_out : scope_trigo;"
TRIGSEL_NEW = ("// levfb: fb_core's sync pulses take E1 pin 4 when its sync output is on\n"
               "assign trig_output_sel = lf_trig_oe ? lf_trig_o :\n"
               "                         (daisy_mode[2] ? trig_asg_out : scope_trigo);")
EXPN_OLD = "assign exp_n_alt  = {{DWE-8{1'b0}},  can_on,  can_on, 5'h0, daisy_mode[1]  };"
EXPN_NEW = "assign exp_n_alt  = {{DWE-8{1'b0}},  can_on,  can_on, 5'h0, daisy_mode[1] | lf_trig_oe};"

AXI2_OLD = "axi_sys_if axi2_sys (.clk(dac_axi_clk), .rstn(dac_axi_rstn));"
AXI2_NEW = ("axi_sys_if axi2_sys (.clk(adc_clk    ), .rstn(adc_rstn    ));  "
            "// levfb: capture port on the ADC clock")

SUM_OLD = """assign dac_a_sum = asg_dat[0] + pid_dat[0];
assign dac_b_sum = asg_dat[1] + pid_dat[1];
"""
SUM_NEW = """// levfb: the outputs come from fb_core only (signal generator disconnected)
assign dac_a_sum = pid_dat[0];
assign dac_b_sum = pid_dat[1];
"""


# Red Pitaya's oscilloscope: levfb has its own capture, and the scope's
# decimator held the paths that failed timing in the first levfb build.
SCOPE_START = """rp_scope_com #(
  .CHN(0),"""
SCOPE_NEW = """// levfb: Red Pitaya's oscilloscope is removed (levfb has its own capture; the
// scope's decimator held the paths that failed timing). Its bus slot
// (0x40100000) answers reads with 0 and ignores writes; its HP0 and HP1 write
// ports stay idle.
assign trig_ch_0_1      = '0;
assign trig_ext_asg01   = '0;
assign scope_trigo      = 1'b0;
assign adc_state_ch_0_1 = '0;
assign axi_state_ch_0_1 = '0;
assign trg_state_ch_0_1 = '0;
assign scope_irq        = 1'b0;
assign scope_irq_ch     = '0;
assign axi0_sys.waddr = '0; assign axi0_sys.wdata = '0; assign axi0_sys.wsel = '0;
assign axi0_sys.wvalid = 1'b0; assign axi0_sys.wlen = '0; assign axi0_sys.wfixed = 1'b0;
assign axi1_sys.waddr = '0; assign axi1_sys.wdata = '0; assign axi1_sys.wsel = '0;
assign axi1_sys.wvalid = 1'b0; assign axi1_sys.wlen = '0; assign axi1_sys.wfixed = 1'b0;
assign sys[1].ack   = 1'b1;
assign sys[1].err   = 1'b0;
assign sys[1].rdata = 32'd0;"""


FEATURES = {"full": (1, 1), "lean": (0, 0), "nonotch": (0, 1)}     # (NOTCH, SVF)


def main(rp: pathlib.Path, name: str = "levfbIQ", nch: int = 5, features: str = "full") -> None:
    if nch not in (3, 5, 6):
        sys.exit("channels: 5, 3 (Z10) or 6 (Z20 only; check its timing before offering it)")
    if features not in FEATURES:
        sys.exit("features: full, lean or nonotch")
    notch, svf = FEATURES[features]
    src, dst = rp / "prj" / "v0.94", rp / "prj" / name
    if not src.is_dir():
        sys.exit(f"{src} not found: give the path of the RedPitaya-FPGA folder")
    if dst.exists():
        sys.exit(f"{dst} already exists; delete it first to start again")
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
        "out", "project", "build", "sdk", ".Xil", ".gen"))
    for f in (HERE / "rtl").glob("*.v"):
        shutil.copy(f, dst / "rtl")

    top = dst / "rtl" / "red_pitaya_top.sv"
    raw = top.read_bytes().decode("utf-8")
    crlf = "\r\n" in raw
    text = raw.replace("\r\n", "\n")
    for old, new, what in ((PID_OLD, PID_NEW, "PID instance"),
                           (SUM_OLD, SUM_NEW, "DAC sum"),
                           (AXI2_OLD, AXI2_NEW, "HP2 port declaration"),
                           (TRIGDECL_OLD, TRIGDECL_NEW, "trigger declarations"),
                           (TRIGSEL_OLD, TRIGSEL_NEW, "trigger output select"),
                           (EXPN_OLD, EXPN_NEW, "E1 alternative functions")):
        if text.count(old) != 1:
            shutil.rmtree(dst)
            sys.exit(f"Could not find the {what} in red_pitaya_top.sv. The "
                     "repository version differs from the one this was written "
                     "for; send the file and I'll update the script.")
        text = text.replace(old, new)
    # remove the signal generator instance
    if text.count(ASG_START) != 1:
        shutil.rmtree(dst)
        sys.exit("Could not find the signal generator in red_pitaya_top.sv; "
                 "send the file and I'll update the script.")
    a = text.index(ASG_START)
    b = text.index("\n);", a) + len("\n);")
    text = text[:a] + ASG_NEW + text[b:]
    # remove the oscilloscope instance
    if text.count(SCOPE_START) != 1:
        shutil.rmtree(dst)
        sys.exit("Could not find the oscilloscope in red_pitaya_top.sv; "
                 "send the file and I'll update the script.")
    a = text.index(SCOPE_START)
    b = text.index("\n);", a) + len("\n);")
    text = text[:a] + SCOPE_NEW + text[b:]
    if (nch, notch, svf) != (5, 1, 1):               # another build: other channels or features
        text = text.replace("fb_core i_lf (", f"fb_core #(.NCH({nch}), .NOTCH({notch}), .SVF({svf})) i_lf (", 1)
    # comments carried over from pictrap's version of this edit
    text = text.replace("(adc_dat[0]  ),  // IN1: return signal", "(adc_dat[0]  ),  // IN1")
    text = text.replace("(adc_dat[1]  ),  // IN2: phase photodiode", "(adc_dat[1]  ),  // IN2")
    text = text.replace("(pid_dat[0]  ),  // OUT1: I", "(pid_dat[0]  ),  // OUT1 (direct, or I)")
    text = text.replace("(pid_dat[1]  ),  // OUT2: Q", "(pid_dat[1]  ),  // OUT2 (direct, or Q)")
    if crlf:
        text = text.replace("\n", "\r\n")
    top.write_bytes(text.encode("utf-8"))
    print(f"Created {dst}")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3, 4, 5):
        sys.exit(__doc__)
    main(pathlib.Path(sys.argv[1]).resolve(), sys.argv[2] if len(sys.argv) >= 3 else "levfbIQ",
         int(sys.argv[3]) if len(sys.argv) >= 4 else 5, sys.argv[4] if len(sys.argv) == 5 else "full")
