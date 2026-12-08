//! Exact point-in-ring and edge selection for `copperlint.copper.kernels.Ring` (integer arithmetic, `None`
//! when a value would overflow so the caller runs the Python code).
//!
//! A ring with many edges (a zone outline) keeps an interval tree over the y range of its edges, so a point
//! query looks only at the edges that can matter: those whose y range reaches the point. The result of a
//! query does not depend on the order the edges are visited in (a boundary hit wins, crossings are counted
//! with even-odd parity).

/// Rings with fewer edges than this are scanned in order.
const INDEX_FROM: usize = 48;

pub struct Edges {
    /// Rows x0, y0, x1, y1 of `n` edges each.
    e: Vec<i64>,
    n: usize,
    /// Edge ids sorted by `(ymin, id)`; empty when the ring is small.
    order: Vec<u32>,
    ymin: Vec<i64>,
    ymax: Vec<i64>,
    /// Per position of `order`, the largest ymax in the implicit subtree rooted there.
    maxend: Vec<i64>,
}

impl Edges {
    pub fn new(e: Vec<i64>) -> Self {
        let n = e.len() / 4;
        let mut s = Edges { e, n, order: Vec::new(), ymin: Vec::new(), ymax: Vec::new(), maxend: Vec::new() };
        if n >= INDEX_FROM {
            let lo = |i: u32| s.e[n + i as usize].min(s.e[3 * n + i as usize]);
            let hi = |i: u32| s.e[n + i as usize].max(s.e[3 * n + i as usize]);
            let mut order: Vec<u32> = (0..n as u32).collect();
            order.sort_unstable_by_key(|&i| (lo(i), i));
            let ymin: Vec<i64> = order.iter().map(|&i| lo(i)).collect();
            let ymax: Vec<i64> = order.iter().map(|&i| hi(i)).collect();
            let mut maxend = vec![0i64; n];
            build(&ymax, &mut maxend, 0, n);
            s.order = order;
            s.ymin = ymin;
            s.ymax = ymax;
            s.maxend = maxend;
        }
        s
    }

    pub fn edge(&self, i: usize) -> (i64, i64, i64, i64) {
        (self.e[i], self.e[self.n + i], self.e[2 * self.n + i], self.e[3 * self.n + i])
    }

    /// Edge ids whose y range meets `[ylo, yhi]`, in no particular order.
    fn candidates(&self, ylo: i64, yhi: i64) -> Vec<u32> {
        let mut out = Vec::new();
        if self.order.is_empty() {
            for i in 0..self.n {
                let (_, ay, _, by) = self.edge(i);
                if ay.min(by) <= yhi && ay.max(by) >= ylo {
                    out.push(i as u32);
                }
            }
        } else {
            self.stab(0, self.n, ylo, yhi, &mut out);
        }
        out
    }

    fn stab(&self, lo: usize, hi: usize, qlo: i64, qhi: i64, out: &mut Vec<u32>) {
        if lo >= hi {
            return;
        }
        let mid = (lo + hi) / 2;
        if self.maxend[mid] < qlo {
            return;
        }
        self.stab(lo, mid, qlo, qhi, out);
        if self.ymin[mid] <= qhi {
            if self.ymax[mid] >= qlo {
                out.push(self.order[mid]);
            }
            self.stab(mid + 1, hi, qlo, qhi, out);
        }
    }

    /// `-1` outside, `0` on the boundary, `1` inside (even-odd) for the point `(px / den, py / den)`.
    /// Same as `_contains_edges` over all edges of the ring.
    pub fn contains(&self, px: i128, py: i128, den: i128) -> Option<i64> {
        // Edges with integer end points reach the rational height `py / den` only if their y range meets
        // `[floor, ceil]` of it; any other edge neither touches the point nor crosses its horizontal line.
        let clamp = |v: i128| v.clamp(i64::MIN as i128, i64::MAX as i128) as i64;
        let ylo = clamp(py.div_euclid(den));
        let yhi = clamp(-((-py).div_euclid(den)));
        let mut inside = false;
        for id in self.candidates(ylo, yhi) {
            let (ax, ay, bx, by) = self.edge(id as usize);
            let (ax, ay, bx, by) = (ax as i128, ay as i128, bx as i128, by as i128);
            let ay_d = ay.checked_mul(den)?;
            let by_d = by.checked_mul(den)?;
            let ax_d = ax.checked_mul(den)?;
            let bx_d = bx.checked_mul(den)?;
            let o = (bx - ax)
                .checked_mul(py.checked_sub(ay_d)?)?
                .checked_sub((by - ay).checked_mul(px.checked_sub(ax_d)?)?)?;
            if o == 0
                && ax_d.min(bx_d) <= px
                && px <= ax_d.max(bx_d)
                && ay_d.min(by_d) <= py
                && py <= ay_d.max(by_d)
            {
                return Some(0);
            }
            if (ay_d > py) != (by_d > py) && (o > 0) == (by > ay) {
                inside = !inside;
            }
        }
        Some(if inside { 1 } else { -1 })
    }

