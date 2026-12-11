// iq_engine.v -- levfbIQ: one channel's IQ filter, once per channel sample.
//
// A band-pass built by shifting the mode at f0 to zero frequency, filtering its
// complex envelope E = I + iQ there and shifting it back (docs/design.md). Per sample n:
//
//   phase   t = (n - 1) fw                    (32 bit, 2^32 = one turn; sample 0: 0)
//   demod   d = x e^(-i t):  dI = (x cos t) >>> 17,  dQ = (x (-sin t)) >>> 17
//   notches two complex first-order notches on the envelope, N(z) = (1 - z0 z^-1)/(1 - w z^-1),
//           z0 = e^(i 2 pi doff / fs) at the neighbour's offset doff, w = r z0:
//             n1 = sat25(d - c1),  n2 = sat25(n1 - c2),
//             c1(next) = sat26((z1 d - w1 n1) >>> 23),  c2(next) = sat26((z2 n1 - w2 n2) >>> 23)
//           (coefficients Q1.23; all zero = no notch). c is formed from this sample's
//           values during this sample, so a notch costs one subtraction in the path.
//   low-pass on u = n2, mode:
//           0: one first-order stage   y1 += (u - (y1 >>> 24)) k1                (state y 2^24)
//           1: two first-order stages, y2 += ((y1 >>> 24) - (y2 >>> 24)) k2
//           2: second-order state-variable low-pass (f = k1 Q0.24, q = k2 Q1.23, q = 1/Q):
//                out = sat25(lp >>> 24);  hp = sat26(u - out' - qbp)  where out' = sat26(lp >>> 24)
//                bp += f hp;  lp += f sat26(bp >>> 24);  qbp = sat26((q sat26(bp >>> 24)) >>> 23)
//              (lp already holds lp(n-1) + f bp(n-1) when the sample arrives: one sample of
//              envelope delay, in the exact response; Butterworth q = sqrt 2, Bessel q = sqrt 3)
//   remod   r   = sat25((uI cos(t + phi) - uQ sin(t + phi)) >>> 16)
//   linear  lin = clamp((r lgain) >>> lshift, +-llim)
//   param   e_re = sat25((uI^2 - uQ^2) >>> 21),  e_im = sat25((uI uQ) >>> 20)
//           pr  = sat25((e_re cos(2t + psi) - e_im sin(2t + psi)) >>> 19)
//           par = clamp((pr pgain) >>> pshift, +-plim)
//
// Two multipliers (26 x 25 bit), each issued at most once per clock, read 3 clocks
// later. Schedule after `start` (step 0); A carries the I path, B the Q path:
//   0 demod   3 d, n1   4 n2   5 LP1 (mode 0,1) / hp (mode 2)   6 f hp   7, 8 z1 d
//   9 LP2 / bp   10 f bp   11 q bp   12 w1 n1   13 remod, out   14 uI^2, uQ^2   15 uI uQ
//   16 w1 n1   17 gain   18 z2 n1   19 param remod   20 lin, z2 n1   21 w2 n2   22 w2 n2
//   23 pgain   26 par shift, c2   27 par clamp   28 done (lin: shift 20, clamp 21)
// Model: IqEngine in model/levfb_model.py (bit exact).
`timescale 1ns/1ps
module iq_engine #(
  parameter NOTCH = 1,                     // 0: no envelope notches (their logic is removed)
  parameter SVF   = 1                      // 0: no state-variable low-pass (modes 0 and 1 only)
)(
  input  wire               clk,
  input  wire               rst,
  input  wire               start,         // one clock: x_in is this sample
  input  wire               pre,           // one clock before start (start is pre, registered)
  input  wire signed [24:0] x_in,
  input  wire        [31:0] fw, phi, psi,
  input  wire signed [24:0] k1, k2,
  input  wire         [1:0] mode,          // 0: one stage, 1: two stages, 2: state-variable low-pass
  input  wire signed [24:0] z1r, z1i, w1r, w1i, z2r, z2i, w2r, w2i,   // notches, Q1.23
  input  wire signed [24:0] lgain, pgain,
  input  wire         [5:0] lshift, pshift,
  input  wire        [30:0] llim, plim,
  output reg  signed [31:0] lin,
  output reg  signed [31:0] par,
  output reg  signed [24:0] i_o,           // the filtered envelope (for readback and capture)
  output reg  signed [24:0] q_o,
  output reg                done
);
  // ---------------- step counter
  reg        run;
  reg  [4:0] st;
  always @(posedge clk)
    if (rst) begin run <= 0; st <= 0; end
    else if (start) begin run <= 1; st <= 5'd1; end
    else if (run) begin
      if (st == 5'd28) run <= 0;
      st <= st + 5'd1;
    end
  // the step and 'active', as registers set one clock early (from pre): the step decode below then
  // starts from flip-flops, not from start through a multiplexer. Each channel keeps its own copy
  // (keep): merged across channels, one register drove all six engines across the chip and missed
  // timing on a 6-channel Z20 build. Same values as start ? 0 : st and start | run.
  wire [4:0] st_nx  = start ? 5'd1 : run ? st + 5'd1 : st;
  wire       run_nx = start ? 1'b1 : run ? (st != 5'd28) : 1'b0;
  (* keep = "true" *) reg [4:0] s;
  (* keep = "true" *) reg       act;
  always @(posedge clk)
    if (rst) begin s <= 5'd0; act <= 1'b0; end
    else begin s <= pre ? 5'd0 : st_nx; act <= pre | run_nx; end

  // ---------------- oscillator: sines for the next sample, looked up during this one
  reg [31:0] th, th_l;
  reg signed [17:0] nx_c0, nx_s0, nx_c1, nx_s1, nx_c2, nx_s2;
  reg signed [17:0] c1, s1, c2, s2;
  wire [31:0] sc_phase = (act && s == 5'd1) ? th_l :
                         (act && s == 5'd2) ? th_l + phi :
                         (act && s == 5'd3) ? {th_l[30:0], 1'b0} + psi : 32'd0;
  wire signed [17:0] sc_s, sc_c;
  sincos u_sc (.clk(clk), .phase(sc_phase), .sin_o(sc_s), .cos_o(sc_c));
  always @(posedge clk)
    if (rst) begin
      th <= 0; th_l <= 0;
      nx_c0 <= 0; nx_s0 <= 0; nx_c1 <= 0; nx_s1 <= 0; nx_c2 <= 0; nx_s2 <= 0;
      c1 <= 0; s1 <= 0; c2 <= 0; s2 <= 0;
    end else begin
      if (start) begin
        th_l <= th; th <= th + fw;
        c1 <= nx_c1; s1 <= nx_s1; c2 <= nx_c2; s2 <= nx_s2;
      end
      if (run && st == 5'd6) begin nx_c0 <= sc_c; nx_s0 <= sc_s; end
      if (run && st == 5'd7) begin nx_c1 <= sc_c; nx_s1 <= sc_s; end
      if (run && st == 5'd8) begin nx_c2 <= sc_c; nx_s2 <= sc_s; end
    end

  // ---------------- two multipliers
  reg  signed [25:0] a1, b1;
  reg  signed [24:0] a2, b2;
  reg  signed [50:0] pa1, pb1, pa, pb;
  always @(posedge clk) begin
    pa1 <= a1 * a2;  pa <= pa1;
    pb1 <= b1 * b2;  pb <= pb1;
  end

  // ---------------- data path
  // saturation: v is in range exactly when its bits above the result's sign bit all
  // equal that sign; checked that way (a few LUTs) rather than with wide comparators
  function signed [24:0] sat25(input signed [52:0] v);
    sat25 = ((&v[52:24]) || !(|v[52:24])) ? v[24:0] : (v[52] ? -25'sd16777216 : 25'sd16777215);
  endfunction
  function signed [25:0] sat26(input signed [52:0] v);
    sat26 = ((&v[52:25]) || !(|v[52:25])) ? v[25:0] : (v[52] ? -26'sd33554432 : 26'sd33554431);
  endfunction
  function signed [25:0] ext(input signed [24:0] v);
    ext = {v[24], v};
  endfunction

  reg signed [24:0] di, dq, n1i, n1q, n2i, n2q, ui, uq, r, e_re, e_im, pr;
  reg signed [25:0] c1i, c1q, c2i, c2q, hpi, hpq, qbpi, qbpq;
  reg signed [50:0] acc1r, acc1i, acc2r, acc2i;           // notch sums, Q.23: four products of |z|, |w| <= 1
                                                           // by 25-26-bit values, below 2^50
  reg signed [49:0] y1i, y1q, y2i, y2q, lpi, lpq, bpi, bpq;
  wire signed [24:0] y1i_h = y1i[48:24], y1q_h = y1q[48:24];
  wire signed [24:0] y2i_h = y2i[48:24], y2q_h = y2q[48:24];
  wire signed [25:0] lpi_h = sat26(lpi >>> 24), lpq_h = sat26(lpq >>> 24);
  wire signed [25:0] bpi_h = sat26(bpi >>> 24), bpq_h = sat26(bpq >>> 24);
  wire signed [24:0] outi = (SVF != 0 && mode == 2'd2) ? sat25(lpi >>> 24) : (mode == 2'd1) ? y2i_h : y1i_h;
  wire signed [24:0] outq = (SVF != 0 && mode == 2'd2) ? sat25(lpq >>> 24) : (mode == 2'd1) ? y2q_h : y1q_h;
  wire               svf = (SVF != 0) && (mode == 2'd2);

  // output stages over two clocks (timing): the variable shift, then the clamp
  reg  signed [50:0] lin_n, par_n;
  wire signed [17:0] nx_s0_neg = -nx_s0;
  wire signed [52:0] dI_w = pa >>> 17, dQ_w = pb >>> 17;

  always @(posedge clk)
    if (rst) begin
      a1 <= 0; a2 <= 0; b1 <= 0; b2 <= 0;
      di <= 0; dq <= 0; n1i <= 0; n1q <= 0; n2i <= 0; n2q <= 0; ui <= 0; uq <= 0;
      r <= 0; e_re <= 0; e_im <= 0; pr <= 0;
      c1i <= 0; c1q <= 0; c2i <= 0; c2q <= 0; hpi <= 0; hpq <= 0; qbpi <= 0; qbpq <= 0;
      acc1r <= 0; acc1i <= 0; acc2r <= 0; acc2i <= 0;
      y1i <= 0; y1q <= 0; y2i <= 0; y2q <= 0; lpi <= 0; lpq <= 0; bpi <= 0; bpq <= 0;
      lin <= 0; par <= 0; i_o <= 0; q_o <= 0; done <= 0; lin_n <= 0; par_n <= 0;
    end else begin
      done <= 0;
      if (act) case (s)
        5'd0: begin                                        // demod
          a1 <= {x_in[24], x_in}; a2 <= {{7{nx_c0[17]}}, nx_c0};
          b1 <= {x_in[24], x_in}; b2 <= {{7{nx_s0_neg[17]}}, nx_s0_neg};
        end
        5'd3: begin                                        // d; notch 1
          di <= dI_w[24:0]; dq <= dQ_w[24:0];
          // d fits 25 bits (|x| < 2^24, |cos| < 2^17): subtract at 27 bits
          n1i <= sat25($signed(dI_w[24:0]) - c1i); n1q <= sat25($signed(dQ_w[24:0]) - c1q);
        end
        5'd4: begin n2i <= sat25(n1i - c2i); n2q <= sat25(n1q - c2q); end   // notch 2
        5'd5: if (svf) begin                               // hp = u - lp - q bp
                hpi <= sat26(n2i - lpi_h - qbpi); hpq <= sat26(n2q - lpq_h - qbpq);
              end else begin                               // low-pass 1
                a1 <= ext(n2i) - ext(y1i_h); a2 <= k1;
                b1 <= ext(n2q) - ext(y1q_h); b2 <= k1;
              end
        5'd6: if (svf) begin a1 <= hpi; a2 <= k1; b1 <= hpq; b2 <= k1; end   // f hp
        5'd7: if (NOTCH) begin a1 <= ext(di); a2 <= z1r; b1 <= ext(dq); b2 <= z1i; end   // z1 d: dI z1r, dQ z1i
        5'd8: begin                                        // z1 d: dQ z1r, dI z1i; low-pass 1 done
          if (NOTCH) begin a1 <= ext(dq); a2 <= z1r; b1 <= ext(di); b2 <= z1i; end
          if (!svf) begin y1i <= y1i + pa[49:0]; y1q <= y1q + pb[49:0]; end
        end
        5'd9: if (svf) begin bpi <= bpi + pa[49:0]; bpq <= bpq + pb[49:0]; end   // bp += f hp
              else begin                                   // low-pass 2
                a1 <= ext(y1i_h) - ext(y2i_h); a2 <= k2;
                b1 <= ext(y1q_h) - ext(y2q_h); b2 <= k2;
              end
        5'd10: begin
          if (NOTCH) acc1r <= pa[50:0] - pb[50:0];                     // z1r dI - z1i dQ
          if (svf) begin a1 <= bpi_h; a2 <= k1; b1 <= bpq_h; b2 <= k1; end   // f bp
        end
        5'd11: begin
          if (NOTCH) acc1i <= pa[50:0] + pb[50:0];                     // z1r dQ + z1i dI
          if (svf) begin a1 <= bpi_h; a2 <= k2; b1 <= bpq_h; b2 <= k2; end   // q bp
        end
        5'd12: begin
          if (!svf) begin y2i <= y2i + pa[49:0]; y2q <= y2q + pb[49:0]; end
          if (NOTCH) begin a1 <= ext(n1i); a2 <= w1r; b1 <= ext(n1q); b2 <= w1i; end   // w1 n1: n1I w1r, n1Q w1i
        end
        5'd13: begin                                       // output; remod; lp += f bp
          ui <= outi; uq <= outq; i_o <= outi; q_o <= outq;
          a1 <= ext(outi); a2 <= {{7{c1[17]}}, c1};
          b1 <= ext(outq); b2 <= {{7{s1[17]}}, s1};
          if (svf) begin lpi <= lpi + pa[49:0]; lpq <= lpq + pb[49:0]; end
        end
        5'd14: begin                                       // uI^2, uQ^2; qbp
          a1 <= ext(ui); a2 <= ui; b1 <= ext(uq); b2 <= uq;
          if (svf) begin qbpi <= sat26(pa >>> 23); qbpq <= sat26(pb >>> 23); end
        end
        5'd15: begin
          a1 <= ext(ui); a2 <= uq;                         // uI uQ
          if (NOTCH) acc1r <= acc1r - pa[50:0] + pb[50:0];             // - (w1r n1I - w1i n1Q)
        end
        5'd16: begin
          r <= sat25((pa - pb) >>> 16);
          if (NOTCH) begin a1 <= ext(n1q); a2 <= w1r; b1 <= ext(n1i); b2 <= w1i; end   // w1 n1: n1Q w1r, n1I w1i
        end
        5'd17: begin a1 <= {r[24], r}; a2 <= lgain; e_re <= sat25((pa - pb) >>> 21); end   // gain
        5'd18: begin
          e_im <= sat25(pa >>> 20);
          if (NOTCH) begin a1 <= ext(n1i); a2 <= z2r; b1 <= ext(n1q); b2 <= z2i; end   // z2 n1: n1I z2r, n1Q z2i
        end
        5'd19: begin
          a1 <= {e_re[24], e_re}; a2 <= {{7{c2[17]}}, c2};                   // param remod
          b1 <= {e_im[24], e_im}; b2 <= {{7{s2[17]}}, s2};
          if (NOTCH) acc1i <= acc1i - pa[50:0] - pb[50:0];             // - (w1r n1Q + w1i n1I)
        end
        5'd20: begin
          lin_n <= pa >>> lshift;                          // linear output: the shift (clamp at 21)
          if (NOTCH) begin
            c1i <= sat26(acc1r >>> 23); c1q <= sat26(acc1i >>> 23);         // notch 1, next sample
            a1 <= ext(n1q); a2 <= z2r; b1 <= ext(n1i); b2 <= z2i;            // z2 n1: n1Q z2r, n1I z2i
          end
        end
        5'd21: begin
          lin <= (lin_n > $signed({20'd0, llim})) ? $signed({1'b0, llim}) :          // linear: the clamp
                 (lin_n < -$signed({20'd0, llim})) ? -$signed({1'b0, llim}) : lin_n[31:0];
          if (NOTCH) begin
            acc2r <= pa[50:0] - pb[50:0];                                  // z2r n1I - z2i n1Q
            a1 <= ext(n2i); a2 <= w2r; b1 <= ext(n2q); b2 <= w2i;            // w2 n2: n2I w2r, n2Q w2i
          end
        end
        5'd22: begin
          pr <= sat25((pa - pb) >>> 19);
          if (NOTCH) begin a1 <= ext(n2q); a2 <= w2r; b1 <= ext(n2i); b2 <= w2i; end   // w2 n2: n2Q w2r, n2I w2i
        end
        5'd23: begin a1 <= {pr[24], pr}; a2 <= pgain; if (NOTCH) acc2i <= pa[50:0] + pb[50:0]; end   // pgain; z2r n1Q + z2i n1I
        5'd24: if (NOTCH) acc2r <= acc2r - pa[50:0] + pb[50:0];                   // - (w2r n2I - w2i n2Q)
        5'd25: if (NOTCH) acc2i <= acc2i - pa[50:0] - pb[50:0];                   // - (w2r n2Q + w2i n2I)
        5'd26: begin
          par_n <= pa >>> pshift;                          // parametric output: the shift (clamp at 27)
          if (NOTCH) begin c2i <= sat26(acc2r >>> 23); c2q <= sat26(acc2i >>> 23); end   // notch 2, next sample
        end
        5'd27: par <= (par_n > $signed({20'd0, plim})) ? $signed({1'b0, plim}) :
                      (par_n < -$signed({20'd0, plim})) ? -$signed({1'b0, plim}) : par_n[31:0];
        5'd28: done <= 1;
        default: ;
      endcase
    end
endmodule
