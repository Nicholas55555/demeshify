"""One B-spline face whose four sides are given border curves, fitted through a patch's points.

The four sides (each a chain of border-curve pieces) become the surface's boundary rows of poles exactly, so the face's
edges are those curves themselves. Interior poles are solved by least squares: points + smoothing + a tangency
penalty along sides that meet their neighbour smoothly. Parameters of the points come from a mean-value embedding of
the patch's triangles in the unit square, then from projection onto the fitted surface.
"""
import math

import numpy as np
from OCP.Geom import Geom_BSplineCurve, Geom_BSplineSurface
from OCP.TColgp import TColgp_Array2OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.gp import gp_Pnt
from scipy import sparse
from scipy.interpolate import BSpline
from scipy.sparse.linalg import spsolve

from .curves import bspline3d, curve_data, xyz

SMOOTH = 1e-5       # weight of the second-difference energy (relative, see fit)
SPAN_MM = 0.25      # the surface gets at least one knot span per this length in each direction
MAX_SPANS = 80
TANGENT = 3.0       # weight of the tangency penalty (relative)


# ---------------------------------------------------------------- sides

def curve_length(c, n=200):
    a, b = c.FirstParameter(), c.LastParameter()
    pts = np.array([xyz(c.Value(float(t))) for t in np.linspace(a, b, n)])
    return float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())


def piece_bspline(c3d, t_start, t_end):
    """The part of c3d from t_start to t_end (either order) as a new B-spline running start -> end."""
    c = c3d.Copy()
    a, b = min(t_start, t_end), max(t_start, t_end)
    if a > c.FirstParameter() + 1e-12 or b < c.LastParameter() - 1e-12:
        c.Segment(a, b)
    if t_start > t_end:
        c.Reverse()
    return c


def join_side(pieces, lengths):
    """Concatenate B-spline pieces (each running in the side's direction) into one curve on [0, 1], each piece on a
    share of [0, 1] proportional to its length. Returns (curve, [(u_a, u_b)] per piece)."""
    deg = max(p.Degree() for p in pieces)
    total = float(sum(lengths))
    bounds = []
    u = 0.0
    all_poles, all_knots = [], []
    for k, (p, L) in enumerate(zip(pieces, lengths)):
        p = p.Copy()
        if p.Degree() < deg:
            p.IncreaseDegree(deg)
        poles, flat, _ = curve_data(p)
        a, b = flat[0], flat[-1]
        ua, ub = u, (u + L / total if k < len(pieces) - 1 else 1.0)
        knots = ua + (flat - a) / (b - a) * (ub - ua)
        bounds.append((ua, ub))
        if k == 0:
            all_knots = list(knots[:-1])          # drop one end knot; the junction gets multiplicity deg
            all_poles = list(poles)
        else:
            all_knots += list(knots[deg + 1:-1])   # the start has deg+1 knots equal to ua: keep deg (already have 1)
            all_poles += list(poles[1:])           # first pole equals the previous last pole
        u = ub
    all_knots.append(1.0)
    flat = np.array(all_knots)
    # junctions: the previous piece contributed deg copies of ua (its end, minus the dropped last), and the
    # next piece's start contributes none beyond the first deg+1 dropped -> multiplicity deg at each junction.
    curve = bspline3d(np.array(all_poles), flat, deg)
    return curve, bounds


def compatible(c1, c2):
    """Make two B-spline curves on [0, 1] share degree and knots (exact knot insertion)."""
    c1 = c1.Copy()
    c2 = c2.Copy()
    d = max(c1.Degree(), c2.Degree())
    for c in (c1, c2):
        if c.Degree() < d:
            c.IncreaseDegree(d)
    for _ in range(2):
        for src, dst in ((c1, c2), (c2, c1)):
            for i in range(1, src.NbKnots() + 1):
                dst.InsertKnot(src.Knot(i), src.Multiplicity(i), 1e-12, False)
    return c1, c2


# ---------------------------------------------------------------- parameters of the points

