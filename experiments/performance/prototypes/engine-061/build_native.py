"""Build the compiled kernels with the winding-number kernel added, from the package's own native/ crate.

usage: python -I -B build_native.py <package root> <work folder> [--target-dir <short folder>] [--jobs 4]
Copies native/ (src, Cargo.toml, Cargo.lock) into the work folder, adds native/winding.rs from this folder and the
changes to lib.rs below, and builds it with cargo for this Python (PYO3_PYTHON). Prints the path of the built
library; make_prototype.py --native puts it into an engine copy. Give the target folder a short path: the MSVC
linker fails on paths longer than 260 characters.
"""
import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NEW_FILES = {'native/src/winding.rs': os.path.join(HERE, 'native', 'winding.rs')}
NATIVE_EDITS = {
    'native/src/lib.rs': [
        ("mod loops;\n", "mod loops;\nmod winding;\n"),
        ("use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2};\n",
         "use numpy::{IntoPyArray, PyArray1, PyReadonlyArray2, PyReadonlyArray3};\n"),
        ("/// Threads rayon uses for parallel kernels in this process.\n",
         """/// rebuild_kernel.winding_number, bit for bit: the generalised winding number of each point with respect to an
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
"""),
        ("    module.add_function(wrap_pyfunction!(region_loops, module)?)?;\n",
         "    module.add_function(wrap_pyfunction!(region_loops, module)?)?;\n"
         "    module.add_function(wrap_pyfunction!(winding_numbers, module)?)?;\n"),
    ],
}


def patched(text, pairs, name):
    newline = '\r\n' if '\r\n' in text else '\n'
    for old, new in pairs:
        old, new = old.replace('\n', newline), new.replace('\n', newline)
        if text.count(old) != 1:
            raise SystemExit('the text it changes is not in %s (%d matches): %r' % (name, text.count(old), old[:70]))
        text = text.replace(old, new)
    return text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('package')
    ap.add_argument('work')
    ap.add_argument('--target-dir')
    ap.add_argument('--jobs', default='4')
    a = ap.parse_args()
    crate = os.path.join(a.work, 'native')
    if os.path.exists(crate):
        shutil.rmtree(crate)
    os.makedirs(crate)
    for name in ('src', 'Cargo.toml', 'Cargo.lock'):
        source = os.path.join(a.package, 'native', name)
        (shutil.copytree if os.path.isdir(source) else shutil.copyfile)(source, os.path.join(crate, name))
    for name, pairs in NATIVE_EDITS.items():
        path = os.path.join(a.work, *name.split('/'))
        with open(path, encoding='utf-8', newline='') as f:
            text = f.read()
        with open(path, 'w', encoding='utf-8', newline='') as f:
            f.write(patched(text, pairs, name))
    for name, source in NEW_FILES.items():
        shutil.copyfile(source, os.path.join(a.work, *name.split('/')))
    env = dict(os.environ, PYO3_PYTHON=sys.executable)
    if a.target_dir:
        env['CARGO_TARGET_DIR'] = a.target_dir
    subprocess.run(['cargo', 'build', '--release', '--locked', '-j', a.jobs, '--manifest-path',
                    os.path.join(crate, 'Cargo.toml')], check=True, env=env)
    built = os.path.join(a.target_dir or os.path.join(crate, 'target'), 'release', '_native.dll')
    print(built)


if __name__ == '__main__':
    main()
