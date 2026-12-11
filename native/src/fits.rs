//! Surface fits of the blend search and recognition, as in flatface/rebuild_blends.py and rebuild_recognise.py.

use crate::linalg::{lstsq, solve};

pub type P3 = [f64; 3];

fn dot(a: P3, b: P3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn add_scaled(a: P3, s: f64, b: P3) -> P3 {
    [a[0] + s * b[0], a[1] + s * b[1], a[2] + s * b[2]]
}

/// How far along an axis each point is, and how far from it (`_split`).
fn split(points: &[P3], axis: P3, point: P3, along: &mut [f64], away: &mut [f64]) {
    for (i, p) in points.iter().enumerate() {
        let offset = [p[0] - point[0], p[1] - point[1], p[2] - point[2]];
        let a = dot(offset, axis);
        along[i] = a;
        away[i] = (dot(offset, offset) - a * a).max(0.0).sqrt();
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Cylinder,
    Cone,
    Torus,
}

pub struct Revolution<'a> {
    pub kind: Kind,
    pub points: &'a [P3],
    pub axis: P3,
    pub point: P3,
    pub u: P3,
    pub v: P3,
}

impl Revolution<'_> {
    pub fn unknowns(&self) -> usize {
        match self.kind {
            Kind::Cylinder => 5,
            Kind::Cone => 6,
            Kind::Torus => 7,
        }
    }

    /// The residual of `fit_cylinder` and `fit_revolved` for parameters `p`.
    fn residual(&self, p: &[f64], along: &mut [f64], away: &mut [f64], out: &mut [f64]) {
        let tilted = add_scaled(add_scaled(self.axis, p[0], self.u), p[1], self.v);
        let length = dot(tilted, tilted).sqrt();
        let axis = [tilted[0] / length, tilted[1] / length, tilted[2] / length];
        let mut point = add_scaled(add_scaled(self.point, p[2], self.u), p[3], self.v);
        if self.kind != Kind::Cylinder {
            point = add_scaled(point, p[4], self.axis);
        }
        split(self.points, axis, point, along, away);
        match self.kind {
            Kind::Cylinder => {
                for i in 0..out.len() {
                    out[i] = away[i] - p[4];
                }
            }
            Kind::Cone => {
                let (cos, sin) = (p[5].cos(), p[5].sin());
                for i in 0..out.len() {
                    out[i] = away[i] * cos - along[i] * sin;
                }
            }
            Kind::Torus => {
                for i in 0..out.len() {
                    out[i] = along[i].hypot(away[i] - p[5]) - p[6];
                }
            }
        }
    }

    /// A few Levenberg-Marquardt steps with a numeric Jacobian (`_polish`). Returns the parameters and the
    /// largest residual.
    pub fn polish(&self, start: &[f64], steps: usize) -> (Vec<f64>, f64) {
        let m = self.points.len();
        let n = start.len();
        let mut along = vec![0.0; m];
        let mut away = vec![0.0; m];
        let mut values = start.to_vec();
        let mut error = vec![0.0; m];
        self.residual(&values, &mut along, &mut away, &mut error);
        let mut cost: f64 = error.iter().map(|e| e * e).sum();
        let mut damping = 1e-3;
        let mut jacobian = vec![0.0; m * n];
        let mut shifted_error = vec![0.0; m];
        let mut trial_error = vec![0.0; m];
        let mut last_move: Option<Vec<f64>> = None;
        for _ in 0..steps {
            for k in 0..n {
                let step = 1e-7 * values[k].abs().max(1.0);
                let mut shifted = values.clone();
                shifted[k] += step;
                self.residual(&shifted, &mut along, &mut away, &mut shifted_error);
                for i in 0..m {
                    jacobian[i * n + k] = (shifted_error[i] - error[i]) / step;
                }
            }
            let mut gradient = vec![0.0; n];
            let mut normal = vec![0.0; n * n];
            for i in 0..m {
                let row = &jacobian[i * n..(i + 1) * n];
                for a in 0..n {
                    gradient[a] += row[a] * error[i];
                    for b in 0..n {
                        normal[a * n + b] += row[a] * row[b];
                    }
                }
            }
            let mut moved = false;
            for _ in 0..8 {
                let mut system = normal.clone();
                for a in 0..n {
                    system[a * n + a] = normal[a * n + a] + damping * (normal[a * n + a] + 1e-15);
                }
                let negative: Vec<f64> = gradient.iter().map(|g| -g).collect();
                let Some(step) = solve(&system, &negative, n) else {
                    damping *= 10.0;
                    continue;
                };
                let trial: Vec<f64> = values.iter().zip(&step).map(|(v, s)| v + s).collect();
                self.residual(&trial, &mut along, &mut away, &mut trial_error);
                let trial_cost: f64 = trial_error.iter().map(|e| e * e).sum();
                last_move = Some(step);
                if trial_cost < cost {
                    values = trial;
                    std::mem::swap(&mut error, &mut trial_error);
                    cost = trial_cost;
                    damping /= 5.0;
                    moved = true;
                    break;
                }
                damping *= 10.0;
            }
            let small = last_move.as_ref().is_some_and(|step| step.iter().fold(0.0f64, |w, s| w.max(s.abs())) < 1e-13);
            if !moved || small || cost < 1e-22 * m as f64 {
                break;
            }
        }
        let worst = error.iter().fold(0.0f64, |w, e| w.max(e.abs()));
        (values, worst)
    }
}

