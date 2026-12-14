"""Checks of shapes.py: the sphere unchanged, the geometry consistent, the drag against known results,
the orientation rules, and the mode suggestion and damping check."""
import math
import numpy as np
import shapes as S

gas = dict(pressure_mbar=1.0, temperature_K=295.0)
close = lambda a, b, tol: abs(a - b) <= tol * abs(b)

# 1. a sphere is exactly as before (15.8 R^2 P / (m vbar))
p = S.normalise(dict(shape="sphere", diameter_nm=143.0, material="silica (Stöber)"))
m = S.Model(p); md = m.modes(gas)
r = 71.5e-9; mass = 1850 * 4 / 3 * math.pi * r ** 3
v = math.sqrt(8 * S.KB * 295 / (math.pi * 4.65e-26)); old = 15.8 * r * r * 100.0 / (mass * v)
assert close(m.m, mass, 1e-12)
for ax in "xyz":
    assert close(md["translational"][ax]["gamma"], old, 2e-3), (md["translational"][ax]["gamma"], old)
assert md["librational"] is None and not md["anisotropic"]

# 2. geometry: analytic volume against the grid used for inertia; known inertias; extents
for q in [dict(shape="dumbbell", spacing=1.0), dict(shape="dumbbell", spacing=0.7), dict(shape="trimer", spacing=0.9),
          dict(shape="rod", diameter_nm=100, length_nm=300), dict(shape="bipyramid"), dict(shape="bipyramid", sides=5, length_nm=300, width_nm=100),
          dict(shape="spheroid", diameter_nm=150, length_nm=90), dict(shape="cuboid")]:
    q = S.normalise(q); hx, hy, hz = S._half_extents(q); n = 140
    ax = [(np.arange(n) + 0.5) / n * 2 * h - h for h in (hx, hy, hz)]
    X, Y, Z = np.meshgrid(*ax, indexing="ij"); ins = S._inside(q, np, X, Y, Z)
    vg = ins.sum() * (2 * hx / n) * (2 * hy / n) * (2 * hz / n) * 1e-27
    assert close(vg, S.volume(q), 0.02), (q["shape"], vg, S.volume(q))
    # the shape fills its stated extents
    ext = S.extents(q)
    for A, e in zip((X, Y, Z), ext):
        assert close(float(A[ins].max() - A[ins].min()), e, 0.03), (q["shape"], float(A[ins].max() - A[ins].min()), e)
q = S.normalise(dict(shape="dumbbell", spacing=1.0)); I = S.inertia(q); R = 71.5e-9; ms = S.mass(q) / 2
assert close(I[2], 2 * 0.4 * ms * R * R, 0.02) and close(I[0], 2 * (0.4 * ms * R * R + ms * R * R), 0.02), I   # parallel axes
q = S.normalise(dict(shape="rod", diameter_nm=100, length_nm=100.0))                                   # a rod as long as wide is a sphere
assert close(S.volume(q), S.volume(S.normalise(dict(shape="sphere", diameter_nm=100))), 1e-9)

# 3. drag: Epstein for the sphere (translation and rotation), sphere limits of the other shapes, published ratios
kt, kr = S.drag_tensors(dict(shape="sphere", diameter_nm=1e9))         # R = 0.5 m: Kt = 14.855 R^2
R = 0.5
assert all(close(k, 32 / 3 * (1 + math.pi / 8) * R * R, 3e-3) for k in kt), kt
assert all(close(k, 16 / 3 * R ** 4, 5e-3) for k in kr), kr
base = S.drag_tensors(S.normalise(dict(shape="sphere", diameter_nm=100)))
for q in (dict(shape="spheroid", diameter_nm=100, length_nm=100), dict(shape="rod", diameter_nm=100, length_nm=100.001)):
    kt, kr = S.drag_tensors(S.normalise(q))
    assert all(close(a, b, 5e-3) for a, b in zip(kt + kr, base[0] + base[1])), (q, kt, kr)
