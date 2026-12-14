"""The levitated particle: shape, size and material; its mass and moments of inertia; its gas damping for
each kind of motion; how it sits in the trap; and which motion a spectral peak is likely to be.

Gas damping: free-molecular flow (mean free path much larger than the particle, true below about 10 mbar
for 100 nm particles), diffuse re-emission with full accommodation at the gas temperature (Epstein). For a
convex body every surface element contributes on its own (exact):
    dF = -(P / vbar) (8/pi) [ (1/4 + pi/8) n n^T + I/4 ] u_local dA
and the integrals over the surface give the translational tensor Kt (F = -(P/vbar) Kt u) and the rotational
one Kr (torque = -(P/vbar) Kr w). A dumbbell and a trimer are not convex (molecules bounce between the
spheres), so their tensors come from a test-particle Monte Carlo (tools/shape_tables.py): translation exact,
rotation in the usual quasi-static approximation. Checks: the sphere gives Epstein's 32/3 (1 + pi/8) R^2;
a dumbbell of touching spheres gives Kt_perp/Kt_par = 1.256 (Ahn et al., PRL 121, 033603: 1.258); a
triangular trimer gives 1.13 between the polarisation axis and the others (Schellenberg et al.,
arXiv:2306.17515, measured 1.11).

All the damping rates are scaled by 15.8 / 14.855 so that a sphere's is exactly Lilac's earlier
15.8 R^2 P / (m vbar): nothing changes for spheres.

In the trap (linear polarisation): the particle's longest axis lines up with the polarisation; it turns
freely about that axis, so the other two directions see the average of the other two body axes. The long
axis librates about the two other axes. With circular polarisation an anisotropic particle spins about its
shortest axis, which lines up with the beam (z). In a trap that is not optical (a Paul trap, a magnetic
trap) the particle can be held by another field: its long axis (or, for a magnetic particle, its moment)
along a chosen lab axis, librating about the other two whatever its shape (a magnetised sphere librates
too). Not aligned: it tumbles, every direction sees the average of the three body axes, and nothing
librates.
"""
import math

KB = 1.380649e-23
GAS_MASS = {"N2": 4.65e-26}                     # kg per molecule
SCALE = 15.8 / (32.0 / 3.0 * (1.0 + math.pi / 8.0))

DENSITY = {                                     # kg/m^3
    "silica (Stöber)": 1850.0,
    "silica (fused)": 2200.0,
    "silicon": 2329.0,
    "diamond": 3510.0,
    "polystyrene": 1050.0,
    "PMMA": 1180.0,
    "YIG": 5170.0,
    "NdFeB": 7500.0,
}
MATERIALS = list(DENSITY) + ["custom"]

# name, fields (key, label, default, min, max), and a one-line description for the page
SHAPES = {
    "sphere": dict(name="sphere", fields=[("diameter_nm", "Diameter (nm)", 143.0, 5, 20000)],
                   about="A sphere: the same gas damping in every direction, and no libration."),
    "dumbbell": dict(name="dumbbell (two spheres)",
                     fields=[("diameter_nm", "Sphere diameter (nm)", 143.0, 5, 20000),
                             ("spacing", "Centre spacing / diameter", 1.0, 0.6, 1.0)],
                     about="Two equal spheres; spacing 1 when they touch, less when they are fused. Its axis lines up with the polarisation."),
    "trimer": dict(name="trimer (three spheres)",
                   fields=[("diameter_nm", "Sphere diameter (nm)", 143.0, 5, 20000),
                           ("spacing", "Centre spacing / diameter", 1.0, 0.87, 1.0)],
                   about="Three equal spheres in a triangle; spacing 1 when they touch. Its plane holds the polarisation."),
    "rod": dict(name="rod (rounded ends)",
                fields=[("diameter_nm", "Diameter (nm)", 100.0, 5, 20000), ("length_nm", "Length, end to end (nm)", 300.0, 5, 50000)],
                about="A cylinder with hemispherical ends. Its axis lines up with the polarisation."),
    "spheroid": dict(name="spheroid",
                     fields=[("diameter_nm", "Equatorial diameter (nm)", 143.0, 5, 20000), ("length_nm", "Length along the axis (nm)", 200.0, 5, 50000)],
                     about="Prolate (cigar) when the length is the larger, oblate (disc) when it is the smaller."),
    "cuboid": dict(name="cuboid",
                   fields=[("a_nm", "Edge a (nm)", 200.0, 5, 50000), ("b_nm", "Edge b (nm)", 120.0, 5, 50000), ("c_nm", "Edge c (nm)", 100.0, 5, 50000)],
                   about="A rectangular block; its longest edge lines up with the polarisation."),
    "bipyramid": dict(name="bipyramid",
                      fields=[("sides", "Base sides (4 or 5)", 4, 4, 5), ("length_nm", "Length, tip to tip (nm)", 200.0, 5, 50000),
                              ("width_nm", "Base width, corner to corner (nm)", 141.0, 5, 50000)],
                      about="Two pyramids base to base (square base: an octahedron when the length equals the width; five sides: like gold nanobipyramids)."),
}

