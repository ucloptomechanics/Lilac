// fb_channel.v -- one feedback channel: input select, decimation, engine.
//
//   x[n] = (sum of the 32 samples of IN1 or IN2 in sample period n) <<< 5
//
// in units of ADC LSB * 1024 (an ADC full scale of +-8192 fills +-2^23 of the
// engine's 25-bit range, leaving a factor 2 of headroom for filter gain).
// `tick` (one clock every 32, shared by all channels) closes a sum and starts
// the engine on it; `done` follows 22 clocks later with lin and par valid.
// Latency from an ADC sample to the outputs: up to 32 clocks of summing,
// 1 to start, 22 in the engine: 55 clocks (440 ns) for the last sample of a
// period, 86 for its first.
`timescale 1ns/1ps
module fb_channel #(
  parameter NSEC = 4
)(
  input  wire               clk,
  input  wire               rst,
  input  wire               tick,
  input  wire signed [13:0] adc1,
  input  wire signed [13:0] adc2,
  input  wire               sel,           // 0 = IN1, 1 = IN2
  input  wire               coef_we,
  input  wire         [1:0] coef_sec,
  input  wire         [2:0] coef_idx,
  input  wire signed [34:0] coef_data,
  input  wire               commit,
  input  wire         [2:0] lsel, asel, bsel,
  input  wire signed [24:0] lgain, pgain,
  input  wire         [5:0] lshift, pshift,
  input  wire        [30:0] llim, plim,
  output wire signed [31:0] lin,
  output wire signed [31:0] par,
  output wire signed [24:0] mon,           // the decimated input, for capture
  output wire               done
);
  reg signed [18:0] acc;
  reg signed [24:0] xs;
  (* keep = "true" *) reg go;             // per channel (not merged with the other channels' copies: shorter routes)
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

  wire [25*(NSEC+1)-1:0] taps;
  chan_engine #(.NSEC(NSEC)) u_eng (
    .clk(clk), .rst(rst), .start(go), .x_in(xs),
    .coef_we(coef_we), .coef_sec(coef_sec), .coef_idx(coef_idx), .coef_data(coef_data),
    .commit(commit), .lsel(lsel), .asel(asel), .bsel(bsel), .lgain(lgain), .pgain(pgain),
    .lshift(lshift), .pshift(pshift), .llim(llim), .plim(plim),
    .lin(lin), .par(par), .taps(taps), .done(done));
endmodule
