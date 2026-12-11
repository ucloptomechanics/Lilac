// fb_core.v -- levfbIQ: five IQ feedback channels, a mixer and the outputs.
//
//   channels:  see iq_channel.v / iq_engine.v (IN1 or IN2, 3.906 MS/s; demodulate at f0,
//              one or two low-pass stages, remodulate with phase phi; lin, par, I, Q)
//   mixer:     S1 = sat( sum_k (w1L_k lin_k + w1P_k par_k) >>> 16 )
//              S2 = sat( sum_k (w2L_k lin_k + w2P_k par_k) >>> 16 )
//              weights Q2.16 (18-bit signed), lin/par/S Q1.31; one multiplier,
//              twenty products within each sample period.
//   direct:    OUT1 = sat14((S1 + tone) >>> 18) + dc1,  OUT2 = sat14(S2 >>> 18) + dc2
//   IQ:        theta = S1 + tone + phase0 (2^32 = one turn, so S1 = +-1 is +-half a turn)
//              A = A0 (1 + S2), clamped to 0..2 A0;  I, Q by iq_out.v (2x2 correction, offsets)
//   tone:      tt_amp * sin(2 pi f t), Q1.31 (fraction of full scale, or of half a turn)
//
// Register map: see docs/registers.md (also model/levfb_regs.py).
`timescale 1ns/1ps
module fb_core #(
  parameter NCH   = 5,
  parameter NOTCH = 1,                          // the channels' envelope notches (0: removed)
  parameter SVF   = 1                           // the Butterworth/Bessel low-pass (0: removed)
)(
  input  wire               clk_i,
  input  wire               rstn_i,
  input  wire               trig_i,             // E1 pin 3 (DIO0_P): sync pulses in
  output wire               trig_o,             // E1 pin 4 (DIO0_N): sync pulses out (primary)
  output wire               trig_oe,
  input  wire signed [13:0] adc_a_i,
  input  wire signed [13:0] adc_b_i,
  output wire signed [13:0] dac_a_o,
  output wire signed [13:0] dac_b_o,
  input  wire        [31:0] sys_addr,
  input  wire        [31:0] sys_wdata,
  input  wire               sys_wen,
  input  wire               sys_ren,
  output reg         [31:0] sys_rdata,
  output reg                sys_err,
  output reg                sys_ack,
  // capture to DDR (Red Pitaya's axi_master write port)
  output wire        [31:0] m_waddr,
  output wire        [63:0] m_wdata,
  output wire         [7:0] m_wsel,
  output wire               m_wvalid,
  output wire         [3:0] m_wlen,
  output wire               m_wfixed,
  input  wire               m_wrdy,
  input  wire               m_werr
);
  localparam [31:0] ID = 32'h4C510001;          // "LQ" (levfbIQ), version 1
  wire clk = clk_i;
  reg  rst;
  always @(posedge clk) rst <= ~rstn_i;

  // ---------------- registers
  reg        mode_iq, out_en, commit;
  reg [15:0] a0;
  reg [31:0] phase0, tt_fw;
  reg [23:0] tt_amp;
  reg signed [13:0] dc1, dc2;
  reg signed [17:0] m11, m12, m21, m22;
  reg signed [15:0] off_i, off_q;
  reg  [NCH-1:0] ch_sel;
  reg        iw_en;                              // an IQ register write, one clock late
  reg  [3:0] iw_k;
  reg  [7:0] iw_off;
  reg [31:0] iw_d;
  reg  [2:0] ch_lsel [0:NCH-1];
  reg  [2:0] ch_asel [0:NCH-1];
  reg  [2:0] ch_bsel [0:NCH-1];
  reg signed [24:0] ch_lgain [0:NCH-1];
  reg signed [24:0] ch_pgain [0:NCH-1];
  reg  [5:0] ch_lshift [0:NCH-1];
  reg  [5:0] ch_pshift [0:NCH-1];
  reg [30:0] ch_llim [0:NCH-1];
  reg [30:0] ch_plim [0:NCH-1];
  reg signed [17:0] w1l [0:NCH-1];
  reg signed [17:0] w1p [0:NCH-1];
  reg signed [17:0] w2l [0:NCH-1];
  reg signed [17:0] w2p [0:NCH-1];
  // IQ channel settings (0x400 + 0x100 k)
  reg [31:0] iq_fw  [0:NCH-1];
  reg [31:0] iq_phi [0:NCH-1];
  reg [31:0] iq_psi [0:NCH-1];
  reg signed [24:0] iq_k1 [0:NCH-1];
  reg signed [24:0] iq_k2 [0:NCH-1];
  reg  [1:0] iq_mode [0:NCH-1];                 // 0 one stage, 1 two stages, 2 state-variable low-pass
  reg signed [24:0] iq_nt [0:8*NCH-1];          // notch coefficients: 8 per channel (z1r z1i w1r w1i z2r z2i w2r w2i)
  // capture and sync (offsets as pictrap_fpga's arm_core)
  reg [31:0] cap_base, cap_nfast, cap_nstream;
  reg [15:0] cap_dec;
  reg  [4:0] cap_shift;
  reg        cap_start, cap_abort, cap_arm;
  reg  [1:0] src_a, src_b;                      // fast traces: 0 IN1, 1 IN2, 2 OUT1, 3 OUT2
  reg  [2:0] str_cha, str_chb;                  // channels in the stream words
  reg        str_iq;                            // 1: stream I, Q of str_cha in place of lin, par of str_chb
  reg [15:0] str_dec;                           // channel samples per stream sample
  reg        sync_primary, sync_out_en, sync_meas_rst;
  reg [31:0] sync_period;
  reg [15:0] sync_width, sync_mark;
  wire       cap_restart;

  // ---------------- sample strobe
  reg [4:0] div;
  wire tick = (div == 5'd31);
  always @(posedge clk) div <= rst ? 5'd0 : div + 5'd1;

  // ---------------- channels
  wire signed [31:0] lin [0:NCH-1];
  wire signed [31:0] par [0:NCH-1];
  wire signed [24:0] mon [0:NCH-1];
  wire signed [24:0] chi [0:NCH-1];
  wire signed [24:0] chq [0:NCH-1];
  wire        [NCH-1:0] ch_done;
  genvar g;
  generate
    for (g = 0; g < NCH; g = g + 1) begin : g_ch
      iq_channel #(.NOTCH(NOTCH), .SVF(SVF)) u_ch (
        .clk(clk), .rst(rst), .tick(tick), .adc1(adc_a_i), .adc2(adc_b_i), .sel(ch_sel[g]),
        .fw(iq_fw[g]), .phi(iq_phi[g]), .psi(iq_psi[g]), .k1(iq_k1[g]), .k2(iq_k2[g]), .mode(iq_mode[g]),
        .z1r(iq_nt[8*g]), .z1i(iq_nt[8*g+1]), .w1r(iq_nt[8*g+2]), .w1i(iq_nt[8*g+3]),
        .z2r(iq_nt[8*g+4]), .z2i(iq_nt[8*g+5]), .w2r(iq_nt[8*g+6]), .w2i(iq_nt[8*g+7]),
        .lgain(ch_lgain[g]), .pgain(ch_pgain[g]), .lshift(ch_lshift[g]), .pshift(ch_pshift[g]),
        .llim(ch_llim[g]), .plim(ch_plim[g]),
        .lin(lin[g]), .par(par[g]), .mon(mon[g]), .i_o(chi[g]), .q_o(chq[g]), .done(ch_done[g]));
    end
  endgenerate

  // ---------------- mixer: 4 NCH products, one per clock, after the channels finish
  reg        mx_run;
  reg  [4:0] mx_j;                               // term: channel = j / 4, kind = j % 4
  reg signed [31:0] mx_v;
  reg signed [17:0] mx_w;
  reg        mx_to2, mx_valid;
  reg signed [49:0] mx_p;
  reg        mx_p_to2, mx_p_valid;
  reg signed [55:0] acc1, acc2;
  reg signed [31:0] s1, s2;
  wire [2:0] mx_k = mx_j[4:2];
  wire [1:0] mx_t = mx_j[1:0];
  function signed [31:0] sat32(input signed [55:0] v);
    sat32 = (v > 56'sd2147483647) ? 32'sh7FFFFFFF : (v < -56'sd2147483647) ? -32'sd2147483647 : v[31:0];
  endfunction
  always @(posedge clk)
    if (rst) begin
      mx_run <= 0; mx_j <= 0; mx_v <= 0; mx_w <= 0; mx_to2 <= 0; mx_valid <= 0;
      mx_p <= 0; mx_p_to2 <= 0; mx_p_valid <= 0; acc1 <= 0; acc2 <= 0; s1 <= 0; s2 <= 0;
    end else begin
      // operands
      mx_valid <= 0;
      if (ch_done[0]) begin                      // all channels finish together
        mx_run <= 1; mx_j <= 0; acc1 <= 0; acc2 <= 0;
      end else if (mx_run) begin
        mx_v <= mx_t[0] ? par[mx_k] : lin[mx_k];
        mx_w <= (mx_t == 2'd0) ? w1l[mx_k] : (mx_t == 2'd1) ? w1p[mx_k] :
                (mx_t == 2'd2) ? w2l[mx_k] : w2p[mx_k];
        mx_to2 <= mx_t[1];
        mx_valid <= 1;
        if (mx_j == 4 * NCH - 1) mx_run <= 0; else mx_j <= mx_j + 5'd1;
      end
      // product
      mx_p <= mx_v * mx_w;
      mx_p_to2 <= mx_to2;
      mx_p_valid <= mx_valid;
      // accumulate; finish when the last product is in
      if (mx_p_valid) begin
        if (mx_p_to2) acc2 <= acc2 + mx_p; else acc1 <= acc1 + mx_p;
      end
      if (!mx_run && !mx_valid && mx_p_valid) begin
        s1 <= sat32((mx_p_to2 ? acc1 : acc1 + mx_p) >>> 16);
        s2 <= sat32((mx_p_to2 ? acc2 + mx_p : acc2) >>> 16);
      end
    end

  // ---------------- test tone
  reg  [31:0] tt_acc;
  reg         tt_free;              // CTRL bit 2: the tone keeps its phase through capture starts
  always @(posedge clk)
    if (rst || (cap_restart && !tt_free)) tt_acc <= 32'd0;   // restarts with each capture (its phase known), unless free
    else                     tt_acc <= tt_acc + tt_fw;
  wire signed [17:0] tt_s, tt_c_unused;
  sincos u_tt (.clk(clk), .phase(tt_acc), .sin_o(tt_s), .cos_o(tt_c_unused));
  wire signed [42:0] tt_prod = tt_s * $signed({1'b0, tt_amp});
  reg  signed [31:0] tone;
  always @(posedge clk) tone <= rst ? 32'sd0 : (tt_prod + 43'sd512) >>> 10;

  // ---------------- outputs: direct
  wire signed [32:0] o1 = $signed(s1) + $signed(tone);
  wire signed [32:0] d1s = o1 >>> 18;
  wire signed [32:0] d2s = $signed(s2) >>> 18;
  // S1 + tone can reach +-2 of full scale and the DC level adds another: 17
  // bits hold the sum, so the outputs clamp and never wrap
  wire signed [16:0] d1 = $signed(d1s[16:0]) + $signed(dc1);
  wire signed [16:0] d2 = $signed(d2s[16:0]) + $signed(dc2);
  reg  signed [13:0] dir1, dir2;
  always @(posedge clk) begin
    dir1 <= (d1 > 17'sd8191) ? 14'sd8191 : (d1 < -17'sd8192) ? -14'sd8192 : d1[13:0];
    dir2 <= (d2 > 17'sd8191) ? 14'sd8191 : (d2 < -17'sd8192) ? -14'sd8192 : d2[13:0];
  end

  // ---------------- outputs: IQ
  // amplitude A0 (1 + S2), clamped to 0..65535, in three registered stages
  // (1 + S2; the product; the clamp): in one clock it missed timing by 0.5 ns.
  // S2 changes once per 32 clocks, so the 2 extra clocks only delay it slightly.
  reg  [31:0] theta;
  reg  [15:0] amp;
  reg  signed [17:0] fac;
  reg  signed [34:0] amp_p;
  always @(posedge clk)
    if (rst) begin
      theta <= 0; amp <= 0; fac <= 18'sd65536; amp_p <= 0;
    end else begin
      theta <= phase0 + s1 + tone;
      fac   <= 18'sd65536 + (s2 >>> 15);                    // 1 + S2, Q0.16
      amp_p <= $signed({1'b0, a0}) * fac;
      amp   <= (amp_p < 0) ? 16'd0 : ((amp_p >>> 16) > 35'sd65535) ? 16'hFFFF : amp_p[31:16];
    end
  wire signed [13:0] iq_i, iq_q;
  iq_out u_iq (.clk(clk), .rst(rst), .sync(1'b0), .theta(theta), .amp(amp), .am_fw(32'd0),
    .am_depth(16'd0), .m11(m11), .m12(m12), .m21(m21), .m22(m22), .off_i(off_i), .off_q(off_q),
    .dac_i(iq_i), .dac_q(iq_q));

  // output limits (LIM1, LIM2): each DAC code is held between its low and high limit, whatever the
  // feedback, tone or DC asks for (e.g. 0 to 1 V for a driver input that takes no negative voltage).
  // One register stage (8 ns) so the comparisons stay off the DAC's timing path. Outputs off: 0 V.
  reg signed [13:0] lim1_lo, lim1_hi, lim2_lo, lim2_hi;
  reg signed [13:0] out_a, out_b;
  wire signed [13:0] raw_a = mode_iq ? iq_i : dir1;
  wire signed [13:0] raw_b = mode_iq ? iq_q : dir2;
  always @(posedge clk)
    if (rst) begin out_a <= 0; out_b <= 0; end
    else begin
      out_a <= !out_en ? 14'sd0 : (raw_a > lim1_hi) ? lim1_hi : (raw_a < lim1_lo) ? lim1_lo : raw_a;
      out_b <= !out_en ? 14'sd0 : (raw_b > lim2_hi) ? lim2_hi : (raw_b < lim2_lo) ? lim2_lo : raw_b;
    end
  assign dac_a_o = out_a;
  assign dac_b_o = out_b;

  // ---------------- sync pulses between boards
  wire        sync_rise, sync_marker, sync_alive;
  wire [31:0] sync_edges;
  wire [63:0] sync_ticks;
  sync_unit u_sync (
    .clk(clk), .rst(rst), .trig_in(trig_i), .primary(sync_primary), .out_en(sync_out_en),
    .period(sync_period), .width(sync_width), .mark(sync_mark), .mark_req(cap_arm),
    .meas_reset(sync_meas_rst), .trig_o(trig_o), .trig_oe(trig_oe),
    .rise(sync_rise), .marker(sync_marker), .edges(sync_edges), .ticks(sync_ticks),
    .alive(sync_alive));
  wire cap_go_marker = cap_arm && sync_marker;

  // ---------------- stream: every str_dec-th channel sample
  reg  [15:0] str_cnt;
  reg  [31:0] str_count;
  reg         z_valid;
  always @(posedge clk)
    if (rst || cap_restart) begin
      str_cnt <= 0; str_count <= 0; z_valid <= 0;
    end else begin
      z_valid <= 0;
      if (ch_done[0]) begin
        if (str_cnt == 0) begin z_valid <= 1; str_count <= str_count + 32'd1; end
        str_cnt <= (str_cnt + 16'd1 >= str_dec) ? 16'd0 : str_cnt + 16'd1;
      end
    end

  // ---------------- capture to DDR
  wire signed [13:0] fast_a = (src_a == 2'd0) ? adc_a_i : (src_a == 2'd1) ? adc_b_i :
                              (src_a == 2'd2) ? dac_a_o : dac_b_o;
  wire signed [13:0] fast_b = (src_b == 2'd0) ? adc_a_i : (src_b == 2'd1) ? adc_b_i :
                              (src_b == 2'd2) ? dac_a_o : dac_b_o;
  wire cap_busy, cap_done, cap_axi_err, cap_ovf;
  wire [31:0] cap_fast_count, cap_stream_count;
  capture u_cap (
    .clk(clk), .rst(rst), .start(cap_start | cap_go_marker), .abort(cap_abort),
    .base(cap_base), .n_fast(cap_nfast), .n_stream(cap_nstream),
    .dec(cap_dec), .shift(cap_shift), .in_a(fast_a), .in_b(fast_b),
    .z_valid(z_valid), .z1i(lin[str_cha][31:8]), .z1q(par[str_cha][31:8]),
    .z2i(str_iq ? chi[str_cha][24:1] : lin[str_chb][31:8]), .z2q(str_iq ? chq[str_cha][24:1] : par[str_chb][31:8]),
    .u(s1), .zcount(str_count), .e(mon[str_cha]), .flags({6'd0, out_en, mode_iq}), .fb(s2),
    .restart(cap_restart),
    .m_waddr(m_waddr), .m_wdata(m_wdata), .m_wsel(m_wsel), .m_wvalid(m_wvalid),
    .m_wlen(m_wlen), .m_wfixed(m_wfixed), .m_wrdy(m_wrdy), .m_werr(m_werr),
    .busy(cap_busy), .done(cap_done), .axi_err(cap_axi_err), .overflow(cap_ovf),
    .fast_count(cap_fast_count), .stream_count(cap_stream_count));

  // clock comparison during each capture: from its first sync edge onwards
  reg        cs_run;
  reg [63:0] cs_tc, cs_ticks;
  reg [31:0] cs_edges;
  always @(posedge clk)
    if (rst || cap_restart) begin
      cs_run <= 0; cs_tc <= 0; cs_ticks <= 0; cs_edges <= 0;
    end else if (cap_busy) begin
      if (cs_run) cs_tc <= cs_tc + 64'd1;
      if (sync_rise) begin
        if (!cs_run) begin
          cs_run <= 1'b1; cs_tc <= 64'd1;
        end else begin
          cs_edges <= cs_edges + 32'd1;
          cs_ticks <= cs_tc;
        end
      end
    end
  reg [63:0] sync_ticks_h;                      // snapshot when SYNC_EDGES is read
  always @(posedge clk)
    if (rst) sync_ticks_h <= 0;
    else if (sys_ren && sys_addr[11:0] == 12'h330) sync_ticks_h <= sync_ticks;

  // ---------------- register bank
  wire [11:0] a = sys_addr[11:0];
  integer i;
  always @(posedge clk)
    if (rst) begin
      mode_iq <= 0; tt_free <= 0; out_en <= 0; commit <= 0; a0 <= 0; phase0 <= 0; tt_fw <= 0; tt_amp <= 0;
      dc1 <= 0; dc2 <= 0; m11 <= 18'sd65536; m12 <= 0; m21 <= 0; m22 <= 18'sd65536; off_i <= 0; off_q <= 0;
      lim1_lo <= -14'sd8192; lim1_hi <= 14'sd8191; lim2_lo <= -14'sd8192; lim2_hi <= 14'sd8191;
      ch_sel <= 0; str_iq <= 0; iw_en <= 0; iw_k <= 0; iw_off <= 0; iw_d <= 0;
      for (i = 0; i < 8 * NCH; i = i + 1) iq_nt[i] <= 0;
      for (i = 0; i < NCH; i = i + 1) begin
        ch_lsel[i] <= 0; ch_asel[i] <= 0; ch_bsel[i] <= 0; ch_lgain[i] <= 0; ch_pgain[i] <= 0;
        ch_lshift[i] <= 0; ch_pshift[i] <= 0; ch_llim[i] <= 0; ch_plim[i] <= 0;
        iq_fw[i] <= 0; iq_phi[i] <= 0; iq_psi[i] <= 0; iq_k1[i] <= 0; iq_k2[i] <= 0; iq_mode[i] <= 2'd1;
        w1l[i] <= 0; w1p[i] <= 0; w2l[i] <= 0; w2p[i] <= 0;
      end
      sys_ack <= 0; sys_err <= 0; sys_rdata <= 0;
      cap_base <= 32'h02000000; cap_nfast <= 0; cap_nstream <= 0; cap_dec <= 16'd62; cap_shift <= 5'd4;
      cap_start <= 0; cap_abort <= 0; cap_arm <= 0; src_a <= 2'd0; src_b <= 2'd1;
      str_cha <= 0; str_chb <= 3'd1; str_dec <= 16'd78;
      sync_primary <= 0; sync_out_en <= 0; sync_meas_rst <= 0;
      sync_period <= 32'd125000; sync_width <= 16'd125; sync_mark <= 16'd1250;
    end else begin
      commit <= 0; cap_start <= 0; cap_abort <= 0; sync_meas_rst <= 0;
      iw_en <= 0;
      // the IQ write latched a clock ago: channel iw_k, offset iw_off (notch word = offset bits 4:2)
      if (iw_en) begin
        case (iw_off)
          8'h00: iq_fw[iw_k]   <= iw_d;
          8'h04: iq_phi[iw_k]  <= iw_d;
          8'h08: iq_psi[iw_k]  <= iw_d;
          8'h0C: iq_k1[iw_k]   <= iw_d[24:0];
          8'h10: iq_k2[iw_k]   <= iw_d[24:0];
          8'h14: iq_mode[iw_k] <= iw_d[1:0];
          default: if (iw_off[7:5] == 3'b010) iq_nt[{iw_k[2:0], iw_off[4:2]}] <= iw_d[24:0];   // 0x40 .. 0x5C
        endcase
      end
      if (cap_restart || cap_abort) cap_arm <= 1'b0;
      sys_ack <= sys_wen | sys_ren; sys_err <= 0;
      if (sys_wen) begin
        casez (a)
          12'h004: begin mode_iq <= sys_wdata[0]; out_en <= sys_wdata[1]; tt_free <= sys_wdata[2]; commit <= sys_wdata[8]; end
          12'h008: a0 <= sys_wdata[15:0];
          12'h00C: phase0 <= sys_wdata;
          12'h010: dc1 <= sys_wdata[13:0];
          12'h014: dc2 <= sys_wdata[13:0];
          12'h018: tt_fw <= sys_wdata;
          12'h01C: tt_amp <= sys_wdata[23:0];
          12'h020: m11 <= sys_wdata[17:0];
          12'h024: m12 <= sys_wdata[17:0];
          12'h028: m21 <= sys_wdata[17:0];
          12'h02C: m22 <= sys_wdata[17:0];
          12'h030: off_i <= sys_wdata[15:0];
          12'h034: off_q <= sys_wdata[15:0];
          12'h038: begin lim1_lo <= sys_wdata[13:0]; lim1_hi <= sys_wdata[29:16]; end   // OUT1 limits
          12'h03C: begin lim2_lo <= sys_wdata[13:0]; lim2_hi <= sys_wdata[29:16]; end   // OUT2 limits
          12'h0C0: cap_base    <= {sys_wdata[31:7], 7'd0};
          12'h0C4: cap_nfast   <= {sys_wdata[31:5], 5'd0};
          12'h0C8: cap_nstream <= {sys_wdata[31:2], 2'd0};
          12'h0CC: cap_dec     <= sys_wdata[15:0];
          12'h0D0: cap_shift   <= sys_wdata[4:0];
          12'h0D4: begin
                     cap_start <= sys_wdata[0];
                     cap_abort <= sys_wdata[2];
                     if (sys_wdata[1]) cap_arm <= 1'b1;
                   end
          12'h0F0: begin src_a <= sys_wdata[1:0]; src_b <= sys_wdata[3:2];
                         str_cha <= sys_wdata[6:4]; str_chb <= sys_wdata[10:8]; str_iq <= sys_wdata[12]; end
          12'h0F4: str_dec <= (sys_wdata[15:0] == 0) ? 16'd1 : sys_wdata[15:0];
          12'h320: begin
                     sync_primary  <= sys_wdata[0];
                     sync_out_en   <= sys_wdata[1];
                     sync_meas_rst <= sys_wdata[8];
                   end
          12'h324: sync_period <= (sys_wdata < 32'd1000) ? 32'd1000 : sys_wdata;
          12'h328: sync_width  <= sys_wdata[15:0];
          12'h32C: sync_mark   <= sys_wdata[15:0];
          default: ;
        endcase
        // channel k: 0x100 + 0x40 k (k < 5: 0x100 .. 0x23F)
        if (a >= 12'h100 && a < 12'h100 + 12'h040 * NCH) begin : chw
          reg [2:0] k;
          k = (a - 12'h100) >> 6;
          case (a[5:0])
            6'h00: begin ch_sel[k] <= sys_wdata[0]; ch_lsel[k] <= sys_wdata[6:4];
                         ch_asel[k] <= sys_wdata[10:8]; ch_bsel[k] <= sys_wdata[14:12]; end
            6'h04: ch_lgain[k] <= sys_wdata[24:0];
            6'h08: ch_lshift[k] <= sys_wdata[5:0];
            6'h0C: ch_llim[k] <= sys_wdata[30:0];
            6'h10: ch_pgain[k] <= sys_wdata[24:0];
            6'h14: ch_pshift[k] <= sys_wdata[5:0];
            6'h18: ch_plim[k] <= sys_wdata[30:0];
            6'h20: w1l[k] <= sys_wdata[17:0];
            6'h24: w1p[k] <= sys_wdata[17:0];
            6'h28: w2l[k] <= sys_wdata[17:0];
            6'h2C: w2p[k] <= sys_wdata[17:0];
            default: ;
          endcase
        end
        // IQ settings (0x400 + 0x100 k + offset): latched here, written next clock (timing)
        if (a >= 12'h400 && a < 12'h400 + 12'h100 * NCH) begin
          iw_en <= 1'b1; iw_k <= a[11:8] - 4'd4; iw_off <= a[7:0]; iw_d <= sys_wdata;
        end
      end
      if (sys_ren) begin
        sys_rdata <= 32'd0;
        case (a)
          12'h000: sys_rdata <= ID;
          12'h004: sys_rdata <= {29'd0, tt_free, out_en, mode_iq};
          12'h008: sys_rdata <= {16'd0, a0};
          12'h00C: sys_rdata <= phase0;
          12'h038: sys_rdata <= {2'd0, lim1_hi, 2'd0, lim1_lo};
          12'h03C: sys_rdata <= {2'd0, lim2_hi, 2'd0, lim2_lo};
          12'h040: sys_rdata <= s1;
          12'h044: sys_rdata <= s2;
          12'h0C0: sys_rdata <= cap_base;
          12'h0C4: sys_rdata <= cap_nfast;
          12'h0C8: sys_rdata <= cap_nstream;
          12'h0CC: sys_rdata <= {16'd0, cap_dec};
          12'h0D0: sys_rdata <= {27'd0, cap_shift};
          12'h0D8: sys_rdata <= {27'd0, cap_arm, cap_ovf, cap_axi_err, cap_done, cap_busy};
          12'h0DC: sys_rdata <= cap_fast_count;
          12'h0E0: sys_rdata <= cap_stream_count;
          12'h0E4: sys_rdata <= cs_edges;
          12'h0FC: sys_rdata <= {21'd0, 1'b1, (SVF != 0), (NOTCH != 0), 4'd0, NCH[3:0]};   // channels; [8] notches, [9] Butterworth/Bessel, [10] output limits
          12'h0E8: sys_rdata <= cs_ticks[31:0];
          12'h0EC: sys_rdata <= cs_ticks[63:32];
          12'h0F0: sys_rdata <= {19'd0, str_iq, 1'b0, str_chb, 1'b0, str_cha, src_b, src_a};
          12'h0F4: sys_rdata <= {16'd0, str_dec};
          12'h320: sys_rdata <= {30'd0, sync_out_en, sync_primary};
          12'h324: sys_rdata <= sync_period;
          12'h328: sys_rdata <= {16'd0, sync_width};
          12'h32C: sys_rdata <= {16'd0, sync_mark};
          12'h330: sys_rdata <= sync_edges;
          12'h334: sys_rdata <= sync_ticks_h[31:0];
          12'h338: sys_rdata <= sync_ticks_h[63:32];
          12'h33C: sys_rdata <= {29'd0, trig_i, sync_alive, sync_primary};
          default: ;
        endcase
        if (a >= 12'h100 && a < 12'h100 + 12'h040 * NCH) begin : chr
          reg [2:0] k;
          k = (a - 12'h100) >> 6;
          case (a[5:0])
            6'h00: sys_rdata <= {17'd0, ch_bsel[k], 1'b0, ch_asel[k], 1'b0, ch_lsel[k], 3'd0, ch_sel[k]};
            6'h04: sys_rdata <= {{7{ch_lgain[k][24]}}, ch_lgain[k]};
            6'h30: sys_rdata <= lin[k];
            6'h34: sys_rdata <= par[k];
            6'h38: sys_rdata <= {{7{mon[k][24]}}, mon[k]};
            default: ;
          endcase
        end
        if (a >= 12'h400 && a < 12'h400 + 12'h100 * NCH) begin : iqr
          reg [2:0] k;
          k = (a - 12'h400) >> 8;
          case (a[7:0])
            8'h00: sys_rdata <= iq_fw[k];
            8'h04: sys_rdata <= iq_phi[k];
            8'h08: sys_rdata <= iq_psi[k];
            8'h0C: sys_rdata <= {{7{iq_k1[k][24]}}, iq_k1[k]};
            8'h10: sys_rdata <= {{7{iq_k2[k][24]}}, iq_k2[k]};
            8'h14: sys_rdata <= {30'd0, iq_mode[k]};
            8'h40, 8'h44, 8'h48, 8'h4C, 8'h50, 8'h54, 8'h58, 8'h5C:
                   sys_rdata <= {{7{iq_nt[{k, a[4:2]}][24]}}, iq_nt[{k, a[4:2]}]};
            8'h20: sys_rdata <= {{7{chi[k][24]}}, chi[k]};
            8'h24: sys_rdata <= {{7{chq[k][24]}}, chq[k]};
            default: ;
          endcase
        end
      end
    end
endmodule
