//! Exact integer polygon kernels, a line-by-line port of `copperlint.core.geometry` for the paths
//! covered here: axis-aligned rectangles and convex rings for `overlap_area` / `penetration`, and the
//! general `gap`. Every function returns `None` when the case is outside the supported range
//! (a coordinate at or beyond 2^30, or a non-convex ring); the caller then uses the Python code.
//!
//! No floating point is used anywhere. Intermediate values: differences of coordinates stay below 2^31,
//! so cross products stay below 2^63 and squares of them below 2^126 (fits u128).

use num_bigint::{BigInt, BigUint};
use num_integer::Integer;
use num_traits::{One, Signed, ToPrimitive, Zero};

pub const KERNEL_LIMIT: i64 = 1 << 30;

pub type P = (i64, i64);

pub fn in_range(r: &[P]) -> bool {
    r.iter().all(|&(x, y)| x > -KERNEL_LIMIT && x < KERNEL_LIMIT && y > -KERNEL_LIMIT && y < KERNEL_LIMIT)
}

/// Ring from a flat `[x0, y0, x1, y1, ...]` slice, shifted by `(ox, oy)`.
pub fn ring(flat: &[i64], ox: i64, oy: i64) -> Option<Vec<P>> {
    if flat.len() % 2 != 0 {
        return None;
    }
    let r: Vec<P> = flat
        .chunks_exact(2)
        .map(|c| (c[0].checked_add(ox).unwrap_or(i64::MAX), c[1].checked_add(oy).unwrap_or(i64::MAX)))
        .collect();
    if r.is_empty() || !in_range(&r) {
        return None;
    }
    Some(r)
}

#[inline]
pub fn orient(a: P, b: P, c: P) -> i128 {
    (b.0 - a.0) as i128 * (c.1 - a.1) as i128 - (b.1 - a.1) as i128 * (c.0 - a.0) as i128
}

fn area2_ring(r: &[P]) -> i128 {
    let mut t: i128 = 0;
    let (mut px, mut py) = r[r.len() - 1];
    for &(x, y) in r {
        t += px as i128 * y as i128 - x as i128 * py as i128;
        px = x;
        py = y;
    }
    t
}

type Box4 = (i64, i64, i64, i64);

fn bbox(r: &[P]) -> Box4 {
    let mut b = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
    for &(x, y) in r {
        b.0 = b.0.min(x);
        b.1 = b.1.min(y);
        b.2 = b.2.max(x);
        b.3 = b.3.max(y);
    }
    b
}

fn boxes_apart(a: Box4, b: Box4) -> bool {
    a.0 >= b.2 || b.0 >= a.2 || a.1 >= b.3 || b.1 >= a.3
}

fn ccw(r: &[P]) -> Vec<P> {
    let mut v = r.to_vec();
    if area2_ring(r) < 0 {
        v.reverse();
    }
    v
}

fn strip_collinear(r: Vec<P>) -> Vec<P> {
    let mut out = r;
    let mut changed = true;
    while changed && out.len() >= 3 {
        changed = false;
        let n = out.len();
        for i in 0..n {
            let a = out[(i + n - 1) % n];
            let b = out[i];
            let c = out[(i + 1) % n];
            if b == a || orient(a, b, c) == 0 {
                out.remove(i);
                changed = true;
                break;
            }
        }
    }
    out
}

fn is_convex(r: &[P]) -> bool {
    let n = r.len();
    (0..n).all(|i| orient(r[i], r[(i + 1) % n], r[(i + 2) % n]) >= 0)
}

fn rect_bounds(r: &[P]) -> Option<Box4> {
    if r.len() != 4 {
        return None;
    }
    let (x0, y0, x1, y1) = bbox(r);
    if x0 == x1 || y0 == y1 {
        return None;
    }
    let corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)];
    if corners.iter().all(|c| r.contains(c)) {
        Some((x0, y0, x1, y1))
    } else {
        None
    }
}

/// Convex CCW pieces of the ring as the Python `_pieces` / `_canonical_pieces` give them, for the convex
/// case only. `Err(())` when the ring is not convex (caller falls back).
fn single_piece(r: &[P]) -> Result<Option<Vec<P>>, ()> {
    if area2_ring(r) == 0 {
        return Ok(None);
    }
    let s = strip_collinear(ccw(r));
    if s.len() < 3 {
        return Ok(None);
    }
    if is_convex(&s) {
        Ok(Some(s))
    } else {
        Err(())
    }
}

