//! Work-unit budget for the routing stages (the later `cl-opt` crate lives in this module). One unit is one A*
//! expansion. `Budget` is the pool, `Stage` a share of it; the Python twin is `solver/route/budget.py` and both
//! use the same integers (spec: router v2 section 2.2).
//!
//! `left == -1` means unlimited: every stage cut from it is unlimited too and nothing is ever given back.

/// What is left of a run's units (`-1`: unlimited).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Budget {
    left: i64,
}

/// A share of a budget: at most `cap` units (`-1`: unlimited), `used` of them spent.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Stage {
    cap: i64,
    used: i64,
}

impl Budget {
    /// `left < 0` is unlimited.
    pub fn new(left: i64) -> Self {
        Budget { left: if left < 0 { -1 } else { left } }
    }

    pub fn left(&self) -> i64 {
        self.left
    }

    /// Takes `permille` / 1000 of what is left (floor) as a stage; the share leaves the budget.
    pub fn split(&mut self, permille: i64) -> Stage {
        if self.left < 0 {
            return Stage { cap: -1, used: 0 };
        }
        let cap = (i128::from(self.left) * i128::from(permille.clamp(0, 1000)) / 1000) as i64;
        self.left -= cap;
        Stage { cap, used: 0 }
    }

    /// What the stage did not spend returns to the budget.
    pub fn give_back(&mut self, stage: &Stage) {
        if self.left >= 0 && stage.cap >= 0 {
            self.left += stage.cap - stage.used;
        }
    }
}

impl Stage {
    pub fn cap(&self) -> i64 {
        self.cap
    }

    pub fn used(&self) -> i64 {
        self.used
    }

    /// An unlimited stage becomes bounded at `cap` units; a bounded one keeps its cap.
    pub fn cap_unlimited(&mut self, cap: i128) {
        if self.cap < 0 {
            self.cap = cap.clamp(0, i128::from(i64::MAX)) as i64;
        }
    }

    /// Spends `n` units. When they do not fit nothing is spent and the answer is false.
    pub fn spend(&mut self, n: i64) -> bool {
        let Some(total) = self.used.checked_add(n) else { return false };
        if n < 0 || (self.cap >= 0 && total > self.cap) {
            return false;
        }
        self.used = total;
        true
    }

    /// What a search may still use (`-1`: unlimited).
    pub fn left(&self) -> i64 {
        if self.cap < 0 { -1 } else { self.cap - self.used }
    }

    /// A bounded stage with nothing left.
    pub fn exhausted(&self) -> bool {
        self.cap >= 0 && self.left() <= 0
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_takes_a_share_of_the_remainder() {
        let mut b = Budget::new(1000);
        let a = b.split(600);
        assert_eq!((a.cap(), b.left()), (600, 400));
        let c = b.split(500);
        assert_eq!((c.cap(), b.left()), (200, 200));
        assert_eq!(Budget::new(7).split(500).cap(), 3);
    }

    #[test]
    fn failed_spend_spends_nothing_and_give_back_returns_the_rest() {
        let mut b = Budget::new(100);
        let mut s = b.split(500);
        assert!(s.spend(30));
        assert!(!s.spend(21));
        assert_eq!((s.used(), s.left()), (30, 20));
        assert!(s.spend(20) && s.exhausted());
        let mut b2 = Budget::new(100);
        let mut s2 = b2.split(500);
        s2.spend(10);
        b2.give_back(&s2);
        assert_eq!(b2.left(), 90);
    }

    #[test]
    fn an_unlimited_stage_takes_a_cap_once() {
        let mut s = Budget::new(-1).split(800);
        s.cap_unlimited(10);
        assert!(s.spend(10) && s.exhausted() && !s.spend(1));
        s.cap_unlimited(99);
        assert_eq!(s.cap(), 10);
    }

    #[test]
    fn unlimited_stays_unlimited() {
        let mut b = Budget::new(-1);
        let mut s = b.split(300);
        assert_eq!((s.cap(), s.left(), b.left()), (-1, -1, -1));
        assert!(s.spend(1 << 40) && !s.exhausted());
        b.give_back(&s);
        assert_eq!(b.left(), -1);
    }
}
