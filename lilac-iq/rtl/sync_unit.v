// sync_unit.v -- shared pulse train between boards (stage 3b, without a
// shared clock).
//
// The primary board sends a pulse every `period` clocks on E1 pin 4 (DIO0_N):
// normally `width` clocks long; when a capture start is requested (`mark_req`,
// i.e. its capture is armed) the next pulse is `mark` clocks long instead.
// Secondary boards receive the pulses on E1 pin 3 (DIO0_P).
//
// Every board, primary or secondary, then:
//  * measures its own clock against the pulse train: `edges` intervals and
//    `ticks` own clocks between the first and the latest rising edge since
//    `meas_reset`. The primary's period is exact in its own clock, so a
//    secondary's clock rate relative to the primary is ticks / (edges * period).
//  * gives `marker` (one clock) at the falling edge of a long pulse, on which
//    armed captures start. A secondary recognises a pulse as long if it lasts
//    more than mark/2 clocks of its own clock.
//
// The external input is asynchronous: it passes three flip-flops, so a
// secondary sees each edge 3 to 4 clocks (24 to 32 ns) after it arrives.
`timescale 1ns/1ps
module sync_unit (
  input  wire        clk,
  input  wire        rst,
  input  wire        trig_in,         // DIO0_P, asynchronous
  input  wire        primary,         // generate the pulse train
  input  wire        out_en,          // drive DIO0_N
  input  wire [31:0] period,          // clocks between rising edges (primary)
  input  wire [15:0] width,           // normal pulse, clocks
  input  wire [15:0] mark,            // start-marker pulse, clocks
  input  wire        mark_req,        // primary: make the next pulse a marker
  input  wire        meas_reset,      // strobe: restart the measurement
  output reg         trig_o,          // to DIO0_N
  output wire        trig_oe,
  output wire        rise,            // one clock at each rising edge (selected source)
  output wire        marker,          // one clock at the end of a marker pulse
  output reg  [31:0] edges,           // intervals measured since meas_reset
  output reg  [63:0] ticks,           // own clocks from the first to the latest edge
  output wire        alive            // an edge within the last 2 periods
);
  assign trig_oe = primary && out_en;

  // ---------------- primary: pulse generator ----------------
  reg [31:0] cnt;
  reg        cur_mark, gen_rise, gen_mark;
  reg [15:0] cur_w;
  always @(posedge clk)
    if (rst || !primary) begin
      cnt <= 0; cur_mark <= 0; cur_w <= 0; trig_o <= 0; gen_rise <= 0; gen_mark <= 0;
    end else begin
      gen_rise <= 1'b0;
      gen_mark <= 1'b0;
      if (cnt >= period - 32'd1) begin
        cnt <= 0;
      end else begin
        cnt <= cnt + 32'd1;
      end
      if (cnt == 32'd0) begin                // a new pulse starts
        cur_mark <= mark_req;
        cur_w    <= mark_req ? mark : width;
        trig_o   <= out_en;
        gen_rise <= 1'b1;
      end else if (cnt == {16'd0, cur_w}) begin
        trig_o   <= 1'b0;
        gen_mark <= cur_mark;                // falling edge of a marker
      end
    end

  // ---------------- secondary: input edges and pulse length ----------------
  reg  [2:0] s;
  reg [15:0] hi;
  reg        ext_rise, ext_mark;
  always @(posedge clk)
    if (rst) begin
      s <= 0; hi <= 0; ext_rise <= 0; ext_mark <= 0;
    end else begin
      s        <= {s[1:0], trig_in};
      ext_rise <= s[1] && !s[2];
      ext_mark <= !s[1] && s[2] && (hi > {1'b0, mark[15:1]});
      if (s[1]) hi <= (hi == 16'hFFFF) ? hi : hi + 16'd1;
      else      hi <= 0;
    end

  assign rise   = primary ? gen_rise : ext_rise;
  assign marker = primary ? gen_mark : ext_mark;

  // ---------------- clock comparison ----------------
  reg        run;
  reg [63:0] tc;
  reg [31:0] since;                          // clocks since the last edge
  always @(posedge clk)
    if (rst || meas_reset) begin
      run <= 0; tc <= 0; edges <= 0; ticks <= 0;
    end else begin
      if (run) tc <= tc + 64'd1;
      if (rise) begin
        if (!run) begin
          run <= 1'b1; tc <= 64'd1;
        end else begin
          edges <= edges + 32'd1;
          ticks <= tc;
        end
      end
    end
  always @(posedge clk)
    if (rst)       since <= 32'hFFFFFFFF;
    else if (rise) since <= 0;
    else if (since != 32'hFFFFFFFF) since <= since + 32'd1;
  assign alive = since < {period[30:0], 1'b0};
endmodule
