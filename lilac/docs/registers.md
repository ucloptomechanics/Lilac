# levfb registers

Byte offsets from the core's base address (0x40300000 in the Red Pitaya
build). `model/levfb_regs.py` has the same map for the software.

| Offset | Name | R/W | Meaning |
| --- | --- | --- | --- |
| 0x000 | ID | R | 0x4C460001 ("LF", version 1) |
| 0x004 | CTRL | R/W | bit0 mode (0 direct, 1 IQ), bit1 outputs on; bit8 commit all channels' coefficients (strobe) |
| 0x008 | A0 | R/W | IQ amplitude, Q1.15 (32768 = full scale) |
| 0x00C | PHASE0 | R/W | IQ phase offset, 2^32 = one turn |
| 0x010, 0x014 | DC1, DC2 | R/W | direct-mode DC levels, DAC LSB (signed 14 bit) |
| 0x018, 0x01C | TT_FW, TT_AMP | R/W | test tone: frequency word (f x 2^32 / 125 MHz); amplitude x 2^24 as a fraction of full scale (direct, on OUT1) or of half a turn (IQ, on the phase) |
| 0x020-0x02C | M11 M12 M21 M22 | R/W | IQ 2x2 correction, Q2.16 |
| 0x030, 0x034 | OFF_I, OFF_Q | R/W | IQ output offsets |
| 0x040, 0x044 | S1, S2 | R | mixer sums now, Q1.31 |
| 0x100 + 0x40 k | channel k (0..4) | | |
| +0x00 | CFG | R/W | bit0 input (0 IN1, 1 IN2); [6:4] linear tap; [10:8], [14:12] the two taps multiplied for parametric feedback |
| +0x04, +0x08, +0x0C | LGAIN, LSHIFT, LLIM | R/W | linear: lin = clamp(tap x LGAIN >>> LSHIFT, +-LLIM) |
| +0x10, +0x14, +0x18 | PGAIN, PSHIFT, PLIM | R/W | parametric: p = sat25(tapA x tapB >>> 24); par = clamp(p x PGAIN >>> PSHIFT, +-PLIM) |
| +0x20 .. +0x2C | W1L W1P W2L W2P | R/W | mixer weights, Q2.16: S1 += W1L lin + W1P par, S2 += W2L lin + W2P par |
| +0x30, +0x34, +0x38 | LIN, PAR, MON | R | outputs now (Q1.31), decimated input |
| 0x400 + 0x100 k + 0x40 s + 8 i | coefficients | W | channel k, section s (0..3), coefficient i (b0 b1 b2 a1 a2), Q3.31: low word, then high bits (+4); write every coefficient of the channels you change, then commit: only channels written since their last commit take new coefficients, the others are untouched |

| 0x0C0-0x0EC | capture | | as pictrap_fpga: CAP_BASE, CAP_NFAST, CAP_NSTREAM, CAP_DEC, CAP_SHIFT, CAP_CTRL (bit0 start, bit1 arm on the next sync marker, bit2 abort), CAP_STATUS, counts, sync comparison |
| 0x0F0 | CAP_SRC | R/W | [1:0] fast trace a, [3:2] fast trace b (0 IN1, 1 IN2, 2 OUT1, 3 OUT2); [6:4] channel A, [10:8] channel B of the stream words |
| 0x0F4 | STR_DEC | R/W | channel samples per stream sample (78: 50 kS/s) |
| 0x320-0x33C | sync | | as pictrap_fpga: SYNC_CTRL, PERIOD, WIDTH, MARK, EDGES, TICKS, STATUS |

Stream words (8 x 32 bit per sample, after the fast traces): lin_A >> 8,
par_A >> 8, lin_B >> 8, par_B >> 8, S1, sample count, the decimated input of
channel A, S2 (top 24 bits) with flags. A capture start restarts the test tone
and the stream counter.

Taps: 0 = the decimated input (ADC LSB x 1024), s = the output of section s-1.
