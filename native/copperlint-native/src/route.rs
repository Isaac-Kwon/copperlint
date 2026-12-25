//! The routing search: PathFinder negotiation over an A* on the grid, then a legal pass. The Python
//! reference is `solver/route/negotiate.route_grid_py` with `solver/route/maze.search`; the output stream is
//! the same, ties included (see those modules for the meaning of the inputs).
//!
//! A search state is `(layer, cell, direction)`. The queue key is `(f, h, state, direction)`, ascending; a
//! virtual sink is `state + number of states`. Costs are integers, floored once at the end of each formula.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BinaryHeap};

use crate::opt::{Budget, Stage};
use crate::rng::Rng;
use crate::score::{f10, f12, f13, f14, f3, gain, Key};

const DIRS: [(i64, i64); 8] = [(1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1)];
const NO_DIR: u8 = 8;
const MAX_CLASSES: usize = 16;
/// A pour layer is a bit of an int64 mask.
const MAX_LAYERS: usize = 63;
/// Largest cost, multiplier and factor taken; keeps every product inside 128 bits.
const MAX_FACTOR: i64 = 1 << 24;
/// Largest start cost and path cost taken.
const MAX_START: i64 = 1 << 40;
const MAX_COST: i64 = i64::MAX / 4;

const TT: usize = 0;
const TV: usize = 1;
const VT: usize = 2;
const VV: usize = 3;

const ROUTED: i64 = 0;
const NO_PATH: i64 = 1;
const BUDGET: i64 = 2;

/// The kernel's buffers, flattened in C order.
pub struct Input<'a> {
    pub nx: usize,
    pub ny: usize,
    pub nl: usize,
    pub nk: usize,
    /// `(nk, nl, ny, nx)`
    pub blk: &'a [u32],
    /// `(nk, ny, nx)`
    pub via_ok: &'a [u32],
    pub layer_mult: &'a [i64],
    /// `(m, 2)`
    pub stencil_off: &'a [i32],
    /// `(4, nk, nk, 9, 2)`
    pub stencil_idx: &'a [i64],
    /// `(a, 3)`
    pub access: &'a [i64],
    pub pin_ptr: &'a [i64],
    pub net_ptr: &'a [i64],
    /// `(n_nets, 4)`
    pub net_meta: &'a [i64],
    pub order: &'a [i64],
    /// `(2, nk, nl + 1, ny, nx)`
    pub occ_init: &'a [u16],
    pub params: &'a [i64],
}

/// The search left the supported cost range.
struct TooLarge;

struct Params {
    orth: i64,
    diag: i64,
    bend45: i64,
    bend90: i64,
    via: i64,
    pres0: i64,
    growth: i64,
    hist_add: i64,
    iterations: i64,
    exp_search: i64,
    exp_total: i64,
    mode: i64,
    hist_cap: i64,
    pres_cap: i64,
    drop_limit: i64,
    /// Margin in cells of the first search window (0: the whole board).
    window: i64,
    /// Rip-up rounds after the legal pass.
    rounds: i64,
    /// Shares of the units left, in thousandths, for the negotiate, legal and rip-up stages.
    share_negotiate: i64,
    share_legal: i64,
    share_ripup: i64,
    /// Large-neighbourhood search instead of the rip-up rounds (mode 0 only).
    lns: bool,
    seed: i64,
    lns_k: i64,
    lns_stall: i64,
    lns_t0: i64,
    lns_cool: i64,
    lns_max_steps: i64,
    /// Cap of the rip-up / LNS stage on an unlimited run, in thousandths of the units the negotiate and legal
    /// stages spent (0: no cap).
    lns_cap: i64,
    /// v2 entry: negotiation ends when its share is spent (the v1 entry runs on, as it always did).
    stop_negotiate: bool,
}

/// Largest window margin and round count taken.
const MAX_WINDOW: i64 = 1 << 24;
const MAX_ROUNDS: i64 = 100;

/// The words 16..32 of a v1 call: shares of 1000 keep the single pool of the v1 entry.
const V1_EXTRA: [i64; 16] = [2, 1000, 1000, 1000, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0];

/// `p` has 16 words (v1: the defaults of `V1_EXTRA`) or, with `v2`, 32.
fn params(p: &[i64], v2: bool) -> Option<Params> {
    if p.len() != if v2 { 32 } else { 16 } {
        return None;
    }
    let extra = if v2 { &p[16..] } else { &V1_EXTRA[..] };
    let shares_ok = extra[1..4].iter().all(|v| (0..=1000).contains(v));
    // terms (word 27) and violation history (word 28) are not built: only 0 is taken
    let rest_ok = extra[0] == 2
        && (0..=1).contains(&extra[4])
        && (1..=64).contains(&extra[6])
        && (1..=1_000_000).contains(&extra[7])
        && (0..=1 << 40).contains(&extra[8])
        && (0..=16).contains(&extra[9])
        && (1..=10_000_000).contains(&extra[10])
        && extra[11] == 0
        && extra[12] == 0
        && (0..=10_000).contains(&extra[13])
        && extra[14..].iter().all(|&v| v == 0);
    if !shares_ok || !rest_ok {
        return None;
    }
    let factors = [p[0], p[1], p[2], p[3], p[4], p[5], p[6], p[7], p[12], p[13]];
    if factors.iter().any(|v| !(0..=MAX_FACTOR).contains(v)) {
        return None;
    }
    let (window, rounds) = (p[15] & 0xFFFF_FFFF, p[15] >> 32);
    if p[15] < 0 || window > MAX_WINDOW || rounds > MAX_ROUNDS {
        return None;
    }
    Some(Params {
        orth: p[0],
        diag: p[1],
        bend45: p[2],
        bend90: p[3],
        via: p[4],
        pres0: p[5],
        growth: p[6],
        hist_add: p[7],
        iterations: p[8],
        exp_search: p[9],
        exp_total: p[10],
        mode: p[11],
        hist_cap: p[12],
        pres_cap: p[13],
        drop_limit: p[14],
        window,
        rounds,
        share_negotiate: extra[1],
        share_legal: extra[2],
        share_ripup: extra[3],
        lns: extra[4] == 1,
        seed: extra[5],
        lns_k: extra[6],
        lns_stall: extra[7],
        lns_t0: extra[8],
        lns_cool: extra[9],
        lns_max_steps: extra[10],
        lns_cap: extra[13],
        stop_negotiate: v2,
    })
}

/// `(pin, status, path)` of a connection of an earlier round.
type WarmConn = (usize, i64, Vec<u32>);

/// The `aux` sections of a v2 call that the search reads.
#[derive(Default)]
struct Aux {
    /// Per net in input order, per connection `(pin, status, path)`: the routes of an earlier round.
    warm: Option<Vec<Vec<WarmConn>>>,
    /// Nets the exact check refused (ascending).
    force: Vec<usize>,
    /// Where each net may not go, and what a priced cell costs it.
    zones: Option<Zones>,
    /// Per net its yield factor in thousandths (1000 for a net the section leaves out).
    yields: Option<Vec<i64>>,
    /// What a fast or medium net pays where its reference plane is missing, split, or needs a return via.
    refs: Option<Refs>,
}

const TAG_WARM: i64 = 1;
const TAG_FORCE: i64 = 2;
const TAG_ZONES: i64 = 4;
const TAG_YIELD: i64 = 5;
const TAG_REFS: i64 = 6;
const TAG_CROSS: i64 = 7;
/// Per-net bits of the `REFS` section: judged over gaps of its reference plane, judged on layers without a
/// reference, judged at layer changes that need a return via.
const REF_GAP: u8 = 1;
const REF_LAYER: u8 = 2;
const REF_VIA: u8 = 4;
/// Bounds of a net's yield factor in thousandths.
const YIELD_MIN: i64 = 250;
const YIELD_MAX: i64 = 4000;
/// A net whose factor is below this is last in the yield order: it never gives its wall away.
const YIELD_KEEPS: i64 = 1000;
/// Negotiation iterations without a smaller overused set before a walled net on it gives way (heuristic).
const YIELD_STALL: i64 = 3;
/// Negotiation iterations at the capped present cost without a smaller overused set or a give-way after which
/// negotiation stops, unless a walled net that may give way is still counting towards it (heuristic: twice the
/// give-way stall; only iterations at the cap count, as before it a rising present cost may still shrink the
/// overuse).
const YIELD_STOP: i64 = 2 * YIELD_STALL;
/// Zone masks are 16 bits.
const MAX_ZONES: usize = 16;
/// Bound of a zone weight, length or limit word (as the score formulas take).
const ZONE_LIM: i64 = crate::score::LIM;
/// Largest cost of one (net, zone) pair in the key.
const PAIR_CAP: i64 = 1 << 48;
/// Largest zone part of one net's `soft`: the key's sum over the nets stays inside `i64` for any net count
/// a call can hold.
const NET_ZONE_CAP: i64 = crate::score::LIM;

/// The cost words of one zone.
#[derive(Clone, Copy)]
struct ZoneCost {
    /// Weight of the rule that judges the inside length (Q16).
    w: i64,
    /// Weight of the crossing rule (Q16); 0 leaves the zone's gate band and windows unused.
    w_cross: i64,
    /// Partition: the length inside that is not judged (nm). Body: the allowance (nm).
    min: i64,
    /// Partition: the length scale (nm). Body: the cost denominator (nm).
    l0: i64,
    /// Crossings the crossing rule allows.
    limit: i64,
    body: bool,
}

/// The masks of one net (bit `z` = zone `z`), the crossing masks already cleared on zones whose crossing
/// weight is 0, and per zone the cost of its pad tree inside (Q16, for an open net).
#[derive(Clone)]
struct NetZones {
    wall_in: u16,
    wall_gate: u16,
    price_in: u16,
    price_gate: u16,
    mst: Vec<i64>,
}

/// The `ZONES` section: per cell the zones whose interior, gate band or
/// crossing window holds it, per layer the zones on that layer, per zone its costs, per net its masks.
struct Zones {
    mult: i64,
    pitch: i64,
    zin: Vec<u16>,
    zgate: Vec<u16>,
    zwin: Vec<u16>,
    lmask: Vec<u16>,
    zone: Vec<ZoneCost>,
    nets: Vec<NetZones>,
    /// Per cell the zones whose count reads it as on the outline (`CROSS`); all 0 without the section.
    zon: Vec<u16>,
    /// Per zone the fold length in nm (`CROSS`); all 0 without the section (nothing folds).
    fold: Vec<i64>,
    /// Per zone its portal cells (`window_maps`): interior cells with an 8-neighbour outside that are not in
    /// the gate band, ascending; empty for a zone without a window map.
    portal: Vec<Vec<u32>>,
    /// Per zone and class, per cell the distance (`orth` / `diag` steps) from the nearest portal cell over the
    /// interior cells outside the gate band (`dist[zi][k][0]`) and over the cells outside the interior
    /// (`dist[zi][k][1]`), `i64::MAX` where none leads; empty for a zone or class without a window map.
    dist: Vec<Vec<Vec<Vec<i64>>>>,
    /// Per class and layer (`k * nl + l`) the value every cell of the layer holds, when it is one value other
    /// than 0 (the layer is closed to every net but that owner); `None` otherwise. Empty without a map.
    closed: Vec<Option<u32>>,
    /// Per zone the cells `(x0, x1, y0, y1)` of its interior and gate band, ends included; `None` for a zone
    /// with neither.
    boxes: Vec<Option<Bounds>>,
}

/// Cells `(x0, x1, y0, y1)` of the grid, ends included.
type Bounds = (usize, usize, usize, usize);

/// Per bit `b < count` the box of the cells whose mask (`masks`, in cell order) holds it; `None` for a bit no
/// cell holds.
fn bit_boxes(masks: impl Iterator<Item = u16>, nx: usize, count: usize) -> Vec<Option<Bounds>> {
    let mut out: Vec<Option<Bounds>> = vec![None; count];
    for (c, m) in masks.enumerate() {
        let (x, y) = (c % nx, c / nx);
        for b in bits(m).filter(|&b| b < count) {
            out[b] = Some(join(out[b], (x, x, y, y)));
        }
    }
    out
}

/// The smallest box that holds `a` (when there is one) and `b`.
fn join(a: Option<Bounds>, b: Bounds) -> Bounds {
    a.map_or(b, |a| (a.0.min(b.0), a.1.max(b.1), a.2.min(b.2), a.3.max(b.3)))
}

/// `b` grown by `margin` cells on each side, clipped to the `nx` x `ny` grid.
fn grow(b: Bounds, margin: usize, nx: usize, ny: usize) -> Bounds {
    (b.0.saturating_sub(margin), (b.1 + margin).min(nx - 1), b.2.saturating_sub(margin), (b.3 + margin).min(ny - 1))
}

/// The bits of a zone mask, lowest first.
fn bits(mut m: u16) -> impl Iterator<Item = usize> {
    std::iter::from_fn(move || {
        if m == 0 {
            return None;
        }
        let b = m.trailing_zeros() as usize;
        m &= m - 1;
        Some(b)
    })
}

/// `[n_zones, mode, zone_mult, pitch_nm, per zone (layer_mask, n_in, (start, len) * n_in, n_gate, ...,
/// n_win, ..., w, w_cross, min, l0, limit, kind), per net (wall_in, wall_gate, price_in, price_gate,
/// mst * n_zones)]`. Mode 1 (cost) reads every wall as a price. `None`: malformed.
fn parse_zones(i: &Input<'_>, body: &[i64]) -> Option<Zones> {
    let (n, nl, n_nets) = (i.nx * i.ny, i.nl, i.net_meta.len() / 4);
    let mut at = 0;
    let mut next = || -> Option<i64> {
        let v = *body.get(at)?;
        at += 1;
        Some(v)
    };
    let nz = usize::try_from(next()?).ok().filter(|v| (1..=MAX_ZONES).contains(v))?;
    let mode = next()?;
    let mult = next()?;
    let pitch = next()?;
    if !(1..=2).contains(&mode) || !(0..=MAX_FACTOR).contains(&mult) || !(1..=1 << 30).contains(&pitch) {
        return None;
    }
    let mut z = Zones {
        mult,
        pitch,
        zin: vec![0; n],
        zgate: vec![0; n],
        zwin: vec![0; n],
        lmask: vec![0; nl],
        zone: Vec::with_capacity(nz),
        nets: Vec::with_capacity(n_nets),
        zon: vec![0; n],
        fold: vec![0; nz],
        portal: vec![Vec::new(); nz],
        dist: vec![Vec::new(); nz],
        closed: Vec::new(),
        boxes: Vec::new(),
    };
    for zi in 0..nz {
        let bit = 1u16 << zi;
        let layers = next()?;
        if layers < 0 || layers >> nl != 0 {
            return None;
        }
        for (l, m) in z.lmask.iter_mut().enumerate() {
            if layers >> l & 1 != 0 {
                *m |= bit;
            }
        }
        for set in 0..3 {
            let count = usize::try_from(next()?).ok()?;
            let mut end = 0usize;
            for _ in 0..count {
                let (start, len) = (usize::try_from(next()?).ok()?, usize::try_from(next()?).ok()?);
                let stop = start.checked_add(len)?;
                if start < end || len == 0 || stop > n {
                    return None;
                }
                let cells = match set {
                    0 => &mut z.zin,
                    1 => &mut z.zgate,
                    _ => &mut z.zwin,
                };
                cells[start..stop].iter_mut().for_each(|c| *c |= bit);
                end = stop;
            }
        }
        let w = [next()?, next()?, next()?, next()?, next()?, next()?];
        if w[..5].iter().any(|v| !(0..=ZONE_LIM).contains(v)) || !(0..=1).contains(&w[5]) || (w[5] == 1 && w[3] < 1) {
            return None;
        }
        z.zone.push(ZoneCost { w: w[0], w_cross: w[1], min: w[2], l0: w[3], limit: w[4], body: w[5] == 1 });
    }
    let full = (1i64 << nz) - 1;
    let gate_on = z.zone.iter().enumerate().filter(|(_, c)| c.w_cross != 0).fold(0u16, |m, (zi, _)| m | 1 << zi);
    for _ in 0..n_nets {
        let m = [next()?, next()?, next()?, next()?];
        if m.iter().any(|v| !(0..=full).contains(v)) || m[0] & m[2] != 0 || m[1] & m[3] != 0 {
            return None;
        }
        let [mut wall_in, mut wall_gate, mut price_in, mut price_gate] = m.map(|v| v as u16);
        (wall_gate, price_gate) = (wall_gate & gate_on, price_gate & gate_on);
        if mode == 1 {
            (price_in, price_gate) = (price_in | wall_in, price_gate | wall_gate);
            (wall_in, wall_gate) = (0, 0);
        }
        let mut mst = Vec::with_capacity(nz);
        for _ in 0..nz {
            let v = next()?;
            if !(0..=ZONE_LIM).contains(&v) {
                return None;
            }
            mst.push(v);
        }
        z.nets.push(NetZones { wall_in, wall_gate, price_in, price_gate, mst });
    }
    if at != body.len() {
        return None;
    }
    z.boxes = bit_boxes(z.zin.iter().zip(&z.zgate).map(|(a, b)| a | b), i.nx, nz);
    Some(z)
}

/// `[per zone of the ZONES section (fold_nm, n_on, (start, len) * n_on)]`: per zone the length below which a
/// run between two places on the outline folds, and the cells the count reads as on its outline (a cell of
/// the interior among them counts as on the outline, not inside). Needs the ZONES section. `None`: malformed.
fn parse_cross(i: &Input<'_>, z: &mut Zones, body: &[i64]) -> Option<()> {
    let n = i.nx * i.ny;
    let mut at = 0;
    for zi in 0..z.zone.len() {
        let (fold, count) = (*body.get(at)?, usize::try_from(*body.get(at + 1)?).ok()?);
        at += 2;
        if !(0..=crate::score::LIM).contains(&fold) {
            return None;
        }
        let bit = 1u16 << zi;
        let mut end = 0usize;
        for _ in 0..count {
            let (start, len) = (usize::try_from(*body.get(at)?).ok()?, usize::try_from(*body.get(at + 1)?).ok()?);
            at += 2;
            let stop = start.checked_add(len)?;
            if start < end || len == 0 || stop > n {
                return None;
            }
            z.zon[start..stop].iter_mut().for_each(|c| *c |= bit);
            end = stop;
        }
        z.fold[zi] = fold;
    }
    (at == body.len()).then_some(())
}

/// The window maps of the zones whose gate band some net is walled on. Per such
/// zone its portal cells: the interior cells with an 8-neighbour outside that are not in the gate band, the only
/// cells where a walled net can step between the outside and the interior on the zone's layers. Per such zone and
/// per class of a net walled on it, two maps of the distance from the portals: over the interior cells outside the
/// gate band, and over the cells outside the interior, each through the cells some layer of the class does not
/// close to every net (`u32::MAX`). Per class and layer whether the layer is closed. Built once per call, only
/// when `orth <= diag <= 2 * orth` (the metric of the search's own box distance), the zone has a portal, and no
/// layer of the zone has a multiplier below 1000 (the terms need every move to cost at least its step).
fn window_maps(z: &mut Zones, i: &Input<'_>, orth: i64, diag: i64) {
    let (nx, ny, nl, nk) = (i.nx, i.ny, i.nl, i.nk);
    let n = nx * ny;
    if !(0 <= orth && orth <= diag && diag <= 2 * orth) {
        return;
    }
    let walled = z.nets.iter().fold(0u16, |m, net| m | net.wall_gate);
    let mut open: Vec<Option<Vec<bool>>> = vec![None; nk];
    for zi in bits(walled) {
        let bit = 1u16 << zi;
        if (0..nl).any(|l| z.lmask[l] & bit != 0 && i.layer_mult[l] < 1000) {
            continue;
        }
        let mut portal = Vec::new();
        for c in 0..n {
            if z.zin[c] & bit == 0 || z.zgate[c] & bit != 0 {
                continue;
            }
            let (x, y) = ((c % nx) as i64, (c / nx) as i64);
            let edge = DIRS.iter().any(|&(dx, dy)| {
                let (ax, ay) = (x + dx, y + dy);
                (0..nx as i64).contains(&ax)
                    && (0..ny as i64).contains(&ay)
                    && z.zin[ay as usize * nx + ax as usize] & bit == 0
            });
            if edge {
                portal.push(c as u32);
            }
        }
        if portal.is_empty() {
            continue;
        }
        let mut maps = vec![Vec::new(); nk];
        for (net, m) in z.nets.iter().enumerate() {
            let k = i.net_meta[4 * net] as usize;
            if m.wall_gate & bit == 0 || !maps[k].is_empty() {
                continue;
            }
            let free = open[k].get_or_insert_with(|| {
                (0..n).map(|c| (0..nl).any(|l| i.blk[(k * nl + l) * n + c] != u32::MAX)).collect()
            });
            let inner = |c: usize| free[c] && z.zin[c] & bit != 0 && z.zgate[c] & bit == 0;
            let outer = |c: usize| free[c] && z.zin[c] & bit == 0;
            maps[k] = vec![
                portal_distance(nx, ny, &portal, orth, diag, inner),
                portal_distance(nx, ny, &portal, orth, diag, outer),
            ];
        }
        z.dist[zi] = maps;
        z.portal[zi] = portal;
    }
    if z.dist.iter().any(|d| !d.is_empty()) {
        z.closed = (0..nk * nl)
            .map(|kl| {
                let layer = &i.blk[kl * n..(kl + 1) * n];
                let v = layer[0];
                (v != 0 && layer.iter().all(|&w| w == v)).then_some(v)
            })
            .collect();
    }
}