def mean_value_embedding(pts, tris, boundary_uv):
    """2D positions of all points: boundary points fixed at boundary_uv {index: (u, v)}, the rest the mean-value
    average of their neighbours (Floater)."""
    n = len(pts)
    W = sparse.lil_matrix((n, n))
    for a, b, c in tris:
        for i, j, k in ((a, b, c), (b, c, a), (c, a, b)):
            # angle at i in triangle (i, j, k), shared by edges ij and ik
            e1, e2 = pts[j] - pts[i], pts[k] - pts[i]
            l1, l2 = np.linalg.norm(e1), np.linalg.norm(e2)
            if l1 < 1e-12 or l2 < 1e-12:
                continue
            ang = math.acos(np.clip(e1 @ e2 / (l1 * l2), -1, 1))
            t = math.tan(min(max(ang, 1e-3), math.pi - 1e-3) / 2)
            W[i, j] += t / l1
            W[i, k] += t / l2
    W = W.tocsr()
    fixed = np.zeros(n, bool)
    uv = np.zeros((n, 2))
    for i, q in boundary_uv.items():
        fixed[i] = True
        uv[i] = q
    free = np.flatnonzero(~fixed)
    if len(free) == 0:
        return uv
    deg = np.asarray(W.sum(1)).ravel()
    L = sparse.diags(deg) - W
    Lff = L[free][:, free]
    Lfb = L[free][:, np.flatnonzero(fixed)]
    rhs = -Lfb @ uv[fixed]
    uv[free] = np.column_stack([spsolve(Lff.tocsc(), rhs[:, k]) for k in range(2)])
    return uv


# ---------------------------------------------------------------- the surface

def flat_knots(c):
    _, flat, deg = curve_data(c)
    return flat, deg


def basis(flat, deg, x):
    """Dense matrix of B-spline basis values (len(x) x n)."""
    x = np.clip(np.asarray(x, float), flat[0], flat[-1])
    return BSpline.design_matrix(x, flat, deg, extrapolate=False).toarray()


def basis_d1(flat, deg, x):
    """Derivative of the basis functions at x."""
    n = len(flat) - deg - 1
    out = np.zeros((len(x), n))
    for i in range(n):
        c = np.zeros(n)
        c[i] = 1.0
        out[:, i] = BSpline(flat, c, deg, extrapolate=False).derivative()(np.clip(x, flat[0], flat[-1]))
    return np.nan_to_num(out)


