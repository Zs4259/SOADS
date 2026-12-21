"""Probability of collision (Pc) from NASA CARA open-source algorithms.

Ported to Python from NASA CARA Analysis Tools (nasa/CARA_Analysis_Tools,
NOSA license):
  - DistributedMatlab/ProbabilityOfCollision/Pc2D_Foster.m
  - DistributedMatlab/ProbabilityOfCollision/Utils/CovRemEigValClip.m
The unit-test case values below come from
DistributedMatlab/ProbabilityOfCollision/UnitTests/Pc2D_Foster_UnitTest.m
(Omitron test case).

IMPORTANT: TLE/GP data carry no covariance.  This module is used here with an
explicitly assumed RTN covariance (clearly flagged as a demo), never as an
operational collision-risk product.
"""
from __future__ import annotations

import numpy as np
from scipy.integrate import quad
from scipy.special import erf

NASA_CARA_REPO = "https://github.com/nasa/CARA_Analysis_Tools"


def _remediate_cov(Cp: np.ndarray, lclip: float):
    """Eigenvalue clipping of a 2x2 covariance (CovRemEigValClip.m, Hall 2017)."""
    w, V = np.linalg.eigh(Cp)
    is_remediated = bool(w.min() < lclip)
    lrem = np.maximum(w, lclip)
    if lrem.min() <= 0:
        return None, None, None, None, is_remediated, False
    Arem = V @ np.diag(lrem) @ V.T
    Adet = float(np.prod(lrem))
    Ainv = V @ np.diag(1.0 / lrem) @ V.T
    return lrem, Adet, Ainv, Arem, is_remediated, True


def pc2d_foster(r1, v1, cov1, r2, v2, cov2, hbr: float, rel_tol: float = 1e-8,
                hbr_type: str = "circle") -> dict:
    """2-D Foster Pc in the relative encounter plane.

    Inputs: positions km, velocities km/s, 3x3 (or 6x6) ECI/TEME position
    covariances km^2, hard-body radius hbr km.
    Returns dict: pc, Arem, is_pos_def, is_remediated, hbr_type.
    """
    r1 = np.asarray(r1, float)
    v1 = np.asarray(v1, float)
    r2 = np.asarray(r2, float)
    v2 = np.asarray(v2, float)
    cov1 = np.asarray(cov1, float)[:3, :3]
    cov2 = np.asarray(cov2, float)[:3, :3]
    if hbr <= 0:
        raise ValueError("hbr must be positive")
    kind = hbr_type.lower()
    if kind not in ("circle", "square", "squareequarea"):
        raise ValueError(f"unsupported hbr_type: {hbr_type}")

    covcomb = cov1 + cov2
    r = r1 - r2
    v = v1 - v2
    h = np.cross(r, v)
    vn, hn = np.linalg.norm(v), np.linalg.norm(h)
    if vn == 0 or hn == 0:
        raise ValueError("degenerate relative state (zero relative velocity or collinear)")
    y = v / vn
    z = h / hn
    x = np.cross(y, z)
    eci2xyz = np.vstack([x, y, z])
    covcombxyz = eci2xyz @ covcomb @ eci2xyz.T
    P = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    Cp = P @ covcombxyz @ P.T

    lclip = (1e-4 * hbr) ** 2
    lrem, Adet, Ainv, Arem, is_rem, is_pd = _remediate_cov(Cp, lclip)
    if not is_pd:
        raise ValueError("combined covariance not positive definite in encounter plane")
    C = Ainv
    x0 = float(np.linalg.norm(r))
    z0 = 0.0
    c00, c01, c11 = float(C[0, 0]), float(C[0, 1]), float(C[1, 1])
    k = c01 / c11
    rem = c00 - c01 * c01 / c11
    sfac = np.sqrt(c11 / 2.0)

    def inner_z(xv: float) -> float:
        if kind == "circle":
            half = hbr * hbr - (xv - x0) ** 2
            if half <= 0:
                return 0.0
            a = np.sqrt(half)
            zlo, zhi = -a, a
        elif kind == "square":
            zlo, zhi = z0 - hbr, z0 + hbr
        else:  # squareEquArea
            a = np.sqrt(np.pi) / 2.0 * hbr
            zlo, zhi = z0 - a, z0 + a
        pref = np.exp(-0.5 * rem * xv * xv) * np.sqrt(np.pi / (2.0 * c11))
        return float(pref * (erf(sfac * (zhi + k * xv)) - erf(sfac * (zlo + k * xv))))

    if kind == "circle":
        xlo, xhi = x0 - hbr, x0 + hbr
    elif kind == "square":
        xlo, xhi = x0 - hbr, x0 + hbr
    else:
        a = np.sqrt(np.pi) / 2.0 * hbr
        xlo, xhi = x0 - a, x0 + a
    integral, _err = quad(inner_z, xlo, xhi, epsabs=1e-14, epsrel=min(rel_tol, 1e-8), limit=200)
    pc = integral / (2.0 * np.pi * np.sqrt(Adet))
    return {"pc": float(max(0.0, pc)), "Arem": Arem, "is_pos_def": True,
            "is_remediated": bool(is_rem), "hbr_type": hbr_type}


