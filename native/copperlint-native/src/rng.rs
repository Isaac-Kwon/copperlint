//! Deterministic PRNG, a line-by-line port of `solver/rng.py`: xoshiro256** with the state words seeded by
//! SplitMix64. Same seed gives the same stream and the same integer results as the Python code. Integer
//! only, std only. Not used by the router yet.

/// Why a sampling call was refused (the Python code raises `ValueError` for the first two).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RngError {
    /// `below(0)`: the bound must be positive.
    NotPositive,
    /// `choice_index` with weights that sum to zero.
    ZeroSum,
    /// `choice_index` whose weights sum past `u64::MAX`; the Python code handles it, this port does not.
    Overflow,
}

/// One SplitMix64 step: `(next_state, output)`.
pub fn splitmix64(state: u64) -> (u64, u64) {
    let state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = state;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    (state, z ^ (z >> 31))
}

/// xoshiro256** generator. Seeds and state words are reduced modulo `2**64` first, as in the Python code.
#[derive(Debug)]
pub struct Rng {
    s: [u64; 4],
}

impl Rng {
    /// Generator seeded from `seed mod 2**64` through SplitMix64 (negative seeds wrap like Python's `%`).
    pub fn new(seed: i128) -> Self {
        let mut sm = seed.rem_euclid(1i128 << 64) as u64;
        let mut s = [0u64; 4];
        for word in &mut s {
            let (next, out) = splitmix64(sm);
            sm = next;
            *word = out;
        }
        Rng { s }
    }

    /// Generator with the given state words, each reduced modulo `2**64` (for tests against reference vectors).
    pub fn from_state(s0: i128, s1: i128, s2: i128, s3: i128) -> Self {
        let word = |x: i128| x.rem_euclid(1i128 << 64) as u64;
        Rng { s: [word(s0), word(s1), word(s2), word(s3)] }
    }

    /// Next 64-bit output.
    pub fn next_u64(&mut self) -> u64 {
        let s = &mut self.s;
        let result = s[1].wrapping_mul(5).rotate_left(7).wrapping_mul(9);
        let t = s[1] << 17;
        s[2] ^= s[0];
        s[3] ^= s[1];
        s[1] ^= s[2];
        s[0] ^= s[3];
        s[2] ^= t;
        s[3] = s[3].rotate_left(45);
        result
    }

    /// Uniform integer in `[0, n)` by rejection sampling (unbiased), as `Rng.below`.
    pub fn below(&mut self, n: u64) -> Result<u64, RngError> {
        if n == 0 {
            return Err(RngError::NotPositive);
        }
        // `2**64 mod n`; outputs at or above `2**64 - r` are rejected, so the rest split evenly over `[0, n)`.
        let r = (u64::MAX % n).wrapping_add(1) % n;
        loop {
            let x = self.next_u64();
            if r == 0 || x <= u64::MAX - r {
                return Ok(x % n);
            }
        }
    }

    /// Index drawn with probability proportional to the weights, as `Rng.choice_index`.
    pub fn choice_index(&mut self, weights: &[u64]) -> Result<usize, RngError> {
        let mut total: u64 = 0;
        for &w in weights {
            total = total.checked_add(w).ok_or(RngError::Overflow)?;
        }
        if total == 0 {
            return Err(RngError::ZeroSum);
        }
        let pick = self.below(total)?;
        let mut acc: u64 = 0;
        for (i, &w) in weights.iter().enumerate() {
            acc += w;
            if pick < acc {
                return Ok(i);
            }
        }
        unreachable!("pick < total and the weights sum to total")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn first_eight(seed: i128) -> [u64; 8] {
        let mut r = Rng::new(seed);
        std::array::from_fn(|_| r.next_u64())
    }

    #[test]
    fn first_outputs_seed_0() {
        assert_eq!(
            first_eight(0),
            [
                0x99ec_5f36_cb75_f2b4,
                0xbf6e_1f78_4956_452a,
                0x1a5f_849d_4933_e6e0,
                0x6aa5_94f1_262d_2d2c,
                0xbba5_ad4a_1f84_2e59,
                0xffef_8375_d9eb_caca,
                0x6c16_0dee_d2f5_4c98,
                0x8920_ad64_8fc3_0a3f,
            ]
        );
    }

    #[test]
    fn first_outputs_seed_42() {
        assert_eq!(
            first_eight(42),
            [
                0x1578_0b2e_0c2e_c716,
                0x6104_d986_6d11_3a7e,
                0xae17_5332_39e4_99a1,
                0xecb8_ad47_03b3_60a1,
                0xfde6_dc7f_e2ec_5e64,
                0xc50d_a531_0179_5238,
                0xb821_5485_5a65_ddb2,
                0xd99a_2743_ebe6_0087,
            ]
        );
    }

    #[test]
    fn refusals() {
        let mut r = Rng::new(7);
        assert_eq!(r.below(0), Err(RngError::NotPositive));
        assert_eq!(r.choice_index(&[0, 0]), Err(RngError::ZeroSum));
        assert_eq!(r.choice_index(&[u64::MAX, 1]), Err(RngError::Overflow));
    }
}