// --------------------------------------------------------------------------- 256-bit compare helpers

fn mul_wide(a: u128, b: u128) -> (u128, u128) {
    const M: u128 = (1u128 << 64) - 1;
    let (a1, a0) = (a >> 64, a & M);
    let (b1, b0) = (b >> 64, b & M);
    let p00 = a0 * b0;
    let p01 = a0 * b1;
    let p10 = a1 * b0;
    let p11 = a1 * b1;
    let mid = (p00 >> 64) + (p01 & M) + (p10 & M);
    let lo = (p00 & M) | ((mid & M) << 64);
    let hi = p11 + (p01 >> 64) + (p10 >> 64) + (mid >> 64);
    (hi, lo)
}

/// `a.0 / a.1 < b.0 / b.1` for positive denominators.
fn frac_less(a: (u128, u128), b: (u128, u128)) -> bool {
    mul_wide(a.0, b.1) < mul_wide(b.0, a.1)
}

/// `sqrt(n / d)` rounded half to even (the Python `_round_sqrt`), d > 0.
fn round_sqrt(n: u128, d: u128) -> i64 {
    let n = BigUint::from(n);
    let d = BigUint::from(d);
    let k = (&n / &d).sqrt();
    let lhs = BigUint::from(4u8) * &n;
    let t = BigUint::from(2u8) * &k + BigUint::one();
    let rhs = &t * &t * &d;
    let odd = (&k % 2u8) == BigUint::one();
    let k = if lhs > rhs || (lhs == rhs && odd) { k + BigUint::one() } else { k };
    k.to_i64().unwrap_or(i64::MAX)
}

// --------------------------------------------------------------------------- exact rationals

#[derive(Clone)]
struct Q {
    n: BigInt,
    d: BigInt, // > 0, gcd(n, d) = 1
}

impl Q {
    fn int(v: i64) -> Q {
        Q { n: BigInt::from(v), d: BigInt::one() }
    }
    fn norm(n: BigInt, d: BigInt) -> Q {
        let (mut n, mut d) = (n, d);
        if d.is_negative() {
            n = -n;
            d = -d;
        }
        let g = n.gcd(&d);
        if !g.is_one() && !g.is_zero() {
            n /= &g;
            d /= &g;
        }
        Q { n, d }
    }
    fn add(&self, o: &Q) -> Q {
        Q::norm(&self.n * &o.d + &o.n * &self.d, &self.d * &o.d)
    }
    fn sub(&self, o: &Q) -> Q {
        Q::norm(&self.n * &o.d - &o.n * &self.d, &self.d * &o.d)
    }
    fn mul(&self, o: &Q) -> Q {
        Q::norm(&self.n * &o.n, &self.d * &o.d)
    }
    fn div(&self, o: &Q) -> Q {
        Q::norm(&self.n * &o.d, &self.d * &o.n)
    }
    fn sign(&self) -> i32 {
        if self.n.is_zero() {
            0
        } else if self.n.is_negative() {
            -1
        } else {
            1
        }
    }
}

type QP = (Q, Q);

fn orient_q(c0: P, c1: P, p: &QP) -> Q {
    let ex = Q::int(c1.0 - c0.0);
    let ey = Q::int(c1.1 - c0.1);
    let wx = p.0.sub(&Q::int(c0.0));
    let wy = p.1.sub(&Q::int(c0.1));
    ex.mul(&wy).sub(&ey.mul(&wx))
}

fn cut(p: &QP, q: &QP, op: &Q, oq: &Q) -> QP {
    let t = op.div(&op.sub(oq));
    (p.0.add(&t.mul(&q.0.sub(&p.0))), p.1.add(&t.mul(&q.1.sub(&p.1))))
}

fn clip(subject: Vec<QP>, clip: &[P]) -> Vec<QP> {
    let mut out = subject;
    let n = clip.len();
    for i in 0..n {
        let c0 = clip[i];
        let c1 = clip[(i + 1) % n];
        if out.is_empty() {
            break;
        }
        let inp = std::mem::take(&mut out);
        let mut prev = inp[inp.len() - 1].clone();
        let mut prev_o = orient_q(c0, c1, &prev);
        for cur in inp.iter() {
            let cur_o = orient_q(c0, c1, cur);
            if cur_o.sign() >= 0 {
                if prev_o.sign() < 0 {
                    out.push(cut(&prev, cur, &prev_o, &cur_o));
                }
                out.push(cur.clone());
            } else if prev_o.sign() > 0 {
                out.push(cut(&prev, cur, &prev_o, &cur_o));
            }
            prev = cur.clone();
            prev_o = cur_o;
        }
    }
    out
}

