//! Small dense linear algebra: square solves and least squares for a handful of unknowns.

/// Solve `a x = b` for a small square system by Gaussian elimination with partial pivoting.
/// `a` is row-major, n by n. Returns None when a pivot is exactly zero, as LAPACK's dgesv reports a singular matrix.
pub fn solve(a: &[f64], b: &[f64], n: usize) -> Option<Vec<f64>> {
    let mut m = a.to_vec();
    let mut x = b.to_vec();
    for col in 0..n {
        let mut pivot = col;
        let mut best = m[col * n + col].abs();
        for row in col + 1..n {
            let value = m[row * n + col].abs();
            if value > best {
                best = value;
                pivot = row;
            }
        }
        if best == 0.0 || !best.is_finite() {
            return None;
        }
        if pivot != col {
            for k in 0..n {
                m.swap(col * n + k, pivot * n + k);
            }
            x.swap(col, pivot);
        }
        let diagonal = m[col * n + col];
        for row in col + 1..n {
            let factor = m[row * n + col] / diagonal;
            if factor != 0.0 {
                for k in col..n {
                    m[row * n + k] -= factor * m[col * n + k];
                }
                x[row] -= factor * x[col];
            }
        }
    }
    for col in (0..n).rev() {
        let mut sum = x[col];
        for k in col + 1..n {
            sum -= m[col * n + k] * x[k];
        }
        x[col] = sum / m[col * n + col];
    }
    if x.iter().all(|value| value.is_finite()) { Some(x) } else { None }
}

/// Least-squares solution of `a x ~ b` for a tall system (rows >= cols) by Householder QR.
/// `a` is row-major, rows by cols. Returns None when the columns are close to dependent, where
/// LAPACK's minimum-norm solution would differ: the caller then takes the NumPy route.
pub fn lstsq(a: &[f64], b: &[f64], rows: usize, cols: usize) -> Option<Vec<f64>> {
    if rows < cols {
        return None;
    }
    let mut r = a.to_vec();
    let mut y = b.to_vec();
    let mut largest = 0.0f64;
    for col in 0..cols {
        let mut norm = 0.0;
        for row in col..rows {
            norm += r[row * cols + col] * r[row * cols + col];
        }
        let norm = norm.sqrt();
        if norm == 0.0 {
            return None;
        }
        let alpha = if r[col * cols + col] > 0.0 { -norm } else { norm };
        let mut v: Vec<f64> = (col..rows).map(|row| r[row * cols + col]).collect();
        v[0] -= alpha;
        let vnorm2: f64 = v.iter().map(|value| value * value).sum();
        if vnorm2 > 0.0 {
            for k in col..cols {
                let mut dot = 0.0;
                for (i, row) in (col..rows).enumerate() {
                    dot += v[i] * r[row * cols + k];
                }
                let scale = 2.0 * dot / vnorm2;
                for (i, row) in (col..rows).enumerate() {
                    r[row * cols + k] -= scale * v[i];
                }
            }
            let mut dot = 0.0;
            for (i, row) in (col..rows).enumerate() {
                dot += v[i] * y[row];
            }
            let scale = 2.0 * dot / vnorm2;
            for (i, row) in (col..rows).enumerate() {
                y[row] -= scale * v[i];
            }
        }
        largest = largest.max(r[col * cols + col].abs());
    }
    let limit = largest * f64::EPSILON * rows.max(cols) as f64;
    for col in 0..cols {
        if r[col * cols + col].abs() <= limit {
            return None;
        }
    }
    let mut x = vec![0.0; cols];
    for col in (0..cols).rev() {
        let mut sum = y[col];
        for k in col + 1..cols {
            sum -= r[col * cols + k] * x[k];
        }
        x[col] = sum / r[col * cols + col];
    }
    if x.iter().all(|value| value.is_finite()) { Some(x) } else { None }
}
