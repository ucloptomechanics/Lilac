"""levfb register map (byte offsets from the core's base, 0x40300000)."""
ID, ID_VALUE = 0x000, 0x4C460001        # "LF": levfb; bottom half: the register map's revision (raise it when registers change: board/updater.py)
CTRL = 0x004            # bit0 mode (0 direct, 1 IQ), bit1 outputs on, bit2 test tone runs free (does not restart
                        # with each capture; ignored by bitstreams before 11 Dec 2026), bit8 commit coefficients (strobe)
A0 = 0x008              # IQ amplitude, Q1.15 (32768 = full scale)
PHASE0 = 0x00C          # IQ phase offset, 2^32 = one turn
DC1, DC2 = 0x010, 0x014 # direct-mode DC levels, DAC LSB (signed 14 bit)
TT_FW, TT_AMP = 0x018, 0x01C   # test tone: frequency word; amplitude, fraction * 2^24 (of full scale / half a turn)
M11, M12, M21, M22 = 0x020, 0x024, 0x028, 0x02C   # IQ 2x2 correction, Q2.16
OFF_I, OFF_Q = 0x030, 0x034
LIM1, LIM2 = 0x038, 0x03C   # output limits, DAC LSB (signed 14 bit): [13:0] lowest, [29:16] highest (reset: full range);
                            # bitstreams with them set NCH_REG bit 10 (before 11 Dec 2026: no limits)
S1, S2 = 0x040, 0x044   # mixer sums now (read), Q1.31
CH_BASE, CH_STRIDE = 0x100, 0x040
CH_CFG, CH_LGAIN, CH_LSHIFT, CH_LLIM = 0x00, 0x04, 0x08, 0x0C    # CFG: bit0 input (IN2), [6:4] lsel, [10:8] asel, [14:12] bsel
CH_PGAIN, CH_PSHIFT, CH_PLIM = 0x10, 0x14, 0x18
CH_W1L, CH_W1P, CH_W2L, CH_W2P = 0x20, 0x24, 0x28, 0x2C          # mixer weights, Q2.16
CH_LIN, CH_PAR, CH_MON = 0x30, 0x34, 0x38                         # read
COEF_BASE = 0x400       # channel k, section s, coefficient i (b0 b1 b2 a1 a2): 0x400 + 0x100 k + 0x40 s + 8 i (+4 high)
NCH, NSEC = 5, 4
NCH_MAX = 6             # the most channels the software takes from a bitstream (a 6-channel Z20 build)
NCH_REG = 0x0FC         # read: [3:0] channels in this bitstream; bitstreams before 11 Dec 2026 read 0 (= 5)


def ch(k, off):
    return CH_BASE + CH_STRIDE * k + off


def coef(k, s, i):
    return COEF_BASE + 0x100 * k + 0x40 * s + 8 * i


def weight_word(w: float) -> int:
    v = round(w * 65536)
    if not -(1 << 17) <= v < (1 << 17):
        raise ValueError("weight out of range (|w| < 2)")
    return v & 0x3FFFF


def freq_word(f: float) -> int:
    return round(f / 125e6 * 2 ** 32) & 0xFFFFFFFF

# capture and sync: the same offsets and meanings as pictrap_fpga's arm_core
CAP_BASE, CAP_NFAST, CAP_NSTREAM, CAP_DEC, CAP_SHIFT = 0x0C0, 0x0C4, 0x0C8, 0x0CC, 0x0D0
CAP_CTRL, CAP_STATUS = 0x0D4, 0x0D8          # CTRL: bit0 start, bit1 arm (start on the next sync marker), bit2 abort
CAP_FAST_CNT, CAP_STREAM_CNT = 0x0DC, 0x0E0
CAP_SYNC_EDGES, CAP_SYNC_TICKS = 0x0E4, 0x0E8
CAP_SRC = 0x0F0      # [1:0] fast trace a, [3:2] fast trace b (0 IN1, 1 IN2, 2 OUT1, 3 OUT2);
                     # [6:4] channel A, [10:8] channel B of the stream words
STR_DEC = 0x0F4      # channel samples per stream sample (78: 50 kS/s)
SYNC_CTRL, SYNC_PERIOD, SYNC_WIDTH, SYNC_MARK = 0x320, 0x324, 0x328, 0x32C
SYNC_EDGES, SYNC_TICKS, SYNC_STATUS = 0x330, 0x334, 0x33C
# stream words per sample (8 x 32 bit): lin_A >> 8, par_A >> 8, lin_B >> 8, par_B >> 8,
# S1, count, mon_A (decimated input of channel A), {S2[31:8], flags}
