// iq_out.v -- I and Q to the two fast DACs.
//
//   A_eff = amp * (1 + am_depth * sin(2 pi f_am t))
//   I0 = A_eff cos(theta),  Q0 = A_eff sin(theta)
//   [I; Q] = M [I0; Q0] + [off_i; off_q], rounded and saturated to 14 bits
//
// Formats:
//   amp       unsigned Q1.15  (32768 = 1.0 = DAC full scale; allowed 0..~2)
//   am_fw     frequency word; am_depth unsigned Q0.16 (65536 would be 1.0)
//   m11..m22  signed Q2.16    (65536 = 1.0)
//   off_i/q   signed, units of 2^-15 of full scale (4 counts = 1 DAC LSB)
// Outputs: signed 14 bit two's complement. Red Pitaya's top level converts
// this to the DAC's own data format; keep that conversion.
// Latency theta -> dac: 11 clocks.
`timescale 1ns/1ps
module iq_out (
  input  wire               clk,
  input  wire               rst,
  input  wire               sync,
  input  wire        [31:0] theta,
  input  wire        [15:0] amp,
  input  wire        [31:0] am_fw,
  input  wire        [15:0] am_depth,
  input  wire signed [17:0] m11, m12, m21, m22,
  input  wire signed [15:0] off_i, off_q,
  output reg  signed [13:0] dac_i,
  output reg  signed [13:0] dac_q
);
  // ---- amplitude with optional sinusoidal modulation ----
  reg [31:0] am_acc;
  always @(posedge clk)
    if (rst || sync) am_acc <= 32'd0;
    else             am_acc <= am_acc + am_fw;

  wire signed [17:0] am_s, am_c_unused;
  sincos u_am (.clk(clk), .phase(am_acc), .sin_o(am_s), .cos_o(am_c_unused));

  wire signed [34:0] modp = am_s * $signed({1'b0, am_depth});
  reg  signed [17:0] modv;              // Q0.16 signed
  reg  signed [17:0] gainf;             // Q1.16, 0 .. 131071
  wire signed [35:0] ap = $signed({1'b0, amp}) * gainf;
  reg  signed [17:0] a_eff;             // Q1.15 (Q2.15 range)
  always @(posedge clk)
    if (rst) begin
      modv <= 0; gainf <= 18'sd65536; a_eff <= 0;
    end else begin
      modv  <= (modp + 35'sd65536) >>> 17;
      gainf <= 18'sd65536 + modv;
      a_eff <= (ap + 36'sd32768) >>> 16;
    end

  // ---- I0, Q0 ----
  wire signed [17:0] st, ct;
  sincos u_th (.clk(clk), .phase(theta), .sin_o(st), .cos_o(ct));

  reg  signed [35:0] ip, qp;           // products registered (timing)
  reg  signed [17:0] ix, qx;           // 32768 = full scale
  always @(posedge clk) begin
    ip <= a_eff * ct;
    qp <= a_eff * st;
    ix <= (ip + 36'sd65536) >>> 17;
    qx <= (qp + 36'sd65536) >>> 17;
  end

  // ---- 2x2 correction ----
  reg signed [35:0] pa, pb, pc, pd;
  reg signed [36:0] si, sq;
  reg signed [19:0] i4, q4;
  always @(posedge clk) begin
    pa <= m11 * ix;  pb <= m12 * qx;
    pc <= m21 * ix;  pd <= m22 * qx;
    si <= pa + pb;
    sq <= pc + pd;
    i4 <= ((si + 37'sd32768) >>> 16) + off_i;
    q4 <= ((sq + 37'sd32768) >>> 16) + off_q;
  end

  // ---- round to 14 bits and saturate ----
  wire signed [19:0] ir = (i4 + 20'sd2) >>> 2;
  wire signed [19:0] qr = (q4 + 20'sd2) >>> 2;
  always @(posedge clk)
    if (rst) begin
      dac_i <= 0; dac_q <= 0;
    end else begin
      dac_i <= (ir > 20'sd8191) ? 14'sd8191 : (ir < -20'sd8192) ? -14'sd8192 : ir[13:0];
      dac_q <= (qr > 20'sd8191) ? 14'sd8191 : (qr < -20'sd8192) ? -14'sd8192 : qr[13:0];
    end
endmodule