/// Least-squares cylinder through points from an estimate (`refine_cylinder`): the parameters tilt the estimate's
/// axis along u and v, shift its base point along u and v, and set the radius; every point's residual is its
/// distance from the axis less the radius, measured as `Cylinder.radial` measures it.
pub struct CylinderRefit<'a> {
    pub points: &'a [P3],
    pub axis: P3,
    pub base: P3,
    pub u: P3,
    pub v: P3,
}

impl CylinderRefit<'_> {
    fn residual(&self, p: &[f64], out: &mut [f64]) {
        let tilted = add_scaled(add_scaled(self.axis, p[0], self.u), p[1], self.v);
        let length = dot(tilted, tilted).sqrt();
        let axis = [tilted[0] / length, tilted[1] / length, tilted[2] / length];
        let point = add_scaled(add_scaled(self.base, p[2], self.u), p[3], self.v);
        let foot = dot(point, axis);
        let point = [point[0] - foot * axis[0], point[1] - foot * axis[1], point[2] - foot * axis[2]];
        for (i, q) in self.points.iter().enumerate() {
            let offset = [q[0] - point[0], q[1] - point[1], q[2] - point[2]];
            let a = dot(offset, axis);
            let radial = [offset[0] - a * axis[0], offset[1] - a * axis[1], offset[2] - a * axis[2]];
            out[i] = dot(radial, radial).sqrt() - p[4];
        }
    }

    /// Levenberg-Marquardt to convergence (SciPy's 'lm' with xtol and ftol of 1e-15 runs until it cannot improve).
    /// It stops only when no damped step lowers the cost any more, or the steps have become negligible against
    /// the parameters: from a start far from the answer the path runs along a curved valley, where single steps
    /// gain very little long before the bottom.
    pub fn solve(&self, radius: f64) -> Vec<f64> {
        let m = self.points.len();
        let n = 5;
        let mut values = vec![0.0, 0.0, 0.0, 0.0, radius];
        let mut error = vec![0.0; m];
        self.residual(&values, &mut error);
        let mut cost: f64 = error.iter().map(|e| e * e).sum();
        let mut damping = 1e-3;
        let mut jacobian = vec![0.0; m * n];
        let mut shifted_error = vec![0.0; m];
        let mut trial_error = vec![0.0; m];
        let root_epsilon = f64::EPSILON.sqrt();
        for _ in 0..1000 {
            for k in 0..n {
                // The tilts and shifts are corrections that end near zero: a step in proportion to them would
                // shrink with them until the difference is rounding, so it never goes below sqrt(eps).
                let step = root_epsilon * values[k].abs().max(1.0);
                let mut shifted = values.clone();
                shifted[k] += step;
                self.residual(&shifted, &mut shifted_error);
                let actual = shifted[k] - values[k];
                for i in 0..m {
                    jacobian[i * n + k] = (shifted_error[i] - error[i]) / actual;
                }
            }
            // Each step solves the damped system as least squares by QR, [J; sqrt(damping D)] step ~ [-r; 0], as
            // MINPACK does: the normal equations would square the condition number of a long or short-arc cylinder.
            let mut scale = vec![0.0; n];
            for i in 0..m {
                for a in 0..n {
                    scale[a] += jacobian[i * n + a] * jacobian[i * n + a];
                }
            }
            let mut improved = false;
            let mut small = false;
            for _ in 0..16 {
                let mut system = Vec::with_capacity((m + n) * n);
                system.extend_from_slice(&jacobian);
                let mut target: Vec<f64> = error.iter().map(|e| -e).collect();
                for a in 0..n {
                    for b in 0..n {
                        system.push(if a == b { (damping * (scale[a] + 1e-15)).sqrt() } else { 0.0 });
                    }
                    target.push(0.0);
                }
                let Some(step) = lstsq(&system, &target, m + n, n) else {
                    damping *= 10.0;
                    continue;
                };
                let trial: Vec<f64> = values.iter().zip(&step).map(|(v, s)| v + s).collect();
                self.residual(&trial, &mut trial_error);
                let trial_cost: f64 = trial_error.iter().map(|e| e * e).sum();
                small = step.iter().zip(&values).all(|(s, v)| s.abs() <= 1e-15 * (v.abs() + 1e-15));
                if trial_cost < cost {
                    values = trial;
                    std::mem::swap(&mut error, &mut trial_error);
                    cost = trial_cost;
                    damping = (damping / 5.0).max(1e-15);
                    improved = true;
                    break;
                }
                damping *= 10.0;
            }
            if !improved || small {
                break;
            }
        }
        values
    }
}