POLARISATIONS = {"x": "optical, linear along x", "y": "optical, linear along y", "circular": "optical, circular (beam along z)",
                 "field_x": "held by another field, along x", "field_y": "held by another field, along y",
                 "field_z": "held by another field, along z", "none": "not aligned (tumbling)"}
MODE_TYPES = ("translational", "librational", "rotational")

# test-particle Monte Carlo (tools/shape_tables.py); sphere radius 1, about the centre of mass:
# (spacing, Kt across the axis or in the plane, Kt along the axis or normal, Kr across / in plane, Kr along / normal)
UNION_TABLES = {
    "dumbbell": [(0.6, 25.16, 20.014, 19.66, 9.449), (0.65, 25.92, 20.487, 21.682, 9.702), (0.7, 26.58, 20.924, 23.757, 9.87),
                 (0.75, 27.215, 21.345, 26.011, 10.047), (0.8, 27.837, 21.837, 28.382, 10.181), (0.85, 28.354, 22.211, 30.891, 10.303),
                 (0.9, 28.843, 22.642, 33.609, 10.412), (0.95, 29.27, 23.11, 36.417, 10.477), (1.0, 29.556, 23.532, 39.407, 10.534)],
    "trimer": [(0.87, 32.741, 41.316, 35.835, 51.944), (0.9, 33.23, 42.149, 37.572, 54.925),
               (0.95, 34.152, 43.283, 40.639, 60.473), (1.0, 34.937, 44.062, 43.798, 66.169)],
}


def _num(p, key, default=None):
    v = p.get(key, default)
    if v in (None, ""):
        raise ValueError(f"{key} is missing")
    return float(v)


def normalise(p: dict) -> dict:
    """The particle settings, checked and with defaults for the chosen shape. Raises ValueError."""
    q = dict(p)
    shape = q.get("shape") or "sphere"
    if shape not in SHAPES:
        raise ValueError(f"unknown shape {shape}")
    q["shape"] = shape
    for key, label, default, lo, hi in SHAPES[shape]["fields"]:
        v = q.get(key, default)
        v = default if v in (None, "") else float(v)
        if not lo <= v <= hi:
            raise ValueError(f"{label}: {v:g} is outside {lo:g} to {hi:g}")
        q[key] = int(round(v)) if key == "sides" else v
    if shape == "rod" and q["length_nm"] < q["diameter_nm"]:
        raise ValueError("a rod's length (end to end) must be at least its diameter")
    mat = q.get("material") or "silica (Stöber)"
    if mat not in MATERIALS:
        raise ValueError(f"unknown material {mat}")
    q["material"] = mat
    if mat == "custom":
        d = q.get("density")
        if d in (None, "") or not 100 <= float(d) <= 25000:
            raise ValueError("a custom material needs a density from 100 to 25000 kg/m³")
        q["density"] = float(d)
    pol = q.get("polarisation") or "x"
    if pol not in POLARISATIONS:
        raise ValueError(f"alignment is one of {', '.join(POLARISATIONS)}")
    q["polarisation"] = pol
    return q


def density(p: dict) -> float:
    return float(p["density"]) if p.get("material") == "custom" else DENSITY[p["material"]]


def _lens(R, d):                                # volume shared by two spheres of radius R, centres d apart
    return 0.0 if d >= 2 * R else math.pi * (4 * R + d) * (2 * R - d) ** 2 / 12.0


