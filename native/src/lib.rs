//! Compiled kernels for the Demeshify rebuild engine, imported from Python as `flatface._native`.
//!
//! Every kernel copies what it reads out of NumPy, releases the interpreter while it computes, and returns new
//! values, so the Python side can treat it as a pure function. Each one mirrors a NumPy function of the engine
//! step by step; the engine keeps that function and uses it when this module is missing or switched off
//! (FLATFACE_NATIVE=0), and where a kernel declines a case (it returns None).

mod distance;
mod fits;
mod linalg;
mod loops;
mod winding;

use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2, PyReadonlyArray3};
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::prelude::*;
use rayon::prelude::*;

use fits::{Kind, P3, Revolution};

/// Rows of an (n, 3) float64 array as points.
fn points3(array: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<P3>> {
    let view = array.as_array();
    if view.ncols() != 3 {
        return Err(PyValueError::new_err(format!("expected an (n, 3) array, got {} columns", view.ncols())));
    }
    Ok(view.rows().into_iter().map(|row| [row[0], row[1], row[2]]).collect())
}

/// Rows of an (n, 2) float64 array as points.
fn points2(array: &PyReadonlyArray2<'_, f64>) -> PyResult<Vec<[f64; 2]>> {
    let view = array.as_array();
    if view.ncols() != 2 {
        return Err(PyValueError::new_err(format!("expected an (n, 2) array, got {} columns", view.ncols())));
    }
    Ok(view.rows().into_iter().map(|row| [row[0], row[1]]).collect())
}

/// Length of every row of an (n, 3) array.
#[pyfunction]
fn row_norms<'py>(py: Python<'py>, points: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let rows = points3(&points)?;
    let norms: Vec<f64> = py.detach(|| rows.par_iter().map(|p| (p[0] * p[0] + p[1] * p[1] + p[2] * p[2]).sqrt()).collect());
    Ok(norms.into_pyarray(py))
}

/// Levenberg-Marquardt polish of a cylinder, cone or torus through points (rebuild_blends._polish with the
/// residual of fit_cylinder or fit_revolved). Returns (parameters, largest residual).
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn polish_revolved(
    py: Python<'_>,
    kind: &str,
    points: PyReadonlyArray2<'_, f64>,
    axis: P3,
    point: P3,
    u: P3,
    v: P3,
    start: Vec<f64>,
    steps: usize,
) -> PyResult<(Vec<f64>, f64)> {
    let kind = match kind {
        "cylinder" => Kind::Cylinder,
        "cone" => Kind::Cone,
        "torus" => Kind::Torus,
        other => return Err(PyValueError::new_err(format!("no polish for a {other}"))),
    };
    let points = points3(&points)?;
    let surface = Revolution { kind, points: &points, axis, point, u, v };
    if start.len() != surface.unknowns() {
        return Err(PyValueError::new_err(format!("a {} takes {} parameters", match kind {
            Kind::Cylinder => "cylinder",
            Kind::Cone => "cone",
            Kind::Torus => "torus",
        }, surface.unknowns())));
    }
    Ok(py.detach(|| surface.polish(&start, steps)))
}

/// Least-squares cylinder through (n, 3) points from an estimate (rebuild_recognise.refine_cylinder): the fitted
/// [tilt u, tilt v, shift u, shift v, radius] for the axis, base point and frame u, v given.
#[pyfunction]
fn refine_cylinder(py: Python<'_>, points: PyReadonlyArray2<'_, f64>, axis: P3, base: P3, u: P3, v: P3, radius: f64) -> PyResult<Vec<f64>> {
    let points = points3(&points)?;
    let fit = fits::CylinderRefit { points: &points, axis, base, u, v };
    Ok(py.detach(|| fit.solve(radius)))
}

/// Circle through (n, 2) points (rebuild_recognise._fit_circle): ((x, y), radius), or None to leave it to NumPy.
#[pyfunction]
fn fit_circle(py: Python<'_>, points: PyReadonlyArray2<'_, f64>) -> PyResult<Option<((f64, f64), f64)>> {
    let points = points2(&points)?;
    Ok(py.detach(|| fits::fit_circle(&points)).map(|(c, r)| ((c[0], c[1]), r)))
}

/// A triangle surface that reports how far points are from it (rebuild_kernel.Target): a bounding-volume tree
/// built once, queried on every thread.
#[pyclass(frozen, name = "Surface")]
struct Surface {
    inner: distance::Surface,
}

