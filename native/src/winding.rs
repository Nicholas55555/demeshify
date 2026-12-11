//! The generalised winding number of points with respect to a triangle mesh, as rebuild_kernel.winding_number
//! works it out in NumPy, bit for bit.
//!
//! Each step repeats the order of operations NumPy uses (on x86-64 with NumPy 2.x), found by checking every step:
//! - a, b, c: each corner less the point;
//! - the length of a vector, as np.linalg.norm(v, axis=1): sqrt((x*x + y*y) + z*z);
//! - the cross product, as np.cross: b1*c2 - b2*c1, b2*c0 - b0*c2, b0*c1 - b1*c0;
//! - a dot product, as np.einsum('ij,ij->i'): ((0 + x0*y0) + x2*y2) + (0 + x1*y1) (its two-lane loop);
//! - the angle, as np.arctan2: the C library's atan2;
//! - the sum over the triangles, as ndarray.sum(): NumPy's pairwise sum (eight running sums, blocks of 128);
//! - divided by 2*pi.
//! Rust neither fuses a multiply and an add nor reorders floating point, so the order written here is the order
//! computed.

type V3 = [f64; 3];

#[inline(always)]
fn sub(p: &V3, q: &V3) -> V3 {
    [p[0] - q[0], p[1] - q[1], p[2] - q[2]]
}

#[inline(always)]
fn length(v: &V3) -> f64 {
    ((v[0] * v[0] + v[1] * v[1]) + v[2] * v[2]).sqrt()
}

#[inline(always)]
fn cross(b: &V3, c: &V3) -> V3 {
    [b[1] * c[2] - b[2] * c[1], b[2] * c[0] - b[0] * c[2], b[0] * c[1] - b[1] * c[0]]
}

#[inline(always)]
fn dot(x: &V3, y: &V3) -> f64 {
    // einsum's two running sums start at +0.0: the first element goes into one, the second into the other, the
    // third into the first again, and the two are added. Starting at +0.0 matters only for zeros: 0.0 + -0.0 = 0.0.
    ((0.0 + x[0] * y[0]) + x[2] * y[2]) + (0.0 + x[1] * y[1])
}

/// NumPy's pairwise sum of float64 (numpy/_core/src/umath/loops_utils.h.src, DOUBLE_pairwise_sum).
fn pairwise_sum(a: &[f64]) -> f64 {
    let n = a.len();
    if n < 8 {
        let mut res = 0.0;
        for value in a {
            res += *value;
        }
        res
    } else if n <= 128 {
        let mut r = [a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]];
        let mut i = 8;
        while i < n - (n % 8) {
            for j in 0..8 {
                r[j] += a[i + j];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        while i < n {
            res += a[i];
            i += 1;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise_sum(&a[..n2]) + pairwise_sum(&a[n2..])
    }
}

/// The winding number of one point: about 1 inside, about 0 outside.
pub fn winding_number(triangles: &[[V3; 3]], point: &V3) -> f64 {
    let mut angles = Vec::with_capacity(triangles.len());
    for triangle in triangles {
        let a = sub(&triangle[0], point);
        let b = sub(&triangle[1], point);
        let c = sub(&triangle[2], point);
        let (la, lb, lc) = (length(&a), length(&b), length(&c));
        let numerator = dot(&a, &cross(&b, &c));
        let denominator = la * lb * lc + dot(&a, &b) * lc + dot(&b, &c) * la + dot(&c, &a) * lb;
        angles.push(numerator.atan2(denominator));
    }
    pairwise_sum(&angles) / (2.0 * std::f64::consts::PI)
}
