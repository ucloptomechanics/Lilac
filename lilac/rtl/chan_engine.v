// chan_engine.v -- one feedback channel's arithmetic on two multipliers:
// a cascade of NSEC biquads, then the linear and parametric outputs.
//
//   cascade:    section k: y = b0 x + b1 x1 + b2 x2 - a1 y1 - a2 y2  (x = y of k-1)
//               arithmetic as pictrap's biquad.v (Q3.31 coefficients, 25-bit
//               data, 64-bit sum, y = sat(sum >>> 31)); taps: 0 = input,
//               k = output of section k-1.
//   linear:     lin = clamp((tap[lsel] * lgain) >>> lshift, +-llim)
//   parametric: p   = sat25((tap[asel] * tap[bsel]) >>> 24)
//               par = clamp((p * pgain) >>> pshift, +-plim)
//   lin and par are Q1.31 fractions of full scale (see the output stage).
//
// Schedule (two 35x25 multipliers, operands registered, products registered,
// then accumulated): section k issues on cycles 3k (b1 x1, b2 x2), 3k+1
// (a1 y1, a2 y2) and 3k+2 (b0 x, x forwarded from section k-1's sum), so the
// cascade takes 3 NSEC + 3 cycles; the outputs follow. `done` marks valid
// outputs 3 NSEC + 10 clocks after `start` (22 for NSEC = 4).
// Starts must be at least that far apart (32 clocks at 3.906 MS/s).
// Coefficients: two banks in small RAMs; writes go to the inactive bank, and
// `commit` swaps banks at the next start, but only if this channel received
// coefficient writes since its last swap (a commit shared by several
// channels must not flip the others back to stale coefficients). Write every
// coefficient of every section before committing. Both banks start as
// identity (b0 = 1).
`timescale 1ns/1ps
module chan_engine #(
  parameter NSEC = 4                       // 1..4
)(
  input  wire               clk,
  input  wire               rst,
  input  wire               start,
  input  wire signed [24:0] x_in,
  input  wire               coef_we,
  input  wire         [1:0] coef_sec,
  input  wire         [2:0] coef_idx,      // 0 b0, 1 b1, 2 b2, 3 a1, 4 a2
  input  wire signed [34:0] coef_data,
  input  wire               commit,
  input  wire         [2:0] lsel, asel, bsel,
  input  wire signed [24:0] lgain, pgain,
  input  wire         [5:0] lshift, pshift,
  input  wire        [30:0] llim, plim,
  output reg  signed [31:0] lin,
  output reg  signed [31:0] par,
  output reg  [25*(NSEC+1)-1:0] taps,
  output reg                done
);
  localparam signed [63:0] ROUND = 64'sd1 << 30;
  localparam signed [34:0] ONE   = 35'sd2147483648;

  // ---------------- coefficient RAMs: lane A {b1, a1, b0}, lane B {b2, a2}
  reg signed [34:0] ramA [0:31];           // {bank, sec[1:0], slot[1:0]}
  reg signed [34:0] ramB [0:15];           // {bank, sec[1:0], slot}
  reg               bank, pend, dirty;
  integer i;
  initial begin
    for (i = 0; i < 32; i = i + 1) ramA[i] = (i % 4 == 2) ? ONE : 35'sd0;
    for (i = 0; i < 16; i = i + 1) ramB[i] = 35'sd0;
  end
  wire wsel_a = (coef_idx == 3'd0) || (coef_idx == 3'd1) || (coef_idx == 3'd3);
  wire [1:0] wslot_a = (coef_idx == 3'd1) ? 2'd0 : (coef_idx == 3'd3) ? 2'd1 : 2'd2;
  wire       wslot_b = (coef_idx == 3'd4);
  always @(posedge clk) begin
    if (coef_we && coef_idx < 5 && wsel_a)  ramA[{~bank, coef_sec, wslot_a}] <= coef_data;
    if (coef_we && coef_idx < 5 && !wsel_a) ramB[{~bank, coef_sec, wslot_b}] <= coef_data;
  end

  // ---------------- section states
  reg signed [24:0] sx1 [0:NSEC-1];
  reg signed [24:0] sx2 [0:NSEC-1];
  reg signed [24:0] sy1 [0:NSEC-1];
  reg signed [24:0] sy2 [0:NSEC-1];
  reg signed [24:0] xin_r;
  reg signed [24:0] xk   [0:NSEC-1];       // input each section used this sample

  // ---------------- datapath
  reg         [5:0] c;                     // cycle since start
  reg               run;
  reg signed [34:0] oa1, ob1;              // operands: 35-bit side
  reg signed [24:0] oa2, ob2;              //           25-bit side
  reg signed [59:0] pa, pb;
  reg signed [63:0] acc;
  wire in_range = (acc[63:55] == {9{acc[63]}});
  wire signed [24:0] yacc = in_range ? acc[55:31] : (acc[63] ? -25'sd16777216 : 25'sd16777215);

  // sequencer: the issuing (section, step), delayed by 2 cycles for the
  // accumulation and by 3 for storing the section's result
  wire [5:0] cy = c;
  localparam [5:0] CAS = 3 * NSEC;         // first cycle after the cascade's issues
  reg  [1:0] s_iss, s_d1, s_d2, s_d3;      // section
  reg  [1:0] p_iss, p_d1, p_d2, p_d3;      // step 0..2
  reg        v_iss, v_d1, v_d2, v_d3;      // valid

  wire signed [24:0] t_l = taps[25*lsel +: 25];
  wire signed [24:0] t_a = taps[25*asel +: 25];
  wire signed [24:0] t_b = taps[25*bsel +: 25];
  wire signed [35:0] p_sh = pb >>> 24;                    // product of two taps, scaled
  wire signed [24:0] p_sat = (p_sh > 36'sd16777215) ? 25'sd16777215 :
                             (p_sh < -36'sd16777216) ? -25'sd16777216 : p_sh[24:0];

  reg signed [59:0] lin_n, par_n;
  reg signed [24:0] prod_ab;
  always @(posedge clk)
    if (rst) begin
      bank <= 0; pend <= 0; dirty <= 0; run <= 0; c <= 0; done <= 0;
      oa1 <= 0; ob1 <= 0; oa2 <= 0; ob2 <= 0; pa <= 0; pb <= 0; acc <= 0;
      lin <= 0; par <= 0; taps <= 0; xin_r <= 0; prod_ab <= 0; lin_n <= 0; par_n <= 0;
      s_iss <= 0; p_iss <= 0; v_iss <= 0; s_d1 <= 0; p_d1 <= 0; v_d1 <= 0;
      s_d2 <= 0; p_d2 <= 0; v_d2 <= 0; s_d3 <= 0; p_d3 <= 0; v_d3 <= 0;
      for (i = 0; i < NSEC; i = i + 1) begin
        sx1[i] <= 0; sx2[i] <= 0; sy1[i] <= 0; sy2[i] <= 0; xk[i] <= 0;
      end
    end else begin
      done <= 0;
      if (coef_we && coef_idx < 5) dirty <= 1;
      if (commit && (dirty || (coef_we && coef_idx < 5))) pend <= 1;
      if (start) begin
        if (pend) begin bank <= ~bank; pend <= 0; dirty <= 0; end
        xin_r <= x_in;
        taps[24:0] <= x_in;
        run <= 1; c <= 0;
        s_iss <= 0; p_iss <= 0; v_iss <= 1;
        v_d1 <= 0; v_d2 <= 0; v_d3 <= 0;
      end else if (run) begin
        c <= c + 6'd1;
        // ---- sequencer
        if (v_iss) begin
          if (p_iss == 2'd2) begin
            p_iss <= 0;
            if (s_iss == NSEC - 1) v_iss <= 0; else s_iss <= s_iss + 2'd1;
          end else
            p_iss <= p_iss + 2'd1;
        end
        {s_d1, p_d1, v_d1} <= {s_iss, p_iss, v_iss};
        {s_d2, p_d2, v_d2} <= {s_d1, p_d1, v_d1};
        {s_d3, p_d3, v_d3} <= {s_d2, p_d2, v_d2};
        // ---- operands
        if (v_iss) begin
          case (p_iss)
            2'd0: begin
              oa1 <= ramA[{bank, s_iss[1:0], 2'd0}]; oa2 <= sx1[s_iss];      // b1 x1
              ob1 <= ramB[{bank, s_iss[1:0], 1'b0}]; ob2 <= sx2[s_iss];      // b2 x2
            end
            2'd1: begin
              oa1 <= ramA[{bank, s_iss[1:0], 2'd1}]; oa2 <= sy1[s_iss];      // a1 y1
              ob1 <= ramB[{bank, s_iss[1:0], 1'b1}]; ob2 <= sy2[s_iss];      // a2 y2
            end
            default: begin                                                   // b0 x
              oa1 <= ramA[{bank, s_iss[1:0], 2'd2}];
              oa2 <= (s_iss == 0) ? xin_r : yacc;   // section k-1's sum is final now
              xk[s_iss] <= (s_iss == 0) ? xin_r : yacc;
              ob1 <= 0; ob2 <= 0;
            end
          endcase
        end else if (cy == CAS + 3) begin          // all taps stored: linear, and the product
          oa1 <= {{10{lgain[24]}}, lgain}; oa2 <= t_l;
          ob1 <= {{10{t_a[24]}}, t_a};     ob2 <= t_b;
        end else if (cy == CAS + 6) begin          // parametric gain
          oa1 <= {{10{pgain[24]}}, pgain}; oa2 <= prod_ab;
          ob1 <= 0; ob2 <= 0;
        end else begin
          ob1 <= 0; ob2 <= 0;
        end
        // ---- products
        pa <= oa1 * oa2;
        pb <= ob1 * ob2;
        // ---- accumulate: the products issued two cycles earlier
        if (v_d2) begin
          case (p_d2)
            2'd0: acc <= pa + pb + ROUND;                 // b1 x1 + b2 x2
            2'd1: acc <= acc - pa - pb;                   // - a1 y1 - a2 y2
            default: acc <= acc + pa;                     // + b0 x
          endcase
        end
        // ---- a section's result: its sum is final once its b0 x is in
        if (v_d3 && p_d3 == 2'd2) begin
          sx2[s_d3] <= sx1[s_d3]; sx1[s_d3] <= xk[s_d3];
          sy2[s_d3] <= sy1[s_d3]; sy1[s_d3] <= yacc;
          taps[25*(s_d3+1) +: 25] <= yacc;
        end
        // ---- outputs: the shift in one clock, the clamp in the next (as in Lilac IQ), so neither
        // the variable shift nor the comparison has to fit in a clock after the other. lin and par
        // are still final before done, so the mixer sees the same values at the same time.
        if (cy == CAS + 5) begin
          lin_n <= pa >>> lshift;
          prod_ab <= p_sat;
        end
        if (cy == CAS + 6)
          lin <= (lin_n > $signed({29'd0, llim})) ? {1'b0, llim} :
                 (lin_n < -$signed({29'd0, llim})) ? -$signed({1'b0, llim}) : lin_n[31:0];
        if (cy == CAS + 8)
          par_n <= pa >>> pshift;
        if (cy == CAS + 9) begin
          par <= (par_n > $signed({29'd0, plim})) ? {1'b0, plim} :
                 (par_n < -$signed({29'd0, plim})) ? -$signed({1'b0, plim}) : par_n[31:0];
          done <= 1; run <= 0;
        end
      end
    end
endmodule
