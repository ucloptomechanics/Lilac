"""Phase of a sampled sine by least squares (sin, cos and an offset fitted together):
exact for any window length. Correlating with a sine over a window that is not a whole
number of cycles is biased by the mirror-image frequency; that bias crept into the
timing constants measured before (FB_PATH_CLOCKS 46.66, TONE_PATH_CLOCKS 13.05, ...)."""
import math
import numpy as np


def fit_phase(ph, vals):
    """vals ~ a sin(ph) + b cos(ph) + c: returns the amplitude and the phase lag d
    (vals ~ A sin(ph - d)), d in radians."""
    ph = np.asarray(ph, float); v = np.asarray(vals, float)
    m = np.column_stack([np.sin(ph), np.cos(ph), np.ones_like(ph)])
    a, b, _ = np.linalg.lstsq(m, v, rcond=None)[0]
    return math.hypot(a, b), -math.atan2(b, a)


def delay_clocks(t, vals, w):
    """The delay in clocks of a sampled sine sin(w t) (w in rad per clock)."""
    _, d = fit_phase(np.asarray(t, float) * w, vals)
    return d / w