/// Per cell the distance in `orth` / `diag` steps (8-neighbour moves between cells of `region`, no other
/// obstacle) from the nearest cell of `from` (Dijkstra), `i64::MAX` for a cell no such path reaches and for
/// every cell outside the region (the cells of `from` are 0).
fn portal_distance(
    nx: usize,
    ny: usize,
    from: &[u32],
    orth: i64,
    diag: i64,
    region: impl Fn(usize) -> bool,
) -> Vec<i64> {
    let mut d = vec![i64::MAX; nx * ny];
    let mut heap = BinaryHeap::new();
    for &c in from {
        d[c as usize] = 0;
        heap.push(Reverse((0i64, c)));
    }
    while let Some(Reverse((g, c))) = heap.pop() {
        if g > d[c as usize] {
            continue;
        }
        let (x, y) = ((c as usize % nx) as i64, (c as usize / nx) as i64);
        for (dx, dy) in DIRS {
            let (ax, ay) = (x + dx, y + dy);
            if !(0..nx as i64).contains(&ax) || !(0..ny as i64).contains(&ay) {
                continue;
            }
            let c2 = ay as usize * nx + ax as usize;
            if !region(c2) {
                continue;
            }
            let g2 = g + if dx != 0 && dy != 0 { diag } else { orth };
            if g2 < d[c2] {
                d[c2] = g2;
                heap.push(Reverse((g2, c2 as u32)));
            }
        }
    }
    d
}

/// The crossing count of one net's routed `paths` on zone `zi`: the places where its copper crosses the zone's
/// outline outside its windows, as the crossing rule reads copper (all paths as one).
///
/// Each cell is on the outline (`CROSS`), inside (the zone's interior) or outside. A run is the net's copper on
/// one side that hangs together: states joined by its track moves between two cells of that side and by its
/// vias. A place is where runs meet: the cells on the outline joined by its moves between two such cells
/// (whatever the layer: the rule drops the layer), or one move from an inside cell to an outside cell (the same
/// two cells on another layer are the same place). A run touches a place once per move that leads into it. A
/// run shorter than the zone's fold length (its moves between the pairs of cells it joins, each pair once, in
/// nm) is no excursion: with two touches or more its places are one, and it marks none (a short run with one
/// touch is a path end, which may go on as a pad stub the rule reads with it). Every other run marks the
/// places it touches with its side. A place is counted when it is marked from both sides and no cell of it, of
/// a run folded into it, or at the other end of a move into it lies in the zone's uncounted cells, no short
/// run that touches it shares a cell with another short run (two layers of one cell without a via: the rule
/// reads the two as one run when both have a track end there), and the net does not cross the outline on both
/// diagonals of one block of cells there (the two may meet it at one point). Moves on a layer without the zone
/// are left out.
///
/// Never above the rule's count on the same copper: a run here is part of one run of the rule, at most as long
/// and with at least as many touches, so what the rule folds is folded here or not counted; a run that marks
/// here marks in the rule; and two places the count joins are joined by the rule or lie on one run that marks
/// both there, so a place counted here holds a place the rule marks from both sides.
fn crossings(z: &Zones, zi: usize, paths: &[&[u32]], nx: usize, n: usize, orth: i64, diag: i64) -> i64 {
    let bit = 1u16 << zi;
    let fold = z.fold[zi];
    let cls = |c: usize| -> i8 {
        if z.zon[c] & bit != 0 {
            0
        } else if z.zin[c] & bit != 0 {
            1
        } else {
            -1
        }
    };
    let win = |c: usize| z.zwin[c] & bit != 0;
    // elements: a cell on the outline `c`, a state off it `n + s`, and from `base` on the moves from an inside
    // to an outside cell
    let base = (n + z.lmask.len() * n) as u64;
    let node = |s: usize| -> u64 { if cls(s % n) == 0 { (s % n) as u64 } else { (n + s) as u64 } };
    let mut moves: Vec<(u32, u32)> = Vec::new();
    let mut joins: Vec<(u64, u64)> = Vec::new();
    for path in paths {
        for w in path.windows(2) {
            let (a, b) = (w[0] as usize, w[1] as usize);
            if z.lmask[a / n] & bit == 0 || z.lmask[b / n] & bit == 0 {
                continue;
            }
            if a / n != b / n {
                joins.push((node(a), node(b))); // a via: one cell, one side
            } else {
                moves.push((w[0].min(w[1]), w[0].max(w[1])));
            }
        }
    }
    moves.sort_unstable();
    moves.dedup();
    // (a state of the run, cell, cell) per move inside a run; (a state of the run, place) per move from a run
    // into a place; the places with an uncounted cell
    let mut steps: Vec<(u64, usize, usize)> = Vec::new();
    let mut touch: Vec<(u64, u64)> = Vec::new();
    let mut wins: Vec<u64> = Vec::new();
    // (block of four cells by its lowest cell, place) per diagonal move from an inside to an outside cell
    let mut blocks: Vec<(usize, u64)> = Vec::new();
    for &(a, b) in &moves {
        let (a, b) = (a as usize, b as usize);
        let (ca, cb) = (a % n, b % n);
        let (ka, kb) = (cls(ca), cls(cb));
        if ka == kb {
            joins.push((node(a), node(b)));
            if ka != 0 {
                steps.push(((n + a) as u64, ca.min(cb), ca.max(cb)));
            }
            continue;
        }
        let place = if ka == 0 {
            ca as u64
        } else if kb == 0 {
            cb as u64
        } else {
            let place = base + ca.min(cb) as u64 * n as u64 + ca.max(cb) as u64;
            if ca % nx != cb % nx && ca / nx != cb / nx {
                blocks.push(((ca % nx).min(cb % nx) + nx * (ca / nx).min(cb / nx), place));
            }
            place
        };
        if ka != 0 {
            touch.push(((n + a) as u64, place));
        }
        if kb != 0 {
            touch.push(((n + b) as u64, place));
        }
        if win(ca) || win(cb) {
            wins.push(place);
        }
    }
    // the two diagonals of one block of cells may cross the outline at one point (the block's centre), which
    // the rule reads as one place: a net that crosses on both is not counted there
    blocks.sort_unstable();
    blocks.dedup();
    for group in blocks.chunk_by(|a, b| a.0 == b.0).filter(|g| g.len() > 1) {
        wins.extend(group.iter().map(|&(_, place)| place));
    }
    let mut ids: Vec<u64> = joins.iter().chain(touch.iter()).flat_map(|&(a, b)| [a, b]).collect();
    ids.sort_unstable();
    ids.dedup();
    let at = |id: u64| ids.binary_search(&id).unwrap_or(0);
    let mut parent: Vec<usize> = (0..ids.len()).collect();
    fn find(parent: &mut [usize], mut k: usize) -> usize {
        while parent[k] != k {
            parent[k] = parent[parent[k]];
            k = parent[k];
        }
        k
    }
    fn join(parent: &mut [usize], a: usize, b: usize) {
        let (ra, rb) = (find(parent, a), find(parent, b));
        if ra != rb {
            parent[ra.max(rb)] = ra.min(rb);
        }
    }
    for &(a, b) in &joins {
        join(&mut parent, at(a), at(b));
    }
    // per run (its root): its length, and whether a cell of it is uncounted
    let mut inside: Vec<(usize, usize, usize)> =
        steps.iter().map(|&(run, ca, cb)| (find(&mut parent, at(run)), ca, cb)).collect();
    inside.sort_unstable();
    inside.dedup();
    let mut length = vec![0i64; ids.len()];
    for &(run, ca, cb) in &inside {
        length[run] += if ca % nx != cb % nx && ca / nx != cb / nx { diag } else { orth };
    }
    // per element: a place with an uncounted cell (its own, or at the other end of a move into it)
    let mut closed = vec![false; ids.len()];
    for &place in &wins {
        closed[at(place)] = true;
    }
    let mut won = vec![false; ids.len()];
    for (k, &id) in ids.iter().enumerate() {
        if id < base {
            let c = if id < n as u64 { id as usize } else { (id as usize - n) % n };
            if win(c) {
                if id < n as u64 {
                    closed[k] = true;
                } else {
                    let root = find(&mut parent, k);
                    won[root] = true;
                }
            }
        }
    }
    let mut held: Vec<(usize, usize)> =
        touch.iter().map(|&(run, place)| (find(&mut parent, at(run)), at(place))).collect();
    held.sort_by_key(|&(run, _)| run);
    let short = |run: usize| f10([length[run]], z.pitch).is_some_and(|x| x < fold);
    // two short runs over one cell (on two layers, no via): the rule reads them as one run when both have a
    // track end there, which the count does not know, so the places they touch are not counted
    let mut touches = vec![false; ids.len()];
    for &(run, _) in &held {
        touches[run] = true;
    }
    let mut over: Vec<(usize, usize)> = Vec::new();
    for (k, &id) in ids.iter().enumerate() {
        if id >= n as u64 && id < base {
            let root = find(&mut parent, k);
            if touches[root] && short(root) {
                over.push(((id as usize - n) % n, root));
            }
        }
    }
    over.sort_unstable();
    over.dedup();
    let mut shared = vec![false; ids.len()];
    for group in over.chunk_by(|a, b| a.0 == b.0).filter(|g| g.len() > 1) {
        for &(_, run) in group {
            shared[run] = true;
        }
    }
    for &(run, place) in &held {
        if shared[run] {
            closed[place] = true;
        }
    }
    let mut marks: Vec<(usize, u8)> = Vec::new();
    for group in held.chunk_by(|a, b| a.0 == b.0) {
        let run = group[0].0;
        if short(run) {
            if group.len() > 1 {
                for &(_, place) in &group[1..] {
                    join(&mut parent, group[0].1, place);
                }
                if won[run] {
                    closed[group[0].1] = true;
                }
            }
            continue;
        }
        let side = if cls((ids[run] as usize - n) % n) > 0 { 1 } else { 2 };
        marks.extend(group.iter().map(|&(_, place)| (place, side)));
    }
    let mut seen = vec![0u8; ids.len()];
    for &(place, side) in &marks {
        let root = find(&mut parent, place);
        seen[root] |= side;
    }
    let mut shut = vec![false; ids.len()];
    for k in (0..ids.len()).filter(|&k| closed[k]) {
        let root = find(&mut parent, k);
        shut[root] = true;
    }
    (0..ids.len()).filter(|&k| seen[k] == 3 && !shut[k]).count() as i64
}

/// What one search needs of the zones: the net's masks and its own access states, which are never walled
/// for it.
#[derive(Clone, Copy)]
struct ZoneQ<'q> {
    z: &'q Zones,
    wall_in: u16,
    wall_gate: u16,
    price_in: u16,
    price_gate: u16,
    /// Sorted.
    exempt: &'q [u32],
}

impl<'q> ZoneQ<'q> {
    fn of(z: &'q Zones, net: usize, exempt: &'q [u32]) -> Self {
        let m = &z.nets[net];
        ZoneQ { z, wall_in: m.wall_in, wall_gate: m.wall_gate, price_in: m.price_in, price_gate: m.price_gate, exempt }
    }

    /// The state `s` (cell `c` on `layer`) is closed to the net.
    fn walled(&self, layer: usize, c: usize, s: u32) -> bool {
        let hit = (self.z.zin[c] & self.wall_in | self.z.zgate[c] & self.wall_gate) & self.z.lmask[layer];
        hit != 0 && self.exempt.binary_search(&s).is_err()
    }

    /// The gap-cell multiplier summed over the zones that price the cell for the net.
    fn price(&self, layer: usize, c: usize, step: i64) -> i64 {
        let hit = self.hit(layer, c);
        if hit == 0 { 0 } else { i64::from(hit.count_ones()) * f12(step, self.z.mult) }
    }

    /// The zones that price the cell `c` on `layer` for the net (bit mask).
    fn hit(&self, layer: usize, c: usize) -> u16 {
        (self.z.zin[c] & self.price_in | self.z.zgate[c] & self.price_gate) & self.z.lmask[layer]
    }

    fn has_walls(&self) -> bool {
        self.wall_in | self.wall_gate != 0
    }

    /// The walls turned into prices (the relaxed retry).
    fn relaxed(self) -> Self {
        ZoneQ {
            price_in: self.price_in | self.wall_in,
            price_gate: self.price_gate | self.wall_gate,
            wall_in: 0,
            wall_gate: 0,
            ..self
        }
    }
}

/// The pins a net connects, in connection order: a trace net all but its first, a pour net every one.
fn conn_pins(i: &Input<'_>, net: usize) -> std::ops::Range<usize> {
    let (a, b) = (i.net_ptr[net] as usize, i.net_ptr[net + 1] as usize);
    if i.net_meta[4 * net + 2] == 0 && a < b { a + 1..b } else { a..b }
}

/// Reads the sections `[tag, len, payload]` (tags strictly ascending, none unknown). `None`: malformed.
fn parse_aux(i: &Input<'_>, aux: &[i64]) -> Option<Aux> {
    let (n, n_nets) = (i.nx * i.ny, i.net_meta.len() / 4);
    let mut out = Aux::default();
    let (mut at, mut last) = (0, 0);
    while at < aux.len() {
        let (tag, len) = (aux[at], *aux.get(at + 1)?);
        let end = at.checked_add(2)?.checked_add(usize::try_from(len).ok()?)?;
        let body = aux.get(at + 2..end)?;
        if tag <= last {
            return None;
        }
        last = tag;
        match tag {
            TAG_WARM => {
                let mut nets = Vec::with_capacity(n_nets);
                let mut w = 0;
                for net in 0..n_nets {
                    if *body.get(w)? != net as i64 {
                        return None;
                    }
                    let pins = conn_pins(i, net);
                    if *body.get(w + 1)? != pins.len() as i64 {
                        return None;
                    }
                    w += 2;
                    let mut conns = Vec::with_capacity(pins.len());
                    for pin in pins {
                        let (p, status, count) = (*body.get(w)?, *body.get(w + 1)?, *body.get(w + 2)?);
                        let count = usize::try_from(count).ok()?;
                        let cells = body.get(w + 3..w + 3 + 2 * count)?;
                        w += 3 + 2 * count;
                        if p != pin as i64 || !(0..=2).contains(&status) || (status == ROUTED) != (count > 0) {
                            return None;
                        }
                        let mut path = Vec::with_capacity(count);
                        for c in cells.chunks_exact(2) {
                            if !(0..i.nl as i64).contains(&c[0]) || !(0..n as i64).contains(&c[1]) {
                                return None;
                            }
                            path.push((c[0] as usize * n + c[1] as usize) as u32);
                        }
                        for s in path.windows(2) {
                            let (a, b) = (s[0] as usize, s[1] as usize);
                            let unit = if a / n != b / n {
                                a % n == b % n
                            } else {
                                let step = ((b % n % i.nx) as i64 - (a % n % i.nx) as i64, (b % n / i.nx) as i64 - (a % n / i.nx) as i64);
                                DIRS.contains(&step)
                            };
                            if !unit {
                                return None;
                            }
                        }
                        conns.push((pin, status, path));
                    }
                    nets.push(conns);
                }
                if w != body.len() {
                    return None;
                }
                out.warm = Some(nets);
            }
            TAG_FORCE => {
                if body.iter().any(|&v| v < 0 || v >= n_nets as i64) || body.windows(2).any(|w| w[0] >= w[1]) {
                    return None;
                }
                out.force = body.iter().map(|&v| v as usize).collect();
            }
            TAG_ZONES => out.zones = Some(parse_zones(i, body)?),
            TAG_YIELD => out.yields = Some(parse_yields(body, n_nets)?),
            TAG_REFS => out.refs = Some(parse_refs(i, body)?),
            TAG_CROSS => parse_cross(i, out.zones.as_mut()?, body)?,
            _ => return None,
        }
        at = end;
    }
    Some(out)
}

/// `[(net, yield_permille) ...]`, nets strictly ascending, factors in `YIELD_MIN..=YIELD_MAX` and not 1000
/// (a net left out has 1000). `None`: malformed.
fn parse_yields(body: &[i64], n_nets: usize) -> Option<Vec<i64>> {
    if !body.len().is_multiple_of(2) {
        return None;
    }
    let mut out = vec![1000; n_nets];
    let mut last = -1;
    for pair in body.chunks_exact(2) {
        let (net, v) = (pair[0], pair[1]);
        if net <= last || net >= n_nets as i64 || !(YIELD_MIN..=YIELD_MAX).contains(&v) || v == 1000 {
            return None;
        }
        out[net as usize] = v;
        last = net;
    }
    Some(out)
}

/// The `REFS` section: the search prices and the reported cost of a judged net's moves over a gap of its
/// reference plane (RET-PATH), its via landings on a layer without a reference (STACK-REF, a price only) and its
/// layer changes far from a return via (RET-VIA).
struct Refs {
    n: usize,
    pitch: i64,
    /// Weight (Q16) of the gap rule: a run over a gap costs `w + w * length / min_void`.
    gap_w: i64,
    min_void: i64,
    /// The gap-cell multiplier of a move into a gap cell, and the price of a move that starts a run there.
    gap_mult: i64,
    gap_entry: i64,
    /// A gap step whose cell centre lies within this distance (nm) of a via or an end of the connection's own
    /// path is not counted (RET-PATH's escape allowance).
    escape: i64,
    /// Per state (`layer * n + cell`): over a gap of the layer's reference plane.
    gap: Vec<bool>,
    /// Per state: the id (1..) of the reference island under it, 0 for none; a run between two cells of one
    /// island is a void, between two islands a split or slot.
    island: Vec<i64>,
    /// Per layer: the price of a via landing on it for a net the layer rule judges (0: it has a reference).
    entry: Vec<i64>,
    /// Per layer: bit `l2` set when a via between it and `l2` is judged.
    vpair: Vec<u64>,
    /// Search units per Q16 unit of a judged via's cost.
    via_unit: i64,
    /// Per cell: the weighted cost (Q16) of a judged via there; empty when no layer pair is judged.
    field: Vec<i64>,
    /// Per net: `REF_GAP | REF_LAYER | REF_VIA`.
    nets: Vec<u8>,
    /// The cells `(x0, x1, y0, y1)` of the gap states of every layer; `None` without one.
    gap_box: Option<Bounds>,
}

