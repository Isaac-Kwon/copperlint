//! Fixed-point rotations of `copperlint.core.geometry` (`to_board`, `point_to_board`, `pad_box_on_board`):
//! the sine and cosine come from Python (`sincos_q30`, a cached 50-digit series) as Q30 integers; the rest is
//! integer arithmetic rounded half to even, exactly like `div_round` there.

const Q30: i128 = 1 << 30;
/// Coordinates the model allows are below this; anything else is declined so Python raises its error.
const LIMIT: i64 = 1 << 31;

/// `num / den` rounded half to even (floor division, `den > 0`), as `copperlint.core.units.div_round`.
pub fn div_round(num: i128, den: i128) -> i128 {
    let q = num.div_euclid(den);
    let r = num.rem_euclid(den);
    let twice = 2 * r;
    if twice > den || (twice == den && q & 1 == 1) {
        q + 1
    } else {
        q
    }
}

/// `R(a) . (u, v)` in Q30, rounded: `(u c + v s, -u s + v c) / 2^30`.
pub fn rotate(u: i128, v: i128, s: i128, c: i128) -> (i128, i128) {
    (div_round(u * c + v * s, Q30), div_round(-u * s + v * c, Q30))
}

/// `to_board`: flat `(n, 2)` footprint-frame points to the board frame. `None` when a coordinate is outside
/// the model range or the result does not fit.
pub fn to_board(pts: &[i64], x: i64, y: i64, s: i64, c: i64, bottom: bool) -> Option<Vec<i64>> {
    if pts.len() % 2 != 0 || pts.iter().any(|&v| v <= -LIMIT || v >= LIMIT) {
        return None;
    }
    let mut out = Vec::with_capacity(pts.len());
    for p in pts.chunks_exact(2) {
        let (u, v) = (p[0] as i128, if bottom { -(p[1] as i128) } else { p[1] as i128 });
        let (ru, rv) = rotate(u, v, s as i128, c as i128);
        out.push(i64::try_from(ru + x as i128).ok()?);
        out.push(i64::try_from(rv + y as i128).ok()?);
    }
    Some(out)
}

/// `pad_box_on_board` corners: `(cx, cy)` plus the rotated doubled half sizes `(w, h)`, rounded once by
/// `2 * Q30`. Order (-,-), (+,-), (+,+), (-,+). `None` when a value does not fit.
pub fn pad_box(w: i64, h: i64, cx: i64, cy: i64, s: i64, c: i64) -> Option<[i64; 8]> {
    let mut out = [0i64; 8];
    for (k, (su, sv)) in [(-1i128, -1i128), (1, -1), (1, 1), (-1, 1)].into_iter().enumerate() {
        let (u, v) = (su * w as i128, sv * h as i128);
        let (s, c) = (s as i128, c as i128);
        out[2 * k] = i64::try_from(cx as i128 + div_round(u * c + v * s, 2 * Q30)).ok()?;
        out[2 * k + 1] = i64::try_from(cy as i128 + div_round(-u * s + v * c, 2 * Q30)).ok()?;
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn div_round_is_half_to_even() {
        assert_eq!(div_round(5, 2), 2);
        assert_eq!(div_round(7, 2), 4);
        assert_eq!(div_round(-5, 2), -2);
        assert_eq!(div_round(-7, 2), -4);
        assert_eq!(div_round(3, 4), 1);
        assert_eq!(div_round(-3, 4), -1);
        assert_eq!(div_round(0, 5), 0);
    }

    #[test]
    fn quarter_turns_are_exact() {
        // 90 degrees: sin = 2^30, cos = 0; (u, v) -> (v, -u)
        let r = to_board(&[10, 20, -3, 4], 100, 200, 1 << 30, 0, false).unwrap();
        assert_eq!(r, vec![120, 190, 104, 203]);
        // mirrored (bottom): v is negated first
        let r = to_board(&[10, 20], 0, 0, 0, 1 << 30, true).unwrap();
        assert_eq!(r, vec![10, -20]);
    }

    #[test]
    fn out_of_range_is_declined() {
        assert!(to_board(&[1 << 31, 0], 0, 0, 0, 1 << 30, false).is_none());
        assert!(pad_box(1 << 40, 1 << 40, i64::MAX, 0, 0, 1 << 30).is_none());
    }
}