def volume(p: dict) -> float:
    """m^3."""
    s = p["shape"]
    if s == "sphere":
        return math.pi / 6 * (p["diameter_nm"] * 1e-9) ** 3
    if s in ("dumbbell", "trimer"):
        R = p["diameter_nm"] * 0.5e-9; d = 2 * R * p["spacing"]; n = 2 if s == "dumbbell" else 3
        return n * 4.0 / 3.0 * math.pi * R ** 3 - (1 if n == 2 else 3) * _lens(R, d)
    if s == "rod":
        r = p["diameter_nm"] * 0.5e-9; L = p["length_nm"] * 1e-9
        return math.pi * r * r * (L - 2 * r) + 4.0 / 3.0 * math.pi * r ** 3
    if s == "spheroid":
        a = p["diameter_nm"] * 0.5e-9; c = p["length_nm"] * 0.5e-9
        return 4.0 / 3.0 * math.pi * a * a * c
    if s == "cuboid":
        return p["a_nm"] * p["b_nm"] * p["c_nm"] * 1e-27
    if s == "bipyramid":
        n = p["sides"]; rho = p["width_nm"] * 0.5e-9; L = p["length_nm"] * 1e-9
        return 0.5 * n * rho * rho * math.sin(2 * math.pi / n) * L / 3.0
    raise ValueError(s)


def mass(p: dict) -> float:
    return density(p) * volume(p)


# ---------------------------------------------------------------- geometry (body frame, centre of mass at 0)
def _inside(p, np, X, Y, Z):
    s = p["shape"]
    if s == "sphere":
        R = p["diameter_nm"] / 2
        return X * X + Y * Y + Z * Z <= R * R
    if s in ("dumbbell", "trimer"):
        R = p["diameter_nm"] / 2
        ins = np.zeros(X.shape, bool)
        for c in _centres(p):
            ins |= (X - c[0]) ** 2 + (Y - c[1]) ** 2 + (Z - c[2]) ** 2 <= R * R
        return ins
    if s == "rod":
        r = p["diameter_nm"] / 2; h = p["length_nm"] / 2 - r
        zc = np.clip(Z, -h, h)
        return X * X + Y * Y + (Z - zc) ** 2 <= r * r
    if s == "spheroid":
        a = p["diameter_nm"] / 2; c = p["length_nm"] / 2
        return (X * X + Y * Y) / (a * a) + Z * Z / (c * c) <= 1
    if s == "cuboid":
        return (np.abs(X) <= p["a_nm"] / 2) & (np.abs(Y) <= p["b_nm"] / 2) & (np.abs(Z) <= p["c_nm"] / 2)
    if s == "bipyramid":
        n = p["sides"]; rho = p["width_nm"] / 2; h = p["length_nm"] / 2
        scale = 1 - np.abs(Z) / h
        apo = rho * math.cos(math.pi / n)
        m = np.full(X.shape, -np.inf)
        for k in range(n):
            al = (2 * k + 1) * math.pi / n
            m = np.maximum(m, X * math.cos(al) + Y * math.sin(al))
        return (scale >= 0) & (m <= apo * scale)
    raise ValueError(s)


def _centres(p):
    d = p["diameter_nm"] * p["spacing"]
    if p["shape"] == "dumbbell":
        return [(0.0, 0.0, d / 2), (0.0, 0.0, -d / 2)]
    rc = d / math.sqrt(3)
    return [(rc * math.cos(a), rc * math.sin(a), 0.0) for a in (0.0, 2 * math.pi / 3, 4 * math.pi / 3)]


def _half_extents(p):                           # nm, along body x, y, z
    s = p["shape"]
    if s == "sphere":
        R = p["diameter_nm"] / 2; return (R, R, R)
    if s == "dumbbell":
        R = p["diameter_nm"] / 2; return (R, R, R + p["diameter_nm"] * p["spacing"] / 2)
    if s == "trimer":
        R = p["diameter_nm"] / 2; rc = p["diameter_nm"] * p["spacing"] / math.sqrt(3)
        return (rc + R, rc * math.sin(math.pi / 3) + R, R)
    if s == "rod":
        r = p["diameter_nm"] / 2; return (r, r, p["length_nm"] / 2)
    if s == "spheroid":
        a = p["diameter_nm"] / 2; return (a, a, p["length_nm"] / 2)
    if s == "cuboid":
        return (p["a_nm"] / 2, p["b_nm"] / 2, p["c_nm"] / 2)
    if s == "bipyramid":
        rho = p["width_nm"] / 2; return (rho, rho, p["length_nm"] / 2)
    raise ValueError(s)


