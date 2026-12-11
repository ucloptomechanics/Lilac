// sfifo.v -- synchronous first-word-fall-through FIFO (distributed RAM).
`timescale 1ns/1ps
module sfifo #(
  parameter W = 64,
  parameter A = 7                    // depth 2^A
)(
  input  wire         clk,
  input  wire         clr,           // empties the FIFO
  input  wire         push,
  input  wire [W-1:0] din,
  input  wire         pop,
  output wire [W-1:0] dout,          // head, valid when level > 0
  output reg  [A:0]   level,
  output wire         full
);
  (* ram_style = "distributed" *) reg [W-1:0] mem [0:(1<<A)-1];
  reg [A-1:0] wp, rp;
  assign dout = mem[rp];
  assign full = level[A];
  wire do_push = push && !full;
  wire do_pop  = pop && (level != 0);
  always @(posedge clk) begin
    if (do_push) mem[wp] <= din;
    if (clr) begin
      wp <= 0; rp <= 0; level <= 0;
    end else begin
      if (do_push) wp <= wp + 1'b1;
      if (do_pop)  rp <= rp + 1'b1;
      level <= level + do_push - do_pop;
    end
  end
endmodule
