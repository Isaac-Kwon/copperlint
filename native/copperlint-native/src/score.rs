//! The routing key and the fixed-point formulas (the later `cl-score` crate lives in this module). The Python
//! twin is `solver/route/key.py`; both give the same integers (spec: router v2 sections 1, 3 and 13).
//!
//! Soft quantities are `i64` with 16 fractional bits. Every formula multiplies in `i128` and floors once, at its
//! end. Inputs outside +-2^40 (weights, limits, steps and pitches: 0..=2^40) give `None`, as does a result
//! outside `i64`.

use std::ops::{Add, Sub};

/// Largest magnitude of a formula input.
pub const LIM: i64 = 1 << 40;

/// `(open, hard_count, hard_magnitude, soft, shape, tie)`, compared in this order, lower is better. `soft` is
/// the reported cost of the routing terms, `shape` their unreported pull (it breaks a tie between equal
/// reported costs and never buys one).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, PartialOrd, Ord)]
pub struct Key {
    pub open: i64,
    pub hard_count: i64,
    pub hard_magnitude: i64,
    pub soft: i64,
    pub shape: i64,
    pub tie: i64,
}

impl Key {
    /// The key block of output format 2, in compare order.
    pub fn words(&self) -> [i64; 6] {
        [self.open, self.hard_count, self.hard_magnitude, self.soft, self.shape, self.tie]
    }
}

impl Add for Key {
    type Output = Key;
    fn add(self, o: Key) -> Key {
        Key {
            open: self.open + o.open,
            hard_count: self.hard_count + o.hard_count,
            hard_magnitude: self.hard_magnitude + o.hard_magnitude,
            soft: self.soft + o.soft,
            shape: self.shape + o.shape,
            tie: self.tie + o.tie,
        }
    }
}

impl Sub for Key {
    type Output = Key;
    fn sub(self, o: Key) -> Key {
        Key {
            open: self.open - o.open,
            hard_count: self.hard_count - o.hard_count,
            hard_magnitude: self.hard_magnitude - o.hard_magnitude,
            soft: self.soft - o.soft,
            shape: self.shape - o.shape,
            tie: self.tie - o.tie,
        }
    }
}

/// `a` is not worse than `base` on `(open, hard_count, hard_magnitude)`.
pub fn hard_not_worse(a: &Key, base: &Key) -> bool {
    (a.open, a.hard_count, a.hard_magnitude) <= (base.open, base.hard_count, base.hard_magnitude)
}

/// `a` beats `b` on the first four fields (lower reported cost); `shape` and `tie` never count.
pub fn gain(a: &Key, b: &Key) -> bool {
    (a.open, a.hard_count, a.hard_magnitude, a.soft) < (b.open, b.hard_count, b.hard_magnitude, b.soft)
}

fn dom(v: i64) -> bool {
    (-LIM..=LIM).contains(&v)
}

/// F1, at-most hinge, dimensionless and saturating: `w * min(m, max(0, x - (l - m)))^2 / m^2`.
pub fn f1(w: i64, x: i64, l: i64, m: i64) -> Option<i64> {
    if !(0..=LIM).contains(&w) || !dom(x) || !dom(l) || !(1..=LIM).contains(&m) {
        return None;
    }
    let m = i128::from(m);
    let d = (i128::from(x) - (i128::from(l) - m)).clamp(0, m);
    i64::try_from(i128::from(w) * d * d / (m * m)).ok()
}

/// F2, at-least hinge: F1 of the negated measure.
pub fn f2(w: i64, x: i64, l: i64, m: i64) -> Option<i64> {
    if !dom(x) || !dom(l) {
        return None;
    }
    f1(w, -x, -l, m)
}

/// F3, rule cost in Q16: `w * max(0, x - l) / d`.
pub fn f3(w: i64, x: i64, l: i64, d: i64) -> Option<i64> {
    if !(0..=LIM).contains(&w) || !dom(x) || !dom(l) || !(1..=LIM).contains(&d) {
        return None;
    }
    let over = (i128::from(x) - i128::from(l)).max(0);
    i64::try_from(i128::from(w) * over / i128::from(d)).ok()
}

