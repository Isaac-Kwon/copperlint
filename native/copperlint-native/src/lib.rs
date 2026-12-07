//! Optional native kernels for copperlint: exact integer geometry, box broad phase, Hungarian assignment.
//! Every function returns `None` outside its supported range so the caller can use the Python code.

use pyo3::buffer::PyBuffer;
use pyo3::prelude::*;
use pyo3::types::PyByteArray;

pub mod broad;
pub mod geom;
pub mod hungarian;

fn i64s(obj: &Bound<'_, PyAny>) -> PyResult<Vec<i64>> {
    let buf = PyBuffer::<i64>::get(obj)?;
    buf.to_vec(obj.py())
}

fn bytes_of_i64(py: Python<'_>, v: &[i64]) -> Py<PyByteArray> {
    let mut raw = Vec::with_capacity(v.len() * 8);
    for x in v {
        raw.extend_from_slice(&x.to_ne_bytes());
    }
    PyByteArray::new(py, &raw).unbind()
}

#[pymodule]
mod copperlint_native {
    use super::*;

    /// Version of the native kernels (semantic contract with the Python code).
    #[pymodule_export]
    const KERNEL_VERSION: u32 = 1;

    /// `aabb_pairs(boxes, margin=0, strict=False)`: boxes is a C-contiguous int64 `(n, 4)` buffer. Returns
    /// a bytearray of int64 `(k, 2)` pairs, sorted.
    #[pyfunction]
    #[pyo3(signature = (boxes, margin=0, strict=false))]
    fn aabb_pairs(py: Python<'_>, boxes: &Bound<'_, PyAny>, margin: i64, strict: bool) -> PyResult<Py<PyByteArray>> {
        let b = i64s(boxes)?;
        let pairs = broad::aabb_pairs(&b, margin, strict);
        let flat: Vec<i64> = pairs.iter().flat_map(|&(i, j)| [i as i64, j as i64]).collect();
        Ok(bytes_of_i64(py, &flat))
    }

    /// `rows_overlapping(side_boxes, n, x0, y0, x1, y1)`: `side_boxes` is the C-contiguous `(4, n)` int64
    /// box store of one side. Returns int64 row indices (bytearray) of boxes overlapping with positive area.
    #[pyfunction]
    fn rows_overlapping(
        py: Python<'_>,
        side_boxes: &Bound<'_, PyAny>,
        n: usize,
        x0: i64,
        y0: i64,
        x1: i64,
        y1: i64,
    ) -> PyResult<Py<PyByteArray>> {
        let b = i64s(side_boxes)?;
        if b.len() != 4 * n {
            return Err(pyo3::exceptions::PyValueError::new_err("side_boxes must hold 4 * n values"));
        }
        Ok(bytes_of_i64(py, &broad::rows_overlapping(&b, n, (x0, y0, x1, y1))))
    }

    /// `overlap_area(a, b, aox=0, aoy=0, box=0, boy=0)`: int64 flat `(x, y, ...)` rings, optional offsets.
    /// `None` when unsupported (non-convex ring, coordinate beyond 2^30).
    #[pyfunction]
    #[pyo3(signature = (a, b, aox=0, aoy=0, box_x=0, box_y=0))]
    fn overlap_area(
        a: &Bound<'_, PyAny>,
        b: &Bound<'_, PyAny>,
        aox: i64,
        aoy: i64,
        box_x: i64,
        box_y: i64,
    ) -> PyResult<Option<i64>> {
        let (Some(ra), Some(rb)) = (geom::ring(&i64s(a)?, aox, aoy), geom::ring(&i64s(b)?, box_x, box_y)) else {
            return Ok(None);
        };
        Ok(geom::overlap_area(&ra, &rb))
    }

    #[pyfunction]
    #[pyo3(signature = (a, b, aox=0, aoy=0, box_x=0, box_y=0))]
    fn penetration(
        a: &Bound<'_, PyAny>,
        b: &Bound<'_, PyAny>,
        aox: i64,
        aoy: i64,
        box_x: i64,
        box_y: i64,
    ) -> PyResult<Option<i64>> {
        let (Some(ra), Some(rb)) = (geom::ring(&i64s(a)?, aox, aoy), geom::ring(&i64s(b)?, box_x, box_y)) else {
            return Ok(None);
        };
        Ok(geom::penetration(&ra, &rb))
    }

    /// `(area, penetration)` in one call; penetration is 0 when the area is 0.
    #[pyfunction]
    #[pyo3(signature = (a, b, aox=0, aoy=0, box_x=0, box_y=0))]
    fn overlap_pen(
        a: &Bound<'_, PyAny>,
        b: &Bound<'_, PyAny>,
        aox: i64,
        aoy: i64,
        box_x: i64,
        box_y: i64,
    ) -> PyResult<Option<(i64, i64)>> {
        let (Some(ra), Some(rb)) = (geom::ring(&i64s(a)?, aox, aoy), geom::ring(&i64s(b)?, box_x, box_y)) else {
            return Ok(None);
        };
        let Some(area) = geom::overlap_area(&ra, &rb) else { return Ok(None) };
        if area <= 0 {
            return Ok(Some((0, 0)));
        }
        let Some(pen) = geom::penetration(&ra, &rb) else { return Ok(None) };
        Ok(Some((area, pen)))
    }

    #[pyfunction]
    #[pyo3(signature = (a, b, aox=0, aoy=0, box_x=0, box_y=0))]
    fn gap(
        a: &Bound<'_, PyAny>,
        b: &Bound<'_, PyAny>,
        aox: i64,
        aoy: i64,
        box_x: i64,
        box_y: i64,
    ) -> PyResult<Option<i64>> {
        let (Some(ra), Some(rb)) = (geom::ring(&i64s(a)?, aox, aoy), geom::ring(&i64s(b)?, box_x, box_y)) else {
            return Ok(None);
        };
        Ok(geom::gap(&ra, &rb))
    }

    /// `hungarian(cost)`: list of rows of Python ints. Returns the column of each row, or `None` when the
    /// input is outside the supported range. Raises `OverflowError` for ints beyond 128 bits.
    #[pyfunction]
    fn hungarian(cost: Vec<Vec<i128>>) -> Option<Vec<usize>> {
        let n = cost.len();
        if n == 0 {
            return Some(Vec::new());
        }
        let m = cost[0].len();
        if cost.iter().any(|r| r.len() != m) {
            return None;
        }
        let flat: Vec<i128> = cost.into_iter().flatten().collect();
        crate::hungarian::hungarian(&flat, n, m)
    }

    /// Call-overhead probe: returns its argument.
    #[pyfunction]
    fn noop(x: i64) -> i64 {
        x
    }
}
