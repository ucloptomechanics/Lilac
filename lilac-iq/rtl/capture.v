// capture.v -- contiguous capture of IN1/IN2 and the demodulator streams to DDR.
//
// Started by a one-clock `start`. From that clock on:
//  * fast traces: IN1 and IN2 summed over `dec` samples, scaled by >>> shift,
//    saturated to 16 bits; stored as pairs (a, b), two pairs per 64-bit word.
//    n_fast samples (a multiple of 32) go to [base, base + 4*n_fast).
//  * streams: each demodulator sample (z_valid) is stored as 8 x 32-bit words
//    z1i, z1q, z2i, z2q, u, count, e, {fb[31:8], flags}; n_stream samples (a multiple of
//    4) go to [base + 4*n_fast, ... + 32*n_stream).
// `restart` pulses with the accepted start, to restart the demodulator
// decimators so the streams share the start time of the fast traces.
//
// Memory writes use Red Pitaya's axi_master "sys" write port: a word moves
// when m_wvalid && m_wrdy; the first word of each burst carries the address
// and m_wlen (= 15, 16 words, 128 bytes, aligned). base must be 128-byte
// aligned. `done` rises 4096 clocks (33 us) after the last word is accepted, so the
// final bursts have reached DDR before software reads the buffer.
`timescale 1ns/1ps
module capture (
  input  wire               clk,
  input  wire               rst,
  input  wire               start,
  input  wire               abort,
  input  wire        [31:0] base,
  input  wire        [31:0] n_fast,
  input  wire        [31:0] n_stream,
  input  wire        [15:0] dec,
  input  wire         [4:0] shift,
  input  wire signed [13:0] in_a,
  input  wire signed [13:0] in_b,
  input  wire               z_valid,
  input  wire signed [23:0] z1i, z1q, z2i, z2q,
  input  wire        [31:0] u,
  input  wire        [31:0] zcount,
  input  wire signed [24:0] e,
  input  wire         [7:0] flags,
  input  wire signed [31:0] fb,           // feedback phase, top 24 bits stored
  output wire               restart,
  output reg         [31:0] m_waddr,
  output wire        [63:0] m_wdata,
  output wire         [7:0] m_wsel,
  output reg                m_wvalid,
  output wire         [3:0] m_wlen,
  output wire               m_wfixed,
  input  wire               m_wrdy,
  input  wire               m_werr,
  output reg                busy,
  output reg                done,
  output reg                axi_err,
  output reg                overflow,
  output reg         [31:0] fast_count,     // fast samples taken
  output reg         [31:0] stream_count    // stream samples taken
);
  assign restart  = start && !busy;
  assign m_wsel   = 8'hFF;
  assign m_wlen   = 4'd15;
  assign m_wfixed = 1'b0;

  wire go = restart;
  wire clr = rst || abort || go;

  // ---------------- fast traces ----------------
  // Sum `dec` samples, then shift and saturate over two more clocks (timing).
  reg        [15:0] dcnt;                 // counts down to 0 within each average
  reg        [31:0] fast_left;            // fast samples still to take
  reg signed [29:0] sa, sb;
  reg signed [29:0] sum_a, sum_b, sh_a, sh_b;
  reg               d1, d2;
  reg signed [15:0] ya, yb;
  reg               y_valid, half;
  reg        [31:0] pair0;
  reg               ff_push;
  reg        [63:0] ff_din;
  wire [15:0] dec_m1 = (dec == 16'd0) ? 16'd0 : dec - 16'd1;
  wire fast_on = busy && (fast_left != 32'd0);
  wire signed [29:0] sa_n = sa + in_a;
  wire signed [29:0] sb_n = sb + in_b;
  always @(posedge clk) begin
    d1 <= 1'b0;
    ff_push <= 1'b0;
    if (clr) begin
      dcnt <= dec_m1; sa <= 0; sb <= 0; half <= 0; fast_count <= 0;
      fast_left <= go ? n_fast : 32'd0;
    end else if (fast_on) begin
      if (dcnt == 16'd0) begin
        dcnt <= dec_m1; sa <= 0; sb <= 0;
        sum_a <= sa_n; sum_b <= sb_n;
        d1 <= 1'b1;
        fast_count <= fast_count + 32'd1;
        fast_left  <= fast_left - 32'd1;
      end else begin
        dcnt <= dcnt - 16'd1;
        sa <= sa_n; sb <= sb_n;
      end
    end
    // stage 2: shift
    sh_a <= sum_a >>> shift;
    sh_b <= sum_b >>> shift;
    d2   <= d1 && !clr;
    // stage 3: saturate to 16 bits
    ya <= (sh_a > 30'sd32767) ? 16'sd32767 : (sh_a < -30'sd32768) ? -16'sd32768 : sh_a[15:0];
    yb <= (sh_b > 30'sd32767) ? 16'sd32767 : (sh_b < -30'sd32768) ? -16'sd32768 : sh_b[15:0];
    y_valid <= d2 && !clr;
    if (y_valid) begin
      if (!half) pair0 <= {yb, ya};
      else begin
        ff_din  <= {yb, ya, pair0};
        ff_push <= 1'b1;
      end
      half <= ~half;
    end
    if (clr) half <= 0;
  end

  // ---------------- streams ----------------
  reg  [2:0] sph;                      // 0: idle, 1..4: pushing beat 0..3
  reg [63:0] sbeat [0:3];
  reg        sf_push;
  reg [63:0] sf_din;
  reg [31:0] stream_left;
  wire stream_on = busy && (stream_left != 32'd0);
  always @(posedge clk) begin
    sf_push <= 1'b0;
    if (clr) begin
      sph <= 0; stream_count <= 0;
      stream_left <= go ? n_stream : 32'd0;
    end else begin
      if (z_valid && stream_on && sph == 0) begin
        stream_left <= stream_left - 32'd1;
        sbeat[0] <= {{8{z1q[23]}}, z1q, {8{z1i[23]}}, z1i};
        sbeat[1] <= {{8{z2q[23]}}, z2q, {8{z2i[23]}}, z2i};
        sbeat[2] <= {zcount, u};
        sbeat[3] <= {fb[31:8], flags, {7{e[24]}}, e};
        stream_count <= stream_count + 32'd1;
        sph <= 3'd1;
      end else if (sph != 0) begin
        sf_din  <= sbeat[sph - 3'd1];
        sf_push <= 1'b1;
        sph     <= (sph == 3'd4) ? 3'd0 : sph + 3'd1;
      end
    end
  end

  // ---------------- FIFOs ----------------
  wire [63:0] ff_dout, sf_dout;
  wire  [7:0] ff_lvl, sf_lvl;
  wire        ff_full, sf_full;
  reg         sel;                      // 0: fast, 1: stream
  wire        beat_ok = m_wvalid && m_wrdy;
  sfifo #(.W(64), .A(7)) u_ff (.clk(clk), .clr(clr), .push(ff_push), .din(ff_din),
    .pop(beat_ok && !sel), .dout(ff_dout), .level(ff_lvl), .full(ff_full));
  sfifo #(.W(64), .A(7)) u_sf (.clk(clk), .clr(clr), .push(sf_push), .din(sf_din),
    .pop(beat_ok && sel), .dout(sf_dout), .level(sf_lvl), .full(sf_full));
  assign m_wdata = sel ? sf_dout : ff_dout;

  // ---------------- burst writer ----------------
  reg  [3:0] beat;
  reg [31:0] f_addr, s_addr, f_bursts, s_bursts;
  reg [11:0] tail;
  wire [31:0] f_total = n_fast >> 5;     // bursts per region
  wire [31:0] s_total = n_stream >> 2;
  wire writes_done = (f_bursts == f_total) && (s_bursts == s_total);
  always @(posedge clk) begin
    if (rst || abort) begin
      busy <= 0; done <= 0; axi_err <= 0; overflow <= 0;
      m_wvalid <= 0; sel <= 0; beat <= 0; tail <= 0;
      f_bursts <= 0; s_bursts <= 0;
    end else if (go) begin
      busy <= 1; done <= 0; axi_err <= 0; overflow <= 0;
      m_wvalid <= 0; beat <= 0; tail <= 0;
      f_addr <= base; s_addr <= base + (n_fast << 2);
      f_bursts <= 0; s_bursts <= 0;
    end else if (busy) begin
      if ((ff_push && ff_full) || (sf_push && sf_full)) overflow <= 1;
      if (m_werr) axi_err <= 1;
      if (!m_wvalid) begin
        if (ff_lvl >= 8'd16 && f_bursts != f_total) begin
          sel <= 0; m_waddr <= f_addr; m_wvalid <= 1; beat <= 0;
        end else if (sf_lvl >= 8'd16 && s_bursts != s_total) begin
          sel <= 1; m_waddr <= s_addr; m_wvalid <= 1; beat <= 0;
        end else if (writes_done) begin
          tail <= tail + 12'd1;
          if (&tail) begin
            busy <= 0; done <= 1;
          end
        end
      end else if (beat_ok) begin
        beat <= beat + 4'd1;
        if (beat == 4'd15) begin
          m_wvalid <= 0;
          if (sel) begin s_addr <= s_addr + 32'd128; s_bursts <= s_bursts + 32'd1; end
          else     begin f_addr <= f_addr + 32'd128; f_bursts <= f_bursts + 32'd1; end
        end
      end
    end
  end
endmodule
