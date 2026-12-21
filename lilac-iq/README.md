# Lilac IQ

**Lilac IQ** (Live Interface for Levitation and Active Cooling) — formerly `levfbIQ`. The program's files, folders, service and FPGA ID keep the old name for now (`/root/levfbiq`, service `levfbiq`).

## levfbIQ

A fork of levfb in which each channel isolates its mode with an **IQ filter** instead of
biquad sections: the input is demodulated at the channel's frequency f0 into a complex
envelope I + iQ, filtered there and remodulated with the phase you set. Everything else
(inputs, mixer, outputs, test tone, capture, sync, calibration, page) is levfb's, so the
two can be compared on the same board. FPGA ID 0x4C510001 ("LQ"); levfb is 0x4C460001.

## The IQ channel (`rtl/iq_engine.v`, inside `iq_channel.v`)

- demodulation at f0 (32-bit phase, 0.9 mHz steps);
- up to two **envelope notches**, each removing one neighbouring mode on its own side of f0;
- a low-pass on the envelope: **one** or **two** first-order stages, or a second-order
  **Butterworth** or **Bessel** (state-variable form, accurate at low corner frequencies);
- remodulation at phase phi: the driver solves phi and the gain so that the response at
  f0 is exactly as set (the channel is a linear filter, H(f) = C(f - f0) e^(i phi) +
  conj(C(-f - f0)) e^(-i phi); the second term matters only for wide bands);
- linear output (gain, limit) and a parametric drive at 2 f0 from I^2 - Q^2 and 2IQ, with
  its own phase psi (default -90 degrees, the cooling phase, independent of the linear phase);
- I and Q readable live and streamable through capture (CAP_SRC bit 12).

Two time-shared multipliers per channel; ADC to output 83 clocks (664 ns), whatever the
options (levfb: 77). All of it is bit-exact against `model/levfb_model.py` (IqEngine) in
the tests (`tb/test_iq_channel.py`: one and two stages, Butterworth, Bessel, notches, limits).

## Build and deploy (Windows)

```
cd C:\Users\<you>\levfbIQ\redpitaya
build_windows.bat C:\Users\<you>\RedPitaya-FPGA Z10        (or Z20; add 3 for a 3-channel build)
deploy.bat <board> "" C:\Users\<you>\RedPitaya-FPGA\prj\levfbIQ_Z10\out\red_pitaya.bin
```

Build options (third and fourth arguments): channels `5` or `3`; features `full` (notches
and the Butterworth/Bessel low-pass), `lean` (one or two stages only) or `nonotch` (the
Butterworth/Bessel low-pass, no notches). Projects: `prj\levfbIQ_Z10`, `..._3ch`, `..._lean`,
`..._3ch_lean` and so on; delete a project folder to rebuild it from changed sources.
The board reports what it was built with (register 0x0FC), and the driver and page follow.

Fitting the Zynq 7010 (17,600 LUTs). Five full channels needed 22,515 LUTs in Vivado (the
first build, before the saturation logic was slimmed). Per channel (Yosys): full 3,700 LUTs,
nonotch 2,500, lean 1,950 (a levfb channel: 2,700). Estimates for the 7010, to be confirmed
by Vivado:

| Build | Estimated LUT use |
| --- | --- |
| 5 channels, full | about 120 %: does not fit |
| 3 channels, full | about 78 % |
| 5 channels, nonotch | about 86 % (timing may be tight) |
| 5 channels, lean | about 70 % |

The Zynq 7020 (53,200 LUTs) takes five full channels. On the board it installs into /root/levfbiq as
the service `levfbiq`; installing levfb or levfbIQ disables the other. The board reports
its channel count (register 0x0FC), and the driver, server and page follow it.

---

# levfb (the original, for reference)