/// `[pitch_nm, gap_w, min_void_nm, gap_mult, gap_entry, escape_nm, n_runs, (start, len) * n_runs, n_islands,
/// (start, len, id) * n_islands, entry * nl, vpair * nl, via_unit, n_field, field * n_field, mask * n_nets]`. Runs
/// cover the flat state index `layer * n + cell`, ascending, disjoint, `len >= 1`, island ids `1..=2^31`; `vpair` is symmetric without a layer's own bit; `n_field` is `n` exactly when
/// some pair is judged, else 0; a net's gap bit needs a gap cell, its layer bit a priced layer, its via bit the
/// field. `None`: malformed.
fn parse_refs(i: &Input<'_>, body: &[i64]) -> Option<Refs> {
    let (n, nl, n_nets) = (i.nx * i.ny, i.nl, i.net_meta.len() / 4);
    let mut at = 0;
    let mut next = || -> Option<i64> {
        let v = *body.get(at)?;
        at += 1;
        Some(v)
    };
    let (pitch, gap_w, min_void, gap_mult, gap_entry) = (next()?, next()?, next()?, next()?, next()?);
    let escape = next()?;
    if !(1..=1 << 30).contains(&pitch)
        || !(0..=ZONE_LIM).contains(&gap_w)
        || !(1..=ZONE_LIM).contains(&min_void)
        || !(0..=MAX_FACTOR).contains(&gap_mult)
        || !(0..=MAX_FACTOR).contains(&gap_entry)
        || !(0..=ZONE_LIM).contains(&escape)
    {
        return None;
    }
    let mut gap = vec![false; nl * n];
    let runs = usize::try_from(next()?).ok()?;
    let mut end = 0usize;
    for _ in 0..runs {
        let (start, len) = (usize::try_from(next()?).ok()?, usize::try_from(next()?).ok()?);
        let stop = start.checked_add(len)?;
        if start < end || len == 0 || stop > nl * n {
            return None;
        }
        gap[start..stop].iter_mut().for_each(|g| *g = true);
        end = stop;
    }
    let mut island = vec![0i64; nl * n];
    let islands = usize::try_from(next()?).ok()?;
    let mut end = 0usize;
    for _ in 0..islands {
        let (start, len) = (usize::try_from(next()?).ok()?, usize::try_from(next()?).ok()?);
        let id = next()?;
        let stop = start.checked_add(len)?;
        if start < end || len == 0 || stop > nl * n || !(1..=1 << 31).contains(&id) {
            return None;
        }
        island[start..stop].iter_mut().for_each(|v| *v = id);
        end = stop;
    }
    let mut entry = Vec::with_capacity(nl);
    for _ in 0..nl {
        let v = next()?;
        if !(0..=MAX_FACTOR).contains(&v) {
            return None;
        }
        entry.push(v);
    }
    let mut vpair = Vec::with_capacity(nl);
    for l in 0..nl {
        let v = next()?;
        if v < 0 || v >> nl != 0 || v >> l & 1 != 0 {
            return None;
        }
        vpair.push(v as u64);
    }
    if (0..nl).any(|a| (0..nl).any(|b| (vpair[a] >> b & 1) != (vpair[b] >> a & 1))) {
        return None;
    }
    let via_unit = next()?;
    let n_field = usize::try_from(next()?).ok()?;
    let judged = vpair.iter().any(|&v| v != 0);
    if !(0..=MAX_FACTOR).contains(&via_unit) || n_field != if judged { n } else { 0 } {
        return None;
    }
    let mut field = Vec::with_capacity(n_field);
    for _ in 0..n_field {
        let v = next()?;
        if !(0..=ZONE_LIM).contains(&v) {
            return None;
        }
        field.push(v);
    }
    let (any_gap, any_entry) = (runs > 0, entry.iter().any(|&v| v != 0));
    let mut nets = Vec::with_capacity(n_nets);
    for _ in 0..n_nets {
        let m = next()?;
        if !(0..=7).contains(&m) {
            return None;
        }
        let m = m as u8;
        if (m & REF_GAP != 0 && !any_gap) || (m & REF_LAYER != 0 && !any_entry) || (m & REF_VIA != 0 && !judged) {
            return None;
        }
        nets.push(m);
    }
    let gap_box = bit_boxes((0..n).map(|c| u16::from((0..nl).any(|l| gap[l * n + c]))), i.nx, 1)[0];
    (at == body.len()).then_some(Refs {
        gap_box,
        n,
        pitch,
        gap_w,
        min_void,
        gap_mult,
        gap_entry,
        escape,
        gap,
        island,
        entry,
        vpair,
        via_unit,
        field,
        nets,
    })
}

/// One net's view of the `REFS` section for a search.
#[derive(Clone, Copy)]
struct RefQ<'q> {
    r: &'q Refs,
    m: u8,
}

impl<'q> RefQ<'q> {
    /// The net's view; `None` when the section does not judge it.
    fn of(r: &'q Refs, net: usize) -> Option<Self> {
        let m = r.nets[net];
        (m != 0).then_some(RefQ { r, m })
    }

    /// The price of a track move on `layer` from cell `c` to `c2` of length `step`: the gap-cell multiplier over a gap cell, and
    /// the run's start price when `c` is not over one.
    fn track(&self, layer: usize, c: usize, c2: usize, step: i64) -> i64 {
        let r = self.r;
        if self.m & REF_GAP == 0 || !r.gap[layer * r.n + c2] {
            return 0;
        }
        f12(step, r.gap_mult) + if r.gap[layer * r.n + c] { 0 } else { r.gap_entry }
    }

    /// The price of a via at cell `c` from `layer` to `l2`.
    fn via(&self, layer: usize, l2: usize, c: usize) -> i64 {
        let r = self.r;
        let mut price = 0;
        if self.m & REF_LAYER != 0 {
            price += r.entry[l2];
        }
        if self.m & REF_GAP != 0 && r.gap[l2 * r.n + c] {
            price += r.gap_entry;
        }
        if self.m & REF_VIA != 0 && r.vpair[layer] >> l2 & 1 != 0 {
            price += (i128::from(r.field[c]) * i128::from(r.via_unit) / 65536) as i64;
        }
        price
    }
}

fn valid(i: &Input<'_>) -> bool {
    let (nk, nl) = (i.nk, i.nl);
    if !(1..=MAX_CLASSES).contains(&nk) || !(1..=MAX_LAYERS).contains(&nl) {
        return false;
    }
    let Some(n) = i.nx.checked_mul(i.ny) else { return false };
    if n == 0 || n.checked_mul(nl).is_none_or(|s| s >= 1 << 31) {
        return false;
    }
    if !i.net_meta.len().is_multiple_of(4) || !i.access.len().is_multiple_of(3) || !i.stencil_off.len().is_multiple_of(2) {
        return false;
    }
    let n_nets = i.net_meta.len() / 4;
    let rows = i.access.len() / 3;
    let offsets = i.stencil_off.len() / 2;
    if i.blk.len() != nk * nl * n
        || i.via_ok.len() != nk * n
        || i.occ_init.len() != 2 * nk * (nl + 1) * n
        || i.layer_mult.len() != nl
        || i.stencil_idx.len() != 4 * nk * nk * 9 * 2
        || i.pin_ptr.is_empty()
        || i.net_ptr.len() != n_nets + 1
        || i.order.len() != n_nets
    {
        return false;
    }
    let n_pins = i.pin_ptr.len() - 1;
    let ascending =
        |v: &[i64], top: usize| v.windows(2).all(|w| w[0] <= w[1]) && v[0] >= 0 && v[v.len() - 1] <= top as i64;
    ascending(i.pin_ptr, rows)
        && ascending(i.net_ptr, n_pins)
        && i.layer_mult.iter().all(|m| (0..=MAX_FACTOR).contains(m))
        && i.order.iter().all(|&v| v >= 0 && (v as usize) < n_nets)
        && permutation(i.order, n_nets)
        && i.net_meta.chunks_exact(4).all(|m| m[0] >= 0 && (m[0] as usize) < nk)
        && i.access.chunks_exact(3).all(|a| {
            a[0] >= 0 && (a[0] as usize) < nl && a[1] >= 0 && (a[1] as usize) < n && (0..=MAX_START).contains(&a[2])
        })
        && i.stencil_idx
            .chunks_exact(2)
            .all(|s| s[0] >= 0 && s[1] >= 0 && s[0].checked_add(s[1]).is_some_and(|e| e <= offsets as i64))
}

/// `order` (every value in `0..n`) names each of the `n` nets once.
fn permutation(order: &[i64], n: usize) -> bool {
    let mut seen = vec![false; n];
    order.iter().all(|&v| !std::mem::replace(&mut seen[v as usize], true))
}

// ------------------------------------------------------------------ per-key search memory

const PAGE_BITS: usize = 12;
const NO_PARENT: u64 = u64::MAX;

#[derive(Clone, Copy)]
struct Slot {
    g: i64,
    length: i64,
    parent: u64,
    epoch: u32,
}

const EMPTY: Slot = Slot { g: 0, length: 0, parent: NO_PARENT, epoch: 0 };

/// `key -> Slot` in pages made on first touch; one epoch per search, so nothing is cleared between searches.
struct Memory {
    pages: Vec<Option<Box<[Slot]>>>,
    epoch: u32,
}

impl Memory {
    fn new(keys: usize) -> Self {
        let mut pages = Vec::new();
        pages.resize_with((keys >> PAGE_BITS) + 1, || None);
        Memory { pages, epoch: 0 }
    }

    fn next_search(&mut self) {
        if self.epoch == u32::MAX {
            self.pages.iter_mut().for_each(|p| *p = None);
            self.epoch = 0;
        }
        self.epoch += 1;
    }

    fn get(&self, key: u64) -> Option<&Slot> {
        let page = self.pages[(key >> PAGE_BITS) as usize].as_ref()?;
        let slot = &page[key as usize & ((1 << PAGE_BITS) - 1)];
        (slot.epoch == self.epoch).then_some(slot)
    }

    fn put(&mut self, key: u64, g: i64, length: i64, parent: u64) {
        let page = self.pages[(key >> PAGE_BITS) as usize].get_or_insert_with(|| vec![EMPTY; 1 << PAGE_BITS].into());
        page[key as usize & ((1 << PAGE_BITS) - 1)] = Slot { g, length, parent, epoch: self.epoch };
    }
}

/// `(f, h, state or sink, direction)`, smallest first.
type Queue = BinaryHeap<Reverse<(i64, i64, u32, u8)>>;

#[derive(Clone)]
struct Found {
    status: i64,
    /// States from a source to the target; empty unless routed.
    path: Vec<u32>,
    /// State closest to the target when not routed.
    nearest: Option<u32>,
    used: i64,
    /// States from a source to `nearest` when not routed.
    near_path: Vec<u32>,
    /// The cells `(x0, x1, y0, y1)` the search that gave this result was kept in.
    bounds: (usize, usize, usize, usize),
    /// The result is the relaxed retry's, run because a walled search of the connection ended on its cap (this
    /// one, or an earlier one of the call, after which the walled search is skipped), not because the walls
    /// leave no path.
    capped: bool,
    /// The search cost of `path` (its `g` at the target, the target's own cost included); 0 unless routed.
    cost: i64,
}

struct Query<'q> {
    k: usize,
    owner: u32,
    sources: &'q BTreeMap<u32, i64>,
    targets: &'q BTreeMap<u32, i64>,
    pour_mask: i64,
    /// Per cell: this net may not put a via there.
    via_block: &'q [bool],
    legal: bool,
    budget: i64,
    /// Expansions one search may take (the per-search cap, `exp_search` unless `search` splits it).
    cap: i64,
    /// `(x0, x1, y0, y1)`, ends included.
    bounds: (usize, usize, usize, usize),
    /// The net's zones; `None` when the call has none.
    zone: Option<ZoneQ<'q>>,
    /// What the net pays over gaps of its reference plane and at its layer changes; `None` when not judged.
    refs: Option<RefQ<'q>>,
}

struct Grid<'a> {
    nx: usize,
    ny: usize,
    nl: usize,
    blk: &'a [u32],
    via_ok: &'a [u32],
    layer_mult: &'a [i64],
}

fn path_to(memory: &Memory, mut key: u64) -> Vec<u32> {
    let mut out = vec![(key / 9) as u32];
    while let Some(slot) = memory.get(key) {
        if slot.parent == NO_PARENT {
            break;
        }
        key = slot.parent;
        out.push((key / 9) as u32);
    }
    out.reverse();
    out
}

/// A zone whose gate wall makes a connection cross the outline only at a portal. `e` is the least distance of
/// a target from the portals on the targets' side (`near`); a state on the other side is at least its distance
/// to a portal on its side (`far`) plus `e` from a target, a state on the targets' side at least `e` less its
/// own distance from the portals.
struct WinTerm<'q> {
    zin: &'q [u16],
    bit: u16,
    /// The targets lie inside the zone.
    inside: bool,
    e: i64,
    near: &'q [i64],
    far: &'q [i64],
}

/// The zones whose gate wall sends one search through a portal: the net is
/// walled on the zone's gate band, the zone has a window map, every grid layer off the zone is closed to the
/// net (so the side of a state changes only by a move on the zone's layers, which lands on or leaves a band
/// cell), all targets lie on one side, and no source, target or own access state lies on a gate cell (from
/// which a path could step across without a portal). Ascending.
fn forced_zones(q: &Query<'_>, n: usize, nl: usize) -> Vec<usize> {
    let Some(zq) = q.zone else { return Vec::new() };
    let z = zq.z;
    let mut out = Vec::new();
    for zi in bits(zq.wall_gate) {
        let bit = 1u16 << zi;
        if z.dist[zi].get(q.k).is_none_or(|m| m.is_empty()) || q.owner == u32::MAX {
            continue;
        }
        let open_off = (0..nl).any(|l| z.lmask[l] & bit == 0 && z.closed[q.k * nl + l].is_none_or(|v| v == q.owner));
        if open_off {
            continue;
        }
        let side = |s: u32| z.zin[s as usize % n] & bit != 0;
        let Some(&first) = q.targets.keys().next() else { continue };
        if q.targets.keys().any(|&t| side(t) != side(first)) {
            continue;
        }
        let on_gate = |s: &u32| z.zgate[*s as usize % n] & bit != 0;
        if q.targets.keys().chain(q.sources.keys()).any(on_gate) || zq.exempt.iter().any(on_gate) {
            continue;
        }
        out.push(zi);
    }
    out
}

/// The window terms of one search, per zone of `forced_zones`. A path from a
/// state to a target crosses the outline only at portals: its part before the first crossing stays on the
/// state's side and its part after the last one on the targets' side, so it costs at least `far + e` from the
/// other side, and `e - near` from the targets' side (the triangle inequality of `near`). Both change by at
/// most a move's step within a side, and a crossing move lands on or leaves a portal (0 on both maps); with
/// moves that cost at least their step, the maximum with the box distance stays admissible and consistent.
/// A zone with no target reached from its portals gives no term.
fn window_terms<'q>(q: &Query<'q>, n: usize, nl: usize) -> Vec<WinTerm<'q>> {
    let Some(zq) = q.zone else { return Vec::new() };
    let z = zq.z;
    let mut out = Vec::new();
    for zi in forced_zones(q, n, nl) {
        let bit = 1u16 << zi;
        let inside = q.targets.keys().next().is_some_and(|&t| z.zin[t as usize % n] & bit != 0);
        let maps = &z.dist[zi][q.k];
        let (near, far) = if inside { (&maps[0], &maps[1]) } else { (&maps[1], &maps[0]) };
        let e = q.targets.keys().map(|&t| near[t as usize % n]).min().unwrap_or(i64::MAX);
        if e != i64::MAX {
            out.push(WinTerm { zin: &z.zin, bit, inside, e, near, far });
        }
    }
    out
}

/// One search inside `q.bounds` (`maze._search`).
#[allow(clippy::too_many_arguments)]
fn search_once(
    grid: &Grid<'_>,
    p: &Params,
    pres: i64,
    occ: &[u16],
    hist: &[i64],
    q: &Query<'_>,
    memory: &mut Memory,
    queue: &mut Queue,
) -> Result<Found, TooLarge> {
    let (nx, ny, nl) = (grid.nx, grid.ny, grid.nl);
    let n = nx * ny;
    let (wx0, wx1, wy0, wy1) = q.bounds;
    let states = (nl * n) as u32;
    let drop = q.pour_mask != 0;
    let limit = if q.budget < 0 { q.cap } else { q.cap.min(q.budget) };
    let blk_k = q.k * nl * n;
    let occ_k = q.k * (nl + 1) * n;
    let via_k = q.k * n;
    let (mut x0, mut x1, mut y0, mut y1) = (0, 0, 0, 0);
    if !q.targets.is_empty() && !drop {
        (x0, y0) = (i64::MAX, i64::MAX);
        (x1, y1) = (i64::MIN, i64::MIN);
        for &s in q.targets.keys() {
            let c = s as usize % n;
            let (x, y) = ((c % nx) as i64, (c / nx) as i64);
            (x0, x1, y0, y1) = (x0.min(x), x1.max(x), y0.min(y), y1.max(y));
        }
    }
    let to_box = |c: usize| -> i64 {
        let (x, y) = ((c % nx) as i64, (c / nx) as i64);
        let dx = if x < x0 { x0 - x } else if x > x1 { x - x1 } else { 0 };
        let dy = if y < y0 { y0 - y } else if y > y1 { y - y1 } else { 0 };
        let (lo, hi) = if dx < dy { (dx, dy) } else { (dy, dx) };
        p.orth * (hi - lo) + p.diag * lo
    };
    let wins = if drop || q.targets.is_empty() { Vec::new() } else { window_terms(q, n, nl) };
    let h_of = |s: u32| -> i64 {
        if drop {
            return if q.pour_mask >> (s as usize / n) & 1 != 0 { 0 } else { p.via };
        }
        let c = s as usize % n;
        let mut h = to_box(c);
        for w in &wins {
            if (w.zin[c] & w.bit != 0) != w.inside {
                if w.far[c] != i64::MAX {
                    h = h.max(w.far[c] + w.e);
                }
            } else if w.near[c] < w.e {
                h = h.max(w.e - w.near[c]);
            }
        }
        h
    };
    let free = |v: u32| v == 0 || v == q.owner;

    memory.next_search();
    queue.clear();
    for (&s, &g) in q.sources {
        memory.put(u64::from(s) * 9 + u64::from(NO_DIR), g, 0, NO_PARENT);
        let h = h_of(s);
        queue.push(Reverse((g + h, h, s, NO_DIR)));
    }

    let mut used = 0;
    let mut near: Option<(u32, i64, u64)> = None;
    let near_path =
        |near: Option<(u32, i64, u64)>, memory: &Memory| near.map_or_else(Vec::new, |v| path_to(memory, v.2));
    while let Some(Reverse((f, h, s, d))) = queue.pop() {
        if s >= states {
            let path = path_to(memory, u64::from(s - states) * 9 + u64::from(d));
            return Ok(Found {
                status: ROUTED,
                path,
                nearest: None,
                used,
                near_path: Vec::new(),
                bounds: q.bounds,
                capped: false,
                cost: f,
            });
        }
        let g = f - h;
        let key = u64::from(s) * 9 + u64::from(d);
        let slot = match memory.get(key) {
            Some(slot) if g <= slot.g => *slot,
            _ => continue,
        };
        if used >= limit {
            return Ok(Found {
                status: BUDGET,
                path: Vec::new(),
                nearest: near.map(|v| v.0),
                used,
                near_path: near_path(near, memory),
                bounds: q.bounds,
                capped: false,
                cost: 0,
            });
        }
        used += 1;
        // the state nearest the target box (the window terms aside)
        let hb = if wins.is_empty() || drop { h } else { to_box(s as usize % n) };
        if near.is_none_or(|(_, best, _)| hb < best) {
            near = Some((s, hb, key));
        }
        let (layer, c) = (s as usize / n, s as usize % n);
        if drop {
            if d == NO_DIR && slot.parent != NO_PARENT && q.pour_mask >> layer & 1 != 0 {
                return Ok(Found {
                    status: ROUTED,
                    path: path_to(memory, key),
                    nearest: None,
                    used,
                    near_path: Vec::new(),
                    bounds: q.bounds,
                    capped: false,
                    cost: g,
                });
            }
        } else if let Some(&g0) = q.targets.get(&s) {
            queue.push(Reverse((g + g0, 0, s + states, d)));
        }
        let (y, x) = (c / nx, c % nx);
        if free(grid.blk[blk_k + s as usize]) {
            let base = blk_k + layer * n;
            for nd in 0..8u8 {
                let mut bend = 0;
                if d != NO_DIR {
                    let mut turn = (nd + 8 - d) % 8;
                    if turn > 4 {
                        turn = 8 - turn;
                    }
                    if turn > 2 {
                        continue;
                    }
                    if turn != 0 {
                        bend = if turn == 1 { p.bend45 } else { p.bend90 };
                    }
                }
                let (dx, dy) = DIRS[nd as usize];
                let (ax, ay) = (x as i64 + dx, y as i64 + dy);
                if ax < wx0 as i64 || ax > wx1 as i64 || ay < wy0 as i64 || ay > wy1 as i64 {
                    continue;
                }
                let (ax, ay) = (ax as usize, ay as usize);
                let c2 = ay * nx + ax;
                if !free(grid.blk[base + c2]) {
                    continue;
                }
                let mut step = p.orth;
                if nd & 1 != 0 {
                    // no corner cutting: both side cells of the 2x2 block
                    if !free(grid.blk[base + y * nx + ax]) || !free(grid.blk[base + ay * nx + x]) {
                        continue;
                    }
                    step = p.diag;
                }
                let s2 = layer * n + c2;
                let mut price = 0;
                if let Some(zq) = &q.zone {
                    if zq.walled(layer, c2, s2 as u32) {
                        continue;
                    }
                    price = zq.price(layer, c2, step);
                }
                if let Some(rq) = &q.refs {
                    price += rq.track(layer, c, c2, step);
                }
                let crowd = i64::from(occ[occ_k + layer * n + c2]);
                if q.legal && crowd != 0 {
                    continue;
                }
                let key2 = s2 as u64 * 9 + u64::from(nd);
                let mut run = 0;
                if drop {
                    run = slot.length + step;
                    if run > p.drop_limit {
                        continue;
                    }
                }
                let cost = i128::from(step + bend)
                    * i128::from(grid.layer_mult[layer])
                    * i128::from(1000 + hist[s2])
                    * i128::from(1000 + pres * crowd)
                    / 1_000_000_000;
                let g2 = add(g, cost + i128::from(price))?;
                if memory.get(key2).is_none_or(|old| g2 < old.g) {
                    memory.put(key2, g2, run, key);
                    let h2 = h_of(s2 as u32);
                    queue.push(Reverse((g2 + h2, h2, s2 as u32, nd)));
                }
            }
        }
        // a state a via reached takes a second via on the same cell only back to the layer it came from: a chain
        // through a middle layer would be priced by its hops, not by its ends (the direct move to the far layer
        // is open and never dearer, so this changes no route without the reference prices)
        let back = (d == NO_DIR && slot.parent != NO_PARENT).then(|| (slot.parent / 9) as usize / n);
        if nl > 1 && free(grid.via_ok[via_k + c]) && !q.via_block[c] {
            let crowd = i64::from(occ[occ_k + nl * n + c]);
            if !(q.legal && crowd != 0) {
                let cost =
                    i128::from(p.via) * i128::from(1000 + hist[nl * n + c]) * i128::from(1000 + pres * crowd) / 1_000_000;
                let g2 = add(g, cost)?;
                for l2 in (0..nl).filter(|&l2| l2 != layer && back.is_none_or(|b| b == l2)) {
                    let s2 = l2 * n + c;
                    let mut g3 = g2;
                    if let Some(zq) = &q.zone {
                        if zq.walled(l2, c, s2 as u32) {
                            continue;
                        }
                        g3 = add(g2, i128::from(zq.price(l2, c, p.orth)))?;
                    }
                    if let Some(rq) = &q.refs {
                        g3 = add(g3, i128::from(rq.via(layer, l2, c)))?;
                    }
                    let key2 = s2 as u64 * 9 + u64::from(NO_DIR);
                    if memory.get(key2).is_none_or(|old| g3 < old.g) {
                        memory.put(key2, g3, slot.length, key);
                        let h2 = h_of(s2 as u32);
                        queue.push(Reverse((g3 + h2, h2, s2 as u32, NO_DIR)));
                    }
                }
            }
        }
    }
    Ok(Found {
        status: NO_PATH,
        path: Vec::new(),
        nearest: near.map(|v| v.0),
        used,
        near_path: near_path(near, memory),
        bounds: q.bounds,
        capped: false,
        cost: 0,
    })
}