fn area2_q(r: &[QP]) -> Q {
    let mut t = Q::int(0);
    let mut p = r[r.len() - 1].clone();
    for q in r {
        t = t.add(&p.0.mul(&q.1).sub(&q.0.mul(&p.1)));
        p = q.clone();
    }
    t
}

fn convex_overlap2(a: &[P], b: &[P]) -> Q {
    if boxes_apart(bbox(a), bbox(b)) {
        return Q::int(0);
    }
    let subj: Vec<QP> = a.iter().map(|&(x, y)| (Q::int(x), Q::int(y))).collect();
    let res = clip(subj, b);
    if res.len() < 3 {
        return Q::int(0);
    }
    let ar = area2_q(&res);
    if ar.sign() < 0 {
        Q { n: -ar.n, d: ar.d }
    } else {
        ar
    }
}

// --------------------------------------------------------------------------- overlap area

pub fn overlap_area(ra: &[P], rb: &[P]) -> Option<i64> {
    let (ba, bb) = (bbox(ra), bbox(rb));
    if boxes_apart(ba, bb) {
        return Some(0);
    }
    if let (Some(qa), Some(qb)) = (rect_bounds(ra), rect_bounds(rb)) {
        let w = qa.2.min(qb.2) - qa.0.max(qb.0);
        let h = qa.3.min(qb.3) - qa.1.max(qb.1);
        return Some(if w > 0 && h > 0 { w * h } else { 0 });
    }
    let pb = single_piece(rb).ok()?;
    let pa = single_piece(ra).ok()?;
    let (Some(pa), Some(pb)) = (pa, pb) else { return Some(0) };
    let total = convex_overlap2(&pa, &pb);
    if total.n.is_zero() {
        return Some(0);
    }
    // half = total / 2, rounded half to even; a positive area below one half reports 1
    let num = total.n;
    let den = total.d * BigInt::from(2);
    let (q, r) = num.div_mod_floor(&den);
    let twice = BigInt::from(2) * r;
    let up = twice > den || (twice == den && q.is_odd());
    let q = if up { q + BigInt::one() } else { q };
    q.to_i64().map(|v| v.max(1))
}

// --------------------------------------------------------------------------- penetration

fn pen2_pair(a: &[P], b: &[P]) -> Option<(u128, u128)> {
    let mut best: Option<(u128, u128)> = None;
    for r in [a, b] {
        let n = r.len();
        for i in 0..n {
            let p = r[i];
            let q = r[(i + 1) % n];
            let nx = (q.1 - p.1) as i128;
            let ny = (p.0 - q.0) as i128;
            let n2 = nx * nx + ny * ny;
            if n2 == 0 {
                continue;
            }
            let (mut a0, mut a1, mut b0, mut b1) = (i128::MAX, i128::MIN, i128::MAX, i128::MIN);
            for &(x, y) in a {
                let d = nx * x as i128 + ny * y as i128;
                a0 = a0.min(d);
                a1 = a1.max(d);
            }
            for &(x, y) in b {
                let d = nx * x as i128 + ny * y as i128;
                b0 = b0.min(d);
                b1 = b1.max(d);
            }
            let o = (b1 - a0).min(a1 - b0);
            if o <= 0 {
                return None;
            }
            let cand = ((o * o) as u128, n2 as u128);
            if best.map_or(true, |bst| frac_less(cand, bst)) {
                best = Some(cand);
            }
        }
    }
    best
}

pub fn penetration(ra: &[P], rb: &[P]) -> Option<i64> {
    let (ba, bb) = (bbox(ra), bbox(rb));
    if boxes_apart(ba, bb) {
        return Some(0);
    }
    if let (Some(qa), Some(qb)) = (rect_bounds(ra), rect_bounds(rb)) {
        let px = (qb.2 - qa.0).min(qa.2 - qb.0);
        let py = (qb.3 - qa.1).min(qa.3 - qb.1);
        return Some(px.min(py));
    }
    let pb = single_piece(rb).ok()?;
    let pa = single_piece(ra).ok()?;
    let (Some(pa), Some(pb)) = (pa, pb) else { return Some(0) };
    Some(match pen2_pair(&pa, &pb) {
        None => 0,
        Some((n, d)) => round_sqrt(n, d).max(1),
    })
}