#[pymethods]
impl Surface {
    #[new]
    fn new(py: Python<'_>, vertices: PyReadonlyArray2<'_, f64>, triangles: PyReadonlyArray2<'_, i64>) -> PyResult<Self> {
        let vertices = points3(&vertices)?;
        let view = triangles.as_array();
        if view.ncols() != 3 {
            return Err(PyValueError::new_err(format!("expected (m, 3) triangles, got {} columns", view.ncols())));
        }
        let count = vertices.len() as i64;
        let mut corners = Vec::with_capacity(view.nrows());
        for row in view.rows() {
            if row.iter().any(|&index| index < 0 || index >= count) {
                return Err(PyValueError::new_err("a triangle names a vertex that is not there"));
            }
            corners.push([row[0] as usize, row[1] as usize, row[2] as usize]);
        }
        let inner = py.detach(|| distance::Surface::new(&vertices, &corners));
        Ok(Surface { inner })
    }

    /// Distance from each of (n, 3) points to the closest point of the surface.
    fn distance<'py>(&self, py: Python<'py>, samples: PyReadonlyArray2<'py, f64>) -> PyResult<Bound<'py, PyArray1<f64>>> {
        let points = points3(&samples)?;
        let distances = py.detach(|| self.inner.distances(&points));
        Ok(distances.into_pyarray(py))
    }
}

/// Boundary loops of the triangles `ids` of an (m, 3) int64 face array (converter._region_loops), exactly as the
/// Python function gives them, or None where it gives None.
#[pyfunction]
fn region_loops(faces: PyReadonlyArray2<'_, i64>, ids: Vec<i64>) -> PyResult<Option<Vec<Vec<i64>>>> {
    let view = faces.as_array();
    if view.ncols() != 3 {
        return Err(PyValueError::new_err(format!("expected (m, 3) faces, got {} columns", view.ncols())));
    }
    loops::region_loops(&view, &ids).map_err(|id| PyIndexError::new_err(format!("no triangle {id}")))
}

/// rebuild_kernel.winding_number, bit for bit: the generalised winding number of each point with respect to an
/// (n, 3, 3) array of triangles (about 1 inside the solid, about 0 outside). The points are worked out side by
/// side; each one in NumPy's own order of operations (see winding.rs).
#[pyfunction]
fn winding_numbers<'py>(
    py: Python<'py>,
    triangles: PyReadonlyArray3<'py, f64>,
    points: PyReadonlyArray2<'py, f64>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    let view = triangles.as_array();
    let shape = view.shape();
    if shape[1] != 3 || shape[2] != 3 {
        return Err(PyValueError::new_err(format!("expected (n, 3, 3) triangles, got {:?}", shape)));
    }
    let corners: Vec<[[f64; 3]; 3]> = view
        .outer_iter()
        .map(|t| {
            [
                [t[[0, 0]], t[[0, 1]], t[[0, 2]]],
                [t[[1, 0]], t[[1, 1]], t[[1, 2]]],
                [t[[2, 0]], t[[2, 1]], t[[2, 2]]],
            ]
        })
        .collect();
    let places = points3(&points)?;
    let numbers: Vec<f64> =
        py.detach(|| places.par_iter().map(|point| winding::winding_number(&corners, point)).collect());
    Ok(numbers.into_pyarray(py))
}

/// Threads rayon uses for parallel kernels in this process.
#[pyfunction]
fn threads() -> usize {
    rayon::current_num_threads()
}

/// Let the parallel kernels use this many threads in this process (the profile's number, as OpenCascade gets).
/// Takes effect only before the first parallel kernel runs; returns whether it did.
#[pyfunction]
fn set_threads(threads: usize) -> bool {
    threads > 0 && rayon::ThreadPoolBuilder::new().num_threads(threads).build_global().is_ok()
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", env!("CARGO_PKG_VERSION"))?;
    module.add_function(wrap_pyfunction!(row_norms, module)?)?;
    module.add_function(wrap_pyfunction!(polish_revolved, module)?)?;
    module.add_function(wrap_pyfunction!(fit_circle, module)?)?;
    module.add_function(wrap_pyfunction!(refine_cylinder, module)?)?;
    module.add_function(wrap_pyfunction!(region_loops, module)?)?;
    module.add_function(wrap_pyfunction!(winding_numbers, module)?)?;
    module.add_function(wrap_pyfunction!(threads, module)?)?;
    module.add_function(wrap_pyfunction!(set_threads, module)?)?;
    module.add_class::<Surface>()?;
    Ok(())
}
