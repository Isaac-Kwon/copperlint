//! The routing key and the fixed-point formulas (the later `cl-score` crate lives in this module). The Python
//! twin is `solver/route/key.py`; both give the same integers (spec: router v2 sections 1 and 3).
//!
//! Soft quantities are `i64` with 16 fractional bits. Every formula multiplies in `i128` and floors once, at its
//! end. Inputs outside +-2^40 (weights and limits: 0..=2^40) give `None`, as does a result outside `i64`.

/// Largest magnitude of a formula input.
pub const LIM: i64 = 1 << 40;

/// `(open, hard_count, hard_magnitude, soft, tie)`, compared in this order, lower is better.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, PartialOrd, Ord)]
pub struct Key {
    pub open: i64,
    pub hard_count: i64,
    pub hard_magnitude: i64,
    pub soft: i64,
    pub tie: i64,
}

impl Key {
    pub fn words(&self) -> [i64; 5] {
        [self.open, self.hard_count, self.hard_magnitude, self.soft, self.tie]
    }
}

/// `a` is not worse than `base` on `(open, hard_count, hard_magnitude)`.
pub fn hard_not_worse(a: &Key, base: &Key) -> bool {
    (a.open, a.hard_count, a.hard_magnitude) <= (base.open, base.hard_count, base.hard_magnitude)
}

/// `a` beats `b` on the first four fields; the tie-break never counts.
pub fn gain(a: &Key, b: &Key) -> bool {
    (a.open, a.hard_count, a.hard_magnitude, a.soft) < (b.open, b.hard_count, b.hard_magnitude, b.soft)
}

fn dom(v: i64) -> bool {
    (-LIM..=LIM).contains(&v)
}

/// F1, at-most hinge: `w * max(0, x - (l - m))^2 / m`.
pub fn f1(w: i64, x: i64, l: i64, m: i64) -> Option<i64> {
    if !(0..=LIM).contains(&w) || !dom(x) || !dom(l) || !(1..=LIM).contains(&m) {
        return None;
    }
    let d = (i128::from(x) - (i128::from(l) - i128::from(m))).max(0);
    i64::try_from(i128::from(w) * d * d / i128::from(m)).ok()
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn key_order_is_lexicographic_and_tie_is_no_gain() {
        let a = Key { open: 1, ..Key::default() };
        let b = Key { open: 0, soft: 99, tie: 99, ..Key::default() };
        assert!(b < a);
        let c = Key { tie: 5, ..Key::default() };
        assert!(Key::default() < c && !gain(&c, &Key::default()) && !gain(&Key::default(), &c));
        assert!(hard_not_worse(&Key { soft: 9, ..Key::default() }, &Key::default()));
        assert!(!hard_not_worse(&a, &Key::default()));
    }

    #[test]
    fn formulas_floor_once() {
        assert_eq!(f1(65536, 10, 10, 4), Some(65536 * 16 / 4));
        assert_eq!(f1(65536, 0, 100, 4), Some(0));
        assert_eq!(f2(3, 7, 10, 2), Some(3 * 25 / 2));
        assert_eq!(f3(65536, 15, 10, 3), Some(65536 * 5 / 3));
        assert_eq!(f3(65536, 5, 10, 3), Some(0));
        assert_eq!(f8(100, 15), Some(93));
        assert_eq!(f1(1, 0, 0, 0), None);
        assert_eq!(f1(1, i64::MAX, 0, 1), None);
    }
}