/// One connection of one class (`maze.search`): a trace connection first searches the box of its sources and
/// targets grown by the window margin, and doubles the margin while that finds no path, up to the board; when
/// the path it finds paid a zone or gap price, one more search in a box that holds the priced regions (`wider`)
/// keeps the cheaper path.
/// A net with walls takes one more search on the whole board with its walls as prices (the relaxed retry),
/// with the units left, when `reach` is false (the flood under the walls
/// reached no target, or an earlier walled search of the connection in the call ended on its cap: the walled
/// search is skipped), or when the walled search ends with no path, or on its
/// cap while the stage has units left. The walled search (all its windows) may take half the per-search cap and
/// the relaxed retry what is left of it, so one connection never takes more than the cap. Expansions add up.
#[allow(clippy::too_many_arguments)]
fn search(
    grid: &Grid<'_>,
    p: &Params,
    pres: i64,
    occ: &[u16],
    hist: &[i64],
    q: &mut Query<'_>,
    memory: &mut Memory,
    queue: &mut Queue,
    reach: bool,
) -> Result<Found, TooLarge> {
    let budget = q.budget;
    let Some(walled) = q.zone.filter(|z| z.has_walls()) else {
        return search_windows(grid, p, pres, occ, hist, q, memory, queue, false);
    };
    let cap = q.cap;
    let mut used = 0;
    let mut capped = false;
    if reach {
        q.cap = cap.max(0) / 2;
        let found = search_windows(grid, p, pres, occ, hist, q, memory, queue, true)?;
        q.cap = cap;
        // the cap, not the stage, ended it
        capped = found.status == BUDGET && (budget < 0 || found.used < budget);
        if found.status != NO_PATH && !capped {
            return Ok(found);
        }
        used = found.used;
    }
    q.zone = Some(walled.relaxed());
    q.bounds = (0, grid.nx - 1, 0, grid.ny - 1);
    q.budget = if budget < 0 { budget } else { (budget - used).max(0) };
    q.cap = cap - used;
    let mut again = search_once(grid, p, pres, occ, hist, q, memory, queue)?;
    again.used += used;
    again.capped = capped;
    (q.zone, q.budget, q.cap) = (Some(walled), budget, cap);
    Ok(again)
}

// ------------------------------------------------------------------ reachability under the walls

/// The states one move from `s` leads to for a net with its walls closed: the search's own move tests without
/// directions, costs, the window and the net's via block (so a flood over them reaches at least what the
/// walled search can).
#[allow(clippy::too_many_arguments)]
fn moves(
    grid: &Grid<'_>,
    occ: &[u16],
    k: usize,
    owner: u32,
    legal: bool,
    zq: &ZoneQ<'_>,
    s: u32,
    mut f: impl FnMut(u32),
) {
    let (nx, ny, nl) = (grid.nx, grid.ny, grid.nl);
    let n = nx * ny;
    let free = |v: u32| v == 0 || v == owner;
    let (blk_k, occ_k, via_k) = (k * nl * n, k * (nl + 1) * n, k * n);
    let (layer, c) = (s as usize / n, s as usize % n);
    let (y, x) = (c / nx, c % nx);
    if free(grid.blk[blk_k + s as usize]) {
        let base = blk_k + layer * n;
        for (dx, dy) in DIRS {
            let (ax, ay) = (x as i64 + dx, y as i64 + dy);
            if ax < 0 || ay < 0 || ax >= nx as i64 || ay >= ny as i64 {
                continue;
            }
            let (ax, ay) = (ax as usize, ay as usize);
            let c2 = ay * nx + ax;
            if !free(grid.blk[base + c2]) {
                continue;
            }
            if dx != 0 && dy != 0 && (!free(grid.blk[base + y * nx + ax]) || !free(grid.blk[base + ay * nx + x])) {
                continue;
            }
            let s2 = layer * n + c2;
            if zq.walled(layer, c2, s2 as u32) || legal && occ[occ_k + s2] != 0 {
                continue;
            }
            f(s2 as u32);
        }
    }
    if nl > 1 && free(grid.via_ok[via_k + c]) && !(legal && occ[occ_k + nl * n + c] != 0) {
        for l2 in (0..nl).filter(|&l2| l2 != layer) {
            let s2 = l2 * n + c;
            if !zq.walled(l2, c, s2 as u32) {
                f(s2 as u32);
            }
        }
    }
}

/// Which targets a walled net can reach with its walls closed. Two
/// ways, the same answer: a flood from the connection's sources (kept for the next connection of the same
/// net, whose sources include these), and, for the searches of stage 1 (no occupancy test), labels of the
/// components of the net's own access states, made once per net and call: there every move is reversible,
/// so a target is reachable exactly when its component is one of the tree's.
#[derive(Default)]
struct Reach {
    /// Per state: `epoch` when the current flood reached it.
    seen: Vec<u32>,
    epoch: u32,
    queue: std::collections::VecDeque<u32>,
    /// Per state: its component label (labels below `base` belong to earlier nets).
    comp: Vec<u32>,
    next: u32,
    /// Per net: the component labels of its access states (aligned with `Router::exempt`).
    labels: Vec<Option<Vec<u32>>>,
}

impl Reach {
    /// A new flood (nothing reached yet).
    fn begin(&mut self, states: usize) {
        if self.seen.len() != states {
            self.seen = vec![0; states];
            self.epoch = 0;
        }
        if self.epoch == u32::MAX {
            self.seen.fill(0);
            self.epoch = 0;
        }
        self.epoch += 1;
        self.queue.clear();
    }

    /// Adds `sources` to the flood, then floods until a state of `targets` is reached (true) or nothing is
    /// left (false).
    #[allow(clippy::too_many_arguments)]
    fn flood(
        &mut self,
        grid: &Grid<'_>,
        occ: &[u16],
        k: usize,
        owner: u32,
        legal: bool,
        zq: &ZoneQ<'_>,
        sources: &BTreeMap<u32, i64>,
        targets: &BTreeMap<u32, i64>,
    ) -> bool {
        let (seen, queue, epoch) = (&mut self.seen, &mut self.queue, self.epoch);
        for &s in sources.keys() {
            if seen[s as usize] != epoch {
                seen[s as usize] = epoch;
                queue.push_back(s);
            }
        }
        if targets.keys().any(|&t| seen[t as usize] == epoch) {
            return true;
        }
        while let Some(s) = queue.pop_front() {
            let mut hit = false;
            moves(grid, occ, k, owner, legal, zq, s, |s2| {
                if seen[s2 as usize] != epoch {
                    seen[s2 as usize] = epoch;
                    queue.push_back(s2);
                    hit |= targets.contains_key(&s2);
                }
            });
            if hit {
                return true;
            }
        }
        false
    }

    /// The component labels of the access states `own` of net `net` (stage 1: no occupancy test), made on
    /// first use.
    #[allow(clippy::too_many_arguments)]
    fn labels_of(
        &mut self,
        grid: &Grid<'_>,
        occ: &[u16],
        net: usize,
        n_nets: usize,
        k: usize,
        owner: u32,
        zq: &ZoneQ<'_>,
        own: &[u32],
    ) -> &[u32] {
        if self.labels.len() != n_nets {
            self.labels = vec![None; n_nets];
        }
        if self.labels[net].is_none() {
            let states = grid.nl * grid.nx * grid.ny;
            if self.comp.len() != states || self.next > u32::MAX - states as u32 - 1 {
                self.comp = vec![0; states];
                self.next = 0;
            }
            let base = self.next + 1;
            let comp = &mut self.comp;
            let mut stack = Vec::new();
            let mut out = Vec::with_capacity(own.len());
            for &e in own {
                if comp[e as usize] < base {
                    self.next += 1;
                    let label = self.next;
                    comp[e as usize] = label;
                    stack.push(e);
                    while let Some(s) = stack.pop() {
                        moves(grid, occ, k, owner, false, zq, s, |s2| {
                            if comp[s2 as usize] < base {
                                comp[s2 as usize] = label;
                                stack.push(s2);
                            }
                        });
                    }
                }
                out.push(comp[e as usize]);
            }
            self.labels[net] = Some(out);
        }
        self.labels[net].as_deref().unwrap_or_default()
    }
}

/// `search` without the relaxed retry (with the second search of `wider`). With `shared` the windows take
/// `q.cap` together, else each its own.
#[allow(clippy::too_many_arguments)]
fn search_windows(
    grid: &Grid<'_>,
    p: &Params,
    pres: i64,
    occ: &[u16],
    hist: &[i64],
    q: &mut Query<'_>,
    memory: &mut Memory,
    queue: &mut Queue,
    shared: bool,
) -> Result<Found, TooLarge> {
    let (nx, ny) = (grid.nx, grid.ny);
    let n = nx * ny;
    let full = (0, nx - 1, 0, ny - 1);
    let budget = q.budget;
    let cap = q.cap;
    if p.window <= 0 || q.pour_mask != 0 || q.targets.is_empty() || q.sources.is_empty() {
        q.bounds = full;
        return search_once(grid, p, pres, occ, hist, q, memory, queue);
    }
    let (mut bx0, mut bx1, mut by0, mut by1) = (usize::MAX, 0, usize::MAX, 0);
    // a connection that has to cross at a portal (no source on the targets' side of the zone) searches windows
    // that hold the zone's portals; one that need not cross keeps its own box
    let portals = q.zone.map_or(Vec::new(), |zq| {
        let side = |s: &u32, zi: usize| zq.z.zin[*s as usize % n] >> zi & 1;
        let first = q.targets.keys().next();
        forced_zones(q, n, grid.nl)
            .into_iter()
            .filter(|&zi| first.is_some_and(|t| q.sources.keys().all(|s| side(s, zi) != side(t, zi))))
            .flat_map(|zi| zq.z.portal[zi].iter().copied())
            .collect()
    });
    for &s in q.sources.keys().chain(q.targets.keys()).chain(portals.iter()) {
        let c = s as usize % n;
        let (x, y) = (c % nx, c / nx);
        (bx0, bx1, by0, by1) = (bx0.min(x), bx1.max(x), by0.min(y), by1.max(y));
    }
    let mut margin = p.window as usize;
    let mut used = 0;
    loop {
        let bounds = grow((bx0, bx1, by0, by1), margin, nx, ny);
        q.bounds = bounds;
        q.budget = if budget < 0 { budget } else { (budget - used).max(0) };
        q.cap = if shared { cap - used } else { cap };
        let found = search_once(grid, p, pres, occ, hist, q, memory, queue);
        q.cap = cap;
        let mut found = found?;
        used += found.used;
        if found.status != NO_PATH || bounds == full {
            // a path that paid a zone or gap price had no way round inside the window: search once more in a
            // box that holds the priced regions and keep the cheaper path
            let wide = if found.status == ROUTED { wider(q, &found.path, grid, p, bounds, margin) } else { None };
            if let Some(wide) = wide {
                q.bounds = wide;
                q.budget = if budget < 0 { budget } else { (budget - used).max(0) };
                q.cap = if shared { cap - used } else { cap };
                let again = search_once(grid, p, pres, occ, hist, q, memory, queue);
                q.cap = cap;
                let again = again?;
                used += again.used;
                if again.status == ROUTED && again.cost < found.cost {
                    found = again;
                }
                // the result depends on the cells of both boxes (selective rip-up reads them)
                found.bounds = wide;
            }
            found.used = used;
            return Ok(found);
        }
        margin = (margin * 2).min(1 << 30);
    }
}

/// The box of the second search of a routed `path` found inside `bounds`: `bounds` joined with the box of every
/// zone whose price the path paid and, when it paid a gap price, the box of the gap cells, each grown by
/// `margin`. `None` when the path paid no such price or the box adds no cell. A layer price or a via field
/// price alone has no region to go round, so it widens nothing.
fn wider(q: &Query<'_>, path: &[u32], grid: &Grid<'_>, p: &Params, bounds: Bounds, margin: usize) -> Option<Bounds> {
    if q.zone.is_none() && q.refs.is_none() {
        return None;
    }
    let (nx, ny) = (grid.nx, grid.ny);
    let n = nx * ny;
    let (mut zones, mut gap) = (0u16, false);
    for w in path.windows(2) {
        let (la, ca, lb, cb) = (w[0] as usize / n, w[0] as usize % n, w[1] as usize / n, w[1] as usize % n);
        if la == lb {
            let step = if ca % nx != cb % nx && ca / nx != cb / nx { p.diag } else { p.orth };
            if let Some(zq) = &q.zone {
                if zq.price(la, cb, step) > 0 {
                    zones |= zq.hit(la, cb);
                }
            }
            gap |= q.refs.is_some_and(|rq| rq.track(la, ca, cb, step) > 0);
        } else {
            if let Some(zq) = &q.zone {
                if zq.price(lb, ca, p.orth) > 0 {
                    zones |= zq.hit(lb, ca);
                }
            }
            gap |= q.refs.is_some_and(|rq| rq.m & REF_GAP != 0 && rq.r.gap[lb * n + ca] && rq.r.gap_entry > 0);
        }
    }
    let mut wide = bounds;
    if let Some(zq) = &q.zone {
        for zi in bits(zones) {
            if let Some(b) = zq.z.boxes[zi] {
                wide = join(Some(wide), grow(b, margin, nx, ny));
            }
        }
    }
    if let Some(b) = q.refs.and_then(|rq| rq.r.gap_box).filter(|_| gap) {
        wide = join(Some(wide), grow(b, margin, nx, ny));
    }
    (wide != bounds).then_some(wide)
}

fn add(g: i64, cost: i128) -> Result<i64, TooLarge> {
    let sum = i128::from(g) + cost;
    if sum > i128::from(MAX_COST) {
        return Err(TooLarge);
    }
    Ok(sum as i64)
}

// ------------------------------------------------------------------ nets

/// `(connection pin, result)` of one net, in connection order.
type Conns = Vec<(usize, Found)>;

/// Cells `(x0, x1, y0, y1)`, ends included.
type Area = (usize, usize, usize, usize);

/// The cells a net's centre lines and vias use and the cells its halo covers, as indices of the occupancy.
struct Print {
    used: Vec<usize>,
    stamp: Vec<usize>,
}

/// What the large-neighbourhood search did (`end`: 0 not run, 1 stall, 2 units, 3 empty, 4 max steps).
#[derive(Default)]
struct LnsStats {
    steps: i64,
    accepts: i64,
    lateral: i64,
    refused: i64,
    end: i64,
    best_step: i64,
}

struct Router<'a> {
    input: &'a Input<'a>,
    grid: Grid<'a>,
    p: Params,
    pres: i64,
    occ: Vec<u16>,
    hist: Vec<i64>,
    used_total: i64,
    /// The stage whose units the searches spend.
    stage: Stage,
    memory: Memory,
    queue: Queue,
    via_block: Vec<bool>,
    /// Scratch bitmap over the occupancy, all false between uses.
    seen: Vec<bool>,
    zones: Option<&'a Zones>,
    /// The `REFS` section, if the call has one.
    refs: Option<&'a Refs>,
    /// Per net with a wall: its access states (sorted), which its walls never close.
    exempt: Vec<Vec<u32>>,
    /// Reachability under the walls (scratch, and per net the labels of its access states).
    reach: Reach,
    /// Per net its yield factor in thousandths (`NET_YIELD`); `None` without the section.
    yields: Option<&'a [i64]>,
    /// Per net: it gave way in negotiation, so its walls are prices for the rest of the call.
    lifted: Vec<bool>,
    /// Per net, the negotiation iterations in a row whose overuse its route holds on or next to a cell walled
    /// for it (walled nets that may give way and have not; 0 for every other net).
    near_wall: Vec<i64>,
    /// The largest yield factor of the call (1000 without the section): the yield-scaled present cost divides by it.
    top: i64,
    /// Per pin: its connection's walled search with occupancy as a cost (negotiation, the LNS's wished routes)
    /// ended on its cap in this call, so its later searches go straight to the relaxed retry.
    capped_at: Vec<bool>,
}