/// Circle through 2-D points: an algebraic start refined geometrically (`_fit_circle`).
/// None where a least-squares system is close to rank-deficient; NumPy then answers.
pub fn fit_circle(points: &[[f64; 2]]) -> Option<([f64; 2], f64)> {
    let m = points.len();
    let mut system = Vec::with_capacity(m * 3);
    let mut rhs = Vec::with_capacity(m);
    for p in points {
        system.extend_from_slice(&[p[0], p[1], 1.0]);
        rhs.push(-(p[0] * p[0] + p[1] * p[1]));
    }
    let start = lstsq(&system, &rhs, m, 3)?;
    let mut center = [-start[0] / 2.0, -start[1] / 2.0];
    let mut radius = (center[0] * center[0] + center[1] * center[1] - start[2]).max(0.0).sqrt();
    let mut jacobian = vec![0.0; m * 3];
    let mut target = vec![0.0; m];
    for _ in 0..12 {
        let mut degenerate = false;
        for (i, p) in points.iter().enumerate() {
            let offset = [p[0] - center[0], p[1] - center[1]];
            let rho = (offset[0] * offset[0] + offset[1] * offset[1]).sqrt();
            if rho < 1e-12 {
                degenerate = true;
                break;
            }
            jacobian[i * 3] = -offset[0] / rho;
            jacobian[i * 3 + 1] = -offset[1] / rho;
            jacobian[i * 3 + 2] = -1.0;
            target[i] = -(rho - radius);
        }
        if degenerate {
            break;
        }
        let step = lstsq(&jacobian, &target, m, 3)?;
        center = [center[0] + step[0], center[1] + step[1]];
        radius += step[2];
    }
    Some((center, radius))
}