kt, kr = S.drag_tensors(S.normalise(dict(shape="cuboid", a_nm=100, b_nm=100, c_nm=100)))   # a cube: isotropic translation
assert max(kt) / min(kt) < 1.003 and max(kr) / min(kr) < 1.003, (kt, kr)
kt, _ = S.drag_tensors(S.normalise(dict(shape="dumbbell", spacing=1.0)));  assert close(kt[0] / kt[2], 1.258, 0.01)  # Ahn et al.
kt, _ = S.drag_tensors(S.normalise(dict(shape="dumbbell", spacing=0.95))); assert close(kt[0] / kt[2], 1.276, 0.015)
md = S.Model(dict(shape="trimer", spacing=1.0)).modes(gas)
assert close(md["translational"]["y"]["gamma"] / md["translational"]["x"]["gamma"], 1.11, 0.03)           # Schellenberg et al.
# a flat plate: the normal sees more drag than the edges; a long rod: across more than along
kt, _ = S.drag_tensors(S.normalise(dict(shape="cuboid", a_nm=400, b_nm=400, c_nm=20)));  assert kt[2] > 1.3 * kt[0]
kt, _ = S.drag_tensors(S.normalise(dict(shape="rod", diameter_nm=50, length_nm=1000)));  assert kt[0] > 1.6 * kt[2]
# the rotational table's quasi-static estimate is close to the shadow-free two-sphere value it should sit just below
_, kr = S.drag_tensors(dict(shape="dumbbell", diameter_nm=2e9, spacing=1.0))
free = 2 * (16 / 3 + 32 / 3 * (1 + math.pi / 8) * 1.0)
assert 0.9 * free < kr[0] < free, (kr[0], free)

# 4. orientation: long axis on the polarisation, the others averaged; circular: shortest axis on z
mod = S.Model(dict(shape="rod", diameter_nm=100, length_nm=400, polarisation="y")); md = mod.modes(gas)
assert md["long_axis"] == "z" and md["translational"]["y"]["gamma"] < md["translational"]["x"]["gamma"]
assert close(md["translational"]["x"]["gamma"], md["translational"]["z"]["gamma"], 1e-9)
md = S.Model(dict(shape="spheroid", diameter_nm=200, length_nm=60, polarisation="circular")).modes(gas)
assert md["orientation"] == "circular" and md["librational"] is None
assert md["translational"]["z"]["gamma"] > md["translational"]["x"]["gamma"]          # the disc's face moves along z
md = S.Model(dict(shape="cuboid", a_nm=100, b_nm=300, c_nm=150)).modes(gas)
assert md["long_axis"] == "y" and md["librational"]["gamma"] > 0
# effective "mass" for each kind of motion: kg for translation, kg m^2 for libration and rotation
assert md["translational"]["x"]["m"] > 1e-19 and md["librational"]["m"] < 1e-30

# 4b. held by another field (Paul or magnetic trap): along any lab axis, and a sphere librates; tumbling averages all
md = S.Model(dict(shape="rod", diameter_nm=100, length_nm=400, polarisation="field_z")).modes(gas)
assert md["orientation"] == "field" and md["aligned_along"] == "z" and md["librational"]
assert md["translational"]["z"]["gamma"] < md["translational"]["x"]["gamma"] == md["translational"]["y"]["gamma"]
md = S.Model(dict(shape="sphere", polarisation="field_x")).modes(gas)
assert md["librational"] and close(md["librational"]["gamma"], md["rotational"]["gamma"], 1e-9)
s = S.suggest(md, 3e5, md["librational"]["gamma"] / 2 / math.pi * 0.98)
assert not any("isotropic" in r for r in s["reasons"])
md = S.Model(dict(shape="rod", diameter_nm=100, length_nm=400, polarisation="none")).modes(gas)
assert md["librational"] is None and len({round(md["translational"][a]["gamma"], 6) for a in "xyz"}) == 1
kt, _ = S.drag_tensors(S.normalise(dict(shape="rod", diameter_nm=100, length_nm=400)))
assert close(md["translational"]["x"]["gamma"] * md["mass_kg"], S.SCALE * 100.0 / S.vbar(gas) * sum(kt) / 3, 1e-9)
assert any("not aligned" in r for r in S.suggest(md, 3e5)["reasons"])

# 5. settings are checked
for bad in (dict(shape="star"), dict(shape="rod", diameter_nm=200, length_nm=100), dict(material="unobtainium"),
            dict(material="custom"), dict(material="custom", density=50), dict(shape="dumbbell", spacing=0.3), dict(polarisation="z"), dict(polarisation="field_w")):
    try:
        S.normalise(bad); raise SystemExit(f"accepted {bad}")
    except ValueError:
        pass
assert close(S.mass(S.normalise(dict(material="custom", density=1000, diameter_nm=100))), 1000 * math.pi / 6 * 1e-21, 1e-12)