class SideSurface:
    """sides: dict bottom/right/top/left -> 3D B-spline on [0, 1]; bottom and top run with u, left and right with v.
    Builds the pole grid with the boundary rows fixed."""

    def __init__(self, bottom, right, top, left, span_mm=SPAN_MM, max_spans=MAX_SPANS):
        # at least cubic both ways: a straight side is degree 1, and the knots added below for the inside of the
        # patch would then be C0 lines, a faceted surface that Fusion splits into strips
        sides = []
        for c in (bottom, right, top, left):
            c = c.Copy()
            if c.Degree() < 3:
                c.IncreaseDegree(3)
            sides.append(c)
        bottom, right, top, left = sides
        self.bottom, self.top = compatible(bottom, top)
        self.left, self.right = compatible(left, right)
        # enough knots across each direction for the inside of the patch, not just for its sides
        for a, b in ((self.bottom, self.top), (self.left, self.right)):
            length = (curve_length(a) + curve_length(b)) / 2
            want = min(max_spans, int(math.ceil(length / span_mm)))
            have = len(set(np.round(curve_data(a)[1], 12))) - 1
            if want > have:
                for x in np.linspace(0, 1, want + 1)[1:-1]:
                    a.InsertKnot(float(x), 1, 1e-9, False)
                    b.InsertKnot(float(x), 1, 1e-9, False)
        self.U, self.du = flat_knots(self.bottom)
        self.V, self.dv = flat_knots(self.left)
        self.nu = len(self.U) - self.du - 1
        self.nv = len(self.V) - self.dv - 1
        P = np.full((self.nu, self.nv, 3), np.nan)
        P[:, 0] = curve_data(self.bottom)[0]
        P[:, -1] = curve_data(self.top)[0]
        P[0, :] = curve_data(self.left)[0]
        P[-1, :] = curve_data(self.right)[0]
        self.corner_gap = max(np.linalg.norm(curve_data(self.bottom)[0][0] - curve_data(self.left)[0][0]),
                              np.linalg.norm(curve_data(self.bottom)[0][-1] - curve_data(self.right)[0][0]),
                              np.linalg.norm(curve_data(self.top)[0][0] - curve_data(self.left)[0][-1]),
                              np.linalg.norm(curve_data(self.top)[0][-1] - curve_data(self.right)[0][-1]))
        # exact corners: the bottom/top rows win
        P[0, 0], P[-1, 0], P[0, -1], P[-1, -1] = P[0, 0], P[-1, 0], P[0, -1], P[-1, -1]
        # discrete Coons start for the interior
        gu = self.greville(self.U, self.du)
        gv = self.greville(self.V, self.dv)
        for i in range(1, self.nu - 1):
            for j in range(1, self.nv - 1):
                s, t = gu[i], gv[j]
                P[i, j] = ((1 - t) * P[i, 0] + t * P[i, -1] + (1 - s) * P[0, j] + s * P[-1, j]
                           - ((1 - s) * (1 - t) * P[0, 0] + s * (1 - t) * P[-1, 0] + (1 - s) * t * P[0, -1]
                              + s * t * P[-1, -1]))
        self.P = P
        self.P0 = P.copy()          # the Coons surface of the sides: the smoothing resists bending away from it

    @staticmethod
    def greville(flat, deg):
        n = len(flat) - deg - 1
        return np.array([flat[i + 1:i + deg + 1].mean() for i in range(n)])

    def geom(self):
        poles = TColgp_Array2OfPnt(1, self.nu, 1, self.nv)
        for i in range(self.nu):
            for j in range(self.nv):
                poles.SetValue(i + 1, j + 1, gp_Pnt(*map(float, self.P[i, j])))
        ku, mu = _km(self.U)
        kv, mv = _km(self.V)
        return Geom_BSplineSurface(poles, ku, kv, mu, mv, self.du, self.dv)

    def evaluate(self, uv):
        Bu = basis(self.U, self.du, uv[:, 0])
        Bv = basis(self.V, self.dv, uv[:, 1])
        return np.einsum('ki,kj,ijc->kc', Bu, Bv, self.P)

    def fit(self, pts, uv, tangent=None, smooth=SMOOTH, tangent_weight=TANGENT, weights=None):
        """Least squares for the interior poles: points (weight 1 per point, normalised), a thin-plate-like energy
        on the pole grid (weight `smooth`, in parameter space), and for tangent sides n . dS/d(cross) = 0 at the
        given samples. tangent: list of (side, x samples, neighbour normals), side in bottom/top (x = u) or
        left/right (x = v)."""
        nu, nv = self.nu, self.nv
        N = nu * nv
        fixed = np.ones((nu, nv), bool)
        fixed[1:-1, 1:-1] = False
        fixed = fixed.ravel()
        free = np.flatnonzero(~fixed)
        nf = len(free)
        if nf == 0:
            return
        Pflat = self.P.reshape(N, 3)
        # data rows: A[k, i*nv + j] = Bu[k, i] Bv[k, j]
        Bu = BSpline.design_matrix(np.clip(uv[:, 0], self.U[0], self.U[-1]), self.U, self.du).tocsr()
        Bv = BSpline.design_matrix(np.clip(uv[:, 1], self.V[0], self.V[-1]), self.V, self.dv).tocsr()
        rows, cols, vals = [], [], []
        for k in range(len(pts)):
            iu = Bu.indices[Bu.indptr[k]:Bu.indptr[k + 1]]
            bu = Bu.data[Bu.indptr[k]:Bu.indptr[k + 1]]
            jv = Bv.indices[Bv.indptr[k]:Bv.indptr[k + 1]]
            bv = Bv.data[Bv.indptr[k]:Bv.indptr[k + 1]]
            c = (iu[:, None] * nv + jv[None, :]).ravel()
            rows.append(np.full(len(c), k))
            cols.append(c)
            vals.append((bu[:, None] * bv[None, :]).ravel())
        A = sparse.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(len(pts), N))
        if weights is not None:
            W = sparse.diags(np.sqrt(np.asarray(weights, float)))
            A = W @ A
            pts = pts * np.sqrt(np.asarray(weights, float))[:, None]
        # smoothing rows on the full grid (index i*nv + j)
        def second(n):
            return sparse.diags([np.ones(n - 2), -2 * np.ones(n - 2), np.ones(n - 2)], [0, 1, 2], shape=(n - 2, n))
        def first(n):
            return sparse.diags([-np.ones(n - 1), np.ones(n - 1)], [0, 1], shape=(n - 1, n))
        blocks_s = []
        if nu > 2:
            blocks_s.append(sparse.kron(second(nu), sparse.identity(nv)) * (nu ** 1.5 / nv ** 0.5))
        if nv > 2:
            blocks_s.append(sparse.kron(sparse.identity(nu), second(nv)) * (nv ** 1.5 / nu ** 0.5))
        blocks_s.append(sparse.kron(first(nu), first(nv)) * math.sqrt(2.0 * nu * nv))
        D = sparse.vstack(blocks_s).tocsr()
        w_data = 1.0 / math.sqrt(len(pts))
        w_s = math.sqrt(smooth) / math.sqrt(D.shape[0])
        Af, Ax = A[:, free], A[:, fixed]
        Df, Dx = D[:, free], D[:, fixed]
        rhs_d = pts - Ax @ Pflat[fixed]
        # minimise |D (P - P0)|: the fixed poles equal P0's, so the right-hand side is D_free P0_free
        rhs_s = Df @ self.P0.reshape(N, 3)[free]
        I3 = sparse.identity(3)
        blocks = [sparse.kron(I3, Af * w_data), sparse.kron(I3, Df * w_s)]
        rhs = [(rhs_d * w_data).T.ravel(), (rhs_s * w_s).T.ravel()]
        if tangent:
            T_rows, T_cols, T_vals, T_rhs = [], [], [], []
            col_of = -np.ones(N, int)
            col_of[free] = np.arange(nf)
            r = 0
            for side, xs, normals in tangent:
                if side in ('bottom', 'top'):
                    Bx = BSpline.design_matrix(np.clip(xs, self.U[0], self.U[-1]), self.U, self.du).toarray()
                    jb, ji = (0, 1) if side == 'bottom' else (nv - 1, nv - 2)
                    pairs = [(i * nv + jb, i * nv + ji) for i in range(nu)]
                else:
                    Bx = BSpline.design_matrix(np.clip(xs, self.V[0], self.V[-1]), self.V, self.dv).toarray()
                    ib, ii = (0, 1) if side == 'left' else (nu - 1, nu - 2)
                    pairs = [(ib * nv + j, ii * nv + j) for j in range(nv)]
                for k in range(len(xs)):
                    n = normals[k]
                    const = 0.0
                    any_free = False
                    for q in np.flatnonzero(Bx[k] > 0):
                        b_idx, i_idx = pairs[q]
                        const -= Bx[k, q] * (n @ Pflat[b_idx])
                        if fixed[i_idx]:
                            const += Bx[k, q] * (n @ Pflat[i_idx])
                        else:
                            any_free = True
                            for c3 in range(3):
                                T_rows.append(r)
                                T_cols.append(c3 * nf + col_of[i_idx])
                                T_vals.append(Bx[k, q] * n[c3])
                    if any_free:
                        T_rhs.append(-const)
                        r += 1
                    else:
                        # drop the entries of a row with nothing free
                        while T_rows and T_rows[-1] == r:
                            T_rows.pop(); T_cols.pop(); T_vals.pop()
            if r:
                T = sparse.csr_matrix((T_vals, (T_rows, T_cols)), shape=(r, 3 * nf))
                w_t = tangent_weight / math.sqrt(r)
                blocks.append(T * w_t)
                rhs.append(np.array(T_rhs) * w_t)
        M = sparse.vstack(blocks).tocsr()
        rr = np.concatenate(rhs)
        x = spsolve((M.T @ M).tocsc(), M.T @ rr)
        X = x.reshape(3, nf).T
        Pflat = Pflat.copy()
        Pflat[free] = X
        self.P = Pflat.reshape(nu, nv, 3)


def _km(flat):
    vals, mults = [], []
    for k in flat:
        if vals and abs(k - vals[-1]) < 1e-14:
            mults[-1] += 1
        else:
            vals.append(float(k))
            mults.append(1)
    K = TColStd_Array1OfReal(1, len(vals))
    M = TColStd_Array1OfInteger(1, len(vals))
    for i, (k, m) in enumerate(zip(vals, mults)):
        K.SetValue(i + 1, k)
        M.SetValue(i + 1, m)
    return K, M