impl<'a> Router<'a> {
    fn new(input: &'a Input<'a>, p: Params, zones: Option<&'a Zones>, yields: Option<&'a [i64]>) -> Self {
        let n = input.nx * input.ny;
        let per_class = (input.nl + 1) * n;
        let cells = input.nk * per_class;
        let n_nets = input.net_meta.len() / 4;
        let mut exempt = vec![Vec::new(); n_nets];
        if let Some(z) = zones {
            for (net, own) in exempt.iter_mut().enumerate() {
                if z.nets[net].wall_in | z.nets[net].wall_gate == 0 {
                    continue;
                }
                let (a, b) = (input.net_ptr[net] as usize, input.net_ptr[net + 1] as usize);
                let (r0, r1) = (input.pin_ptr[a] as usize, input.pin_ptr[b] as usize);
                let rows = input.access[3 * r0..3 * r1].chunks_exact(3);
                own.extend(rows.map(|r| (r[0] as usize * n + r[1] as usize) as u32));
                own.sort_unstable();
                own.dedup();
            }
        }
        Router {
            zones,
            refs: None,
            exempt,
            input,
            grid: Grid {
                nx: input.nx,
                ny: input.ny,
                nl: input.nl,
                blk: input.blk,
                via_ok: input.via_ok,
                layer_mult: input.layer_mult,
            },
            pres: p.pres0,
            p,
            occ: input.occ_init[..cells].to_vec(),
            hist: vec![0; per_class],
            used_total: 0,
            stage: Budget::new(-1).split(1000),
            memory: Memory::new(input.nl * n * 9),
            queue: BinaryHeap::new(),
            via_block: vec![false; n],
            seen: vec![false; cells],
            reach: Reach::default(),
            yields,
            lifted: vec![false; n_nets],
            near_wall: vec![0; n_nets],
            top: yields.and_then(|y| y.iter().copied().max()).unwrap_or(1000),
            capped_at: vec![false; input.pin_ptr.len()],
        }
    }

    /// The present cost of a net's searches (the yield-scaled present cost): `pres * yield_permille / top`, one floor, so the nets of the
    /// largest factor pay `pres` as without the section and the others less.
    fn pres_of(&self, net: usize) -> i64 {
        self.yields.map_or(self.pres, |y| self.pres * y[net] / self.top)
    }

    /// The cell `c` (`layer * n + cell`, the via plane for a via) or a 4-neighbour on its layer (every track
    /// layer for a via) is walled for `net`.
    fn touches(&self, z: &Zones, net: usize, c: usize) -> bool {
        let (nx, ny, nl) = (self.input.nx, self.input.ny, self.input.nl);
        let n = nx * ny;
        let (layer, cell) = (c / n, c % n);
        let (x0, y0) = ((cell % nx) as i64, (cell / nx) as i64);
        let q = ZoneQ::of(z, net, &self.exempt[net]);
        let mut near = vec![cell];
        for (dx, dy) in [(1, 0), (-1, 0), (0, 1), (0, -1)] {
            let (x, y) = (x0 + dx, y0 + dy);
            if x >= 0 && x < nx as i64 && y >= 0 && y < ny as i64 {
                near.push(y as usize * nx + x as usize);
            }
        }
        let mut layers = if layer == nl { 0..nl } else { layer..layer + 1 };
        layers.any(|l| near.iter().any(|&c2| q.walled(l, c2, (l * n + c2) as u32)))
    }

    /// After a negotiation iteration with overuse `now` (sorted): the count of `near_wall` of each walled net
    /// that may give way and has not grows by one when its route holds a cell of `now` on or next to its wall,
    /// else it is 0.
    fn count_near_wall(&mut self, now: &[usize], prints: &[Option<Print>], y: &[i64]) {
        let Some(z) = self.zones else { return };
        let per_class = self.hist.len();
        for net in 0..self.near_wall.len() {
            let m = &z.nets[net];
            let near = match &prints[net] {
                Some(print) if m.wall_in | m.wall_gate != 0 && !self.lifted[net] && y[net] >= YIELD_KEEPS => print
                    .used
                    .iter()
                    .map(|&i| i % per_class)
                    .any(|c| now.binary_search(&c).is_ok() && self.touches(z, net, c)),
                _ => false,
            };
            self.near_wall[net] = if near { self.near_wall[net] + 1 } else { 0 };
        }
    }

