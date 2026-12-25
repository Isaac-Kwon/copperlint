//! Optional native kernels for copperlint: exact integer geometry, box broad phase, Hungarian assignment, routing search.
//! Every function returns `None` outside its supported range so the caller can use the Python code.

use pyo3::buffer::PyBuffer;
use pyo3::prelude::*;
use pyo3::types::PyByteArray;

pub mod broad;
pub mod geom;
pub mod hungarian;
pub mod opt;
pub mod ring;
pub mod rng;
pub mod route;
pub mod scan;
pub mod score;
pub mod sexpr;
pub mod xform;

fn i64s(obj: &Bound<'_, PyAny>) -> PyResult<Vec<i64>> {
    let buf = PyBuffer::<i64>::get(obj)?;
    buf.to_vec(obj.py())
}

/// The values of a C-contiguous buffer and its shape.
fn array<T: pyo3::buffer::Element>(obj: &Bound<'_, PyAny>) -> PyResult<(Vec<T>, Vec<usize>)> {
    let buf = PyBuffer::<T>::get(obj)?;
    Ok((buf.to_vec(obj.py())?, buf.shape().to_vec()))
}

fn bytes_of_i64(py: Python<'_>, v: &[i64]) -> Py<PyByteArray> {
    let mut raw = Vec::with_capacity(v.len() * 8);
    for x in v {
        raw.extend_from_slice(&x.to_ne_bytes());
    }
    PyByteArray::new(py, &raw).unbind()
}

/// The shared body of `route_grid` (`aux` is `None`) and `route_grid2`.
#[allow(clippy::too_many_arguments)]
fn route_call(
    py: Python<'_>,
    nx: usize,
    ny: usize,
    nl: usize,
    nk: usize,
    blk: &Bound<'_, PyAny>,
    via_ok: &Bound<'_, PyAny>,
    layer_mult: &Bound<'_, PyAny>,
    stencil_off: &Bound<'_, PyAny>,
    stencil_idx: &Bound<'_, PyAny>,
    access: &Bound<'_, PyAny>,
    pin_ptr: &Bound<'_, PyAny>,
    net_ptr: &Bound<'_, PyAny>,
    net_meta: &Bound<'_, PyAny>,
    order: &Bound<'_, PyAny>,
    occ_init: &Bound<'_, PyAny>,
    params: &Bound<'_, PyAny>,
    aux: Option<&Bound<'_, PyAny>>,
) -> PyResult<Option<Py<PyByteArray>>> {
    let (blk, blk_shape) = array::<u32>(blk)?;
    let (via_ok, via_shape) = array::<u32>(via_ok)?;
    let (layer_mult, mult_shape) = array::<i64>(layer_mult)?;
    let (stencil_off, off_shape) = array::<i32>(stencil_off)?;
    let (stencil_idx, idx_shape) = array::<i64>(stencil_idx)?;
    let (access, access_shape) = array::<i64>(access)?;
    let (pin_ptr, pin_shape) = array::<i64>(pin_ptr)?;
    let (net_ptr, net_shape) = array::<i64>(net_ptr)?;
    let (net_meta, meta_shape) = array::<i64>(net_meta)?;
    let (order, order_shape) = array::<i64>(order)?;
    let (occ_init, occ_shape) = array::<u16>(occ_init)?;
    let (params, params_shape) = array::<i64>(params)?;
    let aux = aux.map(array::<i64>).transpose()?;
    if blk_shape != [nk, nl, ny, nx]
        || via_shape != [nk, ny, nx]
        || occ_shape != [2, nk, nl.saturating_add(1), ny, nx]
        || idx_shape != [4, nk, nk, 9, 2]
        || off_shape.len() != 2
        || off_shape[1] != 2
        || access_shape.len() != 2
        || access_shape[1] != 3
        || meta_shape.len() != 2
        || meta_shape[1] != 4
        || [mult_shape, pin_shape, net_shape, order_shape, params_shape].iter().any(|s| s.len() != 1)
        || aux.as_ref().is_some_and(|(_, shape)| shape.len() != 1)
    {
        return Ok(None);
    }
    let input = route::Input {
        nx,
        ny,
        nl,
        nk,
        blk: &blk,
        via_ok: &via_ok,
        layer_mult: &layer_mult,
        stencil_off: &stencil_off,
        stencil_idx: &stencil_idx,
        access: &access,
        pin_ptr: &pin_ptr,
        net_ptr: &net_ptr,
        net_meta: &net_meta,
        order: &order,
        occ_init: &occ_init,
        params: &params,
    };
    let out = match &aux {
        None => route::route_grid(&input),
        Some((aux, _)) => route::route_grid2(&input, aux),
    };
    Ok(out.map(|v| bytes_of_i64(py, &v)))
}

#[pymodule]
mod copperlint_native {
    use super::*;

    /// Version of the native kernels (semantic contract with the Python code).
    #[pymodule_export]
    const KERNEL_VERSION: u32 = 15;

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

    /// `route_grid(...)`: the routing search (negotiation, then a legal pass), see `route.rs` and
    /// `solver/route/negotiate.route_grid_py`. A bytearray of the int64 result stream (format 1), or `None`
    /// when the shapes, indices or numbers are not supported.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn route_grid(
        py: Python<'_>,
        nx: usize,
        ny: usize,
        nl: usize,
        nk: usize,
        blk: &Bound<'_, PyAny>,
        via_ok: &Bound<'_, PyAny>,
        layer_mult: &Bound<'_, PyAny>,
        stencil_off: &Bound<'_, PyAny>,
        stencil_idx: &Bound<'_, PyAny>,
        access: &Bound<'_, PyAny>,
        pin_ptr: &Bound<'_, PyAny>,
        net_ptr: &Bound<'_, PyAny>,
        net_meta: &Bound<'_, PyAny>,
        order: &Bound<'_, PyAny>,
        occ_init: &Bound<'_, PyAny>,
        params: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Py<PyByteArray>>> {
        route_call(
            py, nx, ny, nl, nk, blk, via_ok, layer_mult, stencil_off, stencil_idx, access, pin_ptr, net_ptr, net_meta,
            order, occ_init, params, None,
        )
    }

    /// `route_grid2(..., params, aux)`: the same search with 32 parameter words and the `aux` sections, output
    /// format 2 (see `route.rs`, `solver/route/negotiate.route_grid2_py`).
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn route_grid2(
        py: Python<'_>,
        nx: usize,
        ny: usize,
        nl: usize,
        nk: usize,
        blk: &Bound<'_, PyAny>,
        via_ok: &Bound<'_, PyAny>,
        layer_mult: &Bound<'_, PyAny>,
        stencil_off: &Bound<'_, PyAny>,
        stencil_idx: &Bound<'_, PyAny>,
        access: &Bound<'_, PyAny>,
        pin_ptr: &Bound<'_, PyAny>,
        net_ptr: &Bound<'_, PyAny>,
        net_meta: &Bound<'_, PyAny>,
        order: &Bound<'_, PyAny>,
        occ_init: &Bound<'_, PyAny>,
        params: &Bound<'_, PyAny>,
        aux: &Bound<'_, PyAny>,
    ) -> PyResult<Option<Py<PyByteArray>>> {
        route_call(
            py, nx, ny, nl, nk, blk, via_ok, layer_mult, stencil_off, stencil_idx, access, pin_ptr, net_ptr, net_meta,
            order, occ_init, params, Some(aux),
        )
    }

    /// Call-overhead probe: returns its argument.
    #[pyfunction]
    fn noop(x: i64) -> i64 {
        x
    }
}
