//! Distance from points to a triangle surface: a bounding-volume tree over the triangles, queried in parallel.
//! It answers what flatface/rebuild_kernel.Target answers with VTK's vtkImplicitPolyDataDistance (whose sign
//! the engine drops): the distance to the closest point of the surface.

use rayon::prelude::*;

type P3 = [f64; 3];

fn sub(a: P3, b: P3) -> P3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn dot(a: P3, b: P3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn along(a: P3, s: f64, d: P3) -> P3 {
    [a[0] + s * d[0], a[1] + s * d[1], a[2] + s * d[2]]
}

/// Closest point of triangle abc to p (Ericson, Real-Time Collision Detection, 5.1.5), as squared distance.
fn squared_distance_to_triangle(p: P3, a: P3, b: P3, c: P3) -> f64 {
    let ab = sub(b, a);
    let ac = sub(c, a);
    let ap = sub(p, a);
    let d1 = dot(ab, ap);
    let d2 = dot(ac, ap);
    let closest = if d1 <= 0.0 && d2 <= 0.0 {
        a
    } else {
        let bp = sub(p, b);
        let d3 = dot(ab, bp);
        let d4 = dot(ac, bp);
        if d3 >= 0.0 && d4 <= d3 {
            b
        } else {
            let vc = d1 * d4 - d3 * d2;
            if vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0 {
                along(a, d1 / (d1 - d3), ab)
            } else {
                let cp = sub(p, c);
                let d5 = dot(ab, cp);
                let d6 = dot(ac, cp);
                if d6 >= 0.0 && d5 <= d6 {
                    c
                } else {
                    let vb = d5 * d2 - d1 * d6;
                    if vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0 {
                        along(a, d2 / (d2 - d6), ac)
                    } else {
                        let va = d3 * d6 - d5 * d4;
                        if va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0 {
                            along(b, (d4 - d3) / ((d4 - d3) + (d5 - d6)), sub(c, b))
                        } else {
                            let denominator = va + vb + vc;
                            if denominator == 0.0 || !denominator.is_finite() {
                                // A triangle with no area: the nearest of its three edges.
                                return segment(p, a, b).min(segment(p, b, c)).min(segment(p, c, a));
                            }
                            let v = vb / denominator;
                            let w = vc / denominator;
                            [a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w]
                        }
                    }
                }
            }
        }
    };
    let d = sub(p, closest);
    dot(d, d)
}

fn segment(p: P3, a: P3, b: P3) -> f64 {
    let ab = sub(b, a);
    let length = dot(ab, ab);
    let t = if length > 0.0 { (dot(sub(p, a), ab) / length).clamp(0.0, 1.0) } else { 0.0 };
    let d = sub(p, along(a, t, ab));
    dot(d, d)
}

#[derive(Clone, Copy)]
struct Bounds {
    low: P3,
    high: P3,
}

impl Bounds {
    fn empty() -> Self {
        Bounds { low: [f64::INFINITY; 3], high: [f64::NEG_INFINITY; 3] }
    }
    fn grow(&mut self, p: P3) {
        for k in 0..3 {
            self.low[k] = self.low[k].min(p[k]);
            self.high[k] = self.high[k].max(p[k]);
        }
    }
    fn join(&mut self, other: &Bounds) {
        for k in 0..3 {
            self.low[k] = self.low[k].min(other.low[k]);
            self.high[k] = self.high[k].max(other.high[k]);
        }
    }
    /// Squared distance from p to the box (0 inside).
    fn squared_distance(&self, p: P3) -> f64 {
        let mut sum = 0.0;
        for k in 0..3 {
            let d = if p[k] < self.low[k] { self.low[k] - p[k] } else if p[k] > self.high[k] { p[k] - self.high[k] } else { 0.0 };
            sum += d * d;
        }
        sum
    }
}

enum Node {
    Leaf { bounds: Bounds, first: usize, count: usize },
    Split { bounds: Bounds, left: usize, right: usize },
}

impl Node {
    fn bounds(&self) -> &Bounds {
        match self {
            Node::Leaf { bounds, .. } | Node::Split { bounds, .. } => bounds,
        }
    }
}

pub struct Surface {
    corners: Vec<[P3; 3]>,
    order: Vec<usize>,
    nodes: Vec<Node>,
}

const LEAF: usize = 4;

impl Surface {
    pub fn new(vertices: &[P3], triangles: &[[usize; 3]]) -> Self {
        let corners: Vec<[P3; 3]> = triangles.iter().map(|t| [vertices[t[0]], vertices[t[1]], vertices[t[2]]]).collect();
        let centres: Vec<P3> = corners
            .iter()
            .map(|c| [(c[0][0] + c[1][0] + c[2][0]) / 3.0, (c[0][1] + c[1][1] + c[2][1]) / 3.0, (c[0][2] + c[1][2] + c[2][2]) / 3.0])
            .collect();
        let boxes: Vec<Bounds> = corners
            .iter()
            .map(|c| {
                let mut b = Bounds::empty();
                for p in c {
                    b.grow(*p);
                }
                b
            })
            .collect();
        let mut surface = Surface { corners, order: (0..triangles.len()).collect(), nodes: Vec::new() };
        if !triangles.is_empty() {
            let count = triangles.len();
            surface.build(0, count, &centres, &boxes);
        }
        surface
    }

    /// Builds the subtree over order[first..first + count] and returns its node index.
    fn build(&mut self, first: usize, count: usize, centres: &[P3], boxes: &[Bounds]) -> usize {
        let mut bounds = Bounds::empty();
        let mut spread = Bounds::empty();
        for &t in &self.order[first..first + count] {
            bounds.join(&boxes[t]);
            spread.grow(centres[t]);
        }
        if count <= LEAF {
            self.nodes.push(Node::Leaf { bounds, first, count });
            return self.nodes.len() - 1;
        }
        let extent = [spread.high[0] - spread.low[0], spread.high[1] - spread.low[1], spread.high[2] - spread.low[2]];
        let axis = if extent[0] >= extent[1] && extent[0] >= extent[2] { 0 } else if extent[1] >= extent[2] { 1 } else { 2 };
        let half = count / 2;
        self.order[first..first + count].select_nth_unstable_by(half, |&x, &y| centres[x][axis].total_cmp(&centres[y][axis]));
        let index = self.nodes.len();
        self.nodes.push(Node::Leaf { bounds, first, count });  // replaced below
        let left = self.build(first, half, centres, boxes);
        let right = self.build(first + half, count - half, centres, boxes);
        self.nodes[index] = Node::Split { bounds, left, right };
        index
    }

    /// Distance from p to the closest point of the surface.
    pub fn distance(&self, p: P3) -> f64 {
        if self.nodes.is_empty() {
            return f64::INFINITY;
        }
        let mut best = f64::INFINITY;
        let mut stack: Vec<(usize, f64)> = Vec::with_capacity(64);
        stack.push((0, self.nodes[0].bounds().squared_distance(p)));
        while let Some((index, reach)) = stack.pop() {
            if reach >= best {
                continue;
            }
            match &self.nodes[index] {
                Node::Leaf { first, count, .. } => {
                    for &t in &self.order[*first..*first + *count] {
                        let c = &self.corners[t];
                        let d = squared_distance_to_triangle(p, c[0], c[1], c[2]);
                        if d < best {
                            best = d;
                        }
                    }
                }
                Node::Split { left, right, .. } => {
                    let dl = self.nodes[*left].bounds().squared_distance(p);
                    let dr = self.nodes[*right].bounds().squared_distance(p);
                    // The nearer child last, so it is searched first.
                    if dl < dr {
                        if dr < best {
                            stack.push((*right, dr));
                        }
                        if dl < best {
                            stack.push((*left, dl));
                        }
                    } else {
                        if dl < best {
                            stack.push((*left, dl));
                        }
                        if dr < best {
                            stack.push((*right, dr));
                        }
                    }
                }
            }
        }
        best.sqrt()
    }

    pub fn distances(&self, points: &[P3]) -> Vec<f64> {
        points.par_iter().map(|p| self.distance(*p)).collect()
    }
}