    fn offsets(&self, family: usize, a: usize, b: usize, d: u8) -> &'a [i32] {
        let nk = self.input.nk;
        let at = (((family * nk + a) * nk + b) * 9 + usize::from(d)) * 2;
        let start = self.input.stencil_idx[at] as usize;
        let count = self.input.stencil_idx[at + 1] as usize;
        &self.input.stencil_off[2 * start..2 * (start + count)]
    }

    fn pin_access(&self, pin: usize) -> BTreeMap<u32, i64> {
        let n = self.input.nx * self.input.ny;
        let (a, b) = (self.input.pin_ptr[pin] as usize, self.input.pin_ptr[pin + 1] as usize);
        let mut out = BTreeMap::new();
        for row in self.input.access[3 * a..3 * b].chunks_exact(3) {
            let s = (row[0] as usize * n + row[1] as usize) as u32;
            let g0 = out.entry(s).or_insert(row[2]);
            *g0 = row[2].min(*g0);
        }
        out
    }

    /// The connections of one net: each pin to the tree so far, or each pin down to a pour layer.
    fn route_net(&mut self, net: usize, legal: bool) -> Result<Conns, TooLarge> {
        let (nx, ny) = (self.input.nx, self.input.ny);
        let n = nx * ny;
        let meta = &self.input.net_meta[4 * net..4 * net + 4];
        let (k, pour) = (meta[0] as usize, meta[2]);
        // an owner outside u32 matches no cell of the grid
        let owner = u32::try_from(meta[1]).unwrap_or(0);
        let pins = self.input.net_ptr[net] as usize..self.input.net_ptr[net + 1] as usize;
        let halo: Vec<(i64, i64)> = self
            .offsets(VV, k, k, NO_DIR)
            .chunks_exact(2)
            .map(|o| (i64::from(o[0]), i64::from(o[1])))
            .filter(|&o| o != (0, 0))
            .collect();
        self.via_block.fill(false);
        let mut tree = BTreeMap::new();
        let empty = BTreeMap::new();
        let mut out = Vec::new();
        let lifted = self.lifted[net];
        let zone = self.zones.map(|z| {
            let q = ZoneQ::of(z, net, &self.exempt[net]);
            if lifted { q.relaxed() } else { q }
        });
        let pres = self.pres_of(net);
        let mut first = pins.start;
        if pour == 0 && !pins.is_empty() {
            tree = self.pin_access(pins.start);
            first += 1;
        }
        // a trace net with walls: is a target reachable with them closed? Stage 1 reads the component labels
        // while the tree holds no walled state (`tree_labels`), otherwise one flood serves the net's connections
        let walled = zone.filter(|z| z.has_walls() && pour == 0);
        let mut tree_labels: Option<std::collections::BTreeSet<u32>> = None;
        if let Some(zq) = walled.filter(|_| !legal) {
            let own = &self.exempt[net];
            let labels =
                self.reach.labels_of(&self.grid, &self.occ, net, self.exempt.len(), k, owner, &zq, own);
            let label = |s: &u32| own.binary_search(s).ok().map(|i| labels[i]);
            tree_labels = Some(tree.keys().filter_map(label).collect());
        }
        let mut flooding = false;
        for pin in first..pins.end {
            let goal = self.pin_access(pin);
            let budget = self.stage.left();
            let (sources, targets) = if pour != 0 { (&goal, &empty) } else { (&tree, &goal) };
            let mut reach = true;
            if let Some(zq) = walled.filter(|_| !sources.is_empty() && !targets.is_empty()) {
                if let Some(have) = &tree_labels {
                    let (own, labels) = (&self.exempt[net], self.reach.labels[net].as_deref().unwrap_or_default());
                    reach = targets.keys().any(|t| own.binary_search(t).is_ok_and(|i| have.contains(&labels[i])));
                } else {
                    if !flooding {
                        self.reach.begin(self.input.nl * n);
                        flooding = true;
                    }
                    reach = self.reach.flood(&self.grid, &self.occ, k, owner, legal, &zq, sources, targets);
                }
            }
            // a connection whose walled search ended on its cap earlier in the call skips it (heuristic: history
            // and the present cost only rise over the iterations, so it would most likely end there again)
            let skip = !legal && walled.is_some() && self.capped_at[pin];
            let mut query = Query {
                k,
                owner,
                sources,
                targets,
                pour_mask: pour,
                via_block: &self.via_block,
                legal,
                budget,
                cap: self.p.exp_search,
                bounds: (0, 0, 0, 0),
                zone,
                refs: self.refs.and_then(|r| RefQ::of(r, net)),
            };
            let mut found = search(
                &self.grid,
                &self.p,
                pres,
                &self.occ,
                &self.hist,
                &mut query,
                &mut self.memory,
                &mut self.queue,
                reach && !skip,
            )?;
            if skip && reach {
                found.capped = true;
            }
            if !legal && found.capped {
                self.capped_at[pin] = true;
            }
            self.used_total += found.used;
            // a search never uses more than the stage has left
            let fits = self.stage.spend(found.used);
            debug_assert!(fits);
            if found.status == ROUTED {
                for w in found.path.windows(2) {
                    let (a, b) = (w[0] as usize, w[1] as usize);
                    if a / n != b / n {
                        let (y, x) = ((a % n / nx) as i64, (a % n % nx) as i64);
                        for &(dx, dy) in &halo {
                            if (0..nx as i64).contains(&(x + dx)) && (0..ny as i64).contains(&(y + dy)) {
                                self.via_block[((y + dy) * nx as i64 + x + dx) as usize] = true;
                            }
                        }
                    }
                }
                if pour == 0 {
                    for &s in &found.path {
                        tree.insert(s, 0);
                    }
                    for (&s, &g0) in &goal {
                        let at = tree.entry(s).or_insert(g0);
                        *at = g0.min(*at);
                    }
                }
                if let (Some(have), Some(zq)) = (&mut tree_labels, walled) {
                    if found.path.iter().any(|&s| zq.walled(s as usize / n, s as usize % n, s)) {
                        // a relaxed path: its far side is in components no access state names
                        tree_labels = None;
                    } else {
                        let (own, labels) = (&self.exempt[net], self.reach.labels[net].as_deref().unwrap_or_default());
                        have.extend(goal.keys().filter_map(|s| own.binary_search(s).ok().map(|i| labels[i])));
                    }
                }
            }
            out.push((pin, found));
        }
        Ok(out)
    }

    fn footprint(&mut self, net: usize, conns: &Conns) -> Print {
        let (nx, ny, nl) = (self.input.nx, self.input.ny, self.input.nl);
        let n = nx * ny;
        let k = self.input.net_meta[4 * net] as usize;
        let mut used = Vec::new();
        let mut moves: Vec<(usize, u8, usize)> = Vec::new();
        let mut vias: Vec<usize> = Vec::new();
        for (_, found) in conns {
            for &s in &found.path {
                let s = s as usize;
                used.push((k * (nl + 1) + s / n) * n + s % n);
            }
            for w in found.path.windows(2) {
                let (la, ca) = (w[0] as usize / n, w[0] as usize % n);
                let (lb, cb) = (w[1] as usize / n, w[1] as usize % n);
                if la != lb {
                    vias.push(ca);
                    used.push((k * (nl + 1) + nl) * n + ca);
                } else {
                    let step = ((cb % nx) as i64 - (ca % nx) as i64, (cb / nx) as i64 - (ca / nx) as i64);
                    // a path has only unit moves between cells of one layer
                    if let Some(d) = DIRS.iter().position(|&v| v == step) {
                        moves.push((la, d as u8, ca));
                    }
                }
            }
        }
        used.sort_unstable();
        used.dedup();
        moves.sort_unstable();
        moves.dedup();
        vias.sort_unstable();
        vias.dedup();

        let mut stamp = Vec::new();
        let mut seen = std::mem::take(&mut self.seen);
        let mut cover = |cell: usize, class: usize, layer: usize, at: &[i32]| {
            let (x, y) = ((cell % nx) as i64, (cell / nx) as i64);
            let base = (class * (nl + 1) + layer) * n;
            for o in at.chunks_exact(2) {
                let (xs, ys) = (x + i64::from(o[0]), y + i64::from(o[1]));
                if xs >= 0 && xs < nx as i64 && ys >= 0 && ys < ny as i64 {
                    let i = base + ys as usize * nx + xs as usize;
                    if !seen[i] {
                        seen[i] = true;
                        stamp.push(i);
                    }
                }
            }
        };
        for other in 0..self.input.nk {
            for &(layer, d, cell) in &moves {
                cover(cell, other, layer, self.offsets(TT, k, other, d));
                cover(cell, other, nl, self.offsets(TV, k, other, d));
            }
            for &cell in &vias {
                for layer in 0..nl {
                    cover(cell, other, layer, self.offsets(VT, k, other, NO_DIR));
                }
                cover(cell, other, nl, self.offsets(VV, k, other, NO_DIR));
            }
        }
        for &i in &stamp {
            seen[i] = false;
        }
        self.seen = seen;
        Print { used, stamp }
    }

    /// Selective rip-up (calls with ZONES only): in a negotiation iteration a
    /// net keeps its route without a search when it has been searched before, every connection is routed, it
    /// (none by a relaxed retry that a walled search's cap set off: that net is searched again), it
    /// has not given way since, no cell of its centre lines is covered by another net's halo now, and no search
    /// since its own freed a cell (a cell of an old halo that the new one does not cover) inside the union of
    /// the boxes its connections were searched in. Costs only rise elsewhere (history, present cost, others'
    /// halos), so a search of that net would find a route of the same cost in the same boxes.
    fn keeps(
        &mut self,
        net: usize,
        conns: &Conns,
        print: &Option<Print>,
        at: u64,
        lifted_at: bool,
        freed: &[(u64, Area)],
    ) -> bool {
        let Some(print) = print else { return false };
        if at == 0 || self.lifted[net] != lifted_at || conns.iter().any(|(_, f)| f.status != ROUTED || f.capped) {
            return false;
        }
        let mut area: Option<Area> = None;
        for (_, f) in conns {
            let b = f.bounds;
            area = Some(area.map_or(b, |a| (a.0.min(b.0), a.1.max(b.1), a.2.min(b.2), a.3.max(b.3))));
        }
        if let Some(a) = area {
            let hit = |b: &Area| b.0 <= a.1 && a.0 <= b.1 && b.2 <= a.3 && a.2 <= b.3;
            if freed.iter().rev().take_while(|(when, _)| *when > at).any(|(_, b)| hit(b)) {
                return false;
            }
        }
        for &i in &print.stamp {
            self.seen[i] = true;
        }
        let crowded = print.used.iter().any(|&i| i64::from(self.occ[i]) - i64::from(self.seen[i]) > 0);
        for &i in &print.stamp {
            self.seen[i] = false;
        }
        !crowded
    }

    /// The box `(x0, x1, y0, y1)` of the cells of `old`'s halo that `fresh`'s does not cover, if any.
    fn freed_area(&mut self, old: &Print, fresh: &Print) -> Option<Area> {
        let (nx, n) = (self.input.nx, self.input.nx * self.input.ny);
        for &i in &fresh.stamp {
            self.seen[i] = true;
        }
        let mut area: Option<Area> = None;
        for &i in old.stamp.iter().filter(|&&i| !self.seen[i]) {
            let (x, y) = (i % n % nx, i % n / nx);
            area = Some(area.map_or((x, x, y, y), |a| (a.0.min(x), a.1.max(x), a.2.min(y), a.3.max(y))));
        }
        for &i in &fresh.stamp {
            self.seen[i] = false;
        }
        area
    }

    /// Cells (layer and cell, whatever the class) on some net's centre line that another net's halo covers.
    fn overused(&mut self, prints: &[Option<Print>]) -> Vec<usize> {
        let per_class = self.hist.len();
        let mut over = Vec::new();
        let mut marked = vec![false; per_class];
        for &net in self.input.order {
            let Some(mine) = &prints[net as usize] else { continue };
            for &i in &mine.stamp {
                self.seen[i] = true;
            }
            for &i in &mine.used {
                if i64::from(self.occ[i]) - i64::from(self.seen[i]) > 0 && !marked[i % per_class] {
                    marked[i % per_class] = true;
                    over.push(i % per_class);
                }
            }
            for &i in &mine.stamp {
                self.seen[i] = false;
            }
        }
        over
    }

    /// When negotiation has stalled (see the Python reference's module text): among the walled nets that have
    /// not given way and whose `near_wall` count is above `YIELD_STALL`, the one with the largest factor gives way
    /// (on a tie the last in the input order): its walls become prices for the rest of the call
    /// (`Some(true)`). With none: `Some(false)` when every overused cell lies on the centre line of a walled net
    /// that never gives way and no net that gave way holds one, so negotiation stops; `None` otherwise, it runs
    /// on (until the stall stop: `YIELD_STOP` iterations at the capped present cost without a smaller overused
    /// set or a give-way, while no walled net that may give way has a `near_wall` count in 1..=`YIELD_STALL`).
    fn give_way(&mut self, over: &[usize], prints: &[Option<Print>], y: &[i64]) -> Option<bool> {
        let z = self.zones?;
        let per_class = self.hist.len();
        let mut sorted_over = over.to_vec();
        sorted_over.sort_unstable();
        let (mut moving, mut pick) = (false, None::<usize>);
        let mut covered: Vec<usize> = Vec::new();
        for &net in self.input.order {
            let net = net as usize;
            let m = &z.nets[net];
            if m.wall_in | m.wall_gate == 0 {
                continue;
            }
            let Some(print) = &prints[net] else { continue };
            let held: Vec<usize> =
                print.used.iter().map(|&i| i % per_class).filter(|c| sorted_over.binary_search(c).is_ok()).collect();
            if held.is_empty() {
                continue;
            }
            if self.lifted[net] {
                moving = true;
                continue;
            }
            if y[net] < YIELD_KEEPS {
                covered.extend(held);
                continue;
            }
            if pick.is_none_or(|p| y[net] >= y[p]) && self.near_wall[net] > YIELD_STALL {
                pick = Some(net);
            }
        }
        if let Some(net) = pick {
            self.lifted[net] = true;
            return Some(true);
        }
        covered.sort_unstable();
        covered.dedup();
        (!moving && covered.len() == sorted_over.len()).then_some(false)
    }

    /// The legal pass in `order`: a net not in `again` keeps its route when no net before it has a cell of it.
    fn legal_pass(
        &mut self,
        order: &[usize],
        again: &[usize],
        results: &mut [Conns],
        prints: &mut [Option<Print>],
    ) -> Result<(), TooLarge> {
        let cells = self.seen.len();
        self.occ.copy_from_slice(&self.input.occ_init[..cells]);
        for &net in order {
            let keep = !again.contains(&net)
                && prints[net].as_ref().is_some_and(|m| m.used.iter().all(|&i| self.occ[i] == 0));
            if !keep {
                results[net] = self.route_net(net, true)?;
                prints[net] = Some(self.footprint(net, &results[net]));
            }
            for &i in &prints[net].as_ref().expect("every net has a print here").stamp {
                self.occ[i] = self.occ[i].wrapping_add(1);
            }
        }
        Ok(())
    }

    /// The key of one net: its open connections, the reported zone cost in `soft` (`zone_soft`) and the
    /// tie-break (the base step costs along its routed paths); no HARD or shape terms yet.
    fn net_key(&self, net: usize, conns: &Conns) -> Key {
        let (nx, n) = (self.input.nx, self.input.nx * self.input.ny);
        let (mut open, mut tie) = (0, 0);
        for (_, found) in conns {
            if found.status != ROUTED {
                open += 1;
                continue;
            }
            for w in found.path.windows(2) {
                let (a, b) = (w[0] as usize, w[1] as usize);
                tie += if a / n != b / n {
                    self.p.via
                } else {
                    let (dx, dy) = ((b % n % nx) as i64 - (a % n % nx) as i64, (b % n / nx) as i64 - (a % n / nx) as i64);
                    if dx == 0 || dy == 0 { self.p.orth } else { self.p.diag }
                };
            }
        }
        Key { open, soft: self.zone_soft(net, conns) + self.ref_soft(net, conns), tie, ..Key::default() }
    }

    /// The reference part of a net's `soft`: RET-PATH's cost of each run of a routed path over gap cells, plus
    /// per judged via the cost of its cell (RET-VIA); capped at `LIM`. A run ends at the path's ends and at its
    /// vias. A run between two cells of one island, or one that reaches an end, is a void: `w * len / min_void`
    /// from `min_void` on, else 0; between two islands a split or slot: `w + w * len / min_void`. `len` counts
    /// the gap steps whose cell lies beyond `escape` of the path's ends and vias; a run with none costs 0.
    fn ref_soft(&self, net: usize, conns: &Conns) -> i64 {
        let Some(r) = self.refs else { return 0 };
        let m = r.nets[net];
        if m == 0 {
            return 0;
        }
        let (nx, n) = (self.input.nx, self.input.nx * self.input.ny);
        let lim = crate::score::LIM;
        let mut total = 0i64;
        let close = |steps: i64, void: bool| -> i64 {
            if steps == 0 {
                return 0;
            }
            let Some(len) = f10([steps], r.pitch) else { return lim };
            let part = f3(r.gap_w, len, 0, r.min_void).unwrap_or(lim);
            if void {
                if len >= r.min_void { part } else { 0 }
            } else {
                r.gap_w.saturating_add(part)
            }
        };
        for (_, found) in conns {
            let path = &found.path;
            if path.is_empty() {
                continue;
            }
            let mut stops: Vec<usize> = vec![path[0] as usize % n, path[path.len() - 1] as usize % n];
            for w in path.windows(2) {
                if w[0] as usize / n != w[1] as usize / n {
                    stops.push(w[0] as usize % n);
                }
            }
            let e2 = i128::from(r.escape) * i128::from(r.escape);
            let near = |c: usize| {
                stops.iter().any(|&t| {
                    let dx = i128::from((c % nx) as i64 - (t % nx) as i64) * i128::from(r.pitch);
                    let dy = i128::from((c / nx) as i64 - (t / nx) as i64) * i128::from(r.pitch);
                    dx * dx + dy * dy <= e2
                })
            };
            let gap_on = m & REF_GAP != 0;
            // the open run: (island before it, 0 for a path end or a via; counted steps)
            let mut run: Option<(i64, i64)> = (gap_on && r.gap[path[0] as usize]).then_some((0, 0));
            for w in path.windows(2) {
                let (a, b) = (w[0] as usize, w[1] as usize);
                if a / n != b / n {
                    if let Some((_, steps)) = run.take() {
                        total = total.saturating_add(close(steps, true));
                    }
                    if gap_on && r.gap[b] {
                        run = Some((0, 0));
                    }
                    if m & REF_VIA != 0 && r.vpair[a / n] >> (b / n) & 1 != 0 {
                        total = total.saturating_add(r.field[a % n]);
                    }
                } else if gap_on && r.gap[b] {
                    let (ca, cb) = (a % n, b % n);
                    let step = if ca % nx != cb % nx && ca / nx != cb / nx { self.p.diag } else { self.p.orth };
                    let open = run.get_or_insert((r.island[a], 0));
                    if !near(cb) {
                        open.1 += step;
                    }
                } else if let Some((before, steps)) = run.take() {
                    let after = r.island[b];
                    total = total.saturating_add(close(steps, before == 0 || after == 0 || before == after));
                }
            }
            if let Some((_, steps)) = run.take() {
                total = total.saturating_add(close(steps, true));
            }
        }
        total.min(lim)
    }

    /// The zone part of a net's `soft`: per zone the net is foreign to, the
    /// inside cost of its routed moves into the zone's interior (a body zone: its rule cost), or, while a connection
    /// is open, the cost of its pad tree; per zone it crosses, the crossing cost on the places where its routed paths, read as
    /// one copper, cross the outline outside the windows (nothing while open). Each pair is capped at
    /// `PAIR_CAP`, the net's sum at `NET_ZONE_CAP`.
    fn zone_soft(&self, net: usize, conns: &Conns) -> i64 {
        let Some(z) = self.zones else { return 0 };
        let m = &z.nets[net];
        let (foreign, crossing) = (m.wall_in | m.price_in, m.wall_gate | m.price_gate);
        if foreign | crossing == 0 {
            return 0;
        }
        if conns.iter().any(|(_, f)| f.status != ROUTED) {
            return bits(foreign).map(|zi| m.mst[zi]).fold(0i64, i64::saturating_add).min(NET_ZONE_CAP);
        }
        let (nx, n) = (self.input.nx, self.input.nx * self.input.ny);
        let mut inside = [0i64; MAX_ZONES];
        let mut cross = [0i64; MAX_ZONES];
        for (_, found) in conns {
            for w in found.path.windows(2) {
                let (a, b) = (w[0] as usize, w[1] as usize);
                if a / n != b / n {
                    continue;
                }
                let (lm, ca, cb) = (z.lmask[a / n], a % n, b % n);
                let diagonal = ca % nx != cb % nx && ca / nx != cb / nx;
                let step = if diagonal { self.p.diag } else { self.p.orth };
                for zi in bits(z.zin[cb] & foreign & lm) {
                    inside[zi] += step;
                }
            }
        }
        let paths: Vec<&[u32]> = conns.iter().map(|(_, f)| f.path.as_slice()).collect();
        for zi in bits(crossing) {
            cross[zi] = crossings(z, zi, &paths, nx, n, self.p.orth, self.p.diag);
        }
        let mut soft = 0i64;
        for zi in bits(foreign) {
            let c = z.zone[zi];
            let x = f10([inside[zi]], z.pitch);
            let cost = x.and_then(|x| if c.body { f3(c.w, x, c.min, c.l0) } else { f13(c.w, x, c.min, c.l0) });
            soft = soft.saturating_add(cost.unwrap_or(PAIR_CAP).min(PAIR_CAP));
        }
        for zi in bits(crossing) {
            let c = z.zone[zi];
            soft = soft.saturating_add(f14(c.w_cross, cross[zi], c.limit).unwrap_or(PAIR_CAP).min(PAIR_CAP));
        }
        soft.min(NET_ZONE_CAP)
    }

    /// The routing key of the final routes: the sum of the per-net keys.
    fn key_of(&self, results: &[Conns]) -> Key {
        results.iter().enumerate().fold(Key::default(), |key, (net, conns)| key + self.net_key(net, conns))
    }

    /// Routed connections whose path moves into a cell walled for its net (only a relaxed search makes one).
    fn zone_relaxed(&self, results: &[Conns]) -> i64 {
        let Some(z) = self.zones else { return 0 };
        let n = self.input.nx * self.input.ny;
        let mut count = 0;
        for (net, conns) in results.iter().enumerate() {
            let zq = ZoneQ::of(z, net, &self.exempt[net]);
            if !zq.has_walls() {
                continue;
            }
            for (_, found) in conns {
                let entered = found.path.iter().skip(1).any(|&s| zq.walled(s as usize / n, s as usize % n, s));
                if found.status == ROUTED && entered {
                    count += 1;
                }
            }
        }
        count
    }

    /// Stamps every net's print into a fresh occupancy, in `order` (the start of a warm run).
    fn stamp_all(&mut self, order: &[usize], prints: &[Option<Print>]) {
        let cells = self.seen.len();
        self.occ.copy_from_slice(&self.input.occ_init[..cells]);
        for &net in order {
            for &i in &prints[net].as_ref().expect("every net has a print here").stamp {
                self.occ[i] = self.occ[i].wrapping_add(1);
            }
        }
    }

    fn unstamp(&mut self, print: &Print) {
        for &i in &print.stamp {
            self.occ[i] = self.occ[i].wrapping_sub(1);
        }
    }

    fn restamp(&mut self, print: &Print) {
        for &i in &print.stamp {
            self.occ[i] = self.occ[i].wrapping_add(1);
        }
    }

    /// The large-neighbourhood search: blames an open (or exact-check refused)
    /// net, rips it with the nets in its way and one random net, reroutes them legally and keeps the result
    /// when the key does not get worse. The best routes seen are put back at the end. The Python twin is
    /// `solver/route/lns.py`; the random draws (the extra net, the accept test) happen in the same order.
    fn lns(
        &mut self,
        order: &[usize],
        force: &[usize],
        results: &mut [Conns],
        prints: &mut [Option<Print>],
    ) -> Result<LnsStats, TooLarge> {
        let mut stats = LnsStats::default();
        let mut rng = Rng::new(i128::from(self.p.seed));
        let pos: Vec<usize> = {
            let mut v = vec![0; order.len()];
            for (at, &net) in order.iter().enumerate() {
                v[net] = at;
            }
            v
        };
        let mut force: Vec<usize> = force.to_vec();
        force.sort_by_key(|&net| pos[net]);
        // a forced net counts as open until it is rerouted: its connections (at least 1) go into `open`
        let mut tainted = vec![false; results.len()];
        for &net in &force {
            tainted[net] = true;
        }
        let taint = |net: usize, conns: &Conns, t: &[bool]| if t[net] { conns.len().max(1) as i64 } else { 0 };
        // the per-net keys (all six fields), a forced net's taint in its `open`
        let mut keys: Vec<Key> = results
            .iter()
            .enumerate()
            .map(|(net, c)| {
                let k = self.net_key(net, c);
                Key { open: k.open + taint(net, c, &tainted), ..k }
            })
            .collect();
        let mut cur = keys.iter().fold(Key::default(), |a, &k| a + k);
        let mut best_key = cur;
        let mut best: Vec<Conns> = results.to_vec();
        let (mut temp, mut cursor, mut stall) = (self.p.lns_t0, 0usize, 0i64);
        let is_open = |c: &Conns| c.iter().any(|(_, f)| f.status != ROUTED);
        loop {
            if stats.steps >= self.p.lns_max_steps {
                stats.end = 4;
                break;
            }
            if self.stage.exhausted() {
                stats.end = 2;
                break;
            }
            let mut blame: Vec<usize> = order.iter().copied().filter(|&net| is_open(&results[net])).collect();
            if let Some(y) = self.yields {
                // the smaller factor is served first, so an open net that never gives way comes before every
                // net that may; equal factors keep plan order (the sort is stable)
                blame.sort_by_key(|&net| y[net]);
            }
            blame.extend(force.iter().copied().filter(|&net| tainted[net] && !is_open(&results[net])));
            if blame.is_empty() {
                stats.end = 3;
                break;
            }
            let target = blame[cursor % blame.len()];
            cursor += 1;
            stats.steps += 1;

            // the conflict set: the nets whose halo covers a cell the open connections of the target wish to use
            let open_at: Vec<usize> =
                results[target].iter().enumerate().filter(|(_, (_, f))| f.status != ROUTED).map(|(at, _)| at).collect();
            let mut conflicts: Vec<(usize, usize, usize)> = Vec::new();
            if !open_at.is_empty() {
                let mine = prints[target].take().expect("every net has a print here");
                self.unstamp(&mine);
                let wished = self.route_net(target, false);
                self.restamp(&mine);
                prints[target] = Some(mine);
                let wished = wished?;
                let wished: Conns = open_at.iter().map(|&at| wished[at].clone()).collect();
                let used = self.footprint(target, &wished).used;
                for &i in &used {
                    self.seen[i] = true;
                }
                for &net in order.iter().filter(|&&net| net != target) {
                    let shared = prints[net].as_ref().map_or(0, |m| m.stamp.iter().filter(|&&i| self.seen[i]).count());
                    if shared > 0 {
                        conflicts.push((shared, pos[net], net));
                    }
                }
                for &i in &used {
                    self.seen[i] = false;
                }
                let y = self.yields;
                // the most shared cells first, then the larger yield factor, then plan order
                conflicts.sort_by_key(|&(shared, at, net)| (Reverse(shared), Reverse(y.map_or(0, |y| y[net])), at));
            }
            let mut ripped = vec![target];
            ripped.extend(conflicts.iter().take(self.p.lns_k as usize - 1).map(|c| c.2));
            let rest: Vec<usize> = order.iter().copied().filter(|net| !ripped.contains(net)).collect();
            if !rest.is_empty() {
                let at = rng.below(rest.len() as u64).map_err(|_| TooLarge)?;
                ripped.push(rest[at as usize]);
            }
            // history on the nearest paths of the target's open connections
            let mut cells: Vec<u32> = results[target]
                .iter()
                .filter(|(_, f)| f.status != ROUTED)
                .flat_map(|(_, f)| f.near_path.iter().copied())
                .collect();
            cells.sort_unstable();
            cells.dedup();
            for s in cells {
                let at = &mut self.hist[s as usize];
                *at = (*at + self.p.hist_add).min(self.p.hist_cap);
            }

            // rip, reroute the target first and the rest in plan order
            ripped[1..].sort_by_key(|&net| pos[net]);
            let mut old: Vec<(usize, Conns, Print)> = Vec::new();
            for &net in &ripped {
                let print = prints[net].take().expect("every net has a print here");
                self.unstamp(&print);
                old.push((net, std::mem::take(&mut results[net]), print));
            }
            for &net in &ripped {
                results[net] = self.route_net(net, true)?;
                let fresh = self.footprint(net, &results[net]);
                self.restamp(&fresh);
                prints[net] = Some(fresh);
            }
            let mut next = cur;
            let mut fresh_keys = Vec::with_capacity(ripped.len());
            for &net in &ripped {
                let k = self.net_key(net, &results[net]);
                next = next + k - keys[net];
                fresh_keys.push(k);
            }
            let accepted = if next < cur {
                true
            } else if (next.open, next.hard_count, next.hard_magnitude)
                == (cur.open, cur.hard_count, cur.hard_magnitude)
            {
                let r = rng.below(1024).map_err(|_| TooLarge)?;
                i128::from(next.soft - cur.soft) * 1024 < i128::from(temp) * i128::from(r)
            } else {
                false
            };
            if accepted {
                // equal on the first four fields (open, HARD, reported cost): a lateral step
                if (next.open, next.hard_count, next.hard_magnitude, next.soft)
                    == (cur.open, cur.hard_count, cur.hard_magnitude, cur.soft)
                {
                    stats.lateral += 1;
                } else {
                    stats.accepts += 1;
                }
                for (&net, k) in ripped.iter().zip(&fresh_keys) {
                    keys[net] = *k;
                    tainted[net] = false;
                }
                let better = gain(&next, &best_key);
                if next < best_key {
                    best = results.to_vec();
                    best_key = next;
                    stats.best_step = stats.steps;
                }
                stall = if better { 0 } else { stall + 1 };
                cur = next;
            } else {
                stats.refused += 1;
                for &net in &ripped {
                    if let Some(print) = prints[net].take() {
                        self.unstamp(&print);
                    }
                }
                for (net, conns, print) in old {
                    self.restamp(&print);
                    results[net] = conns;
                    prints[net] = Some(print);
                }
                stall += 1;
            }
            if cfg!(debug_assertions) {
                // the cached keys equal a full recompute
                let full = results.iter().enumerate().fold(Key::default(), |a, (net, c)| {
                    let k = self.net_key(net, c);
                    a + Key { open: k.open + taint(net, c, &tainted), ..k }
                });
                debug_assert_eq!(full, cur);
            }
            temp = temp * self.p.lns_cool / 16;
            if stall >= self.p.lns_stall {
                stats.end = 1;
                break;
            }
        }
        results.clone_from_slice(&best);
        Ok(stats)
    }

    /// Opens the next stage: a share of what is left; the previous one gives back what it did not spend.
    fn next_stage(&mut self, budget: &mut Budget, permille: i64) {
        budget.give_back(&self.stage);
        self.stage = budget.split(permille);
    }

    fn run(mut self, aux: &Aux) -> Result<Outcome, TooLarge> {
        let input = self.input;
        let n_nets = input.order.len();
        let mut results: Vec<Conns> = (0..n_nets).map(|_| Vec::new()).collect();
        let mut prints: Vec<Option<Print>> = (0..n_nets).map(|_| None).collect();
        let mut iterations_run = 0;
        let mut overused = 0;
        let mut units = [0i64; 3];
        let mut budget = Budget::new(if self.p.exp_total == 0 { -1 } else { self.p.exp_total.max(0) });
        self.stage = budget.split(self.p.share_negotiate);
        let order: Vec<usize> = input.order.iter().map(|&v| v as usize).collect();
        // what the searches selective rip-up skipped spent when they last ran
        let mut units_kept = 0i64;
        if let Some(warm) = &aux.warm {
            // the routes of an earlier round: stamped in order, stages 1 and 2 skipped
            for (net, conns) in warm.iter().enumerate() {
                results[net] = conns
                    .iter()
                    .map(|(pin, status, path)| {
                        (*pin, Found {
                            status: *status,
                            path: path.clone(),
                            nearest: None,
                            used: 0,
                            near_path: Vec::new(),
                            bounds: (0, 0, 0, 0),
                            capped: false,
                            cost: 0,
                        })
                    })
                    .collect();
                prints[net] = Some(self.footprint(net, &results[net]));
            }
            self.stamp_all(&order, &prints);
        } else if self.p.mode == 0 {
            // with NET_YIELD: the smallest overused count so far, the iterations since it (or since the last
            // give-way), and those of them run at the capped present cost
            let (mut least, mut stall, mut at_cap) = (usize::MAX, 0i64, 0i64);
            // with ZONES, selective rip-up: per net the search count at its last search (0: none yet) and
            // whether it had given way then; per search that freed cells, its count and their box
            let selective = self.zones.is_some();
            let (mut searches, mut searched_at, mut lifted_at) = (0u64, vec![0u64; n_nets], vec![false; n_nets]);
            let mut freed: Vec<(u64, Area)> = Vec::new();
            'iterations: for it in 1..=self.p.iterations {
                iterations_run = it;
                for &net in input.order {
                    let net = net as usize;
                    if self.p.stop_negotiate && self.stage.exhausted() {
                        overused = self.overused(&prints).len();
                        break 'iterations;
                    }
                    if selective
                        && self.keeps(net, &results[net], &prints[net], searched_at[net], lifted_at[net], &freed)
                    {
                        let spent: i64 = results[net].iter().map(|(_, f)| f.used).sum();
                        units_kept = units_kept.saturating_add(spent);
                        continue;
                    }
                    let old = prints[net].take();
                    if let Some(old) = &old {
                        for &i in &old.stamp {
                            self.occ[i] = self.occ[i].wrapping_sub(1);
                        }
                    }
                    let before = std::mem::take(&mut results[net]);
                    searches += 1;
                    results[net] = self.route_net(net, false)?;
                    if self.p.stop_negotiate
                        && self.stage.exhausted()
                        && results[net].iter().any(|(_, f)| f.status == BUDGET)
                    {
                        // the share ran out inside this net: it keeps its last complete route, or none
                        results[net] = before;
                        if let Some(old) = old {
                            for &i in &old.stamp {
                                self.occ[i] = self.occ[i].wrapping_add(1);
                            }
                            prints[net] = Some(old);
                        }
                        overused = self.overused(&prints).len();
                        break 'iterations;
                    }
                    let fresh = self.footprint(net, &results[net]);
                    if selective {
                        if let Some(area) = old.as_ref().and_then(|old| self.freed_area(old, &fresh)) {
                            freed.push((searches, area));
                        }
                        (searched_at[net], lifted_at[net]) = (searches, self.lifted[net]);
                    }
                    for &i in &fresh.stamp {
                        self.occ[i] = self.occ[i].wrapping_add(1);
                    }
                    prints[net] = Some(fresh);
                }
                let over = self.overused(&prints);
                overused = over.len();
                if over.is_empty() {
                    break;
                }
                if let (Some(y), Some(_)) = (self.yields, self.zones) {
                    if over.len() < least {
                        (least, stall, at_cap) = (over.len(), 0, 0);
                    } else {
                        stall += 1;
                        if self.pres >= self.p.pres_cap {
                            at_cap += 1;
                        }
                    }
                    let mut now = over.clone();
                    now.sort_unstable();
                    self.count_near_wall(&now, &prints, y);
                    if stall >= YIELD_STALL {
                        match self.give_way(&over, &prints, y) {
                            Some(true) => {
                                (least, stall, at_cap) = (over.len(), 0, 0);
                            }
                            Some(false) => break,
                            // the stall stop: not while a walled net that may give way is counting towards it
                            // (`count_near_wall` counts only those)
                            None if at_cap >= YIELD_STOP
                                && !self.near_wall.iter().any(|k| (1..=YIELD_STALL).contains(k)) =>
                            {
                                break
                            }
                            None => {}
                        }
                    }
                }
                for c in over {
                    self.hist[c] = (self.hist[c] + self.p.hist_add).min(self.p.hist_cap);
                }
                self.pres = (self.pres * self.p.growth / 1000).min(self.p.pres_cap);
            }
        }
        units[0] = self.stage.used();

        self.next_stage(&mut budget, self.p.share_legal);
        let mut order = order;
        if aux.warm.is_none() {
            self.legal_pass(&order, &[], &mut results, &mut prints)?;
        }
        units[1] = self.stage.used();

        self.next_stage(&mut budget, self.p.share_ripup);
        // an unlimited run still bounds the LNS: r / 1000 of what stages 1 and 2 spent (warm rounds spent none),
        // counted with the searches selective rip-up skipped, so the cap does not shrink with the units it saves
        let base = units[0].saturating_add(units_kept).saturating_add(units[1]);
        if self.p.mode == 0 && self.p.lns && aux.warm.is_none() && self.p.lns_cap > 0 && base > 0 {
            self.stage.cap_unlimited(i128::from(base) * i128::from(self.p.lns_cap) / 1000);
        }
        let open = |r: &[Conns]| r.iter().flatten().filter(|(_, f)| f.status != ROUTED).count();
        let mut best_open = open(&results);
        let mut best = results.clone();
        let mut lns = LnsStats::default();
        if self.p.mode == 0 && self.p.lns {
            lns = self.lns(&order, &aux.force, &mut results, &mut prints)?;
        } else if self.p.mode == 0 {
            for _ in 0..self.p.rounds {
                if best_open == 0 || self.stage.exhausted() {
                    break;
                }
                let failed: Vec<usize> =
                    order.iter().copied().filter(|&net| results[net].iter().any(|(_, f)| f.status != ROUTED)).collect();
                for &net in &failed {
                    let mut cells: Vec<u32> = results[net]
                        .iter()
                        .filter(|(_, f)| f.status != ROUTED)
                        .flat_map(|(_, f)| f.near_path.iter().copied())
                        .collect();
                    cells.sort_unstable();
                    cells.dedup();
                    for s in cells {
                        let at = &mut self.hist[s as usize];
                        *at = (*at + self.p.hist_add).min(self.p.hist_cap);
                    }
                }
                // failed nets first, the rest after them, each in the old order; with yield factors the nets that
                // never give way come before every net that may (the sort is stable)
                let mut is_failed = vec![false; n_nets];
                for &net in &failed {
                    is_failed[net] = true;
                }
                let yields = self.yields;
                order.sort_by_key(|&net| (yields.is_some_and(|y| y[net] >= YIELD_KEEPS), !is_failed[net]));
                self.legal_pass(&order, &failed, &mut results, &mut prints)?;
                let now = open(&results);
                if now >= best_open {
                    break; // a round that gains nothing ends the rounds
                }
                best_open = now;
                best = results.clone();
            }
            results = best;
        }
        units[2] = self.stage.used();
        let key = self.key_of(&results);
        let zone_relaxed = self.zone_relaxed(&results);
        let yielded = (0..n_nets).filter(|&net| self.lifted[net]).collect();
        Ok(Outcome {
            iterations_run,
            used_total: self.used_total,
            overused: overused as i64,
            units,
            lns,
            zone_relaxed,
            units_kept,
            key,
            term_state: Vec::new(),
            yielded,
            results,
        })
    }
}