/// F8, cooling: `t * num / 16`.
pub fn f8(t: i64, num: i64) -> Option<i64> {
    if !(0..=LIM).contains(&t) || !(0..=16).contains(&num) {
        return None;
    }
    Some((i128::from(t) * i128::from(num) / 16) as i64)
}

/// F9, G1 shape of one (term, paying net), Q16 weight x mm: `sum(h * step) * p / (1000 * 1_000_000)`.
/// `moves` holds `(h_q16, step)` per counted move, `p` is the grid pitch in nm. One floor, at the end. Every
/// addend is non-negative, so an `i128` overflow means a result far outside `i64`: `None`, as in Python.
pub fn f9(moves: impl IntoIterator<Item = (i64, i64)>, p: i64) -> Option<i64> {
    if !(1..=LIM).contains(&p) {
        return None;
    }
    let mut acc: i128 = 0;
    for (h, step) in moves {
        if !(0..=LIM).contains(&h) || !(0..=LIM).contains(&step) {
            return None;
        }
        acc = acc.checked_add(i128::from(h) * i128::from(step))?;
    }
    i64::try_from(acc.checked_mul(i128::from(p))? / 1_000_000_000).ok()
}

/// F10, G1 in-band length of one (term, paying net, source store), nm: `sum(step) * p / 1000`. One floor.
pub fn f10(steps: impl IntoIterator<Item = i64>, p: i64) -> Option<i64> {
    if !(1..=LIM).contains(&p) {
        return None;
    }
    let mut acc: i128 = 0;
    for step in steps {
        if !(0..=LIM).contains(&step) {
            return None;
        }
        acc = acc.checked_add(i128::from(step))?;
    }
    i64::try_from(acc.checked_mul(i128::from(p))? / 1000).ok()
}

/// F12, zone search price of one move into a cell priced for the net, per zone: `step * mult / 1000`. Not a
/// key field; `step` is the move's ORTH or DIAG (a via landing: ORTH), `mult` at most 2^24.
pub fn f12(step: i64, mult: i64) -> i64 {
    (i128::from(step) * i128::from(mult) / 1000) as i64
}

/// F13, inside cost of one (net, partition zone) in Q16: `w + w * x / l0` when the length inside `x` (nm)
/// is over `min`, else 0; `l0 == 0` drops the length part. One floor. A body zone uses F3 instead.
pub fn f13(w: i64, x: i64, min: i64, l0: i64) -> Option<i64> {
    if !(0..=LIM).contains(&w) || x < 0 || !(0..=LIM).contains(&min) || !(0..=LIM).contains(&l0) {
        return None;
    }
    if x <= min {
        return Some(0);
    }
    let part = if l0 > 0 { i128::from(w) * i128::from(x) / i128::from(l0) } else { 0 };
    i64::try_from(i128::from(w) + part).ok()
}

