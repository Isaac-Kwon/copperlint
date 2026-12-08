//! Box filter of the placer's site search: which candidate poses of one footprint are on the board and
//! free of other courtyard boxes. Same decisions as `Occupancy.free` and `_on_board` in
//! `copperlint.solver.place.legalise` (integer comparisons only).

/// One relative box: `x0, y0, x1, y1, valid` (valid is 0 for an absent box).
const STRIDE: usize = 5;

pub struct Scan<'a> {
    /// Occupancy boxes `(2, 4, n)`: side, coordinate (x0, y0, x1, y1), row.
    pub occ: &'a [i64],
    pub n: usize,
    pub row: usize,
    /// The row is a marker: always free.
    pub marker: bool,
    /// Per other row: box penetration below which an overlap is noise.
    pub margin: &'a [i64],
    /// Per other row: rows that never block.
    pub lax: &'a [u8],
    /// Relative courtyard boxes `(R, 2, 5)` per rotation and board side.
    pub rel: &'a [i64],
    /// Relative pad box `(R, 5)` per rotation.
    pub pads: &'a [i64],
    pub oline: [i64; 4],
    pub strict: bool,
}

fn inside(b: [i64; 4], o: &[i64; 4]) -> bool {
    b[0] >= o[0] && b[1] >= o[1] && b[2] <= o[2] && b[3] <= o[3]
}

impl Scan<'_> {
    fn shifted(&self, rel: &[i64], x: i64, y: i64) -> Option<[i64; 4]> {
        (rel[4] != 0).then(|| [rel[0] + x, rel[1] + y, rel[2] + x, rel[3] + y])
    }

    fn on_board(&self, r: usize, x: i64, y: i64) -> bool {
        if !self.strict {
            if let Some(p) = self.shifted(&self.pads[r * STRIDE..r * STRIDE + STRIDE], x, y) {
                return inside(p, &self.oline);
            }
        }
        (0..2).all(|s| {
            let o = (r * 2 + s) * STRIDE;
            self.shifted(&self.rel[o..o + STRIDE], x, y).is_none_or(|b| inside(b, &self.oline))
        })
    }

    fn free(&self, r: usize, x: i64, y: i64) -> bool {
        if self.marker {
            return true;
        }
        for s in 0..2 {
            let o = (r * 2 + s) * STRIDE;
            let Some(b) = self.shifted(&self.rel[o..o + STRIDE], x, y) else { continue };
            let base = s * 4 * self.n;
            let (a0, a1, a2, a3) = (
                &self.occ[base..base + self.n],
                &self.occ[base + self.n..base + 2 * self.n],
                &self.occ[base + 2 * self.n..base + 3 * self.n],
                &self.occ[base + 3 * self.n..base + 4 * self.n],
            );
            for k in 0..self.n {
                if k == self.row || !(a0[k] < b[2] && a2[k] > b[0] && a1[k] < b[3] && a3[k] > b[1]) {
                    continue;
                }
                let ox = b[2].min(a2[k]) - b[0].max(a0[k]);
                let oy = b[3].min(a3[k]) - b[1].max(a1[k]);
                if ox.min(oy) >= self.margin[k] && self.lax[k] == 0 {
                    return false;
                }
            }
        }
        true
    }

    /// For every point (outer) and rotation (inner): 1 when on the board and free, else 0.
    pub fn run(&self, pts: &[i64], rots: usize) -> Vec<u8> {
        let m = pts.len() / 2;
        let mut out = vec![0u8; m * rots];
        for p in 0..m {
            let (x, y) = (pts[2 * p], pts[2 * p + 1]);
            for r in 0..rots {
                out[p * rots + r] = (self.on_board(r, x, y) && self.free(r, x, y)) as u8;
            }
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scan<'a>(occ: &'a [i64], margin: &'a [i64], lax: &'a [u8], rel: &'a [i64], pads: &'a [i64], strict: bool) -> Scan<'a> {
        Scan { occ, n: 2, row: 0, marker: false, margin, lax, rel, pads, oline: [0, 0, 100, 100], strict }
    }

    #[test]
    fn free_and_on_board() {
        // two rows; row 1 sits on the top side at (20, 20)-(40, 40); row 0 is 10 x 10 on top only
        // layout (2, 4, n=2): side 0: x0[0..2], y0[2..4], x1[4..6], y1[6..8]; side 1 follows
        let occ = [
            -(1i64 << 40), 20, -(1 << 40), 20, 1 << 40, 40, 1 << 40, 40, // side 0 (row 0 empty, row 1 box)
            1 << 40, 1 << 40, 1 << 40, 1 << 40, -(1 << 40), -(1 << 40), -(1 << 40), -(1 << 40), // side 1 empty
        ];
        let margin = [0i64, 0];
        let lax = [0u8, 0];
        let rel = [0i64, 0, 10, 10, 1, 0, 0, 0, 0, 0]; // one rotation: top box 10 x 10, no bottom box
        let pads = [0i64; 5];
        let s = scan(&occ, &margin, &lax, &rel, &pads, true);
        // (5, 5): free, on board; (15, 15): overlaps (20,20)-(40,40) by 5 -> blocked; (95, 5): box ends at 105 -> off board
        assert_eq!(s.run(&[5, 5, 15, 15, 95, 5, 30, 30], 1), vec![1, 0, 0, 0]);
        // a lax row never blocks
        let lax = [0u8, 1];
        assert_eq!(scan(&occ, &margin, &lax, &rel, &pads, true).run(&[15, 15], 1), vec![1]);
        // a margin larger than the overlap lets it through
        let lax = [0u8, 0];
        let margin = [0i64, 6];
        assert_eq!(scan(&occ, &margin, &lax, &rel, &pads, true).run(&[15, 15], 1), vec![1]);
    }
}