/// Words of the unit / LNS block of format 2 at this kernel version: it grows only by words every call writes.
const UNIT_WORDS: i64 = 11;

/// What a run gives back; `encode` writes it as format 1 (the v1 entry) or format 2.
struct Outcome {
    iterations_run: i64,
    used_total: i64,
    overused: i64,
    /// Units spent by the negotiate, legal and rip-up stages; they add up to `used_total`.
    units: [i64; 3],
    lns: LnsStats,
    /// Connections a relaxed search routed through a wall; 0 when the call has no zones.
    zone_relaxed: i64,
    /// Units of the negotiation searches selective rip-up skipped (each what the net's last search spent); 0
    /// without zones.
    units_kept: i64,
    key: Key,
    /// `(term, net, mult_q16)` per G2 multiplier, ascending; empty until terms exist.
    term_state: Vec<[i64; 3]>,
    /// Nets that gave way in negotiation (their walls were prices from then on), ascending.
    yielded: Vec<usize>,
    results: Vec<Conns>,
}

impl Outcome {
    fn encode(&self, n: usize, v2: bool) -> Vec<i64> {
        let n_nets = self.results.len() as i64;
        let mut out;
        if v2 {
            out = vec![2, self.iterations_run, self.used_total, self.overused, n_nets, UNIT_WORDS];
            // units per stage, then the LNS words (steps, accepts, lateral, refused, end, best step), then the
            // relaxed zone connections and the units of the searches selective rip-up skipped (0 without zones)
            out.extend(self.units);
            let l = &self.lns;
            out.extend([l.steps, l.accepts, l.lateral, l.refused, l.end, l.best_step]);
            out.push(self.zone_relaxed);
            out.push(self.units_kept);
            out.push(6);
            out.extend(self.key.words());
            // the term-state block: `(term, net, mult_q16)` triples; no term is built yet
            out.push(self.term_state.len() as i64 * 3);
            out.extend(self.term_state.iter().flatten());
            // the yield block: the nets that gave way, every call writes its length word (0 without NET_YIELD)
            out.push(self.yielded.len() as i64);
            out.extend(self.yielded.iter().map(|&net| net as i64));
        } else {
            out = vec![1, self.iterations_run, self.used_total, self.overused, n_nets];
        }
        for (net, conns) in self.results.iter().enumerate() {
            out.extend([net as i64, conns.len() as i64]);
            for (pin, found) in conns {
                out.extend([*pin as i64, found.status, found.path.len() as i64]);
                for &s in &found.path {
                    out.extend([(s as usize / n) as i64, (s as usize % n) as i64]);
                }
                match found.nearest {
                    Some(s) => out.extend([(s as usize / n) as i64, (s as usize % n) as i64]),
                    None => out.extend([-1, -1]),
                }
            }
        }
        out
    }
}

/// The output stream of `route_grid_py` (format 1), or `None` when the shapes, indices or numbers are not
/// supported.
pub fn route_grid(input: &Input<'_>) -> Option<Vec<i64>> {
    let p = params(input.params, false)?;
    if !valid(input) {
        return None;
    }
    let out = Router::new(input, p, None, None).run(&Aux::default()).ok()?;
    Some(out.encode(input.nx * input.ny, false))
}

/// The output stream of `route_grid2_py` (format 2). `aux` carries the optional sections (warm start, forced
/// nets, zones; anything else is declined).
pub fn route_grid2(input: &Input<'_>, aux: &[i64]) -> Option<Vec<i64>> {
    let p = params(input.params, true)?;
    if !valid(input) {
        return None;
    }
    let mut aux = parse_aux(input, aux)?;
    if let Some(z) = aux.zones.as_mut() {
        window_maps(z, input, p.orth, p.diag);
    }
    let mut router = Router::new(input, p, aux.zones.as_ref(), aux.yields.as_deref());
    router.refs = aux.refs.as_ref();
    let out = router.run(&aux).ok()?;
    Some(out.encode(input.nx * input.ny, true))
}

#[cfg(test)]
mod tests {
    use super::*;

    const PARAMS: [i64; 16] =
        [1000, 1414, 200, 1000, 8000, 500, 1500, 200, 30, 2_000_000, 0, 0, 1_000_000, 1_000_000, 0, 0];

    /// One class on a free grid. Stencils: a track move covers its start cell and the next one on tracks.
    struct Board {
        nx: usize,
        ny: usize,
        nl: usize,
        stencil_off: Vec<i32>,
        stencil_idx: Vec<i64>,
        access: Vec<i64>,
        pin_ptr: Vec<i64>,
        net_ptr: Vec<i64>,
        net_meta: Vec<i64>,
        order: Vec<i64>,
        params: [i64; 16],
    }

    /// Two-pin nets on layer 0, pins as cells.
    fn board(nx: usize, ny: usize, nl: usize, nets: &[(usize, usize)]) -> Board {
        let mut stencil_off = Vec::new();
        let mut stencil_idx = vec![0; 4 * 9 * 2];
        for (d, &(dx, dy)) in DIRS.iter().enumerate() {
            stencil_idx[d * 2] = stencil_off.len() as i64 / 2;
            stencil_idx[d * 2 + 1] = 2;
            stencil_off.extend([0, 0, dx as i32, dy as i32]);
        }
        let mut b = Board {
            nx,
            ny,
            nl,
            stencil_off,
            stencil_idx,
            access: Vec::new(),
            pin_ptr: vec![0],
            net_ptr: vec![0],
            net_meta: Vec::new(),
            order: (0..nets.len() as i64).collect(),
            params: PARAMS,
        };
        for (i, &(a, z)) in nets.iter().enumerate() {
            for cell in [a, z] {
                b.access.extend([0, cell as i64, 0]);
                b.pin_ptr.push(b.access.len() as i64 / 3);
            }
            b.net_ptr.push(b.pin_ptr.len() as i64 - 1);
            b.net_meta.extend([0, i as i64 + 1, 0, 0]);
        }
        b
    }

    fn run(b: &Board) -> Option<Vec<i64>> {
        let n = b.nx * b.ny;
        route_grid(&Input {
            nx: b.nx,
            ny: b.ny,
            nl: b.nl,
            nk: 1,
            blk: &vec![0; b.nl * n],
            via_ok: &vec![0; n],
            layer_mult: &vec![1000; b.nl],
            stencil_off: &b.stencil_off,
            stencil_idx: &b.stencil_idx,
            access: &b.access,
            pin_ptr: &b.pin_ptr,
            net_ptr: &b.net_ptr,
            net_meta: &b.net_meta,
            order: &b.order,
            occ_init: &vec![0; 2 * (b.nl + 1) * n],
            params: &b.params,
        })
    }

    /// `(status, path as (layer, cell))` of the single connection of each net.
    fn paths(out: &[i64]) -> Vec<(i64, Vec<(i64, i64)>)> {
        let mut at = 5;
        (0..out[4])
            .map(|_| {
                let (status, len) = (out[at + 3], out[at + 4] as usize);
                let path = out[at + 5..at + 5 + 2 * len].chunks_exact(2).map(|c| (c[0], c[1])).collect();
                at += 5 + 2 * len + 2;
                (status, path)
            })
            .collect()
    }

    #[test]
    fn heap_pops_by_f_then_h_then_state_then_direction() {
        let mut queue = Queue::new();
        let keys = [(2, 0, 0, 0), (1, 1, 0, 0), (1, 0, 5, 0), (1, 0, 2, 3), (1, 0, 2, 1)];
        queue.extend(keys.map(Reverse));
        let popped: Vec<_> = std::iter::from_fn(|| queue.pop().map(|Reverse(k)| k)).collect();
        assert_eq!(popped, [(1, 0, 2, 1), (1, 0, 2, 3), (1, 0, 5, 0), (1, 1, 0, 0), (2, 0, 0, 0)]);
    }

    #[test]
    fn tie_break_matches_the_reference() {
        // (0, 0) to (4, 2) on 6 x 5: the same path as the Python golden
        let out = run(&board(6, 5, 2, &[(0, 16)])).unwrap();
        assert_eq!(&out[..2], [1, 1]);
        let (status, path) = &paths(&out)[0];
        assert_eq!(*status, ROUTED);
        assert_eq!(path.iter().map(|p| p.1).collect::<Vec<_>>(), [0, 7, 14, 15, 16]);
    }

    #[test]
    fn stencils_are_stamped_once_and_clipped_to_the_grid() {
        let b = board(4, 1, 1, &[(0, 3)]);
        let input = Input {
            nx: 4,
            ny: 1,
            nl: 1,
            nk: 1,
            blk: &[0; 4],
            via_ok: &[0; 4],
            layer_mult: &[1000],
            stencil_off: &b.stencil_off,
            stencil_idx: &b.stencil_idx,
            access: &b.access,
            pin_ptr: &b.pin_ptr,
            net_ptr: &b.net_ptr,
            net_meta: &b.net_meta,
            order: &b.order,
            occ_init: &[0; 16],
            params: &b.params,
        };
        let mut router = Router::new(&input, params(&b.params, false).unwrap(), None, None);
        let conns = router.route_net(0, false).ok().unwrap();
        let mut print = router.footprint(0, &conns);
        print.stamp.sort_unstable();
        assert_eq!(print.used, [0, 1, 2, 3]);
        assert_eq!(print.stamp, [0, 1, 2, 3]);
        assert!(router.seen.iter().all(|&v| !v));
    }

    #[test]
    fn legal_pass_keeps_the_first_net_and_reroutes_the_second() {
        // two nets that cross on one layer, no negotiation: the second one has no way around
        let mut b = board(5, 5, 1, &[(10, 14), (2, 22)]);
        b.params[8] = 0;
        let got = paths(&run(&b).unwrap());
        assert_eq!(got[0].0, ROUTED);
        assert_eq!(got[1].0, NO_PATH);
        // with a second layer it goes under the first
        let mut b = board(5, 5, 2, &[(10, 14), (2, 22)]);
        b.params[11] = 1;
        let got = paths(&run(&b).unwrap());
        assert_eq!((got[0].0, got[1].0), (ROUTED, ROUTED));
        assert!(got[1].1.iter().any(|p| p.0 == 1));
    }

    /// The 32 words of a v2 call with the defaults of the spec.
    fn v2_params(b: &Board) -> Vec<i64> {
        let mut p = b.params.to_vec();
        p.extend([2, 600, 500, 800, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]);
        p
    }

    fn run2(b: &Board, params: &[i64], aux: &[i64]) -> Option<Vec<i64>> {
        let n = b.nx * b.ny;
        route_grid2(
            &Input {
                nx: b.nx,
                ny: b.ny,
                nl: b.nl,
                nk: 1,
                blk: &vec![0; b.nl * n],
                via_ok: &vec![0; n],
                layer_mult: &vec![1000; b.nl],
                stencil_off: &b.stencil_off,
                stencil_idx: &b.stencil_idx,
                access: &b.access,
                pin_ptr: &b.pin_ptr,
                net_ptr: &b.net_ptr,
                net_meta: &b.net_meta,
                order: &b.order,
                occ_init: &vec![0; 2 * (b.nl + 1) * n],
                params,
            },
            aux,
        )
    }

    #[test]
    fn format_two_has_the_v1_nets_after_its_header() {
        let b = board(6, 5, 2, &[(0, 16), (5, 23)]);
        let one = run(&b).unwrap();
        let two = run2(&b, &v2_params(&b), &[]).unwrap();
        assert_eq!((two[0], two[5], two[15], two[16], two[17]), (2, 11, 0, 0, 6), "no zones: nothing relaxed or kept");
        assert_eq!(two[6] + two[7] + two[8], two[2], "units add up to the expansions");
        assert_eq!(&two[key_of(&two).2..], &one[5..]);
        assert_eq!(
            &two[18..26],
            [0, 0, 0, 0, 0, two[23], 0, 0],
            "six key words, then an empty term-state block and an empty yield block"
        );
        assert!(two[23] > 0, "the tie-break counts the routed steps");
    }

    #[test]
    fn v2_declines_what_it_cannot_do() {
        let b = board(4, 4, 1, &[(0, 3)]);
        let ok = v2_params(&b);
        assert!(run2(&b, &ok, &[]).is_some());
        assert!(run2(&b, &ok, &[1, 0]).is_none());
        for (at, v) in [(16, 1), (17, 1001), (20, 2), (22, 0), (27, 1), (28, 1), (29, -1), (29, 10_001), (31, 1)] {
            let mut p = ok.clone();
            p[at] = v;
            assert!(run2(&b, &p, &[]).is_none(), "word {at}");
        }
        assert!(run2(&b, &ok[..16], &[]).is_none());
    }

    /// A `ZONES` section of one zone on layer 0 (mode, interior runs, gate runs, cost words) and per net its
    /// masks and pad-tree cost.
    fn zone_section(
        mode: i64,
        inside: &[(i64, i64)],
        gate: &[(i64, i64)],
        cost: [i64; 6],
        nets: &[[i64; 5]],
    ) -> Vec<i64> {
        let mut body = vec![1, mode, 8000, 100_000, 1];
        for runs in [inside, gate, &[]] {
            body.push(runs.len() as i64);
            body.extend(runs.iter().flat_map(|&(a, l)| [a, l]));
        }
        body.extend(cost);
        body.extend(nets.iter().flatten());
        let mut out = vec![TAG_ZONES, body.len() as i64];
        out.extend(body);
        out
    }

    /// Partition cost words: weight 1.0, nothing allowed inside, length scale 1 mm, no crossing rule.
    const PART: [i64; 6] = [65536, 0, 0, 1_000_000, 0, 0];

    /// Header words of format 2: the unit block length, the key block, and where the nets start (past the
    /// term-state and yield blocks).
    fn key_of(out: &[i64]) -> (i64, [i64; 6], usize) {
        let block = out[5] as usize;
        let at = 6 + block;
        let key: [i64; 6] = out[at + 1..at + 7].try_into().unwrap();
        let terms = at + 7;
        let yields = terms + 1 + out[terms] as usize;
        (out[5], key, yields + 1 + out[yields] as usize)
    }

    /// The nets of the yield block (those that gave way in negotiation).
    fn yielded(out: &[i64]) -> Vec<i64> {
        let terms = 6 + out[5] as usize + 7;
        let at = terms + 1 + out[terms] as usize;
        out[at + 1..at + 1 + out[at] as usize].to_vec()
    }

    fn cells(out: &[i64]) -> Vec<(i64, Vec<i64>)> {
        let (_, _, mut at) = key_of(out);
        let mut got = Vec::new();
        for _ in 0..out[4] {
            let conns = out[at + 1];
            at += 2;
            for _ in 0..conns {
                let (status, len) = (out[at + 1], out[at + 2] as usize);
                got.push((status, out[at + 3..at + 3 + 2 * len].chunks_exact(2).map(|c| c[1]).collect()));
                at += 3 + 2 * len + 2;
            }
        }
        got
    }

    #[test]
    fn zones_section_is_read_or_declined() {
        let b = board(7, 5, 1, &[(14, 20)]);
        let p = v2_params(&b);
        let ok = zone_section(2, &[(3, 1), (10, 1)], &[], PART, &[[1, 0, 0, 0, 0]]);
        assert!(run2(&b, &p, &ok).is_some());
        let bad = |f: &dyn Fn(&mut Vec<i64>)| {
            let mut aux = ok.clone();
            f(&mut aux);
            run2(&b, &p, &aux).is_none()
        };
        assert!(bad(&|a| a[2] = 0), "no zone");
        assert!(bad(&|a| a[2] = 17), "more than 16 zones");
        assert!(bad(&|a| a[3] = 3), "mode");
        assert!(bad(&|a| a[5] = 0), "pitch");
        assert!(bad(&|a| a[6] = 2), "a layer the grid does not have");
        assert!(bad(&|a| a[10] = 3), "runs overlap");
        assert!(bad(&|a| a[11] = 0), "empty run");
        assert!(bad(&|a| a[10] = 35), "run past the grid");
        let net = ok.len() - 5;
        assert!(bad(&|a| a[net] = 2), "mask bit past the zones");
        assert!(bad(&|a| a[net + 2] = 1), "walled and priced");
        assert!(bad(&|a| a[net + 4] = -1), "pad tree cost");
        assert!(bad(&|a| a.push(0)), "a word too many");
        assert!(bad(&|a| a.pop().map_or((), |_| ())), "a word short");
        assert!(bad(&|a| a[net - 1] = 2), "kind");
        // tags ascend: zones after the forced nets, not before
        let mut late = vec![TAG_FORCE, 1, 0];
        late.extend(&ok);
        assert!(run2(&b, &p, &late).is_some());
        let mut early = ok.clone();
        early.extend([TAG_FORCE, 1, 0]);
        assert!(run2(&b, &p, &early).is_none(), "zones before the forced nets");
        let mut wrong = vec![TAG_ZONES + 12, 0];
        wrong.extend(&ok);
        assert!(run2(&b, &p, &wrong).is_none());
    }