# 6. suggestions
sph = S.Model(dict(shape="sphere")).modes(gas); db = S.Model(dict(shape="dumbbell")).modes(gas)
g = sph["translational"]["x"]["gamma"] / 2 / math.pi
assert S.suggest(sph, 1e5, g)["type"] == "translational"
s = S.suggest(sph, 3e5, None, slope=-1.02); assert s["type"] == "rotational" and s["strength"] == "strong", s
s = S.suggest(db, 3e5, db["librational"]["gamma"] / 2 / math.pi, trans_freqs=[1e5, 1.2e5]); assert s["type"] == "librational", s
s = S.suggest(db, 1.1e5, db["translational"]["x"]["gamma"] / 2 / math.pi * 1.02); assert s["type"] == "translational" and s["axis"] == "x", s
s = S.suggest(sph, 1e5, g * 5); assert any("matches no prediction" in r for r in s["reasons"])
s = S.suggest(sph, 1e5, g * 5, feedback=True); assert any("feedback is on" in r for r in s["reasons"])
assert S.drift_slope([(1, 100), (2, 50), (4, 25), (8, 12.5)])[0] == -1.0 or abs(S.drift_slope([(1, 100), (2, 50), (4, 25), (8, 12.5)])[0] + 1) < 1e-9
assert S.drift_slope([(1, 100), (1.2, 100), (1.4, 100), (1.5, 100)])[0] is None       # too little pressure span

# 7. the damping check
tr = db["translational"]; hz = lambda a: tr[a]["gamma"] / 2 / math.pi
ok = S.check(db, [dict(k=0, label="x", type="translational", axis="x", width_hz=hz("x")),
                  dict(k=1, label="y", type="translational", axis="y", width_hz=hz("y"))])
assert all(abs(r["ratio"] - 1) < 1e-9 and not r["note"] for r in ok["rows"]) and "predicted for this shape" in ok["notes"][0], ok
both = S.check(db, [dict(k=0, label="x", type="translational", axis="x", width_hz=1.5 * hz("x")),
                    dict(k=1, label="y", type="translational", axis="y", width_hz=1.5 * hz("y"))])
assert any("pressure, the gas temperature" in n for n in both["notes"]), both
swap = S.check(db, [dict(k=0, label="x", type="translational", axis="x", width_hz=hz("y")),
                    dict(k=1, label="y", type="translational", axis="y", width_hz=hz("y")),
                    dict(k=2, label="z", type="translational", axis="z", width_hz=hz("z"))])
assert any("which axis is which" in n for n in swap["notes"]), swap
lone = S.check(sph, [dict(k=0, label="a", type="librational", width_hz=10.0)])
assert "does not librate" in lone["rows"][0]["note"]
fb = S.check(sph, [dict(k=0, label="x", type="translational", axis="x", width_hz=50.0, feedback=True)])
assert fb["rows"][0]["ratio"] is None and "feedback" in fb["rows"][0]["note"]
# 8. a spheroid's aspect ratio back from its damping ratio, and its size from the damping along the held axis
for ar in (0.6, 0.85, 0.97, 1.03, 1.15, 1.6, 2.5):
    for pol in ("x", "field_z"):
        q = S.normalise(dict(shape="spheroid", diameter_nm=150, length_nm=150 * ar, polarisation=pol, material="silica (fused)"))
        r = S.damping_ratio(q); sol = S.aspect_from_ratio(r, pol)
        side = "prolate" if ar > 1 else "oblate"
        assert sol[side] is not None and close(sol[side], ar, 0.004), (ar, pol, r, sol)
        other = sol["oblate" if side == "prolate" else "prolate"]
        assert other is None or (other - 1) * (ar - 1) < 0                 # the mirror solution, on the other side
        a = "x" if pol == "x" else "z"
        g = S.Model(q).modes(gas)["translational"][a]["gamma"]
        assert close(S.spheroid_size(sol[side], g, gas, q), 150, 0.01)
assert S.aspect_from_ratio(1.0)["prolate"] == 1.0 and S.aspect_from_ratio(0.97)["prolate"] in (None, 1.0)
assert S.Model(dict(shape="spheroid", diameter_nm=143, length_nm=144)).modes(gas)["librational"]   # nearly spherical still librates
try:
    S.damping_ratio(S.normalise(dict(shape="spheroid", polarisation="circular"))); raise SystemExit("circular accepted")
except ValueError:
    pass
print("all shape checks passed")