/// F14, cross cost of one (crossing net, zone) in Q16: `w * max(0, k - limit)` for `k` crossings outside the
/// windows.
pub fn f14(w: i64, k: i64, limit: i64) -> Option<i64> {
    if !(0..=LIM).contains(&w) || k < 0 || !(0..=LIM).contains(&limit) {
        return None;
    }
    i64::try_from(i128::from(w) * (i128::from(k) - i128::from(limit)).max(0)).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zone_formulas_floor_once() {
        assert_eq!(f12(1000, 8000), 8000);
        assert_eq!(f12(1414, 8000), 11312);
        assert_eq!(f12(1414, 7), 9);
        assert_eq!(f12(1000, 0), 0);
        // F13: nothing at or under the allowance, then the weight plus the length part
        assert_eq!(f13(65536, 500_000, 500_000, 35_000_000), Some(0));
        assert_eq!(f13(65536, 500_001, 500_000, 35_000_000), Some(65536 + 65536 * 500_001 / 35_000_000));
        assert_eq!(f13(589_824, 8_684_352, 500_000, 35_456_103), Some(589_824 + 589_824 * 8_684_352 / 35_456_103));
        assert_eq!(f13(3, 10, 0, 0), Some(3));
        assert_eq!(f13(-1, 10, 0, 1), None);
        assert_eq!(f13(1, -1, 0, 1), None);
        assert_eq!(f13(LIM, i64::MAX, 0, 1), None);
        assert_eq!(f14(65536, 3, 1), Some(131_072));
        assert_eq!(f14(65536, 1, 1), Some(0));
        assert_eq!(f14(65536, 0, 2), Some(0));
        assert_eq!(f14(-1, 0, 0), None);
    }

    #[test]
    fn key_order_is_lexicographic_and_tie_is_no_gain() {
        let a = Key { open: 1, ..Key::default() };
        let b = Key { open: 0, soft: 99, shape: 99, tie: 99, ..Key::default() };
        assert!(b < a);
        let c = Key { tie: 5, ..Key::default() };
        assert!(Key::default() < c && !gain(&c, &Key::default()) && !gain(&Key::default(), &c));
        assert!(hard_not_worse(&Key { soft: 9, ..Key::default() }, &Key::default()));
        assert!(!hard_not_worse(&a, &Key::default()));
        assert_eq!(c.words(), [0, 0, 0, 0, 0, 5]);
    }

    #[test]
    fn shape_ranks_after_soft_and_is_no_gain() {
        // lower shape with higher soft is worse, and a lower shape alone is never a gain
        let cheap_soft = Key { soft: 1, shape: 900, ..Key::default() };
        let cheap_shape = Key { soft: 2, shape: 0, ..Key::default() };
        assert!(cheap_soft < cheap_shape && !gain(&cheap_shape, &cheap_soft));
        let lower = Key { shape: 1, tie: 9, ..Key::default() };
        let higher = Key { shape: 2, tie: 0, ..Key::default() };
        assert!(lower < higher && !gain(&lower, &higher));
        assert_eq!(Key { shape: 3, tie: 4, ..Key::default() }.words(), [0, 0, 0, 0, 3, 4]);
        let s = lower + higher - lower;
        assert_eq!(s, higher);
    }

    #[test]
    fn formulas_floor_once() {
        // F1 / F2 rev 2: 0 outside the margin, w at the limit and beyond, one floor at / m^2
        assert_eq!(f1(65536, 10, 10, 4), Some(65536));
        assert_eq!(f1(65536, 99, 10, 4), Some(65536));
        assert_eq!(f1(65536, 8, 10, 4), Some(65536 * 4 / 16));
        assert_eq!(f1(65536, 0, 100, 4), Some(0));
        assert_eq!(f1(7, 9, 10, 3), Some(7 * 4 / 9));
        assert_eq!(f2(3, 9, 10, 2), Some(3 * 4 / 4));
        assert_eq!(f2(3, 11, 10, 2), Some(0));
        assert_eq!(f3(65536, 15, 10, 3), Some(65536 * 5 / 3));
        assert_eq!(f3(65536, 5, 10, 3), Some(0));
        assert_eq!(f8(100, 15), Some(93));
        assert_eq!(f1(1, 0, 0, 0), None);
        assert_eq!(f1(1, i64::MAX, 0, 1), None);
        assert_eq!(f1(LIM, LIM, -LIM, LIM), Some(LIM));
    }

    #[test]
    fn f9_f10_floor_once_at_the_end() {
        assert_eq!(f9([(65536, 1000), (65536, 1414)], 250_000), Some(65536 * 2414 * 250_000 / 1_000_000_000));
        assert_eq!(f9([(1, 1)], 999_999_999), Some(0));
        assert_eq!(f9([], 1), Some(0));
        assert_eq!(f9([(1, 1)], 0), None);
        assert_eq!(f9([(-1, 1)], 1), None);
        assert_eq!(f9([(1, LIM + 1)], 1), None);
        assert_eq!(f9([(LIM, LIM)], LIM), None);
        assert_eq!(f10([1000, 1414, 1000], 250_000), Some(3414 * 250));
        assert_eq!(f10([1], 999), Some(0));
        assert_eq!(f10([], 1), Some(0));
        assert_eq!(f10([1], LIM + 1), None);
        assert_eq!(f10([-1], 1), None);
        assert_eq!(f10([LIM; 8], LIM), None);
        assert_eq!(f10([LIM], 1000), Some(LIM));
    }
}