    #[test]
    fn crossings_follow_the_outline_cells_and_the_fold_of_the_cross_section() {
        // the zone holds row 2 of 9 x 5 from column 2 to column 6 but column 4; the net runs straight along
        // row 2 (no search price): two cells outside, two inside, column 4, two inside, two outside
        let b = board(9, 5, 1, &[(18, 26)]);
        let p = v2_params(&b);
        let crossed = [65536, 65536, 0, 1_000_000, 0, 0];
        let mut zones = zone_section(2, &[(20, 2), (23, 2)], &[(20, 2), (23, 2)], crossed, &[[0, 0, 0, 1, 0]]);
        zones[4] = 0;
        let run_with = |cross: &[i64]| {
            let mut aux = zones.clone();
            aux.extend(cross);
            run2(&b, &p, &aux)
        };
        let soft = |cross: &[i64]| {
            let out = run_with(cross).unwrap();
            assert_eq!(cells(&out)[0].1, (18..27).collect::<Vec<i64>>());
            key_of(&out).1[3]
        };
        assert_eq!(soft(&[]), 4 * 65536, "out, in, out, in, out: four places");
        assert_eq!(soft(&[TAG_CROSS, 2, 0, 0]), 4 * 65536, "no fold, no outline cell: as without");
        assert_eq!(soft(&[TAG_CROSS, 4, 0, 1, 22, 1]), 2 * 65536, "column 4 on the outline: in and out once");
        assert_eq!(soft(&[TAG_CROSS, 4, 100_001, 1, 22, 1]), 0, "every run is shorter than the fold");
        assert_eq!(soft(&[TAG_CROSS, 4, 100_000, 1, 22, 1]), 2 * 65536, "a run as long as the fold counts");
        // an interior cell may read as on the outline: columns 3 and 4 are one place then, between two runs
        // inside (column 2; columns 5 and 6)
        assert_eq!(soft(&[TAG_CROSS, 4, 0, 1, 21, 2]), 2 * 65536, "an interior cell on the outline");
        assert!(run_with(&[TAG_CROSS, 4, -1, 1, 22, 1]).is_none(), "fold below 0");
        assert!(run_with(&[TAG_CROSS, 4, 0, 1, 22, 0]).is_none(), "empty run");
        assert!(run_with(&[TAG_CROSS, 4, 0, 1, 44, 2]).is_none(), "run past the grid");
        assert!(run_with(&[TAG_CROSS, 3, 0, 1, 22]).is_none(), "a word short");
        assert!(run_with(&[TAG_CROSS, 4, 0, 0, 0, 0]).is_none(), "a zone too many");
        assert!(run2(&b, &p, &[TAG_CROSS, 2, 0, 0]).is_none(), "no zones before it");
    }

    #[test]
    fn a_wall_keeps_a_foreign_net_out_and_costs_nothing() {
        // the net runs along row 2 of 7 x 5; the zone is column 3, rows 0..3: the way round is row 4
        let b = board(7, 5, 1, &[(14, 20)]);
        let column: Vec<(i64, i64)> = (0..4).map(|y| (y * 7 + 3, 1)).collect();
        let out = run2(&b, &v2_params(&b), &zone_section(2, &column, &[], PART, &[[1, 0, 0, 0, 0]])).unwrap();
        let (block, key, _) = key_of(&out);
        assert_eq!(block, 11);
        assert_eq!(out[15], 0, "nothing relaxed");
        assert_eq!(key[3], 0, "no reported cost");
        let (status, path) = &cells(&out)[0];
        assert_eq!(*status, ROUTED);
        assert!(path.iter().all(|c| c % 7 != 3 || c / 7 == 4), "{path:?}");
    }

    #[test]
    fn a_priced_zone_wider_than_the_window_is_gone_round() {
        // the net runs along row 15 of 40 x 30; the zone is columns 10..29 of rows 5..24, priced (cost mode); the
        // window margin is 2 cells, so the first box (rows 13..17) holds no way round
        let mut b = board(40, 30, 1, &[(15 * 40 + 2, 15 * 40 + 37)]);
        b.params[15] = 2;
        let inside: Vec<(i64, i64)> = (5..25).map(|y| (y * 40 + 10, 20)).collect();
        let zone = |c: &i64| (10..30).contains(&(c % 40)) && (5..25).contains(&(c / 40));
        let plain = run2(&b, &v2_params(&b), &[]).unwrap();
        assert!(cells(&plain)[0].1.iter().all(|c| c / 40 == 15), "straight without the zone");
        let out = run2(&b, &v2_params(&b), &zone_section(1, &inside, &[], PART, &[[1, 0, 0, 0, 0]])).unwrap();
        let (status, path) = &cells(&out)[0];
        assert_eq!(*status, ROUTED);
        assert!(!path.iter().any(zone), "{path:?}");
        assert_eq!(key_of(&out).1[3], 0, "no reported cost");
        // a search of the whole board goes round as well
        let whole = board(40, 30, 1, &[(15 * 40 + 2, 15 * 40 + 37)]);
        let all = run2(&whole, &v2_params(&whole), &zone_section(1, &inside, &[], PART, &[[1, 0, 0, 0, 0]])).unwrap();
        assert!(!cells(&all)[0].1.iter().any(zone));
    }

    #[test]
    fn a_priced_gap_wider_than_the_window_is_gone_round() {
        // the net runs along row 15 of 40 x 30; the reference gap is columns 10..29 of rows 5..24, priced by its
        // length or by its entry alone; with a window margin of 2 cells the search that paid the gap price
        // searches again in a box that holds the gap and takes the route of a whole-board search
        let gap: Vec<(i64, i64)> = (5..25).map(|y| (y * 40 + 10, 20)).collect();
        let in_gap = |c: &i64| (10..30).contains(&(c % 40)) && (5..25).contains(&(c / 40));
        for (mult, entry) in [(1 << 16, 0), (0, 1 << 20)] {
            let path = |margin: i64| {
                let mut b = board(40, 30, 1, &[(15 * 40 + 2, 15 * 40 + 37)]);
                b.params[15] = margin;
                let section = refs_section(&b, [65536, 100_000, mult, entry, 0], &gap, &[0], &[0], &[1]);
                let out = run2(&b, &v2_params(&b), &section).unwrap();
                let (status, path) = cells(&out)[0].clone();
                assert_eq!(status, ROUTED);
                path
            };
            let windowed = path(2);
            assert!(!windowed.iter().any(in_gap), "{windowed:?}");
            assert_eq!(windowed, path(0), "the path of a whole-board search");
        }
    }

    #[test]
    fn a_closed_zone_is_crossed_by_the_relaxed_search_and_reported() {
        // the zone is the whole column 3: no way round on one layer
        let b = board(7, 5, 1, &[(14, 20)]);
        let column: Vec<(i64, i64)> = (0..5).map(|y| (y * 7 + 3, 1)).collect();
        let out = run2(&b, &v2_params(&b), &zone_section(2, &column, &[], PART, &[[1, 0, 0, 0, 0]])).unwrap();
        let (_, key, _) = key_of(&out);
        assert_eq!(out[15], 1, "one relaxed connection");
        assert_eq!(key[0], 0, "no open connection");
        // one orthogonal move into the zone: x = 1 pitch = 0.1 mm
        assert_eq!(key[3], 65536 + 65536 * 100_000 / 1_000_000);
        assert_eq!(cells(&out)[0].0, ROUTED);
        // the same zone priced (cost mode reads the wall as a price): routed through, nothing relaxed
        let cost = run2(&b, &v2_params(&b), &zone_section(1, &column, &[], PART, &[[1, 0, 0, 0, 0]])).unwrap();
        assert_eq!((cost[15], key_of(&cost).1[3]), (0, key[3]));
        // an open net pays its pad-tree cost instead: a budget of one unit leaves it open
        let mut p = v2_params(&b);
        p[10] = 1;
        let open = run2(&b, &p, &zone_section(2, &column, &[], PART, &[[1, 0, 0, 0, 777]])).unwrap();
        assert_eq!(key_of(&open).1[..4], [1, 0, 0, 777]);
    }

    #[test]
    fn a_gate_wall_waits_for_a_crossing_weight() {
        // a crossing net walled on the gate of column 3 (the whole column is gate, no window): with no
        // crossing weight the gate is not read, with one the relaxed search crosses and the crossing count is 2 moves
        let b = board(7, 5, 1, &[(14, 20)]);
        let column: Vec<(i64, i64)> = (0..5).map(|y| (y * 7 + 3, 1)).collect();
        let off = run2(&b, &v2_params(&b), &zone_section(2, &column, &column, PART, &[[0, 1, 0, 0, 0]])).unwrap();
        assert_eq!((off[15], key_of(&off).1[3]), (0, 0));
        let mut on = PART;
        on[1] = 65536;
        let out = run2(&b, &v2_params(&b), &zone_section(2, &column, &column, on, &[[0, 1, 0, 0, 0]])).unwrap();
        assert_eq!((out[15], key_of(&out).1[3]), (1, 2 * 65536));
    }

    #[test]
    fn a_zone_section_without_pairs_changes_nothing() {
        let b = board(6, 5, 2, &[(0, 16), (5, 23)]);
        let plain = run2(&b, &v2_params(&b), &[]).unwrap();
        let zoned = run2(&b, &v2_params(&b), &zone_section(2, &[(7, 3)], &[], PART, &[[0; 5], [0; 5]])).unwrap();
        assert_eq!((plain[5], plain[15], plain[16]), (11, 0, 0));
        assert_eq!(zoned, plain);
    }

    #[test]
    fn a_closed_wall_on_a_large_grid_is_relaxed_without_a_walled_flood() {
        // a full column on both layers of 600 x 600 x 2: proving "no path" would take more than the
        // per-search cap; the flood under the walls finds no way round, so the relaxed search runs at once
        let (nx, ny) = (600usize, 600usize);
        let row = ny / 2;
        let b = board(nx, ny, 2, &[(row * nx + 5, row * nx + nx - 6)]);
        let column: Vec<(i64, i64)> = (0..ny).map(|y| ((y * nx + nx / 2) as i64, 1)).collect();
        let mut section = vec![TAG_ZONES, 0, 1, 2, 8000, 100_000, 3, column.len() as i64];
        section.extend(column.iter().flat_map(|&(a, l)| [a, l]));
        section.extend([0, 0]);
        section.extend(PART);
        section.extend([1, 0, 0, 0, 0]);
        section[1] = section.len() as i64 - 2;
        let out = run2(&b, &v2_params(&b), &section).unwrap();
        let (_, key, _) = key_of(&out);
        assert_eq!((key[0], out[15]), (0, 1), "routed through the wall, counted relaxed");
        assert!(out[2] < 200_000, "no walled flood before the relaxed search: {} units", out[2]);
    }

    #[test]
    fn a_yield_section_is_read_or_declined() {
        let b = board(7, 5, 1, &[(14, 20), (0, 6)]);
        let p = v2_params(&b);
        assert!(run2(&b, &p, &[TAG_YIELD, 0]).is_some(), "an empty section");
        assert!(run2(&b, &p, &[TAG_YIELD, 4, 0, 2000, 1, 500]).is_some());
        for bad in [
            vec![TAG_YIELD, 4, 1, 2000, 0, 500],
            vec![TAG_YIELD, 4, 0, 2000, 0, 500],
            vec![TAG_YIELD, 2, 2, 2000],
            vec![TAG_YIELD, 2, -1, 2000],
            vec![TAG_YIELD, 2, 0, 1000],
            vec![TAG_YIELD, 2, 0, 249],
            vec![TAG_YIELD, 2, 0, 4001],
            vec![TAG_YIELD, 1, 0],
        ] {
            assert!(run2(&b, &p, &bad).is_none(), "{bad:?}");
        }
        // tags ascend: the yield section after the zones, not before
        let zones = zone_section(2, &[(3, 1)], &[], PART, &[[1, 0, 0, 0, 0], [0, 0, 0, 0, 0]]);
        let mut after = zones.clone();
        after.extend([TAG_YIELD, 2, 0, 2000]);
        assert!(run2(&b, &p, &after).is_some());
        let mut before = vec![TAG_YIELD, 2, 0, 2000];
        before.extend(&zones);
        assert!(run2(&b, &p, &before).is_none());
    }

    #[test]
    fn without_a_conflict_the_yield_section_changes_no_route() {
        let b = board(7, 5, 1, &[(14, 20), (0, 6)]);
        let p = v2_params(&b);
        let plain = run2(&b, &p, &[]).unwrap();
        let out = run2(&b, &p, &[TAG_YIELD, 4, 0, 2000, 1, 500]).unwrap();
        assert_eq!(cells(&out), cells(&plain));
        assert!(yielded(&out).is_empty());
        assert_eq!(out.len(), plain.len());
    }

    /// Two walled nets that must share the only row outside a zone: on a 9 x 5 grid the zone is rows 0, 1, 3
    /// and 4 between columns 1 and 7, net 0 runs along row 1 and net 1 along row 3 (pins on columns 0 and 8),
    /// so both are on row 2.
    fn contested() -> (Board, Vec<i64>) {
        let b = board(9, 5, 1, &[(9, 17), (27, 35)]);
        let inside = [(1, 7), (10, 7), (28, 7), (37, 7)];
        let zone = zone_section(2, &inside, &[], PART, &[[1, 0, 0, 0, 0], [1, 0, 0, 0, 0]]);
        (b, zone)
    }

    #[test]
    fn a_stalled_negotiation_lets_the_first_net_in_the_yield_order_give_way() {
        let (b, zones) = contested();
        let p = v2_params(&b);
        let plain = run2(&b, &p, &zones).unwrap();
        assert!(yielded(&plain).is_empty(), "without NET_YIELD nobody gives way");
        assert_eq!(plain[1], 30, "the wall-made overuse runs to the iteration cap");
        for (y0, y1, who) in [(2000, 500, 0), (500, 2000, 1), (2000, 1500, 0), (1000, 1000, 1)] {
            let mut aux = zones.clone();
            let body: Vec<i64> = [(0, y0), (1, y1)]
                .into_iter()
                .filter(|&(_, y)| y != 1000)
                .flat_map(|(n, y)| [n, y])
                .collect();
            aux.extend([TAG_YIELD, body.len() as i64]);
            aux.extend(body);
            let out = run2(&b, &p, &aux).unwrap();
            assert_eq!(yielded(&out), vec![who], "the larger factor gives way, on a tie the last net in the order");
            assert!(out[1] < 30, "negotiation ends before the cap");
            assert_eq!(out[3], 0, "no cell is left overused");
            assert!(out[15] >= 1, "its path enters its wall and is counted relaxed");
        }
    }

    #[test]
    fn a_net_last_in_the_yield_order_never_gives_way_and_negotiation_stops() {
        let (b, zones) = contested();
        let p = v2_params(&b);
        let mut aux = zones;
        aux.extend([TAG_YIELD, 4, 0, 500, 1, 500]);
        let out = run2(&b, &p, &aux).unwrap();
        assert!(yielded(&out).is_empty());
        assert_eq!(out[1], 1 + YIELD_STALL, "stopped at the first stall");
        assert!(out[3] > 0, "the overuse is left to the legal stage");
    }

    #[test]
    fn bad_shapes_and_indices_are_declined() {
        let mut b = board(4, 4, 1, &[(0, 3)]);
        b.order[0] = 1;
        assert!(run(&b).is_none());
        let mut b = board(4, 4, 1, &[(0, 3)]);
        b.access[1] = 16;
        assert!(run(&b).is_none());
        let mut b = board(4, 4, 1, &[(0, 3)]);
        b.stencil_idx[1] = 1000;
        assert!(run(&b).is_none());
        // a net twice in the order (and one left out) is not an order
        let mut b = board(4, 4, 1, &[(0, 3), (12, 15)]);
        b.order = vec![1, 1];
        assert!(run(&b).is_none());
    }

    /// A `REFS` section on `b` (`nl` layers): gap `runs`, layer prices, layer pairs, a zero field when a pair
    /// is judged, and per net its bits.
    fn refs_section(
        b: &Board,
        words: [i64; 5],
        runs: &[(i64, i64)],
        entry: &[i64],
        vpair: &[i64],
        masks: &[i64],
    ) -> Vec<i64> {
        refs_with_islands(b, words, runs, &[], entry, vpair, masks)
    }

    /// `refs_section` with island runs `(start, len, id)`. `words`: `gap_w, min_void, gap_mult, gap_entry` and
    /// the escape distance, the five words after the pitch.
    fn refs_with_islands(
        b: &Board,
        words: [i64; 5],
        runs: &[(i64, i64)],
        islands: &[(i64, i64, i64)],
        entry: &[i64],
        vpair: &[i64],
        masks: &[i64],
    ) -> Vec<i64> {
        let n = (b.nx * b.ny) as i64;
        let mut s = vec![TAG_REFS, 0, 100_000];
        s.extend(words);
        s.push(runs.len() as i64);
        s.extend(runs.iter().flat_map(|&(a, l)| [a, l]));
        s.push(islands.len() as i64);
        s.extend(islands.iter().flat_map(|&(a, l, id)| [a, l, id]));
        s.extend(entry);
        s.extend(vpair);
        let judged = vpair.iter().any(|&v| v != 0);
        s.extend([8000, if judged { n } else { 0 }]);
        if judged {
            s.extend(std::iter::repeat_n(0, n as usize));
        }
        s.extend(masks);
        s[1] = s.len() as i64 - 2;
        s
    }

    #[test]
    fn a_refs_section_is_read_or_declined() {
        let b = board(7, 5, 2, &[(14, 20), (0, 6)]);
        let p = v2_params(&b);
        let w = [65536, 1_500_000, 8000, 8000, 0];
        let good = refs_section(&b, w, &[(3, 1)], &[0, 8000], &[2, 1], &[7, 0]);
        assert!(run2(&b, &p, &good).is_some());
        let mut bad = vec![
            refs_section(&b, [65536, 0, 8000, 8000, 0], &[(3, 1)], &[0, 8000], &[2, 1], &[7, 0]),
            refs_section(&b, w, &[(3, 1)], &[0, 8000], &[2, 0], &[1, 0]),
            refs_section(&b, w, &[(3, 1)], &[0, 8000], &[1, 2], &[1, 0]),
            refs_section(&b, w, &[], &[0, 8000], &[2, 1], &[1, 0]),
            refs_section(&b, w, &[(3, 1)], &[0, 0], &[2, 1], &[2, 0]),
            refs_section(&b, w, &[(3, 1)], &[0, 8000], &[0, 0], &[4, 0]),
            refs_section(&b, w, &[(3, 2), (4, 1)], &[0, 8000], &[2, 1], &[1, 0]),
            refs_section(&b, w, &[(69, 2)], &[0, 8000], &[2, 1], &[1, 0]),
            refs_with_islands(&b, w, &[(3, 1)], &[(4, 2, 0)], &[0, 8000], &[2, 1], &[1, 0]),
            refs_with_islands(&b, w, &[(3, 1)], &[(4, 2, 1), (5, 1, 2)], &[0, 8000], &[2, 1], &[1, 0]),
        ];
        let mut long = good.clone();
        long.push(0);
        long[1] += 1;
        bad.push(long);
        for s in bad {
            assert!(run2(&b, &p, &s).is_none(), "{:?}", &s[..12.min(s.len())]);
        }
    }

    #[test]
    fn a_priced_gap_turns_the_route_away_and_an_unpriced_one_is_counted_in_soft() {
        // net 0 along row 2 of 7 x 5; the gap is row 2 between columns 1 and 5
        let b = board(7, 5, 1, &[(14, 20)]);
        let p = v2_params(&b);
        let plain = run2(&b, &p, &[]).unwrap();
        let gap = [(15, 5)];
        let priced = refs_section(&b, [65536, 100_000, 1 << 20, 1 << 20, 0], &gap, &[0], &[0], &[1]);
        let out = run2(&b, &p, &priced).unwrap();
        let path = &cells(&out)[0].1;
        assert!(path.iter().all(|c| !(15..20).contains(c)), "{path:?}");
        // the same gap with no price: the straight route, one run of five steps between two islands, a split:
        // w + w * 5 * pitch / min_void
        let two = [(0, 15, 1), (20, 15, 2)];
        let counted = refs_with_islands(&b, [65536, 100_000, 0, 0, 0], &gap, &two, &[0], &[0], &[1]);
        let out = run2(&b, &p, &counted).unwrap();
        assert_eq!(cells(&out), cells(&plain));
        let (_, key, _) = key_of(&out);
        assert_eq!(key[3], 65536 + 65536 * 5);
        // one island on both sides: a void, w * len / min_void, and 0 below min_void
        let one = [(0, 15, 1), (20, 15, 1)];
        let void = refs_with_islands(&b, [65536, 100_000, 0, 0, 0], &gap, &one, &[0], &[0], &[1]);
        assert_eq!(key_of(&run2(&b, &p, &void).unwrap()).1[3], 65536 * 5);
        let short = refs_with_islands(&b, [65536, 1_000_000, 0, 0, 0], &gap, &one, &[0], &[0], &[1]);
        assert_eq!(key_of(&run2(&b, &p, &short).unwrap()).1[3], 0);
        // the bit off: nothing changes at all
        let off = refs_section(&b, [65536, 100_000, 1 << 20, 1 << 20, 0], &gap, &[0], &[0], &[0]);
        assert_eq!(run2(&b, &p, &off).unwrap(), plain);
    }
}
