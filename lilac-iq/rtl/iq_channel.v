// iq_channel.v -- levfbIQ: one feedback channel: input select, decimation, IQ engine.
//
//   x[n] = (sum of the 32 samples of IN1 or IN2 in sample period n) <<< 5
//
// in units of ADC LSB * 1024, as fb_channel.v. `tick` (one clock every 32, shared
// by all channels) closes a sum and starts the engine on it; `done` follows 29
// clocks later with lin and par valid (fb_channel: 23).
`timescale 1ns/1ps
module iq_channel #(
  parameter NOTCH = 1,
  parameter SVF   = 1
)(
  input  wire               clk,
  input  wire               rst,
  input  wire               tick,
  input  wire signed [13:0] adc1,
  input  wire signed [13:0] adc2,
  input  wire               sel,           // 0 = IN1, 1 = IN2
  input  wire        [31:0] fw, phi, psi,
  input  wire signed [24:0] k1, k2,
  input  wire         [1:0] mode,
  input  wire signed [24:0] z1r, z1i, w1r, w1i, z2r, z2i, w2r, w2i,
  input  wire signed [24:0] lgain, pgain,
  input  wire         [5:0] lshift, pshift,
  input  wire        [30:0] llim, plim,
  output wire signed [31:0] lin,
  output wire signed [31:0] par,
  output wire signed [24:0] mon,           // the decimated input, for capture
  output wire signed [24:0] i_o,           // the low-passed quadratures
  output wire signed [24:0] q_o,
  output wire               done
);
  reg signed [18:0] acc;
  reg signed [24:0] xs;
  (* keep = "true" *) reg go;             // per channel (not merged with the other channels' copies)
  wire signed [13:0] a = sel ? adc2 : adc1;
  always @(posedge clk)
    if (rst) begin
      acc <= 0; xs <= 0; go <= 0;
    end else begin
      go <= tick;
      if (tick) begin
        xs  <= (acc + a) <<< 5;                // this period's sum, including this sample
        acc <= 0;
      end else
        acc <= acc + a;
    end
  assign mon = xs;

  iq_engine #(.NOTCH(NOTCH), .SVF(SVF)) u_eng (
    .clk(clk), .rst(rst), .start(go), .pre(tick), .x_in(xs),
    .fw(fw), .phi(phi), .psi(psi), .k1(k1), .k2(k2), .mode(mode),
    .z1r(z1r), .z1i(z1i), .w1r(w1r), .w1i(w1i), .z2r(z2r), .z2i(z2i), .w2r(w2r), .w2i(w2i),
    .lgain(lgain), .pgain(pgain), .lshift(lshift), .pshift(pshift), .llim(llim), .plim(plim),
    .lin(lin), .par(par), .i_o(i_o), .q_o(q_o), .done(done));
endmodule
