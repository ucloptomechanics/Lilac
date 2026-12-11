# levfbIQ: feedback for levitated particles on a Red Pitaya, with IQ channels

This is levfb's design (below) with one change: each channel's four biquad sections
are replaced by the IQ engine described in the README and in `rtl/iq_engine.v`. The
input window, mixer, outputs, capture, sync and calibration are unchanged; the
calibration's fixed delay is 83 clocks (`ADC_TO_SUM_CLOCKS`). Sections below that speak
of biquads, sections or coefficient banks describe levfb, not this fork.

# levfb: feedback for levitated particles on a Red Pitaya

A general detection and feedback controller for one or two detectors and up to
five motional modes: linear (velocity) feedback and parametric feedback, on an
AOM (IQ drive) or directly on actuators (electrodes, an RF or laser driver's
amplitude input). It borrows the proven blocks of the PIC trap arm boards
(pictrap_fpga) but has no phase locks, dither or demodulators.

## Signal path

```
IN1 ─┐                      per channel (5)
IN2 ─┴─> select ─> decimate (sum of 32: 3.906 MS/s) ─> biquad cascade (4 sections; every
                                                      section's output is a "tap")
     linear:     tap L ─────────────────────────────> gain, limit ─> lin_k
     parametric: tap A x tap B (band-passed, and 90-degree all-pass) ─> gain, limit ─> par_k

mode IQ:     theta = sum lin_k (+ test tone);  A = A0 (1 + sum par_k);  I, Q as pictrap
mode direct: OUT1 = sum (w1L_k lin_k + w1P_k par_k) + dc1 (+ test tone)
             OUT2 = sum (w2L_k lin_k + w2P_k par_k) + dc2
```

* Channels run at 125 MHz / 32 = 3.906 MS/s. Each channel is one
  `chan_engine.v`: two 35x25 multipliers compute its four biquad sections in
  turn (3 issue cycles per section, overlapped), then its linear gain, the
  parametric product and its gain, all within 22 of the 32 clocks of a
  sample. Coefficients sit in small RAMs with two banks (writes go to the
  idle bank, commit swaps them). This is what lets five channels fit the
  Zynq 7010 (80 DSP blocks) as well as the 7020: 4 to 8 DSP blocks per
  channel. (`bq_engine.v`, an earlier five-multiplier version, is kept for
  reference; it would need 10 per channel.)
* Phase for linear feedback: a first-order all-pass (`phase_shift(f0, phi)`,
  any phase from 0 to -180 degrees, a negative gain for the rest), not coarse
  sample delays. The 90-degree copy for parametric feedback: a first-order
  all-pass with exactly -90 degrees at f0 (`allpass90`); the product of the
  band-passed signal and this copy is a tone at 2 f0 with no mean.
* Latency from input to outputs: under 1 us, fixed.
* The decimator is a boxcar (sum of 32): trap frequencies are far below its
  first null at 3.9 MHz; the analogue front end should low-pass at 1-2 MHz.

## Resources (Zynq 7010: 80 DSP, 17,600 LUT, 35,200 FF, 60 BRAM)

Per channel, from a Yosys synthesis for the 7-series (an upper bound; Vivado
packs 35x25 products into fewer DSP blocks): at most 8 DSP blocks (likely 4),
about 960 flip-flops, 12 distributed RAMs for the coefficients; about 800 to
1,200 LUTs by structure (the two 60-bit variable shifts of the gain outputs
are the largest part, and can be narrowed if space runs short). Five
channels: at most 40 DSP, about 5,000 FF and 4,000 to 6,000 LUT, leaving
room for the output stage, capture and Red Pitaya's base logic. The build
should leave out Red Pitaya's oscilloscope, generator and PID blocks, which
this project replaces.

## Also on the board (from pictrap_fpga)

Test tone (restarted at each capture start), gap-free capture of IN1, IN2 and
channel outputs with armed start and the sync pulse train between boards,
slow inputs, a board server and page (control, live spectrum with peak picking
for the channel frequencies, feedback table), a demo board and a Python driver.

## Python side

Filter design (band-pass, all-pass for a given phase at f0, notches), a
simulated particle (one or two detectors, up to five modes, linear and
parametric feedback, electrode or optical actuation), thermal calibration of
each mode (as pictrap's Stage 5), and loop-delay measurement with gain and
phase set for damping (as pictrap's Stage 7).

## Build order

1. `chan_engine.v`: cascade and outputs on two multipliers, bit-exact against
   the model (done).
2. One channel (`fb_channel.v`): input select, decimator, engine.
3. The core (`fb_core.v`): five channels, output modes, test tone, capture,
   registers; Red Pitaya integration.
4. Board software, simulation, calibration, page.
