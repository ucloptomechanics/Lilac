// sincos.v -- sine and cosine of a 32-bit phase word.
//
// Phase: unsigned, 2^32 = one turn. Outputs: signed 18 bit, amplitude 131071.
// Method: 4096-entry sine table (one block-RAM pair, read as a dual-port ROM)
// at the nearest table point, plus a first-order Taylor correction:
//   sin(t0 + d) ~ sin t0 + d cos t0,   cos(t0 + d) ~ cos t0 - d sin t0
// |d| <= pi/4096, so the neglected d^2/2 term is below 3e-7 (0.04 LSB).
// Phase resolution is set by the 20 low bits of the word: 2*pi/2^32 rad.
//
// Latency: 5 clocks (input sampled at edge 0, output valid after edge 5).
// Uses 3 multipliers (DSP48) and 2 block RAMs (sin_rom.v). No Xilinx IP.
`timescale 1ns/1ps
module sincos (
  input  wire               clk,
  input  wire        [31:0] phase,
  output reg  signed [17:0] sin_o,
  output reg  signed [17:0] cos_o
);
  // 2*pi * 2^14, rounded. d_rad * 2^24 = (delta * C) >> 22
  localparam signed [18:0] C_2PI = 19'sd102944;

  // stage 1: nearest table index (round on bit 19); signed remainder
  reg        [11:0] a_s, a_c;
  reg signed [19:0] d1;
  always @(posedge clk) begin
    a_s <= phase[31:20] + {11'd0, phase[19]};
    a_c <= phase[31:20] + {11'd0, phase[19]} + 12'd1024;
    d1  <= phase[19:0];           // reinterpreted as signed: -2^19 .. 2^19-1
  end

  // stage 2: table read (registered inside sin_rom); remainder in radians
  wire signed [17:0] s2, c2;
  sin_rom u_rom (.clk(clk), .addr_a(a_s), .addr_b(a_c), .q_a(s2), .q_b(c2));
  reg signed [38:0] dm2;
  always @(posedge clk) dm2 <= d1 * C_2PI;

  // stage 3: round the remainder to 16 bits (|d| <= 12868 = pi/4096 * 2^24)
  reg signed [17:0] s3, c3;
  reg signed [15:0] d3;
  always @(posedge clk) begin
    s3 <= s2;
    c3 <= c2;
    d3 <= (dm2 + 39'sd2097152) >>> 22;
  end

  // stage 4: correction products
  reg signed [17:0] s4, c4;
  reg signed [33:0] ps4, pc4;
  always @(posedge clk) begin
    s4  <= s3;
    c4  <= c3;
    ps4 <= c3 * d3;               // d * cos
    pc4 <= s3 * d3;               // d * sin
  end

  // stage 5: apply correction with rounding, saturate to +-131071
  wire signed [18:0] s_sum = s4 + ((ps4 + 34'sd8388608) >>> 24);
  wire signed [18:0] c_sum = c4 - ((pc4 + 34'sd8388608) >>> 24);
  always @(posedge clk) begin
    sin_o <= (s_sum >  19'sd131071) ?  18'sd131071 :
             (s_sum < -19'sd131071) ? -18'sd131071 : s_sum[17:0];
    cos_o <= (c_sum >  19'sd131071) ?  18'sd131071 :
             (c_sum < -19'sd131071) ? -18'sd131071 : c_sum[17:0];
  end
endmodule
