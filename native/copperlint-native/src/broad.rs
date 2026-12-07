//! Box broad phase, same results as `copperlint.core.geometry.aabb_pairs` and the single-box row query of
//! the HARD rules (`overlapping_rows`).

/// Index pairs `(i, j)`, `i < j`, with `x0[i] <= x1[j] + m` style overlap (see Python), sorted lexicographically.
/// `boxes` is `(n, 4)` row-major `(xmin, ymin, xmax, ymax)`. With `strict`, touching boxes do not count
/// (`<` instead of `<=`). The margin is added to the max side of every box, as in Python.
pub fn aabb_pairs(boxes: &[i64], margin: i64, strict: bool) -> Vec<(u32, u32)> {
    let n = boxes.len() / 4;
    let mut out: Vec<(u32, u32)> = Vec::new();
    if n < 2 {
        return out;
    }
    let x0 = |i: usize| boxes[4 * i];
    let y0 = |i: usize| boxes[4 * i + 1];
    let x1 = |i: usize| boxes[4 * i + 2].wrapping_add(margin);
    let y1 = |i: usize| boxes[4 * i + 3].wrapping_add(margin);
    let le = |a: i64, b: i64| if strict { a < b } else { a <= b };
    let mut order: Vec<u32> = (0..n as u32).collect();
    order.sort_unstable_by_key(|&i| (x0(i as usize), i));
    for (k, &a) in order.iter().enumerate() {
        let a = a as usize;
        for &b in &order[k + 1..] {
            let b = b as usize;
            // x0[b] >= x0[a], so once x0[b] is beyond x1[a] no later box can overlap a in x
            if !le(x0(b), x1(a)) {
                break;
            }
            if le(x0(a), x1(b)) && le(y0(a), y1(b)) && le(y0(b), y1(a)) {
                out.push(if a < b { (a as u32, b as u32) } else { (b as u32, a as u32) });
            }
        }
    }
    out.sort_unstable();
    out
}

/// Rows whose box (4 rows of `n` columns: x0, y0, x1, y1) overlaps `(qx0, qy0, qx1, qy1)` with positive area.
pub fn rows_overlapping(b: &[i64], n: usize, q: (i64, i64, i64, i64)) -> Vec<i64> {
    let (x0, y0, x1, y1) = (&b[0..n], &b[n..2 * n], &b[2 * n..3 * n], &b[3 * n..4 * n]);
    let mut out = Vec::new();
    for i in 0..n {
        if x0[i] < q.2 && x1[i] > q.0 && y0[i] < q.3 && y1[i] > q.1 {
            out.push(i as i64);
        }
    }
    out
}