// --------------------------------------------------------------------------- gap

type Frac = (u128, u128);

fn pt_seg_d2(p: P, a: P, b: P) -> Frac {
    let dx = (b.0 - a.0) as i128;
    let dy = (b.1 - a.1) as i128;
    let dd = dx * dx + dy * dy;
    let wx = (p.0 - a.0) as i128;
    let wy = (p.1 - a.1) as i128;
    let t = wx * dx + wy * dy;
    if dd == 0 || t <= 0 {
        return ((wx * wx + wy * wy) as u128, 1);
    }
    if t >= dd {
        let ex = (p.0 - b.0) as i128;
        let ey = (p.1 - b.1) as i128;
        return ((ex * ex + ey * ey) as u128, 1);
    }
    let cr = wx * dy - wy * dx;
    ((cr * cr) as u128, dd as u128)
}

fn min_d2_to_ring(p: P, r: &[P]) -> Frac {
    let mut best: Option<Frac> = None;
    let (mut ax, mut ay) = r[r.len() - 1];
    for &(bx, by) in r {
        let cand = pt_seg_d2(p, (ax, ay), (bx, by));
        if best.map_or(true, |b| frac_less(cand, b)) {
            best = Some(cand);
        }
        ax = bx;
        ay = by;
    }
    best.unwrap()
}

fn ring_gap2(ra: &[P], rb: &[P]) -> Frac {
    let mut best: Option<Frac> = None;
    for (src, dst) in [(ra, rb), (rb, ra)] {
        for &p in src {
            let cand = min_d2_to_ring(p, dst);
            if best.map_or(true, |b| frac_less(cand, b)) {
                best = Some(cand);
                if cand.0 == 0 {
                    return cand;
                }
            }
        }
    }
    best.unwrap()
}

fn segments_cross(a0: P, a1: P, b0: P, b1: P) -> bool {
    let o1 = orient(a0, a1, b0);
    let o2 = orient(a0, a1, b1);
    let o3 = orient(b0, b1, a0);
    let o4 = orient(b0, b1, a1);
    ((o1 > 0 && o2 < 0) || (o1 < 0 && o2 > 0)) && ((o3 > 0 && o4 < 0) || (o3 < 0 && o4 > 0))
}

fn rings_cross(ra: &[P], rb: &[P]) -> bool {
    let (mut ax, mut ay) = ra[ra.len() - 1];
    for &(cx, cy) in ra {
        let (mut bx, mut by) = rb[rb.len() - 1];
        for &(dx, dy) in rb {
            if segments_cross((ax, ay), (cx, cy), (bx, by), (dx, dy)) {
                return true;
            }
            bx = dx;
            by = dy;
        }
        ax = cx;
        ay = cy;
    }
    false
}

fn point_in_ring(p: P, r: &[P]) -> i32 {
    let mut inside = false;
    let (mut ax, mut ay) = r[r.len() - 1];
    for &(bx, by) in r {
        let o = orient((ax, ay), (bx, by), p);
        if o == 0 && ax.min(bx) <= p.0 && p.0 <= ax.max(bx) && ay.min(by) <= p.1 && p.1 <= ay.max(by) {
            return 0;
        }
        if (ay > p.1) != (by > p.1) && (o > 0) == (by > ay) {
            inside = !inside;
        }
        ax = bx;
        ay = by;
    }
    if inside {
        1
    } else {
        -1
    }
}

pub fn gap(ra: &[P], rb: &[P]) -> Option<i64> {
    let best = ring_gap2(ra, rb);
    if best.0 == 0 {
        return Some(0);
    }
    let (ba, bb) = (bbox(ra), bbox(rb));
    let apart = ba.0 > bb.2 || bb.0 > ba.2 || ba.1 > bb.3 || bb.1 > ba.3;
    if !apart && (rings_cross(ra, rb) || point_in_ring(ra[0], rb) > 0 || point_in_ring(rb[0], ra) > 0) {
        return Some(0);
    }
    Some(round_sqrt(best.0, best.1))
}
