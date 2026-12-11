// bq_engine.v -- a cascade of NSEC biquad sections computed by one datapath,
// one section after another, within each input sample.
//
//   section k:  y = b0 x + b1 x1 + b2 x2 - a1 y1 - a2 y2,  x = output of k-1
//
// Arithmetic exactly as pictrap's biquad.v: Q3.31 coefficients (35 bit),
// 25-bit data, 64-bit sum, y = sat(sum >>> 31) to 25 bits.
// Timing: `start` (one clock) presents x_in; each section takes 5 clocks
// (operands, products, partial sums, sum, round and store), so all NSEC
// sections finish 5*NSEC + 1 clocks later, marked by `done`. The caller must
// leave at least 5*NSEC + 2 clocks between starts (32 at 3.906 MS/s).
// Taps: tap 0 is the input, tap k the output of section k-1, for this sample.
// Coefficients: shadow and active banks; `commit` makes the shadow active at
// the next start; reset leaves every section as identity.
`timescale 1ns/1ps
module bq_engine #(
  parameter NSEC = 4
)(
  input  wire                       clk,
  input  wire                       rst,
  input  wire                       start,
  input  wire signed         [24:0] x_in,
  input  wire                       coef_we,
  input  wire                 [2:0] coef_sec,
  input  wire                 [2:0] coef_idx,
  input  wire signed         [34:0] coef_data,
  input  wire                       commit,
  output reg         [25*(NSEC+1)-1:0] taps,
  output reg                        done
);
  localparam signed [34:0] ONE   = 35'sd2147483648;
  localparam signed [63:0] ROUND = 64'sd1 << 30;

  // ---- coefficients
  reg signed [34:0] sh [0:NSEC*5-1];
  reg signed [34:0] ac [0:NSEC*5-1];
  reg               pend;
  // ---- section states
  reg signed [24:0] sx1 [0:NSEC-1];
  reg signed [24:0] sx2 [0:NSEC-1];
  reg signed [24:0] sy1 [0:NSEC-1];
  reg signed [24:0] sy2 [0:NSEC-1];
  // ---- sequencer and datapath
  reg               run;
  reg         [2:0] ph;
  reg         [2:0] k;
  reg signed [24:0] xs;                                  // input of the current section
  reg signed [24:0] ox, ox1, ox2, oy1, oy2;
  reg signed [34:0] ob0, ob1, ob2, oa1, oa2;
  reg signed [59:0] p0, p1, p2, p3, p4;
  reg signed [63:0] r1, r2, m, sum;
  wire in_range = (sum[63:55] == {9{sum[63]}});
  wire signed [24:0] y = in_range ? sum[55:31] : (sum[63] ? -25'sd16777216 : 25'sd16777215);

  integer i;
  always @(posedge clk)
    if (rst) begin
      for (i = 0; i < NSEC*5; i = i + 1) begin
        sh[i] <= (i % 5 == 0) ? ONE : 35'sd0;
        ac[i] <= (i % 5 == 0) ? ONE : 35'sd0;
      end
      for (i = 0; i < NSEC; i = i + 1) begin
        sx1[i] <= 0; sx2[i] <= 0; sy1[i] <= 0; sy2[i] <= 0;
      end
      pend <= 0; run <= 0; ph <= 0; k <= 0; xs <= 0; taps <= 0; done <= 0;
      ox <= 0; ox1 <= 0; ox2 <= 0; oy1 <= 0; oy2 <= 0;
      ob0 <= 0; ob1 <= 0; ob2 <= 0; oa1 <= 0; oa2 <= 0;
      p0 <= 0; p1 <= 0; p2 <= 0; p3 <= 0; p4 <= 0; r1 <= 0; r2 <= 0; m <= 0; sum <= 0;
    end else begin
      done <= 0;
      if (coef_we && coef_sec < NSEC && coef_idx < 5)
        sh[coef_sec*5 + coef_idx] <= coef_data;
      if (commit) pend <= 1;
      if (start) begin
        if (pend) begin
          for (i = 0; i < NSEC*5; i = i + 1) ac[i] <= sh[i];
          pend <= 0;
        end
        xs <= x_in;
        taps[24:0] <= x_in;
        run <= 1; ph <= 0; k <= 0;
      end else if (run) begin
        case (ph)
          3'd0: begin                                    // operands of section k
            ox  <= xs;      ox1 <= sx1[k];  ox2 <= sx2[k];  oy1 <= sy1[k];  oy2 <= sy2[k];
            ob0 <= ac[k*5]; ob1 <= ac[k*5+1]; ob2 <= ac[k*5+2]; oa1 <= ac[k*5+3]; oa2 <= ac[k*5+4];
          end
          3'd1: begin                                    // products
            p0 <= ob0 * ox;  p1 <= ob1 * ox1;  p2 <= ob2 * ox2;
            p3 <= oa1 * oy1; p4 <= oa2 * oy2;
          end
          3'd2: begin                                    // partial sums
            r1 <= p0 + p1 + ROUND;
            r2 <= p2 - p4;
            m  <= p3;
          end
          3'd3: sum <= r1 + r2 - m;
          3'd4: begin                                    // round, store, next section
            sx2[k] <= sx1[k];  sx1[k] <= xs;
            sy2[k] <= sy1[k];  sy1[k] <= y;
            taps[25*(k+1) +: 25] <= y;
            xs <= y;
            if (k == NSEC - 1) begin
              run <= 0; done <= 1;
            end else
              k <= k + 1;
          end
          default: ;
        endcase
        ph <= (ph == 3'd4) ? 3'd0 : ph + 3'd1;
      end
    end
endmodule