    /// The edges whose bounding box meets the closed box, in ring order.
    pub fn in_box(&self, xlo: i64, ylo: i64, xhi: i64, yhi: i64) -> Vec<(i64, i64, i64, i64)> {
        let mut ids = self.candidates(ylo, yhi);
        ids.sort_unstable();
        ids.into_iter()
            .map(|i| self.edge(i as usize))
            .filter(|&(ax, _, bx, _)| ax.min(bx) <= xhi && ax.max(bx) >= xlo)
            .collect()
    }
}

fn build(ymax: &[i64], maxend: &mut [i64], lo: usize, hi: usize) -> i64 {
    if lo >= hi {
        return i64::MIN;
    }
    let mid = (lo + hi) / 2;
    let m = ymax[mid].max(build(ymax, maxend, lo, mid)).max(build(ymax, maxend, mid + 1, hi));
    maxend[mid] = m;
    m
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Deterministic pseudo-random numbers (no dependency).
    struct Lcg(u64);
    impl Lcg {
        fn next(&mut self, lo: i64, hi: i64) -> i64 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            lo + ((self.0 >> 33) as i64) % (hi - lo + 1)
        }
    }

    fn naive(e: &[i64], n: usize, px: i128, py: i128, den: i128) -> Option<i64> {
        let mut inside = false;
        for i in 0..n {
            let (ax, ay, bx, by) = (e[i] as i128, e[n + i] as i128, e[2 * n + i] as i128, e[3 * n + i] as i128);
            let o = (bx - ax) * (py - ay * den) - (by - ay) * (px - ax * den);
            if o == 0
                && ax.min(bx) * den <= px
                && px <= ax.max(bx) * den
                && ay.min(by) * den <= py
                && py <= ay.max(by) * den
            {
                return Some(0);
            }
            if (ay * den > py) != (by * den > py) && (o > 0) == (by > ay) {
                inside = !inside;
            }
        }
        Some(if inside { 1 } else { -1 })
    }

    fn random_ring(r: &mut Lcg, n: usize, ext: i64) -> Vec<i64> {
        let pts: Vec<(i64, i64)> = (0..n).map(|_| (r.next(-ext, ext), r.next(-ext, ext))).collect();
        let mut e = vec![0i64; 4 * n];
        for i in 0..n {
            let (a, b) = (pts[i], pts[(i + 1) % n]);
            (e[i], e[n + i], e[2 * n + i], e[3 * n + i]) = (a.0, a.1, b.0, b.1);
        }
        e
    }

    #[test]
    fn tree_and_scan_agree_with_the_plain_formula() {
        let mut r = Lcg(7);
        for &(n, ext) in &[(5usize, 6i64), (47, 40), (48, 40), (200, 1000), (500, 30), (333, 1 << 30)] {
            let e = random_ring(&mut r, n, ext);
            let ring = Edges::new(e.clone());
            for _ in 0..400 {
                let den = [1i128, 1, 2, 7, 1000, 1 << 32][r.next(0, 5) as usize];
                let px = r.next(-ext - 2, ext + 2) as i128 * den / [1i128, 3][r.next(0, 1) as usize];
                let py = r.next(-ext - 2, ext + 2) as i128 * den / [1i128, 3][r.next(0, 1) as usize];
                assert_eq!(ring.contains(px, py, den), naive(&e, n, px, py, den), "n={n} p=({px},{py}) den={den}");
            }
            // vertices and edge midpoints are boundary hits
            for i in 0..n {
                let (ax, ay) = (e[i] as i128, e[n + i] as i128);
                assert_eq!(ring.contains(ax, ay, 1), Some(0));
            }
        }
    }

    #[test]
    fn edges_in_box_keep_ring_order() {
        let mut r = Lcg(11);
        let n = 300;
        let e = random_ring(&mut r, n, 500);
        let ring = Edges::new(e.clone());
        for _ in 0..200 {
            let (x0, y0) = (r.next(-600, 600), r.next(-600, 600));
            let (x1, y1) = (x0 + r.next(0, 300), y0 + r.next(0, 300));
            let want: Vec<_> = (0..n)
                .map(|i| (e[i], e[n + i], e[2 * n + i], e[3 * n + i]))
                .filter(|&(ax, ay, bx, by)| {
                    ax.min(bx) <= x1 && ax.max(bx) >= x0 && ay.min(by) <= y1 && ay.max(by) >= y0
                })
                .collect();
            assert_eq!(ring.in_box(x0, y0, x1, y1), want);
        }
    }

    #[test]
    fn overflow_is_declined() {
        let e = vec![0, 10, 10, 0, 0, 0, 10, 10, 10, 10, 0, 0, 0, 10, 10, 0];
        let ring = Edges::new(e);
        assert_eq!(ring.contains(1 << 120, 5, 1 << 125), None);
    }
}