Detection and feedback for levitated particles on a Red Pitaya STEMlab 125-14,
Zynq 7010 or 7020: one or two detectors, up to five modes, linear and parametric
feedback, on an AOM (IQ drive) or directly on actuators (electrodes, an RF or
laser driver's amplitude input). A sister project of pictrap_fpga, from which
it borrows the capture, sync, test tone, board server and calibration methods.
See `docs/design.md`.

## Status

| Step | | |
| --- | --- | --- |
| 1 | `chan_engine.v`: a channel's biquad cascade, linear and parametric outputs on two multipliers (fits the 7010) | done: bit-exact against the model, outputs in 22 clocks, clamps |
| 2 | `fb_channel.v`: input select (IN1/IN2), decimation, engine | done: bit-exact on both inputs |
| 3 | `fb_core.v`: five channels, mixer, direct and IQ outputs, test tone, registers | done: mixer bit-exact, outputs, IQ phase and amplitude, tone |
| 4 | capture (IN1/IN2/OUT1/OUT2 traces, channel-output streams), sync, Red Pitaya builds for the 7010 and 7020 | done: capture exact in simulation; fits the Z7010 (75 % of LUTs, 49 % of DSP); both chips meet timing (Z20 +0.113 ns, Z7010 +0.034 ns) |
| 5a | board driver (`board/levfb_board.py`): outputs, channels in physical units (linear gain per LSB, any phase, parametric gain per LSB^2), routing, capture | done: its register writes replayed into the simulated core give the set gain (0.2995 vs 0.3), phase (-60.00 deg), OUT1 level and parametric gain (0.0798 vs 0.08) |
| 5b | board server and page (`board/levfb_server.py`, `levfb.html`), demo with a simulated particle (`board/sim.py`) | done: on the demo, a peak picked from the live spectrum and linear feedback lowered that mode by 12 dB |
| 6 | calibration (`board/calibrate.py`, page card): thermal sensitivity per mode, the actuator loop with the test tone, phase and gain set for damping; deployment (`redpitaya/deploy.bat`, `board/install_board.sh`) | done on the demo: sensitivity within 3 %, loop within 3 %, damping phase found (-56 deg; a manual scan gave -60), x cooled from 295 to 67 K with 4x gas damping; deployment scripts not yet run on a board |
| 4 | board software, simulation, calibration, page | |

## Driver example (on the board)

```python
from levfb_board import LevfbBoard
b = LevfbBoard()
b.set_mode("direct"); b.outputs(True)
b.configure_channel(0, f0=120e3, input=1, linear_gain=2e-4, phase_deg=-90)   # x: velocity feedback
b.configure_channel(1, f0=35e3, input=1, parametric_gain=-5e-8)              # z: parametric
b.route(0, lin=(1.0, 0.0))      # linear x to OUT1 (electrodes)
b.route(1, par=(0.0, 1.0))      # parametric z to OUT2 (a driver's amplitude input)
b.commit()
```

Processing delay from the centre of a 32-sample input window to the channel
outputs: 39.5 clocks (316 ns), fixed; the loop delay that matters also includes
the converters and actuators, which the calibration measures with the test tone.

## Peak tracking and follow (1 December 2026)

* Every labelled peak on the shown input is tracked, applied or not; a label moves only
  with its own peak (it goes elsewhere only when you type an f0 or assign a peak).
* Tracking uses a lightly smoothed spectrum (5 bins), takes the clear local peak NEAREST
  the label within +-min(bandwidth/4, 1 % of f), never one nearer another label, and
  moves the label half-way per spectrum: a strong neighbour's skirt or a noisy spectrum
  cannot pull it.
* Follow retunes a running channel when its label is more than the threshold from f0,
  at most once per 2 s and at most one bandwidth from the frequency you last set; the
  server refuses follow for a channel that is off (another window may have switched it
  off). A strongly cooled, in-loop peak is hard to locate, and feedback away from the
  damping phase shifts the mode: follow stops and warns rather than chase that.
* Demo: `POST /api/demo {"mode": 0, "f": 121000}` moves a simulated mode, to try tracking
  and follow without hardware.

## 1.7.1: connections kept open; the frame's timings on a click (21 December 2026)

- The board now keeps each browser's connection open between requests (HTTP/1.1): every live
  frame and every sync (the page asking for the board's state, every 1.5 s) used to open a new
  connection, on https with a whole TLS handshake (an RSA signature) on the board's processor.
  Headers and body leave together (no 40 ms wait per request); an idle connection closes after a
  minute. A request's body is read before the login check, so a refused one cannot upset the next.
- **Click the frame rate** for each frame's timings over the last 10 s (median and worst): acquire
  (and how much of it is the signal), compute on the board, transfer, draw in the browser, the
  frame rate's range, frames with a sync in them against those without, and the last sync's times
  (on the board, the request, the page). The hover text could not be read while the rate changed.

## 1.7.0: level cursors, the time trace's own axes, harmonics and sidebands (21 December 2026)

- **Level cursors**: Shift + click places a horizontal cursor (two per plot) on the spectrum and on
  the time trace; drag to move, double-click (or ✕) to remove. The Cursors table gives their levels
  and the second relative to the first (dB on the spectrum, V on the trace).
- **The time trace**: a click places a time cursor (t1, t2: the time between them and its
  inverse); drag it to pan, the wheel zooms its time about the pointer (Shift + wheel its level),
  double-click gives both back to auto. **Axes** has a *Time trace* row: the time and level shown
  (or auto) and *remove the mean (AC)*, kept with the page's other settings.
- **Harmonics and sidebands**: Find peaks marks a peak at twice or three times a labelled mode's
  frequency (2x, 3x), or at the sum or difference of two (x+z, z−x), in the list and over the plot:
  a nonlinearity, not a mode (as ptcam). Where several fit, all are given (2x / z−x).
- With the trace and spectrum both shown in a short window the trace no longer spills under the
  spectrum (where it was partly hidden and the spectrum took its clicks).

## 1.6.0: tracking, sweeps about each phase, other pages, plot fixes (21 December 2026)

- **Peak tracking** (Track labelled peaks, and Follow): each label predicts where its peak should be
  from how it has been moving, takes the clear peak nearest that (at least 30 % of its own height, so
  a stronger neighbour cannot take it over), and refines it by the centroid of its power above the
  floor; it tracks the mean of the last 3 spectra (the full average lags and smears a moving peak).
  A peak far from the prediction is believed only after three spectra; after three with no clear
  peak it looks wider. In `tools/track_sim.mjs` (drifting, wandering, weak, narrow and crowded
  peaks, 12 runs each) the tracker before lost the peak in 43 of 192 runs, this one in 12, all of
  them a 20 Hz-wide peak drifting at 200 Hz/s (both lose that; this one stays within about 160 Hz).
- **Phase sweeps about each channel's phase**: Range *± about the phase* (the default) sweeps each
  channel ± that many degrees about the phase it has when its turn comes, so with several channels
  each is swept about its own; *from – to* gives every channel the same degrees (and asks first
  when several are swept). `POST /api/sweep` takes `relative: true` for this.
- **Other pages**: the plot's bar shows how many other pages are live (*N other pages live: stop*),
  each making the board capture and compute frames of its own; stop stops their live views (they
  say so; Start there resumes). Pages showing the same thing now share frames: one capture serves
  them all (`/api/view?page=…`; programs without it still get a frame of their own).
  `POST /api/viewers {"stop_others": id}`; `GET /api/state` lists the `viewers`.
- **Typing in a channel's boxes**: the board's updates (another page, Follow, the pressure) no
  longer touch the box being typed in, nor move its cursor; a box left unchanged shows the board's
  value again. A reply older than what the page has (an Apply's reload came first) is dropped.
- **Plot**: drag it with the mouse to move along both axes (a click still places a cursor, a
  cursor still drags); a log level axis zoomed within a decade now shows 1-2-5, then every digit,
  then finer labels, so Shift + wheel zooms visibly.

## 1.5.0: one place to save (21 December 2026)

- **Save to** replaces the folder fields: one line, in the Saving panel (was *Saving on the board*)
  and in the Sweep panel's More, says where sweeps and recordings go. **Change…** opens a window
  listing the connected network shares (the RDSS), the USB drives in the board (Mount and Eject
  are there too) and this computer; choose one, then a folder in it (or make one), and
  **Save here**. Each sweep or recording gets its own folder inside, as before.
- Sweeps save to the RDSS from the Sweep panel: tick **save sweeps** with Save to on a share or a
  USB drive and the board writes them (the page need not stay open); with Save to on this
  computer the page writes them, as before (Chrome and Edge into the folder, other browsers a .zip).
  The separate *save sweeps there* box in the old board panel is gone.
- Gone: the drive's *Folder on it* field and its Browse, the network share's *Folder (optional)*
  and the sweep's *Folder on this computer*. Recordings need a share or a USB drive: with Save to on
  this computer, Record opens the window to choose one.
- `POST /api/mkdir {"path": …}` makes a folder on a mounted drive or a connected share (never the SD
  card), for the window's Make folder.

## 1.4.1: faster live view of two signals (16 December 2026)

- Two inputs or outputs shown together (IN1 and IN2, say) now record the next capture while the
  last is computed and sent, as one signal already did: a frame costs the longer of the two
  rather than their sum. In a test with 67 ms captures and 40 ms of other work per frame, two
  signals went from 9 to 14 frames/s (the capture alone allows 15). A sweep still takes the
  capture as soon as it needs it.
- `board/test_live_rate.py` checks this with registers whose capture takes real time.

## 1.4.0: phones and tablets (15 December 2026)

- Below 1100 px wide (tablets in portrait) the plot and the channel table come first, full width,
  with the two columns of panels side by side below; below 600 px (phones) everything is in one
  column (plot, channels, the right column's panels, then the left's), each mode as a card, and
  the views, Appearance, Tour, Quiet, Sync and Shut down move under a ☰ menu. No sideways
  scrolling at any width.
- On touch screens buttons and fields are at least 34 to 40 px tall, text in fields is 16 px (no
  zooming in on a tap in iOS), and on the plot a pinch zooms the frequency axis, a sideways drag
  pans it and a double-tap returns it to auto; one finger still scrolls the page.
- With a mouse, the wheel over the spectrum zooms the frequency axis about the pointer, Shift +
  wheel zooms the level axis, and a double-click away from a cursor returns both to auto. In a
  narrow window, where the page scrolls, only a trackpad pinch (Ctrl + wheel) zooms.
- Checked in Chrome's iPhone 13 and iPad Pro 11 emulation, portrait and landscape; not yet on a
  real iPhone or iPad in Safari (#2).

## 1.3.0: Operate, Set up and Expert (15 December 2026)

- A switch in the top bar sets how much of the page shows, in this browser only: **Operate** (run a
  trap that is set up: watch, outputs and each mode's feedback on and off, record; gains, labels
  and frequencies show read-only; only the labelled modes are listed), **Set up** (label and tune
  the modes, calibrate, sweep, particle, gas and gauge, saving, updates) and **Expert** (everything,
  as before). Hiding never changes a setting: the board keeps running it. A section that hides
  settings says how many, in orange when one is not at its default; a running sweep stays visible.
- A computer starts in Expert, a phone or tablet in Operate; a phone offers Operate and Set up.
  The tour skips what the level hides. First step of the phone and tablet layout (#2).

## 1.2.0: a spheroid's shape from its spectrum (14 December 2026)

- **Fit shape** (Particle and gas, for a spheroid): measures the translational linewidths along and
  across the held axis and gives the aspect ratio (prolate and oblate) and the size; Use sets them.
  Neighbouring modes are fitted together. Nominal spheres are usually slightly spheroidal: this
  finds out which way, particle by particle (#11).
- A nearly spherical particle now counts as anisotropic (libration allowed) above 0.1 % rather
  than 2 %.

## 1.1.0: particle shapes and materials, and what each peak is (14 December 2026)

- **Shapes**: dumbbell, triangular trimer, rod, prolate and oblate spheroid, cuboid and four- or
  five-sided bipyramid beside the sphere, with their mass, moments of inertia and gas damping for
  each direction and for libration and rotation. **Materials**: diamond, polystyrene, PMMA, YIG and
  NdFeB added, and a custom density. **Alignment**: optical (linear along x or y, or circular),
  held by another field along x, y or z (Paul and magnetic traps), or not aligned; it sets how the
  particle sits, which damping goes with x, y and z, and whether it librates. Spheres are unchanged.
- **Motion** per channel: translation (x, y, z), libration or free rotation. Librations are
  calibrated in radians with the moment of inertia; free rotations have no temperature.
- **Check modes**: a suggested kind of motion for each labelled peak, and a comparison of each
  linewidth with the predicted gas damping, which flags wrong assignments and a wrong pressure or
  particle. Sweeps and recordings save the particle and the kinds of motion.
- Not yet: birefringent materials (their optical torque, and a sphere's libration).

## 1.0.5: the pressure's source, and a gauge that goes away (12 December 2026)

- **The source of every pressure is recorded**: gauge, held or typed, in `pressure.log` (a fifth
  column), the sweep tables and arrays (`pressure_source`), the sweep history, a channel's
  thermal calibration, and the spectrum's Save data (first row). A recording's `.json` names the
  gauge. Columns were only added at the end, so readers of the existing ones are unaffected.
- **A gauge that stops answering no longer falls back silently to the typed value**: its last
  reading is held and shown in orange, with a note to update it by hand; typing a pressure
  replaces it; the gauge takes over again when it answers. Made for taking the gauge off at low
  pressure (it can charge the particle) without changing how anything behaves.
- **Gain follows pressure** carries on from the held or typed pressure while the gauge is away,
  and ramps (10 % per second at most) to the gauge's value when it returns.
- The guide, tour, info texts and tooltips were gone through: the gauge passages, output limits,
  saving, Appearance and the Software panel's bitstream menu are now covered, and two stale
  phrases about the spectrum controls corrected. No FPGA change.

## 1.0.4: the top bar on narrower windows (12 December 2026)

- The accent and trace colours, the plot text size and the line thickness are under **Appearance**
  in the top bar. The bar stays on one row down to about 1040 px wide: the unopened tabs shorten
  (their full names show on hover) before anything wraps. Page only; no FPGA change.

## 1.0.3: more vacuum gauges (12 December 2026)

- **Gauge** in the gas panel now covers Pfeiffer TPG controllers, Pfeiffer Vacuum protocol
  devices, and Edwards TIC, ADC and AGC controllers as well as the InstruTech Hornet, with
  **Gauge no.** for controllers with several gauges. Lilac only ever reads the pressure.
- **Find gauge…** checks the serial adapter and searches for a controller, read-only and only
  among the kinds ticked; see Live pressure below for its safeguards and its limits.
- The search remembers its last successful ports and kinds, refuses when the USB adapter on a
  port has changed until that is confirmed, is locked while a running channel's gain follows
  the live pressure, and never searches for Thyracont or MKS devices.
- Not yet tried on a real controller: the drivers are written from the makers' manuals and
  tested against stand-ins. No FPGA change (bitstreams of 1.0.2 serve).

## 1.0.2: output limits (11 December 2026)

- **Outputs** has **OUT1 lowest / highest** and **OUT2 lowest / highest** (volts, -1 to +1 V): the
  FPGA holds each DAC code inside its range whatever the feedback, the test tone or the DC level
  ask for, e.g. 0 to 1 V for a driver input that takes no negative voltage. In IQ drive they hold
  the I and Q levels. Outputs off is 0 V, as before. The limits are saved and restored with the
  other settings.
- Registers `LIM1`, `LIM2` (0x038, 0x03C: [13:0] lowest, [29:16] highest, DAC LSB; reset to the
  full range). Bitstreams with them set bit 10 of `NCH_REG`; with an older bitstream the page says
  so, and the outputs will not switch on while a limit is set. The FPGA ID is unchanged.
- The limit is one register stage after the output sum, so the loop is 8 ns longer (one clock);
  the calibration's loop step measures it with the rest. **New bitstreams are needed** for the limits.
- Simulated: with OUT1 held to 0 to +0.5 V, every output sample is the limited sum, and the range
  reached is exactly 0 .. 4096 (`tb/test_review.py`, `output_limits`).

## 1.0.1: six channels on the Z20; a start-up fix (11 December 2026)

- **1.0.0 does not start** (`NameError: updater` in the default settings): fixed in 1.0.1. A board
  that installed 1.0.0 rolls itself back after three failed starts.
- **6 channels on the Z20**: `redpitaya\build_windows.bat <RedPitaya-FPGA> Z20 6` builds
  `prj\levfbIQ_Z20_6ch`. The board reports its channel count (register 0x0FC) and the page, settings
  and driver follow it; the register was already there.
  Check the build's timing report before offering it (`make_release.py bitstream ... --hold`, then `offer`).
  Simulated: the sixth channel passes a 100 kHz signal to OUT1 (`tb/test_six_channels.py`).
- Settings saved with a different number of channels are restored for the channels the board has
  (before, a sixth channel's settings on a 5-channel board stopped the whole restore).
- The demo takes `--channels 6`.
- **Timing, 6-channel Z20 build**: the first build missed by 0.245 ns (5 paths). Vivado had merged the
  channels' identical start registers into one, which drove all six engines across the chip
  (fan-out 913) and then through the step decode into a multiplier input. Each channel now keeps
  its own start register, and Lilac IQ's step and 'active' signals are registered one clock early,
  so the decode starts from flip-flops. Same results, clock for clock (all FPGA tests pass);
  rebuild to check (`rtl/iq_engine.v`, `rtl/iq_channel.v`).

## The name Lilac, and a guided tour (11 December 2026)

- The page, log-in and certificate pages, log messages, saved metadata and installer now say
  **Lilac IQ** (Live Interface for Levitation and Active Cooling). Saved files start `lilacIQ_`. The
  install folder, service, file names and FPGA ID keep the old name for now.
- **Tour** (top right) walks through the page in 17 steps, in the order a particle is cooled:
  the top bar, outputs, inputs, particle and gas, the plot's toolbar and the plot, peaks,
  channels, calibration, switching the outputs on, temperatures, sweeps, saving, the log, and
  the other tabs. It only points: it changes no setting and asks the board nothing. Folded panels
  and columns are opened for their step and folded again afterwards. The first visit in a
  browser offers it once. → and ← move, Esc leaves.

## A frozen reference stays; one certificate per board (11 December 2026)

- **Freeze reference** keeps the spectrum as it is, with its own frequency step and units, until
  **Clear reference**: changing the signal, sample rate, resolution or view no longer drops it.
  It is labelled on the plot (signal and time); **Freeze again** replaces it.
- The board's certificate authority now lives in `/root/levfb_tls`, shared by levfb and levfbIQ
  and kept through reinstalls (one made before is moved there unchanged), so a computer installs
  it once per board. Its **thumbprint** (as Windows shows it) and date are on the certificate page
  and in **Access**, with a PowerShell line to check what the computer has installed.

## The test tone: a gentler loop step, its units, and the clipping warning back (11 December 2026)

Checked from the FPGA to the page. The tone itself is clean: in simulation of `fb_core.v` its
amplitude is right to 0.1 % and every other line is 75 dB or more below it, until the output
clips (tone plus DC level over full scale). What was wrong:

| | Before | Now |
|---|---|---|
| Loop step's tone | fixed at 0.1 of full scale: 0.1 V in direct mode, but **0.31 rad** of phase in IQ drive, which in the simulation drives the mode about 10 times its thermal motion (out of the trap's linear part on a real particle: harmonics, mixing) | chosen for each tone: starts at 0.002, raised only until the lock-in is clear, and never driving the mode harder than twice its thermal motion (at most 0.1); the amplitude used is in the log. Same damping phase (within 2 degrees) |
| Tone set by hand | the loop step switched it off | put back afterwards |
| Amplitude box | "(V)" in both modes | volts in direct mode, **radians of phase** in IQ drive |
| Clipping warning (input near full scale, a channel's output near its limit) | written but never called | shown under the plot again |

**FPGA (needs the new bitstream):** CTRL bit 2 lets the tone run free through capture starts.
A tone set by hand now runs smoothly while the live view captures; the loop step still restarts
it with each capture so it knows its phase. Older bitstreams ignore the bit (the tone then
restarts as before), so the FPGA ID is unchanged. Checked in simulation: at a capture start the
largest step on OUT1 is 4013 LSB restarting and 10 LSB free (the tone's own step).

## Install on a board with one command (11 December 2026)

`tools/bootstrap.sh` is a guided install that runs **on the Red Pitaya**: the PC needs nothing but ssh. It is also served by every board running levfbIQ, at `http://<board>/bootstrap.sh`.

| From | Command, on the board (`ssh root@<board>`) |
|---|---|
| A GitHub release | `curl -fsSL https://raw.githubusercontent.com/ucloptomechanics/Lilac/main/lilac-iq/tools/bootstrap.sh -o /tmp/b.sh && bash /tmp/b.sh` (from github.com/ucloptomechanics/Lilac; `--repo owner/repo` for another) |
| Another board running levfbIQ | `curl -fsSL http://<other board>/bootstrap.sh \| bash -s -- --from <other board>` |

What it does, asking at each step:

1. Finds the board model (`profiles -f`) and the newest release (`--prerelease` takes test releases too); checks the sha256 of the package and of every file in it.
2. Lists the bitstreams offered for this model (held ones are never shown), or keeps the installed one (`k`).
3. Asks for a fixed address (optional), installs into `/root/levfbiq`, runs `install_board.sh`, then `auth.py setup` for the page password.
4. Offers to install the SMB client for network shares, and prints the address to open.

From a PC in one go: `ssh -t root@<board> "curl -fsSL https://raw.githubusercontent.com/ucloptomechanics/Lilac/main/lilac-iq/tools/bootstrap.sh -o /tmp/b.sh && bash /tmp/b.sh"`.

Copying from another board uses https when that board has it, and asks for its page password or an API key (`lfb_...`) when it has one. The other board serves its installed files and bitstream at `/api/bootstrap/info`, `/api/bootstrap/package` and `/api/bootstrap/bitstream` (behind the login).

`--yes` takes every default (newest release, first bitstream, no fixed address). `make_release.py` now lists bitstreams built into `--out` before they are published.

## Physics on the right, files and housekeeping on the left (11 December 2026)

| Left column | Right column |
|---|---|
| Outputs, Inputs, Saving on the board, Access, Software, Log | Temperatures, Particle and gas, Calibrate, Sweep |

Folded panels stay folded: they are remembered by name, not by place.

## Pressure and spectrum errors with a folded panel (11 December 2026)

With the sweep panel (or its column) folded, its canvas had no size, so the polar plot's radius went negative. `arc()` threw inside the page's start-up, which stopped the Signal lists filling: the spectrum then failed with `sp1 is null`, and changing the pressure showed `Negative radius`. Hidden plots are now skipped and redrawn when unfolded, and the spectrum waits with a message if no signal is chosen.

## Page password, API keys, https only, several network shares (11 December 2026)

- **Page password:** one for everyone, set when deploying. `deploy.bat` / `deploy.sh` run
  `auth.py setup`, which asks for it (twice) if none is set yet.
  - Leaving it empty warns that anyone on the network can use the page, and that share passwords
    can't be saved, so they are lost when the board restarts.
  - Change it from the page (**Access** panel; the old password is needed) or on the board with
    `python3 /root/levfbiq/auth.py set-password` (`/root/levfb/…` for levfb).
  - `auth.py clear-password` removes it, and deletes the saved connections.
  - Only a salted scrypt hash is stored, in `/root/levfbiq_secrets/` (root only; updates never touch
    it).
  - Logging in lasts until you log out or the board restarts. There is no idle timeout; one can be set
    with `LEVFB_SESSION_IDLE_S=<seconds>` in the service's environment. Repeated wrong passwords are
    slowed down.
- **API keys** let programs (ptcam, scripts) use the board without the password. Send the header
  `Authorization: Bearer <key>` (or `X-API-Key`).
  - Make them in **Access → API keys**, or with `auth.py new-key <label>`. A key is shown once, and
    only its hash is kept.
  - Revoke them in the same panel or with `auth.py revoke-key <id>`.
  - Keys also work over plain http, for programs that don't trust the board's certificate yet.
- **https only for browsers:** opening `http://<board>/` shows how to install the board's
  certificate, and moves on to `https://<board>/` by itself once the browser trusts it. It also links
  to the https page anyway, for a computer where the certificate can't be installed.
- **Network shares** (in **Saving on the board**): the UCL RDSS preset, or a custom SMB share.
  - A custom share takes a host name or IP (host:port, [IPv6]:port), the share, an optional folder in
    it, an optional domain or workgroup, a user and a password.
  - Several can be connected at once, each with its own sign-in, even on the same server. Only
    SMB2/3 is used, never SMB1.
  - Each connected share is listed with **Disconnect**, and appears as a drive to save to. Server,
    share and folder names are checked; no shell is ever involved.
  - **Read-only shares:** on connecting, the board writes and removes a test file. A share that
    refuses it is marked READ-ONLY and can't be chosen for saving.
  - **Failures:** a write that fails with no permission, read-only or disk full is counted as NOT
    written and reported, not retried. A lost connection keeps the files and retries them, as before.
- **Saved connections:** tick **remember** to keep a connection, password included, in
  `vault.bin`, encrypted (AES-GCM) with a key derived from the page password. The board can only
  read them after someone logs in.
  - After a restart, the connections that were open are made again at the first login.
  - **Forget** deletes one.
  - Without a page password nothing is saved, as before. Passwords never appear in the settings file,
    the log, URLs or command lines.

## The live view starts by itself (11 December 2026)

Opening the page starts the live view (the spectrum, or whatever **Show** is set to); **Stop** pauses
it as before. **Quiet** still stops everything.

## Number boxes step by digit (10 December 2026)

- Every number box is now a plain text box with no spin arrows, which leaves room for more digits.
- **↑ / ↓** add or take one at the digit left of the cursor. Carries work (129.999 → 130.000) and the
  cursor stays on the same digit. In an exponent (`1e-8`), they multiply or divide by 10.
- With the whole box selected (e.g. reached with Tab), ↑ / ↓ step at the field's own resolution. On
  focus the value is shown to that resolution, so each digit can be reached. For example:
  - f0, test tone and calibration f0: 1 Hz (3 decimals in kHz);
  - DC outputs: 1 mV;
  - phase: 0.1°;
  - bandwidth: 10 Hz;
  - gains and ranges: their last shown digit.
- Limits (e.g. at least 2 steps) are kept. Holding a key repeats, and the board gets the value a
  moment after the last step, not at every step. Text that isn't a number counts as empty, as before.

## Updates from the page (10 December 2026)

The **Software** panel (right column) shows the installed version (`board/VERSION`, now 1.0.0), the
board's model and the bitstream it runs (channels and filters, as the FPGA reports them). It installs
newer software, or another bitstream, without SSH (`board/updater.py`).

**Software and bitstreams are published apart.**
- A software release is the board's files only.
- Each bitstream is published once, into a list the boards choose from. Most releases need no new
  bitstream.
- The FPGA ID ties them together. Its top half names the design; its bottom half is the
  **register-map revision** (`model/levfb_regs.py`, `ID_VALUE`). Raise the revision only when the
  registers change, and publish bitstreams built with it.
- A board keeps its bitstream when the new software has the same ID. Otherwise it is offered only the
  listed bitstreams for its model with that ID.

**Where they come from:**
- **GitHub releases** of a *public* repository (owner/repository; no token). Software releases are
  tagged `v<version>`; the bitstreams and their list are in a release tagged `bitstreams`. This is
  meant for the group's public fork.
- **A folder** on a drive or the RDSS that holds both.

**Publishing** (on the PC, in the repository; `--folder <dir>` and/or `--github owner/repo`, the
latter needs `gh`, signed in):
- Software: raise `board/VERSION`, then run
  `python tools/make_release.py release --notes notes.md --folder <dir>`.
- A bitstream:
  `python tools/make_release.py bitstream --model z20_125 --channels 6 --file <red_pitaya.bin> --notes "…" --hold --folder <dir>`.
  - The model is as the board's `/opt/redpitaya/bin/profiles -f` gives it (`z20_125`, `z10_125`, …).
  - `--hold` lists the build without offering it, e.g. until its timing is checked.
  - `--notch 0` / `--svf 0` mark a build without notches or Butterworth/Bessel filters.
- `offer <id>` / `hold <id>` change whether a listed build is offered; `list` shows the list.

The plan for now: Z10 with 3 channels, Z20 with 5 channels (offered), and Z20 with 6 channels (held
until its timing is checked). The software now takes up to 6 channels from a bitstream
(`NCH_MAX = 6`).

**Installing:**
- **Check for updates** shows the newest version, its notes and the **Bitstream** choices: "keep the
  installed one" (when it fits) or a listed one, marked "(installed)" if it is the one running.
  **Install** puts in the new software, the chosen bitstream, or both.
- First it checks:
  - the package's checksum and every file's;
  - that it is for this program;
  - the bitstream's checksum, and that it fits the board's model and the software's FPGA ID.
- The outputs must be off, and no sweep or recording may be running.
- It keeps the current version and bitstream (the last two are kept), installs, and restarts through
  `install_board.sh` (about a minute). The page reloads itself when the board comes back. The settings
  and the board's certificate are left as they are.

**Roll back:** an update stays "being confirmed" until it has run for 30 s with the FPGA answering. If
it fails to start three times (`updater.py guard`, run by the service before each start), or its FPGA
doesn't answer, the board goes back to the kept version and bitstream by itself. **Roll back** does the
same by hand.

## HTTPS, choosing a folder, files kept when the drive drops, line thickness (10 December 2026)

- **HTTPS:** the page is also served at `https://<board>/`, on port 443.
  - The board makes its own small certificate authority (CA) the first time (`tls.py`, with openssl),
    and from it a certificate for its addresses. A new certificate is made when an address changes,
    or a month before it expires.
  - Install the CA once on each computer: download `http://<board>/levfb_ca.crt`, open it, then
    choose **Install certificate → Current user → Trusted Root Certification Authorities**. In
    PowerShell: `Import-Certificate -FilePath levfb_ca.crt -CertStoreLocation Cert:\CurrentUser\Root`.
    Then reopen the browser. Chrome and Edge use the Windows store; Firefox needs
    `security.enterprise_roots.enabled`.
  - After that the page opens without a warning, the RDSS password is encrypted, and **save to a
    folder on this computer** works without the Chrome flag.
  - The CA can only vouch for the board's own names and its /16 network (name constraints), so its key
    can't be used to impersonate any other site. If the board moves to another network, a new CA is made
    and must be installed again.
  - No password is involved. Plain http still works; in the RDSS panel the page says so and links to
    the https page, and Connect asks before sending a password over http.
- **Install the SMB client from the page:** if the board lacks it, the RDSS panel offers **Install it**.
  This runs the one-time `apt-get` / `pip3 --no-deps` install on the board, which needs the internet.
- **Browse** next to **Folder on it** lists the folders on the chosen drive or the RDSS. Click to go in,
  then **Use this folder**.
- **No silent data loss:**
  - If a write fails (the RDSS stops answering, or the stick is pulled out), the files are kept in
    the board's memory in order and written again every 10 s. Up to 256 MB is kept; beyond that the
    oldest raw traces are dropped and counted.
  - The status line shows what is waiting or lost.
  - Disconnecting the RDSS while files are waiting asks first.
- **Lines:** **− / +** next to **Plot text** in the header sets the thickness of the data lines and
  markers on every plot, from 50% to 400%; grid lines stay thin. Plot text keeps its 100% default.
  Both are kept in this browser.

## RDSS and recordings (10 December 2026)

The new **Saving on the board** panel (right column) holds the drive controls, which used to be under the
sweep's **More**, and adds two things.

- **RDSS:** open **RDSS: connect with your UCL account** and enter the share (each project has its own, e.g.
  `ritd-ag-project-rd01y0-abcde12`), your user and password (server and domain are filled in), then press
  **Connect**. The board remembers the share and user for next time, never the password. The RDSS then appears as a drive.
  - The board's kernel has no cifs support, so the board reaches the share over SMB through
    `smbprotocol`, without mounting it. To install it on the board, run once:
    `apt-get install -y python3-cryptography && pip3 install --break-system-packages --no-deps smbprotocol pyspnego`.
  - The password is kept only in the board's memory while connected, so a dropped connection can be made
    again. It is never written to the card: after a restart, connect again.
  - The page is plain http, so the password crosses the lab network unencrypted.
  - **Disconnect** (or choosing the RDSS in **Drive** and pressing Disconnect) turns sweep saving there off.
- **Record:** saves raw data of the plot's signals at the plot's sample rate. Signals can be one or two of
  IN1, IN2, OUT1 and OUT2 (**Signal** and **and**), and two are captured together. The files go to
  `<drive>/<folder>/<date>_levfbCapture_<name>/`:
  - int16 .bin files of up to a second each, 4 per LSB;
  - `streaming_parameter.log` (rate, range code, maxADC: value × range / maxADC = volts) and
    `pressure.log`, as for the sweeps' raw traces;
  - a .json of the settings.

  Each file is continuous, with a short gap between files. If the drive is slower than the data (about
  4 MB/s per signal at 2 MS/s), the gaps grow rather than the board's memory. A sweep and a recording
  don't run at the same time.

## Plots and panels (10 December 2026)

- **Time trace and spectrum together:** **Show → Time trace and spectrum** puts the time trace above the
  spectrum. Both come from the same capture. Temperatures, peak tracking and cursors work on the spectrum
  as before.
- **A second signal:** **Signal … and …** draws a second signal over the first, in orange, on the trace,
  the spectrum, or both.
  - Two of IN1, IN2, OUT1 and OUT2 come from one capture, so they show the same moment. Other pairs are
    captured one after the other.
  - **Save data** adds the second signal as a column.
  - The board's `/api/view` takes `mode=both` and `src2=` and returns the parts in order
    (`info.parts`). A single trace or spectrum is sent as before.
- **Plot text:** **A− / A+** in the header sizes the text on every plot (and the margins with it),
  from 75% to 250%, for legible screenshots. It is kept in this browser. For the whole page, use
  Ctrl + and Ctrl −.
- **Camera:** the camera button at the top right of each plot (spectrum, trace, sweep, large sweep view)
  saves that plot as a PNG with a title line. In the combined view, **Save plot** saves both plots in
  one picture.
- **Folding:**
  - ▾ folds any side panel, and the channels table.
  - **◂ hide** / **hide ▸** collapses a whole side column to a thin bar, so the plots get the width.
  - These are kept in this browser.

## Sweeps saved on a drive on the board (10 December 2026)

The board can now save sweeps to a drive mounted on it (`board/drivesave.py`). The page doesn't need to
stay open, and the board's SD card is never used.

- **To use it:** in the sweep panel, open **More**.
  - Under **Drive on the board**, choose a drive. A USB stick that isn't mounted yet is listed as
    `/dev/sda1, … not mounted`. Press **Mount** and it is mounted at `/media/sda1`. Press **↻** after
    plugging one in.
  - Set **Folder on the drive** (default `levfb`).
  - Tick **save sweeps on the board's drive**.
  - This setting is held on the board, like the feedback settings, so every window shows it.
- **What is written:** each sweep goes to `<drive>/<folder>/<date>_<measurement>/`, with the same files
  as the page's folder saving:
  - every capture as a .bin trace, with `streaming_parameter.log` and `pressure.log`;
  - the .npz (experimentcontrol's keys), .json and .csv, rewritten after every point;
  - a .png and .pdf plot at the end of each channel's sweep. These need matplotlib on the board (Red
    Pitaya OS normally has it; otherwise `pip3 install matplotlib`). Without it the log says so, and
    the other files are still written.
  - The .npz and .csv match what the page writes for the same sweep.
- **Writing never holds up a sweep:** a background thread writes the files, so a slow stick doesn't
  hold up a sweep. Below 300 MB free, the raw traces stop and the results are still written. **with
  the raw traces** applies to both kinds of saving.
- **Eject** writes out what is pending and unmounts the drive, so it can be pulled out. It is refused
  while a sweep is saving to that drive.
- **Network share:** mount it on the board by hand and it is listed too, e.g.
  `mkdir -p /media/lab && mount -t cifs //server/share /media/lab -o username=<your-user>,vers=3.0`
  (or add it to `/etc/fstab`).
- **The SD card can't be chosen:** only folders on a mounted drive other than the SD card are
  accepted.
- The demo lists a folder in `/tmp` as a drive, to try it out.

## Sweep plots: axes by hand, and the plot follows the dropdowns (10 December 2026)

- **Axes.** Each sweep plot has an Axes row under it, and the same row is in the large view. With **auto**
  ticked, the plot fits the data and the boxes show the range in use, so you can start from it. Typing in
  any box turns auto off and keeps that range. x is in degrees (phase) or V/V (gain). y is in the plotted
  unit: K, the ratio, or LSB². On the polar plot, y sets the radius from the centre to the rim. Phase and
  gain keep their own axes, and the page remembers them. Points outside a range set by hand are cut off at
  the frame.
- **The plot follows the channel and kind chosen.** The plot shows the chosen channel's latest sweep of the
  chosen kind: the running one, or the newest in the board's history (with its date). If there is none,
  it says so. If a sweep runs on another channel, the panel says "Sweeping x now". The large view's list
  is for the chosen channel too.
- **Sweeps started elsewhere** (in another window or a script) now show in every open page within about
  1.5 s. Before, you had to press Sync.

## No more waiting behind a sweep (10 December 2026)

- A sweep's measurement was one capture as long as Measure (and the board's spectrum armed its
  next capture ahead of time, which the sweep then had to wait out). The page's spectrum waited
  behind it the whole time, so the page looked frozen for Measure x Averages each step, and Stop
  waited (up to a minute) for the step to end before answering.
- Now: the sweep captures in chunks of at most 1 s; while a sweep runs, the spectrum does not
  queue behind it (the board replies "sweep measuring", 503, and the page asks again 0.25 s
  later, keeping the last spectrum on screen) and arms nothing ahead; Stop answers at once, and
  the sweep stops after the chunk or settling in hand. Tested on an emulated board with captures
  taking their real time: with Measure 2.5 s, the spectrum's longest wait went from 2.8 s to
  0.24 s, and Stop from 1.6 s to at once.
- The board's log notes any capture that had to wait more than 2 s for one started ahead.

## The board holds the settings; pages only show and change them (9 December 2026)

- Every page now shows the board's settings as they are, refreshed with each poll (about every
  1.5 s): outputs (on/off, mode, DC, IQ), test tone, jumpers, particle and gas, and every field of
  each channel row. A field being edited, and a row's values typed but not yet applied, are kept.
  Sync is only needed for the page's own view settings (axes, sweep fields...).
- Each change sends only the field changed (`/api/output {"on": false}`, `/api/state {"gas":
  {"pressure_mbar": 0.5}}`, `/api/tone {"amplitude": 0.2}`), so a page that is behind can no
  longer send old values for fields nobody touched; before, changing any output field sent all of
  them, with the outputs' on/off as that page last showed it.
- The log names where output changes came from: "output: outputs switched OFF (from 192.168.1.20)".
- The installer stops Red Pitaya's own web server (its app launcher on port 80) and Jupyter: they
  load their own FPGA images when opened, which stops the feedback and switches the outputs off.
  The GUI answers on port 80 as well, so http://<board>/ opens it. `KEEP_RP_WEB=1 bash
  install_board.sh` keeps them (to bring them back later: `systemctl enable --now redpitaya_nginx`).
- Unchanged: after a reboot or a redeploy the FPGA image is loaded afresh, so the settings come
  back with the outputs off.

## Sweep ranges kept per kind (9 December 2026)

- Phase and gain sweeps each keep their own From, To, Steps and Narrow to: switching kind brings
  back what that kind had (before, switching reset the other kind to its defaults, so after a gain
  sweep the phase range was lost). A phase range belongs to its channel and is recentred on a new
  channel's phase; a gain range (multiples of the gain) is kept. Saved with the page's settings.

## Sweeps like the lab's experimentcontrol, saved to a folder (8 December 2026)

- The sweep panel's **More** section: the reference with the feedback off (gain ramped to 0) or
  as it is; plot as is or divided by the reference; averages per step (mean, spread as error
  bars); all running channels in turn, each held at its best while the next is swept, with
  passes narrowing around each best (degrees, or a factor for gain); the lab's window metric
  (area under the PSD over f0 ± window, V^2) beside the temperature, and every labelled mode
  measured at each step; gain ramps (at most 25 % per step, 8 steps from or to 0); a full-scale
  input makes a step unusable; a best at the edge of the range is pointed out; at the end, back
  as it was or set to the best.
- **Save sweeps to the folder** (on the computer running the browser): the page writes
  `<folder>/<date>_levfbFeedback{Phase|Gain}Sweep_<name>/` as the sweep runs: the raw traces as
  `<stamp><measurement>_<seq>.bin` (int16 little-endian, x4 the ADC's LSB so nothing is lost to
  rounding; `streaming_parameter.log` lines `name;fs;1;[range code];maxADC`, PicoScope 5000 codes
  6 = ±1 V, 10 = ±20 V, maxADC 32768: value × range / maxADC = volts), `pressure.log`
  (`YYYY-MM-DD_HH-MM-SS,0,0,mbar` per trace), and `<stamp><measurement>.npz` with the keys of
  experimentcontrol's `_save_parabolic_mirror_results` (`pass{p}_{axis}_requested`, `phases`,
  `gains` (V/V), `metric`, `metric_std`, `raw_metric`, `raw_areas`, `all_axes_metric`, `saturated`,
  `files`, `reference`, and `metadata`, a JSON string) plus levfb's own (`T`, `T_std`,
  `T_inloop`, `corrected`, `extra_damping_fit`, `peak_area_LSB2`, `all_axes_T`, `pressure_mbar`,
  `time`, ...); the same as `.json` and `.csv`; the plot (a panel per channel, passes overlaid,
  as experimentcontrol's) as `.png` and `.pdf`. Needs the File System Access API (Chrome, Edge)
  on a secure page: for `http://<board>`, enable `chrome://flags/#unsafely-treat-insecure-origin-as-secure`
  with the board's address. Without it, the sweep's folder is offered as one `.zip` at the end.
- The board keeps raw captures in memory (96 MB at most, oldest dropped) until the page fetches
  them: `GET /api/sweep_raw?after=<seq>` (the capture, header `X-Info`), `GET /api/sweep_plan?kind=`
  (a plan with its finished sweeps). Sweep parameters: `channels`, `passes`, `refine`, `ref`
  ("current"/"off"), `avg`, `window` (Hz), `ramp`, `raw`, `name`, `at_end` ("restore"/"best").
- Gauge units: the Hornet replies in the units set on its front panel; the gas panel's
  **Gauge units** (mbar by default, as the lab's gauge is set; Torr or Pa) says which.
- Note on the lab's metric: a fixed window cuts a mode whose linewidth (with feedback) is wider
  than it, so it reads lower than the temperature ratio; levfb's temperature integrates over the
  peak's own width.

## In-loop temperatures corrected for squashing (8 December 2026)

- In loop, the detector's noise S_n is fed back onto the particle and subtracted from what the
  detector shows. With the thermal calibration's floor (S_n) and peak (the force term A, scaled
  to the gas damping and temperature now), the in-loop spectrum
  `S(w) = [A + S_n((W0^2 - w^2)^2 + w^2 g^2)] / [(W^2 - w^2)^2 + w^2 G^2]` is fitted for the
  mode's frequency with and without feedback (W, W0) and its total damping G (Whittle likelihood,
  Nelder-Mead from five starts, a second pass over a window as wide as the response; numpy only).
  The motion, fed-back noise included, is then `T = T_gas (g/G)[1 + S_n((W^2 - W0^2)^2 + W^2 (G - g)^2)/A]`.
  `calibrate.inloop_temperature` on the board; the same code in the page (`inloopT`), giving the
  same numbers.
- The T column and tiles show "≈ T" for a running channel measured on its own input, with the
  fitted extra damping, what the gain predicts (from the Damp step) and the in-loop reading in the
  tooltip. "⚠ in loop" / "⚠ unsure" when the fit can't be trusted (it says why: the response wider
  than the spectrum around the mode, narrower than a few bins, or a poor fit).
- Sweeps measured in loop are corrected point by point: Apply best and the heating limit use the
  corrected temperature, so a gain sweep finds the real optimum. Points that can't be corrected are
  hollow red, drawn at the fit's estimate and left out of the best. The CSV has the in-loop
  reading, the fitted and gain-predicted extra damping, and why a point was left out.
- The thermal calibration's floor is now the most likely white level under the mode and its
  neighbours (labelled ones and strong peaks nearby, which are fitted as shapes under the in-loop
  model too); where the peaks' tails hide it, the floor above the modes. It keeps the gas damping
  and pressure it was made at, and the Damp step's gain.
- The demo feeds the detector noise back through the loop (the simulator had left it out, so it
  could not squash), and `POST /api/demo {"noise": 300}` raises the detector noise to see it:
  the gain sweep then finds the true optimum (about 22 K at 25 times the gas damping).
- Limits: it assumes the detector noise is white near the mode, does not push the particle
  itself, and has not changed since the calibration (recalibrate after changing the laser power
  or alignment). Out of loop remains the reference.

## Sample rate, squashing and out-of-loop sweeps (7 December 2026)

- **Sample rate** (toolbar): 15.6 MS/s (to 7.8 MHz), 3.9 MS/s (to 1.95 MHz), 2.0 MS/s (to 1 MHz,
  the default, as before), 488 kS/s, 122 kS/s, 30.5 kS/s and 7.6 kS/s. From 488 kS/s down the
  capture averages dec/8 samples and the server decimates by 8 through a 221-tap Blackman FIR,
  corrected for both responses: flat to 0.8 of Nyquist (the spectrum stops there), and a tone
  above the span is gone to within 1 to 2 dB of the floor (60 dB above it before). The faster
  rates are unfiltered (the FIR would cost the board too much time), so strong signals above the
  span fold back. Labelled modes above the span get a note with their fold frequency, and their
  temperature and tracking pause. Resolution shows its bin width at the chosen rate; Time per
  spectrum is lengthened when one segment needs it. `GET /api/view?...&dec=N` (125 MHz / N).
- **Squashing**: the T column and the tiles show "⚠ squashed" when a running channel measured
  on its own input has the floor beside its peak (2 FWHM to max(BW, 4 FWHM) away) below half the
  open-loop floor stored by the thermal calibration (else the floor 3 to 6 times further out).
  The in-loop number is in the tooltip only. Sweep points are flagged the same way on the board:
  drawn hollow red, left out of Apply best, and logged.
- **Thermal calibration** now reports the floor and the peak's height above it, and from them
  the best extra damping (sqrt(1 + 1/r) - 1 times the gas damping, r = floor / peak height in
  power) and the lowest temperature, T_gas (1 + x^2 r) / (1 + x).
- **Measure on** (Sweep panel): in loop (the channel's input), IN1 or IN2. Out of loop needs a
  thermal calibration of the mode on that input (the channel's own, or any within 5 % of its
  frequency) for temperatures; otherwise it reports peak areas. The CSV records where each sweep
  was measured and the squash factor of each point. In loop, a gain sweep finds only the region
  below the onset of squashing.
- The spectrum's frequency axis is labelled at round numbers (steps of 1, 2, 2.5 or 5 times a
  power of ten; on a log axis the decades, with 2 and 5 between them over a few decades).
- The page's own settings (plot, axes, sample rate, resolution, cursors, folded panels, and the
  Calibrate and Sweep fields) are saved on the board as well as in the browser (`ui` in the state,
  `POST /api/state {"ui": {...}}`): another window lights up Sync and takes them on Sync, and a
  new window opens with them. The accent and trace colours stay per browser.
- The frequency axis is linear by default (a log axis saved in a browser before is reset once).
- The linewidth used for the peak window is taken from a smoothed spectrum: at fine bins a noisy
  bin no longer cuts the window short (the temperature read low by up to 3 times at 30 Hz bins).

## Sweeps, history, saving and gain following the pressure (5 December 2026)

* **Gain sweep** beside the phase sweep (`POST /api/sweep` with `kind: "gain"`): steps the
  linear gain from `start` to `stop` times its present value, evenly on a log scale, measuring
  the mode as the phase sweep does (reference first). Both kinds share the heating guard
  (`limit`, "Stop at (x lowest)" on the page, default 20). One sweep runs at a time; `abort`,
  `resume`, `reset` and `apply` (with `kind`) as before. Results: `sweep` (phase) and
  `gsweep` (gain) in the state.
* **History:** the last six sweeps of each kind per channel are kept on the board (with time,
  pressure, the channel's phase and gain), served by `GET /api/sweeps` only, not in the polled
  state. `POST /api/sweep` with `delete: <id>` or `clear_history: true, k, kind` removes them.
* **Enlarge** opens a large view of a channel's sweeps of one kind: tick any to overlay them
  (each with its reference dashed and its lowest dotted), **Save data** (CSV: one row per point
  and per reference) and **Save plot** (PNG with a title line). The spectrum and the time trace
  have **Save data** and **Save plot** in their toolbar (the spectrum's CSV includes the frozen
  reference).
* **Gain follows pressure (sqrt p)**, per channel under More, off by default: with the gauge
  live, the linear gain is scaled as sqrt(p / p_ref) from the gain set at p_ref (the optimum
  against fed-back detector noise scales so), clamped to min..max times the reference
  (defaults 0.05 and 2), moving at most 10 % per second (so the gain ramps, never jumps, when the gauge comes back or a
  pressure is typed), saved at most once a minute. While the gauge is away it follows the held
  or typed pressure (see Live pressure); it holds only with live unticked or before the first
  reading, and pauses while a sweep runs on the channel.
  A gain set by hand (or by Apply best) becomes the new reference at the next fresh reading.
  The demo can set its gauge: `POST /api/demo {"mbar": 0.01}` (with the gauge live, port demo).
* Table rows now show gains, phases and frequencies the board changes (a sweep, Apply best, the
  pressure) at every poll, not only on Sync.

## The page and server (2 December 2026 update)

* **Live views on the board.** `GET /api/view?src=&mode=spectrum|trace&res=&seconds=`
  captures one stage and returns a float32 spectrum (Welch, computed on the board) or a
  time trace (at most 8192 points), with an `X-Info` header (rates, units, timings).
  Stages: `in1 in2 out1 out2 s1 s2` and per channel `chK.in chK.lin chK.par chK.i chK.q`
  (the demo has the inputs only). The capture is in numpy (no per-sample Python), the
  next capture is recorded while the current one is processed, and the spectrum uses
  single precision on strided segments (safe on the board's 32-bit address space).
* **Plot controls:** Show (spectrum or time trace), Signal (any stage), Averages (a
  rolling mean of the last N spectra), Time per spectrum, Resolution. The readout
  gives the frame rate and its capture limit; hovering shows each frame's capture,
  computation, transfer and drawing times. Spectra and traces are drawn at most one
  min-max pair per pixel column. A zero signal says so on the plot.
* **Panels:** Peaks (found when you press Find peaks, or every 2 s when live; label or
  ignore from the list) and Cursors (a table: frequency, level, differences from A).
  Both fold. Plot, axis and panel settings are kept in the browser.
* **Channel rows** show running / running (outputs off) / off; a bar warns when
  channels run with the outputs off. Phase, gain, parametric gain and f0 follow
  changes made on the board (a sweep, Apply best, calibration) unless being edited.
* **Signal path:** each channel as a chain of its stages with their settings, then the
  mixer and the output stage.
* **Phase sweep** (`POST /api/sweep`): measures the mode at the channel's own phase
  first (the reference), then at each step, as the temperature column does (the
  peak's area above the median of two side bands, within +-5 widths). Polar or line
  plot (the reference as a dashed circle or line). `abort` returns once the current
  step is done; `resume` carries on from the next step; `reset` clears the results;
  `apply` sets the best phase. The heating guard compares with the reference too.
* **Captures** have their own lock, so a calibration or a sweep no longer stops the
  live view, and the calibration's spectrum (`calibrate.psd`) runs in single
  precision with SciPy over both cores when available (it releases Python's lock).
* **Ethernet LEDs:** the service switches them off at every start (`led_control -e=Off`): on
  rp-f05a98 they added 15-18 % to the input noise between 20 and 230 kHz (four alternated
  rounds; the floor above 300 kHz did not change). `led_control -e=On` restores them until
  the next start.
* **Noise note:** driving the DAC around 0 V (code 0x2000, all bits flipping) added
  about 50 % to the input noise on rp-f05a98; a DC offset of 0.05 V on the active
  output removed most of it.

## The page: Bench layout (1 December 2026)

One screen, no page scrolling, dark theme (IBM Plex Sans and Mono; system fonts when
Google Fonts cannot be reached). Left: outputs, input jumpers, particle and gas (with
the live gauge). Centre: spectrum toolbar (an Axes panel holds the axis settings and
ignored ranges), the spectrum, the Peaks and Cursors panels, and the channel table (each
row's More opens order, notches, limit, routing, follow threshold, Cal and Remove
label). Right: a temperature tile per labelled mode, the calibration as a 1-2-3
stepper with the test tone, and the log (newest first). Header: status pills (mode,
outputs on/off, pressure), accent and trace colours (kept in the browser), Sync and
Shut down. Element ids and API calls are unchanged.

## The page (30 November 2026 update)

* **Settings are kept on the board** (`levfb_state.json` beside the server, saved
  on every change): reopening the page shows the board's actual settings, and
  **Sync** reloads them after changes in another window (it is highlighted when
  that happens). After a reboot the settings return with the outputs off; if only
  the server restarted while feedback ran, it is kept running.
* **Units:** gains in V/V (output volts per input volt at f0), parametric gain in
  % per V², bandwidth f0/Q in kHz; the **input jumpers** (LV ±1 V, HV ±20 V) are set
  on the page, and the conversions use them.
* **Channels:** labels (x, y, z, a, b by default), a **Cal** button that fills the
  calibration card, **Follow** with a threshold as a fraction of the bandwidth (a
  warning below 0.05), and a live **temperature** per calibrated mode (from the
  peak's area: T = m ω² <x²> / kB) with its width in units of the gas damping.
  Changes apply on Enter or an arrow click; a running channel changes at once.
* **Particle and gas:** the shape (sphere, dumbbell, triangular trimer, rod with
  rounded ends, prolate or oblate spheroid, cuboid, four- or five-sided bipyramid),
  its size, the material (Stöber silica 1850, fused silica 2200, silicon 2329,
  diamond 3510, polystyrene 1050, PMMA 1180, YIG 5170, NdFeB 7500 kg/m³, or a
  custom density) and what aligns it (an optical trap's polarisation, linear along
  x or y or circular; another field along x, y or z, for a Paul or magnetic trap;
  or nothing) give the mass and moments of inertia for the calibration and, with the pressure
  and gas temperature, the gas damping of each kind of motion (`board/shapes.py`).
  The damping is free-molecular (N2, diffuse re-emission, full accommodation):
  exact surface integrals for the convex shapes, a test-particle Monte Carlo for
  the dumbbell and trimer (`tools/shape_tables.py`; translation exact, rotation
  quasi-static), checked against Epstein for the sphere, Ahn et al. (PRL 121,
  033603) for the dumbbell and Schellenberg et al. (arXiv:2306.17515) for the
  trimer. A sphere's damping is exactly as before. In a linearly polarised trap
  the longest axis lines up with the polarisation and turns freely about it, so
  the other two directions see the average of the other body axes; the long axis
  librates about the two other axes. With circular polarisation the particle
  spins about its shortest axis, along z. Held by another field, the long axis (or
  a magnetic particle's moment) lies along the chosen axis and librates about the
  other two, whatever the shape (a magnetised sphere librates too); not aligned,
  the particle tumbles, every direction sees the average damping and nothing
  librates.
* **Kind of motion per channel:** Motion (a channel's More) marks the peak as a
  translation along x, y or z, a libration or a free rotation. A libration's
  thermal calibration uses the moment of inertia (sensitivity in V/rad,
  temperature from I ω² <θ²> = kB T), its gas damping the rotational drag; a free
  rotation has no thermal calibration or temperature. Calibrations remember what
  they were made for and ask to be redone if the marking changes. **Check modes**
  suggests the likely kind of motion for each labelled peak (from the particle's
  shape and the polarisation, the peak's linewidth against each prediction, and
  the slope of its frequency against pressure: about -1 for a free rotation,
  near 0 for a trapped motion, once the pressure has spanned a factor of 2), and
  compares each linewidth with the prediction for what it is marked as. It flags
  a mode far from its prediction, a ratio between two translations that does not
  match the shape's, and every mode off by the same factor (then the pressure,
  temperature, size or density is the likelier error). Sweeps and recordings
  save the particle and each channel's kind of motion.
* **Fit shape** (spheroid only): with the particle held (linear polarisation or
  another field) and the feedback off, the translational modes along the held
  axis and across it are captured in chunks; neighbouring modes on one input are
  fitted together (several Lorentzians on one floor, `calibrate.fit_peaks`) so
  they do not bias each other. The ratio of the mean linewidths across / along
  depends on the aspect ratio alone (`shapes.aspect_from_ratio`), and the linewidth
  along then gives the size (`shapes.spheroid_size`, which does follow the
  pressure, gas temperature and density). Prolate and oblate solutions are both
  given, with the range from the ratio's standard error; Use writes one into the
  particle. On the demo (simulated spheroids, two minutes each at 1 mbar) it
  recovered aspect ratios of 1.000, 1.070 and 0.900 as 1.009, 1.071 and 0.903,
  the ratio to about ±0.8 %.
* **Spectrum:** log or linear axes with manual or automatic ranges, V/√Hz by
  default (or LSB/√Hz), labelled and tracked peaks, peak finding by prominence over
  the local floor (adjustable threshold), and ignored peaks and ranges (kept on the
  board).
* **How to cool a particle:** a second tab with the procedure.
* **Filters:** 4th-order band-pass by default (two sections with the same overall -3 dB
  bandwidth), bandwidth f0 / 10 by default: at 80 kHz with 8 kHz bandwidth, modes at
  35 and 110 kHz are rejected by 43 and 25 dB (2nd order: 25 and 16 dB; the old
  60 kHz default: 9 and 3 dB). The phase at f0 is exact for both orders.
* **Notches:** per channel, typed (kHz, comma-separated) or automatic (the other
  labelled modes on the same input, nearest first). The four sections are shared:
  band-pass 1 (2nd order) or 2 (4th), a phase shifter unless the phase is 0 or 180°,
  a 90° copy only with parametric feedback; notches use what is left (linear, 4th
  order, phase shift: 1 notch; 2nd order: 2). Each notch is 1/20 of its frequency
  wide; one whose width reaches f0 is refused. The notches' phase and gain at f0 are
  compensated, so the channel keeps exactly its set gain and phase (through the FPGA:
  0.2995 vs 0.3, -60.00°, the notched mode 81 dB down; `tb/test_driver_replay.py`).
* **Clipping:** a Limit (V) column per channel; the page warns when a channel's output
  nears its limit or an input nears full scale. Clipping, not the filters, makes
  harmonics: in simulation the filtered output's harmonics are 115 dB or more down below
  the limit, while clipping gives a 3rd harmonic only 16 dB down.
* **Cursors:** click the spectrum for cursor A, again for B (frequencies, levels, and
  their difference).
* **Live pressure** from a vacuum gauge or its controller (`board/gauge.py`), through a USB
  serial adapter on the board's USB port. Lilac only reads: it never changes a gauge's
  settings and never switches a gauge on or off. Set the kind under **Gauge** in the gas
  panel, or let **Find gauge…** search for it:

  | Gauge setting | Covers | Link |
  |---|---|---|
  | Pfeiffer TPG | TPG 261, 262, 300, 361, 362, 366 (INFICON VGC 40x and Leybold CENTER speak the same) | RS232, or RS485/USB on the 36x; 9600 baud |
  | Pfeiffer TPG, listening only | a TPG left sending its readings by itself | as above; nothing is ever sent |
  | Pfeiffer Vacuum protocol | DigiLine gauges, OmniControl, DPG 202 | RS485, 9600 baud, by address |
  | Edwards TIC | TIC Instrument Controller (3 or 6 gauges), TIC Turbo & Instrument Controller | RS232, 9600 baud |
  | Edwards ADC | Active Digital Controller, enhanced version only | RS232, 9600 baud |
  | Edwards AGC | Active Gauge Controller with the RS232 option, MODE 1 | RS232 (ground on pin 7), 9600 or 300 baud |
  | InstruTech Hornet | IGM402, IGM401, CCM501 (Lesker 354, Granville-Phillips 354) | RS485, ASCII protocol, 19200 baud, address 1 |

  **Gauge no.** picks one gauge of a controller with several. The reading is taken once a
  second; the gas damping and the expected linewidths follow it; when the gauge stops
  answering for 5 s (unplugged, switched off), its last reading is held: it becomes the
  typed pressure, the top bar's pressure pill turns orange ("held: gauge away"), the log
  says so, and the Pressure box opens so that the value can be updated by hand. A value
  typed then is used (source "typed") until the gauge answers again, when it takes over by
  itself. Every save records the source next to the pressure: `pressure.log` has a fifth
  column, the sweep tables and arrays a `pressure_source` (gauge, held or typed; joined
  with + when a point's captures differ), the spectrum's Save data three columns filled on
  its first row, and `/api/state` gives `pressure: {mbar, source, since, gauge}`. Hornet wiring (its 9-pin RS485 COM connector):
  pin 6 DATA A (-), pin 9 DATA B (+), pin 4 ground; set FORMAT = ASCII under SETUP COMMS;
  power the gauge through this connector or the analog one, never both.
* **Find gauge…** lists the board's serial adapters, checks one (it exists, opens, and,
  with the gauge unplugged and transmit joined to receive, sends and receives), and
  searches the ticked ports for the ticked kinds of controller. Its safeguards: it must
  be confirmed that only the ticked makes are connected; each port is listened to first
  and nothing is sent on a port where something is talking; only identity and pressure
  queries on a fixed list can be sent (the port refuses anything else); before sending,
  every query is run through the command sets of all the families it knows and a family
  whose query another would take as a command is left out; RS485 addresses are asked
  only as listed, never swept; the search goes on after a find (several controllers can
  share a port) and can be stopped; every string sent is shown under "What was done".
  The boxes start unticked; after a search that found something, the same ports and kinds
  are ticked next time, but the confirmation is asked for every time. Each adapter is shown
  with what USB says it is (maker, product, serial number): if a different adapter has
  taken a port since the list was shown or since the last search, the search is refused
  until the list is read again and confirmed. A search or an adapter check takes the port
  from the live reading for its duration, so both are refused while a channel that is on
  has **Gain follows pressure** ticked with the gauge live. Thyracont and MKS devices are
  never searched for: a Thyracont changes its baud rate to match whatever it hears, and
  an MKS identity query has the same form as its setting commands.
  Use it only with the makes in the table: a controller of another make may take a
  query as a command of its own. Gauges with only a 0 to 10 V signal (Edwards APG, AIM,
  WRG; Pfeiffer TPR, PKR, IKR, PCR and the like on their own) are not read yet; nor are
  Agilent XGS and Granville-Phillips controllers. In the demo the ports
  `demo:…` are pretend controllers of each kind (`demo` is the Hornet).

## Trying it without hardware

```
pip install numpy scipy cryptography
python board/levfb_server.py --demo --port 8080 --https-port 8443
```

then open https://localhost:8443 (accept the warning, or install the certificate shown at
http://localhost:8080). The demo has no page password. Press
**Find peaks**, label a peak, run the calibration (thermal, loop, damp) and switch the
outputs on. The simulated particle has modes at 120, 110 and 35 kHz on IN1 and IN2.

## On a board

The quickest: the one-command install (see *Install on a board with one command*). From a PC:

```
redpitaya\build_windows.bat C:\path\to\RedPitaya-FPGA Z10        (or Z20, for the board's chip)
redpitaya\deploy.bat rp-xxxxxx.local "" C:\path\to\RedPitaya-FPGA\prj\levfbIQ_Z10\out\red_pitaya.bin
```

On Linux: `redpitaya/build_linux.sh` and `redpitaya/deploy.sh`, with the same arguments.
Deploying asks for the page password, then open https://rp-xxxxxx.local/ (the first time on
each computer, http://rp-xxxxxx.local/ shows how to install the board's certificate). The
install script asks Red Pitaya for the board model and puts the overlay in `z10_125` or
`z20_125`. The calibration card needs numpy on the board.

## Review fixes (26 November 2026)

Found by a review and now covered by `tb/test_review.py`:
- a commit made every channel swap coefficient banks, so configuring one
  channel flipped the others back to stale coefficients; a channel now swaps
  only if it was written since its last swap;
- the direct outputs' sum (S + tone + DC) was one bit too narrow and wrapped
  to the opposite rail under overload; it now clamps.

## Loop timing (27 November 2026)

The calibration's test tone measures the loop outside the board's own feedback
path, detection delay included (as it should be). Measured on the core
(`tb/test_timing.py`): 77 clocks from an ADC sample through a channel and the
mixer to the output sum (input window, engine, mixer and output hold), and 6
clocks from the tone's accumulator to the same sum (corrected 1 December 2026: the
first measurement, 78.6 and 8.6, was biased by correlating over windows that were not
whole numbers of cycles; now a least-squares fit, tb/timing_fit.py). `calibrate.py` removes the
tone's and the capture's timing (`levfb_model.tone_correction`) and adds the
77 clocks when it sets the damping phase; the earlier 316 ns (to the channel
output only) left the phase about 14 degrees off at 120 kHz. Tones go at 5 to
14 % from the mode, on both sides, or on the side away from other modes; over
five simulated realisations the damping phase lands within 1.3 degrees of the
best (`board/test_calibrate.py`).

## Tests

```
pip install cocotb                    # with Icarus Verilog 12
PYTHONPATH=tb python3 tb/run_tests.py
python3 board/test_calibrate.py       # the calibration against the simulated particle
```

Blocks copied unchanged from pictrap_fpga: `sincos.v`, `sin_rom.v`,
`capture.v`, `sfifo.v`, `sync_unit.v`.


## Licence

BSD 3-Clause: see `LICENSE`. Copyright (c) 2026, University College London (UCL optomechanics).