def assumed_covariance(r, v, sigma_r: float, sigma_t: float, sigma_n: float) -> np.ndarray:
    """Build an RTN-diagonal position covariance (km^2) mapped to ECI/TEME.

    sigma_r / sigma_t / sigma_n are 1-sigma values in km (radial, along-track,
    cross-track).  This is an *assumption*, not an estimated covariance.
    """
    r = np.asarray(r, float)
    v = np.asarray(v, float)
    R = r / np.linalg.norm(r)
    N = np.cross(r, v)
    N = N / np.linalg.norm(N)
    T = np.cross(N, R)
    B = np.column_stack([R, T, N])
    return B @ np.diag([sigma_r ** 2, sigma_t ** 2, sigma_n ** 2]) @ B.T


# NASA CARA official Omitron test case (Pc2D_Foster_UnitTest.m)
_OMITRON = {
    "r1": [378.39559, 4305.721887, 5752.767554],
    "v1": [2.360800244, 5.580331936, -4.322349039],
    "cov1": [[44.5757544811362, 81.6751751052616, -67.8687662707124],
             [81.6751751052616, 158.453402956163, -128.616921644857],
             [-67.8687662707124, -128.616921644858, 105.490542562701]],
    "r2": [374.5180598, 4307.560983, 5751.130418],
    "v2": [-5.388125081, -3.946827739, 3.322820358],
    "cov2": [[2.31067077720423, 1.69905293875632, -1.4170164577661],
             [1.69905293875632, 1.24957388457206, -1.04174164279599],
             [-1.4170164577661, -1.04174164279599, 0.869260558223714]],
    "hbr": 0.020,
    "expected": {
        "circle": 2.70601573490125e-05,
        "square": 3.44534649703584e-05,
        "squareEquArea": 2.70601573490111e-05,
    },
}


def validate_against_cara(rel_tol: float = 0.001) -> dict:
    """Check our port against NASA CARA's published unit-test expectations."""
    out = {"source": f"{NASA_CARA_REPO} Pc2D_Foster_UnitTest.m (Omitron case)",
           "rel_tol": rel_tol, "cases": []}
    all_ok = True
    for kind in ("circle", "square", "squareEquArea"):
        got = pc2d_foster(_OMITRON["r1"], _OMITRON["v1"], _OMITRON["cov1"],
                          _OMITRON["r2"], _OMITRON["v2"], _OMITRON["cov2"],
                          _OMITRON["hbr"], 1e-8, kind)
        exp = _OMITRON["expected"][kind]
        rel = abs(got["pc"] - exp) / exp
        ok = rel <= rel_tol
        all_ok = all_ok and ok
        out["cases"].append({"hbr_type": kind, "expected": exp, "computed": got["pc"],
                             "rel_error": rel, "pass": ok})
    out["all_pass"] = all_ok
    return out


if __name__ == "__main__":
    v = validate_against_cara()
    for c in v["cases"]:
        print(c["hbr_type"], c["computed"], "exp", c["expected"], "rel_err", f"{c['rel_error']:.2e}", c["pass"])
    print("ALL PASS:", v["all_pass"])
