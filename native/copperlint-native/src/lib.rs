//! Optional native kernels for copperlint: exact integer geometry, box broad phase, Hungarian assignment.
//! Every function returns `None` outside its supported range so the caller can use the Python code.

use pyo3::buffer::PyBuffer;
use pyo3::prelude::*;
use pyo3::types::PyByteArray;

pub mod broad;
pub mod geom;
pub mod hungarian;
pub mod ring;
pub mod scan;
pub mod sexpr;
pub mod xform;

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
    const KERNEL_VERSION: u32 = 2;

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

    /// `sexpr_parse(text, qstr)`: the parse tree of one KiCad s-expression (lists of `str`; quoted strings
    /// built by calling `qstr`), or `None` when the text is not exactly one well-formed expression (the
    /// Python parser then runs and raises its error).
    #[pyfunction]
    fn sexpr_parse<'py>(
        py: Python<'py>,
        text: &str,
        qstr: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, pyo3::types::PyList>>> {
        crate::sexpr::parse(py, text, qstr)
    }

    /// `site_scan(...)`: for each candidate point (outer) and rotation (inner) 1 when the footprint is on the
    /// board and clear of the other courtyard boxes, else 0 (a bytearray). See `scan.rs`. `None` when the
    /// argument shapes do not agree.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn site_scan(
        py: Python<'_>,
        occ: &Bound<'_, PyAny>,
        n: usize,
        row: usize,
        marker: bool,
        margin: &Bound<'_, PyAny>,
        lax: &Bound<'_, PyAny>,
        rel: &Bound<'_, PyAny>,
        pads: &Bound<'_, PyAny>,
        oline: (i64, i64, i64, i64),
        strict: bool,
        pts: &Bound<'_, PyAny>,
        rots: usize,
    ) -> PyResult<Option<Py<PyByteArray>>> {
        let occ = i64s(occ)?;
        let margin = i64s(margin)?;
        let lax: Vec<u8> = PyBuffer::<u8>::get(lax)?.to_vec(py)?;
        let rel = i64s(rel)?;
        let pads = i64s(pads)?;
        let pts = i64s(pts)?;
        if occ.len() != 8 * n
            || margin.len() != n
            || lax.len() != n
            || row >= n
            || rel.len() != rots * 10
            || pads.len() != rots * 5
            || pts.len() % 2 != 0
        {
            return Ok(None);
        }
        let s = scan::Scan {
            occ: &occ,
            n,
            row,
            marker,
            margin: &margin,
            lax: &lax,
            rel: &rel,
            pads: &pads,
            oline: [oline.0, oline.1, oline.2, oline.3],
            strict,
        };
        Ok(Some(PyByteArray::new(py, &s.run(&pts, rots)).unbind()))
    }

    /// A ring's edges held on the Rust side, so repeated queries copy nothing. Built from a C-contiguous
    /// int64 `(4, n)` array (rows x0, y0, x1, y1; edge `i` runs from `(x0, y0)` to `(x1, y1)`).
    #[pyclass(frozen)]
    struct Ring {
        edges: ring::Edges,
    }

    #[pymethods]
    impl Ring {
        #[new]
        fn new(edges: &Bound<'_, PyAny>) -> PyResult<Self> {
            let e = i64s(edges)?;
            let n = e.len() / 4;
            if e.len() != 4 * n {
                return Err(pyo3::exceptions::PyValueError::new_err("edges must hold 4 * n values"));
            }
            Ok(Ring { edges: ring::Edges::new(e) })
        }

        /// `-1` outside, `0` on the boundary, `1` inside (even-odd) for the point `(px / den, py / den)`.
        /// `None` on overflow; `OverflowError` for arguments beyond 128 bits.
        fn contains(&self, px: i128, py: i128, den: i128) -> Option<i64> {
            if den <= 0 {
                return None;
            }
            self.edges.contains(px, py, den)
        }

        /// The edges (as `(x0, y0, x1, y1)` tuples, in ring order) whose bounding box meets the closed box.
        fn edges_in_box(&self, xlo: i64, ylo: i64, xhi: i64, yhi: i64) -> Vec<(i64, i64, i64, i64)> {
            self.edges.in_box(xlo, ylo, xhi, yhi)
        }
    }

    /// `to_board(pts, x, y, s, c, bottom)`: flat int64 `(n, 2)` points to the board frame (mirror when
    /// `bottom`, rotate by the Q30 sine `s` and cosine `c`, translate); a bytearray of int64 `(n, 2)`, or
    /// `None` when a coordinate is outside the model range.
    #[pyfunction]
    fn to_board(
        py: Python<'_>,
        pts: &Bound<'_, PyAny>,
        x: i64,
        y: i64,
        s: i64,
        c: i64,
        bottom: bool,
    ) -> PyResult<Option<Py<PyByteArray>>> {
        let p = i64s(pts)?;
        Ok(xform::to_board(&p, x, y, s, c, bottom).map(|v| bytes_of_i64(py, &v)))
    }

    /// `pad_box(w, h, cx, cy, s, c)`: the four corners of a pad's rotated bounding rectangle, as 8 ints.
    #[pyfunction]
    fn pad_box(w: i64, h: i64, cx: i64, cy: i64, s: i64, c: i64) -> Option<[i64; 8]> {
        xform::pad_box(w, h, cx, cy, s, c)
    }

    /// `rotate(u, v, s, c)`: `(u c + v s, -u s + v c)` in Q30, rounded half to even.
    #[pyfunction]
    fn rotate(u: i64, v: i64, s: i64, c: i64) -> Option<(i64, i64)> {
        let (a, b) = xform::rotate(u as i128, v as i128, s as i128, c as i128);
        Some((i64::try_from(a).ok()?, i64::try_from(b).ok()?))
    }

    /// Call-overhead probe: returns its argument.
    #[pyfunction]
    fn noop(x: i64) -> i64 {
        x
    }
}