def extents(p):
    """Full extents (nm) along body x, y, z (a five-sided bipyramid's base is narrower across than along)."""
    if p["shape"] == "trimer":
        R = p["diameter_nm"] / 2; rc = p["diameter_nm"] * p["spacing"] / math.sqrt(3)
        return (1.5 * rc + 2 * R, 2 * rc * math.sin(math.pi / 3) + 2 * R, 2 * R)
    if p["shape"] == "bipyramid" and p["sides"] % 2:
        n = p["sides"]; rho = p["width_nm"] / 2
        return (rho * (1 + math.cos(math.pi / n)), 2 * rho * math.sin(math.pi * (n // 2) / n), p["length_nm"])
    return tuple(2 * h for h in _half_extents(p))


def inertia(p: dict):
    """Principal moments of inertia about body x, y, z (kg m^2), by integrating over a grid."""
    import numpy as np
    s = p["shape"]; m = mass(p)
    if s == "sphere":
        I = 0.4 * m * (p["diameter_nm"] * 0.5e-9) ** 2; return (I, I, I)
    if s == "spheroid":
        a = p["diameter_nm"] * 0.5e-9; c = p["length_nm"] * 0.5e-9
        return (0.2 * m * (a * a + c * c), 0.2 * m * (a * a + c * c), 0.4 * m * a * a)
    if s == "cuboid":
        a, b, c = (p[k] * 1e-9 for k in ("a_nm", "b_nm", "c_nm"))
        return (m * (b * b + c * c) / 12, m * (a * a + c * c) / 12, m * (a * a + b * b) / 12)
    hx, hy, hz = _half_extents(p); n = 80
    ax = [(np.arange(n) + 0.5) / n * 2 * h - h for h in (hx, hy, hz)]
    X, Y, Z = np.meshgrid(*ax, indexing="ij")
    ins = _inside(p, np, X, Y, Z)
    cnt = ins.sum()
    x2, y2, z2 = (float((A[ins] ** 2).sum()) / cnt * 1e-18 for A in (X, Y, Z))
    return (m * (y2 + z2), m * (x2 + z2), m * (x2 + y2))


def _surface(p, np, n=100):
    """Points, outward normals and areas (nm, nm^2) over a convex shape's surface."""
    s = p["shape"]
    P, N, A = [], [], []

    def param(f, u0, u1, v0, v1, nu, nv):      # r(u, v): normals and areas from the cross product
        u = u0 + (np.arange(nu) + 0.5) / nu * (u1 - u0); v = v0 + (np.arange(nv) + 0.5) / nv * (v1 - v0)
        U, V = np.meshgrid(u, v, indexing="ij"); du, dv = (u1 - u0) / nu, (v1 - v0) / nv; e = 1e-6
        r = f(U, V); ru = (f(U + e, V) - f(U - e, V)) / (2 * e); rv = (f(U, V + e) - f(U, V - e)) / (2 * e)
        cr = np.cross(ru, rv); a = np.linalg.norm(cr, axis=-1)
        P.append(r.reshape(-1, 3)); N.append((cr / a[..., None]).reshape(-1, 3)); A.append((a * du * dv).reshape(-1))

    def tri(a, b, c, m=40):                    # a flat triangle, subdivided
        a, b, c = (np.asarray(t, float) for t in (a, b, c))
        nrm = np.cross(b - a, c - a); area = np.linalg.norm(nrm) / 2; nrm = nrm / (2 * area)
        if np.dot(nrm, a + b + c) < 0:
            nrm = -nrm
        i, j = np.meshgrid(np.arange(m), np.arange(m), indexing="ij"); keep = i + j < m
        pts = []
        for (ii, jj, off) in ((i[keep], j[keep], 1 / 3), ):
            pts.append(a + np.outer((ii + off) / m, b - a) + np.outer((jj + off) / m, c - a))
        i2, j2 = i[(i + j) < m - 1], j[(i + j) < m - 1]
        pts.append(a + np.outer((i2 + 2 / 3) / m, b - a) + np.outer((j2 + 2 / 3) / m, c - a))
        pts = np.concatenate(pts)
        P.append(pts); N.append(np.tile(nrm, (len(pts), 1))); A.append(np.full(len(pts), area / (m * m)))

    if s in ("sphere", "spheroid"):
        a = p["diameter_nm"] / 2; c = a if s == "sphere" else p["length_nm"] / 2
        param(lambda t, f: np.stack([a * np.sin(t) * np.cos(f), a * np.sin(t) * np.sin(f), c * np.cos(t)], -1),
              0, math.pi, 0, 2 * math.pi, n, 2 * n)
    elif s == "rod":
        r = p["diameter_nm"] / 2; h = p["length_nm"] / 2 - r
        param(lambda z, f: np.stack([r * np.cos(f), r * np.sin(f), z], -1), -h, h, 0, 2 * math.pi, max(4, n // 2), 2 * n) if h > 0 else None
        for sg in (1, -1):
            param(lambda t, f, sg=sg: np.stack([r * np.sin(t) * np.cos(f), r * np.sin(t) * np.sin(f), sg * (h + r * np.cos(t))], -1),
                  0, math.pi / 2, 0, 2 * math.pi, n // 2, 2 * n)
    elif s == "cuboid":
        hx, hy, hz = p["a_nm"] / 2, p["b_nm"] / 2, p["c_nm"] / 2
        for sg in (1, -1):
            param(lambda u, v, sg=sg: np.stack([sg * hx + 0 * u, sg * u, v], -1), -hy, hy, -hz, hz, n // 2, n // 2)
            param(lambda u, v, sg=sg: np.stack([sg * u, sg * hy + 0 * u, v], -1), -hx, hx, -hz, hz, n // 2, n // 2)
            param(lambda u, v, sg=sg: np.stack([sg * u, v, sg * hz + 0 * u], -1), -hx, hx, -hy, hy, n // 2, n // 2)
    elif s == "bipyramid":
        k = p["sides"]; rho = p["width_nm"] / 2; h = p["length_nm"] / 2
        base = [(rho * math.cos(2 * math.pi * i / k), rho * math.sin(2 * math.pi * i / k), 0.0) for i in range(k)]
        for i in range(k):
            for apex in ((0, 0, h), (0, 0, -h)):
                tri(base[i], base[(i + 1) % k], apex)
    else:
        raise ValueError(s)
    P, N, A = np.concatenate(P), np.concatenate(N), np.concatenate(A)
    if s == "cuboid":                          # the parametrisation's normals point in or out: make them out
        flip = np.einsum("ij,ij->i", N, P) < 0; N[flip] = -N[flip]
    return P, N, A


def drag_tensors(p: dict):
    """Diagonals of Kt (m^2) and Kr (m^4) in the body frame: F = -(P/vbar) Kt u, torque = -(P/vbar) Kr w."""
    s = p["shape"]
    if s in ("dumbbell", "trimer"):
        R = p["diameter_nm"] * 0.5e-9
        tab = UNION_TABLES[s]; sp = p["spacing"]
        for (s0, *a), (s1, *b) in zip(tab, tab[1:]):
            if s0 <= sp <= s1 + 1e-12:
                w = (sp - s0) / (s1 - s0)
                kt_x, kt_z, kr_x, kr_z = [(1 - w) * x + w * y for x, y in zip(a, b)]
                break
        else:
            raise ValueError("spacing outside the table")
        return (kt_x * R * R, kt_x * R * R, kt_z * R * R), (kr_x * R ** 4, kr_x * R ** 4, kr_z * R ** 4)
    if s == "sphere":                            # Epstein, exactly
        R = p["diameter_nm"] * 0.5e-9
        return (32.0 / 3.0 * (1 + math.pi / 8) * R * R,) * 3, (16.0 / 3.0 * R ** 4,) * 3
    import numpy as np
    P, N, A = _surface(p, np)
    P = P * 1e-9; A = A * 1e-18
    a = 0.25 + math.pi / 8
    Kt = (8 / math.pi) * (a * np.einsum("i,ij,ik->jk", A, N, N) + 0.25 * A.sum() * np.eye(3))
    Kr = np.zeros((3, 3))
    for j in range(3):
        u = np.cross(np.eye(3)[j], P)
        f = (8 / math.pi) * (a * np.einsum("ij,ij->i", N, u)[:, None] * N + 0.25 * u) * A[:, None]
        Kr[:, j] = np.cross(P, f).sum(0)
    return tuple(float(Kt[i, i]) for i in range(3)), tuple(float(Kr[i, i]) for i in range(3))


# ---------------------------------------------------------------- in the trap
def anisotropic(p: dict) -> bool:
    e = extents(p)
    return max(e) / min(e) > 1.001


def orientation(p: dict):
    """Which body axis lies along each lab axis: (long, others) for linear polarisation, (spin, others) for
    circular. Returns dict(kind, along={lab axis: body index or None (averaged)}, lib=[body axes], spin=body axis)."""
    e = extents(p); pol = p.get("polarisation", "x")
    if pol == "none":                            # tumbling: every lab axis sees the average of all three
        return dict(kind="none", spin=None, rest=[0, 1, 2], along={"x": None, "y": None, "z": None}, lib=[])
    if pol.startswith("field_"):                 # held by another field: the long axis (or the moment) along it
        lab = pol[-1]
        long = max(range(3), key=lambda i: (e[i], -i)) if anisotropic(p) else 2
        rest = [i for i in range(3) if i != long]
        along = {a: None for a in "xyz"}; along[lab] = long
        return dict(kind="field", spin=long, rest=rest, along=along, lib=rest, axis=lab)
    if pol == "circular":
        spin = min(range(3), key=lambda i: (e[i], -i))
        rest = [i for i in range(3) if i != spin]
        return dict(kind="circular", spin=spin, rest=rest, along={"x": None, "y": None, "z": spin}, lib=[])
    long = max(range(3), key=lambda i: (e[i], -i))
    rest = [i for i in range(3) if i != long]
    other = "y" if pol == "x" else "x"
    return dict(kind="linear", spin=long, rest=rest, along={pol: long, other: None, "z": None}, lib=rest)


def vbar(gas: dict) -> float:
    return math.sqrt(8.0 * KB * float(gas["temperature_K"]) / (math.pi * GAS_MASS[gas.get("gas", "N2")]))


class Model:
    """Everything that depends only on the particle (cached by the server until the particle changes)."""

    def __init__(self, particle: dict):
        self.p = normalise(particle)
        self.m = mass(self.p)
        self.I = inertia(self.p)
        self.Kt, self.Kr = drag_tensors(self.p)
        self.o = orientation(self.p)
        self.aniso = anisotropic(self.p)

    def _avg(self, K, idx):
        return sum(K[i] for i in idx) / len(idx)

    def modes(self, gas: dict) -> dict:
        """Predicted damping (rad/s) and effective mass or inertia for each kind of motion, at gas['pressure_mbar']."""
        f = SCALE * float(gas["pressure_mbar"]) * 100.0 / vbar(gas)
        o = self.o
        trans = {}
        for ax in ("x", "y", "z"):
            b = o["along"][ax]
            K = self.Kt[b] if b is not None else self._avg(self.Kt, o["rest"])
            trans[ax] = dict(m=self.m, gamma=f * K / self.m)
        aligned = {"linear": self.p.get("polarisation"), "field": o.get("axis")}.get(o["kind"])
        out = dict(translational=trans, mass_kg=self.m, inertia=list(self.I), anisotropic=self.aniso,
                   orientation=o["kind"], aligned_along=aligned,
                   long_axis="xyz"[o["spin"]] if o["kind"] in ("linear", "field") else None)   # the body axis held
        if o["lib"] and (self.aniso or o["kind"] == "field"):
            Ilib = self._avg(self.I, o["lib"])
            g = sum(f * self.Kr[i] / self.I[i] for i in o["lib"]) / len(o["lib"])
            out["librational"] = dict(m=Ilib, gamma=g)
        else:
            out["librational"] = None
        i = o["spin"]
        if i is None:                                # tumbling: the average over the three axes
            out["rotational"] = dict(m=sum(self.I) / 3, gamma=sum(f * self.Kr[j] / self.I[j] for j in range(3)) / 3)
        else:
            out["rotational"] = dict(m=self.I[i], gamma=f * self.Kr[i] / self.I[i])
        return out


# ---------------------------------------------------------------- which motion is a peak?
def drift_slope(hist):
    """d ln f / d ln p from (pressure, frequency) pairs; None unless the pressure spans a factor of 2."""
    pts = [(math.log(p), math.log(f)) for p, f in hist if p and f and p > 0 and f > 0]
    if len(pts) < 4:
        return None, 1.0
    xs = [a for a, _ in pts]; span = math.exp(max(xs) - min(xs))
    if span < 2:
        return None, span
    mx = sum(xs) / len(xs); my = sum(b for _, b in pts) / len(pts)
    sxx = sum((a - mx) ** 2 for a in xs)
    return sum((a - mx) * (b - my) for a, b in pts) / sxx, span


def suggest(pred: dict, f_hz=None, width_hz=None, slope=None, feedback=False, trans_freqs=()):
    """The likely kind of motion for a peak, with the reasons. pred is Model.modes(); width_hz the measured
    linewidth (FWHM) with the feedback off; slope = d ln f / d ln p over at least a factor 2 in pressure;
    trans_freqs the frequencies of peaks already marked translational. Returns dict(type, axis, strength, reasons)."""
    reasons, score = [], {t: 0.0 for t in MODE_TYPES}
    lib = pred.get("librational")
    if pred.get("orientation") == "none":
        score["librational"] -= 3
        reasons.append("the particle is set as not aligned (tumbling): no libration expected")
    elif pred.get("orientation") == "field":
        pass                                     # held by a field: any shape can librate
    elif not pred.get("anisotropic"):
        score["librational"] -= 3
        reasons.append("the particle is set as isotropic (a sphere) in an optical trap: no libration expected")
    elif pred.get("orientation") == "circular":
        score["librational"] -= 1
        reasons.append("with circular polarisation an anisotropic particle spins rather than librates")
    if slope is not None:
        if abs(slope + 1) < 0.35:
            score["rotational"] += 4
            reasons.append(f"its frequency goes as pressure^{slope:.2f}: a free rotation (about 1/p, set by gas drag)")
        elif abs(slope) < 0.15:
            score["rotational"] -= 3
            reasons.append("its frequency does not move with pressure: a trapped motion, not a free rotation")
    else:
        score["rotational"] -= 0.5
    best_axis = None
    if width_hz and width_hz > 0:
        if feedback:
            reasons.append("the linewidth was not compared: the feedback is on for it")
        else:
            g = 2 * math.pi * width_hz
            cands = [("translational", ax, d["gamma"]) for ax, d in pred["translational"].items()]
            if lib:
                cands.append(("librational", None, lib["gamma"]))
            err = [(abs(math.log(g / c)), t, ax, c) for t, ax, c in cands]
            err.sort(key=lambda e: e[0])
            e0, t0, ax0, c0 = err[0]
            if e0 < math.log(1.6):
                score[t0] += 2 if (len(err) < 2 or err[1][1] == t0 or err[1][0] - e0 > 0.2) else 1
                best_axis = ax0
                reasons.append(f"its linewidth, {width_hz:.3g} Hz, is close to the {t0} damping predicted "
                               f"({c0 / 2 / math.pi:.3g} Hz{', ' + ax0 if ax0 else ''})")
            else:
                reasons.append(f"its linewidth, {width_hz:.3g} Hz, matches no prediction within a factor 1.6 "
                               f"(closest: {t0}, {c0 / 2 / math.pi:.3g} Hz); check the pressure and the particle")
    if f_hz and trans_freqs and lib and pred.get("orientation") == "linear":
        if f_hz > 1.5 * max(trans_freqs):
            score["librational"] += 0.5
            reasons.append("it is well above the translational peaks, where librations usually are")
        elif f_hz < max(trans_freqs):
            score["librational"] -= 0.5
    score["translational"] += 0.6                    # the usual case
    t = max(MODE_TYPES, key=lambda k: score[k])
    ranked = sorted(score.values(), reverse=True)
    strength = "strong" if ranked[0] - ranked[1] >= 2 else "weak"
    return dict(type=t, axis=best_axis if t == "translational" else None, strength=strength, reasons=reasons, score=score)


def check(pred: dict, items):
    """Compare measured linewidths with the predictions for the assigned kinds of motion. items: list of
    dict(k, label, type, axis, width_hz, feedback). Returns dict(rows, notes)."""
    rows = []
    for it in items:
        t = it.get("type") or "translational"
        if t == "rotational":
            rows.append(dict(it, predicted_hz=None, ratio=None, note="free rotation: its linewidth is not set by the gas alone"))
            continue
        if t == "librational" and not pred.get("librational"):
            rows.append(dict(it, predicted_hz=None, ratio=None,
                             note="marked librational, but the particle as set does not librate (a sphere in an optical trap, circular polarisation, or not aligned)"))
            continue
        g = pred["librational"]["gamma"] if t == "librational" else pred["translational"][it.get("axis") or "x"]["gamma"]
        w = it.get("width_hz")
        if not w or it.get("feedback"):
            rows.append(dict(it, predicted_hz=g / 2 / math.pi, ratio=None,
                             note="feedback on: not compared" if it.get("feedback") else "no linewidth measured"))
            continue
        rows.append(dict(it, predicted_hz=g / 2 / math.pi, ratio=2 * math.pi * w / g, note=""))
    rated = [r for r in rows if r["ratio"]]
    notes = []
    if rated:
        lr = sorted(math.log(r["ratio"]) for r in rated)
        med = math.exp(lr[len(lr) // 2])
        common = len(rated) >= 2 and all(abs(math.log(r["ratio"] / med)) < math.log(1.2) for r in rated)
        if common and abs(math.log(med)) > math.log(1.3):
            notes.append(f"every mode's linewidth is about {med:.2f} times its prediction: the pressure, the gas temperature, "
                         "the particle's size or its density is probably off, rather than the assignments")
        for r in rated:
            rel = r["ratio"] / (med if common else 1.0)
            if not common and (r["ratio"] > 1.5 or r["ratio"] < 1 / 1.5):
                r["note"] = (f"{r['ratio']:.2f} times the {r['type']} prediction: "
                             + ("another kind of motion, extra damping (feedback, laser noise) or a wrong pressure?" if r["ratio"] > 1 else
                                "a narrower line than gas damping allows: is it another kind of motion, or the pressure lower than set?"))
            elif common and abs(math.log(rel)) > math.log(1.2):
                r["note"] = f"{rel:.2f} times the others' agreement: check this mode's assignment"
        tr = [r for r in rated if r["type"] == "translational"]
        if len(tr) >= 2:
            a, b = sorted(tr, key=lambda r: r["predicted_hz"])[0], sorted(tr, key=lambda r: r["predicted_hz"])[-1]
            pr = b["predicted_hz"] / a["predicted_hz"]; mr = b["width_hz"] / a["width_hz"]
            if pr > 1.08 or mr > 1.08:
                notes.append(f"{b.get('label') or b['k']} against {a.get('label') or a['k']}: linewidth ratio {mr:.2f} measured, "
                             f"{pr:.2f} predicted for this shape" + ("" if abs(math.log(mr / pr)) < math.log(1.12) else
                                                                   " — the shape, or which axis is which, may be off"))
    return dict(rows=rows, notes=notes)


# ---------------------------------------------------------------- a spheroid's aspect ratio from its damping
def _aligned_axes(p):
    """The lab axis the particle is held along, and the two across it (None if it is not held)."""
    pol = p.get("polarisation", "x")
    if pol in ("x", "y"):
        a = pol
    elif pol.startswith("field_"):
        a = pol[-1]
    else:
        return None, []
    return a, [b for b in "xyz" if b != a]


def damping_ratio(p: dict) -> float:
    """Translational damping across the held axis over along it (the average across: the particle turns
    freely about the held axis). Independent of the pressure, gas, density and size."""
    a, across = _aligned_axes(p)
    if a is None:
        raise ValueError("the particle must be held (linear polarisation, or another field) for its shape to show")
    md = Model(p).modes(dict(pressure_mbar=1.0, temperature_K=295.0))["translational"]
    return sum(md[b]["gamma"] for b in across) / len(across) / md[a]["gamma"]


_RATIO_GRID = {}


def _grid(pol):
    key = pol if pol in ("x", "y") else "field"
    if key not in _RATIO_GRID:
        ars = [0.3 + 0.025 * i for i in range(29)] + [1.0] + [1.0 + 0.025 * i for i in range(1, 41)] + [2.0 + 0.1 * i for i in range(1, 21)]
        pts = []
        for ar in ars:
            q = normalise(dict(shape="spheroid", diameter_nm=100.0, length_nm=100.0 * ar, polarisation=pol))
            pts.append((ar, damping_ratio(q)))
        _RATIO_GRID[key] = pts
    return _RATIO_GRID[key]


def aspect_from_ratio(ratio: float, pol: str = "x"):
    """The aspect ratios (length / equatorial diameter) of an aligned spheroid whose damping ratio is
    `ratio`: dict(prolate=..., oblate=...), each None when outside 0.3 to 4."""
    pts = _grid(pol)
    out = {}
    for name, seg in (("oblate", [q for q in pts if q[0] <= 1.0]), ("prolate", [q for q in pts if q[0] >= 1.0])):
        seg = sorted(seg, key=lambda q: q[1])                  # the ratio rises away from 1 on both sides
        if ratio <= seg[0][1]:
            out[name] = 1.0 if ratio >= 1.0 - 1e-9 or abs(ratio - seg[0][1]) < 1e-9 else None
            continue
        out[name] = None
        for (a0, r0), (a1, r1) in zip(seg, seg[1:]):
            if r0 <= ratio <= r1:
                out[name] = a0 + (a1 - a0) * (ratio - r0) / (r1 - r0) if r1 > r0 else a0
                break
    return out


def spheroid_size(aspect: float, gamma_along: float, gas: dict, particle: dict):
    """The equatorial diameter (nm) that gives the measured damping (rad/s) along the held axis, for the
    aspect ratio, material and alignment set; gamma scales as 1/size at a fixed aspect ratio."""
    q = normalise(dict(particle, shape="spheroid", diameter_nm=100.0, length_nm=100.0 * aspect))
    a, _ = _aligned_axes(q)
    g = Model(q).modes(gas)["translational"][a]["gamma"]
    return 100.0 * g / gamma_along
