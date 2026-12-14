"""Free-molecular drag of a dumbbell (two equal spheres) and a triangular trimer (three), by test-particle
Monte Carlo, for board/shapes.py's tables. Diffuse re-emission with full accommodation at the gas temperature.
Translation is exact; rotation uses the usual quasi-static approximation. Units: sphere radius 1, about the
centre of mass; F = -(P/vbar) Kt u, torque = -(P/vbar) Kr w (the sphere gives Kt = 32/3 (1 + pi/8) = 14.855,
Kr = 16/3). Checked against Ahn et al., PRL 121, 033603 (2018): dumbbell L/D = 2 -> Kt_perp/Kt_par = 1.258.

    python tools/shape_tables.py            (about two minutes)
"""
import math
import numpy as np

rng = np.random.default_rng(2026)


def flux_dirs(n, N):
    u1, u2 = rng.random(N), rng.random(N)
    ct, st, ph = np.sqrt(u1), np.sqrt(1 - u1), 2 * np.pi * u2
    a = np.where(np.abs(n[:, 0:1]) < 0.9, np.array([[1.0, 0, 0]]), np.array([[0.0, 1, 0]]))
    t1 = np.cross(n, a); t1 /= np.linalg.norm(t1, axis=1, keepdims=True); t2 = np.cross(n, t1)
    d = ct[:, None] * n + (st * np.cos(ph))[:, None] * t1 + (st * np.sin(ph))[:, None] * t2
    return d * np.sqrt(rng.gamma(2.0, 2.0, N))[:, None]          # speeds ~ v^3 exp(-v^2/2)


def first_hit(P, D, C):
    Du = D / np.linalg.norm(D, axis=1, keepdims=True)
    best, idx = np.full(len(P), np.inf), np.full(len(P), -1)
    for j, c in enumerate(C):
        oc = P - c; b = np.einsum("ij,ij->i", oc, Du); disc = b * b - (np.einsum("ij,ij->i", oc, oc) - 1.0)
        ok = disc > 0
        t = np.where(ok, -b - np.sqrt(np.where(ok, disc, 0)), np.inf)
        t = np.where(t > 1e-9, t, np.inf)
        better = t < best; best = np.where(better, t, best); idx = np.where(better, j, idx)
    return best, idx, Du


def drag(C, N=400000, reps=8):
    C = np.asarray(C, float); Rb = np.max(np.linalg.norm(C, axis=1)) + 1.0 + 1e-6
    vbar = math.sqrt(8 / math.pi); rate = math.pi * Rb ** 2 * vbar; KT, KR = [], []
    for _ in range(reps):
        nrm = rng.normal(size=(N, 3)); nrm /= np.linalg.norm(nrm, axis=1, keepdims=True)
        pos = Rb * nrm; cin = flux_dirs(-nrm, N); c = cin.copy(); alive = np.ones(N, bool)
        T0 = np.zeros((N, 3)); rh = np.full((N, 3), np.nan); last = np.full((N, 3), np.nan); D = np.zeros((3, 3))
        while alive.any():
            ia = np.nonzero(alive)[0]
            t, j, Du = first_hit(pos[ia], c[ia], C)
            h = np.isfinite(t); alive[ia[~h]] = False; ih = ia[h]
            if not len(ih):
                break
            p2 = pos[ih] + t[h, None] * Du[h]
            first = np.isnan(rh[ih, 0]); rh[ih[first]] = p2[first]
            T0[ih] += np.cross(p2, c[ih])
            m = ~first
            if m.any():
                d = last[ih][m] - p2[m]
                for jj in range(3):
                    D[:, jj] += np.cross(p2[m], np.cross(np.eye(3)[jj], d)).sum(0)
            nn = p2 - C[j[h]]
            ce = flux_dirs(nn, len(ih)); T0[ih] -= np.cross(p2, ce)
            c[ih] = ce; pos[ih] = p2 + 1e-7 * nn; last[ih] = p2
        KT.append(rate * vbar * np.einsum("ij,ik->jk", cin - c, cin) / N)
        hm = ~np.isnan(rh[:, 0]); Kr = np.zeros((3, 3))
        for jj in range(3):
            g = np.zeros(N); g[hm] = np.einsum("ij,ij->i", cin[hm], np.cross(np.eye(3)[jj], rh[hm]))
            Kr[:, jj] = -vbar * rate * (-np.einsum("ij,i->j", T0, g) / N + D[:, jj] / N)
        KR.append(Kr)
    return np.mean(KT, 0), np.mean(KR, 0), np.std(KT, 0) / math.sqrt(reps), np.std(KR, 0) / math.sqrt(reps)


if __name__ == "__main__":
    out = {"dumbbell": [], "trimer": []}
    for s in (0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0):
        d = 2 * s
        Kt, Kr, et, er = drag([[0, 0, d / 2], [0, 0, -d / 2]])
        out["dumbbell"].append((s, round(float(0.5 * (Kt[0, 0] + Kt[1, 1])), 3), round(float(Kt[2, 2]), 3),
                                round(float(0.5 * (Kr[0, 0] + Kr[1, 1])), 3), round(float(Kr[2, 2]), 3)))
        print("dumbbell", out["dumbbell"][-1], "err", round(et[2, 2], 3), round(er[0, 0], 3), flush=True)
    for s in (0.87, 0.9, 0.95, 1.0):
        d = 2 * s; rc = d / math.sqrt(3)
        C = [[rc * math.cos(a), rc * math.sin(a), 0] for a in (0, 2 * math.pi / 3, 4 * math.pi / 3)]
        Kt, Kr, et, er = drag(C)
        out["trimer"].append((s, round(float(0.5 * (Kt[0, 0] + Kt[1, 1])), 3), round(float(Kt[2, 2]), 3),
                              round(float(0.5 * (Kr[0, 0] + Kr[1, 1])), 3), round(float(Kr[2, 2]), 3)))
        print("trimer", out["trimer"][-1], flush=True)
    print("UNION_TABLES =", out)
