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
use crate::score::{gain, Key};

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
}

const TAG_WARM: i64 = 1;
const TAG_FORCE: i64 = 2;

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
            _ => return None,
        }
        at = end;
    }
    Some(out)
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
        && i.net_meta.chunks_exact(4).all(|m| m[0] >= 0 && (m[0] as usize) < nk)
        && i.access.chunks_exact(3).all(|a| {
            a[0] >= 0 && (a[0] as usize) < nl && a[1] >= 0 && (a[1] as usize) < n && (0..=MAX_START).contains(&a[2])
        })
        && i.stencil_idx
            .chunks_exact(2)
            .all(|s| s[0] >= 0 && s[1] >= 0 && s[0].checked_add(s[1]).is_some_and(|e| e <= offsets as i64))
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
    /// `(x0, x1, y0, y1)`, ends included.
    bounds: (usize, usize, usize, usize),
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
    let limit = if q.budget < 0 { p.exp_search } else { p.exp_search.min(q.budget) };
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
    let h_of = |s: u32| -> i64 {
        if drop {
            return if q.pour_mask >> (s as usize / n) & 1 != 0 { 0 } else { p.via };
        }
        let c = s as usize % n;
        let (x, y) = ((c % nx) as i64, (c / nx) as i64);
        let dx = if x < x0 { x0 - x } else if x > x1 { x - x1 } else { 0 };
        let dy = if y < y0 { y0 - y } else if y > y1 { y - y1 } else { 0 };
        let (lo, hi) = if dx < dy { (dx, dy) } else { (dy, dx) };
        p.orth * (hi - lo) + p.diag * lo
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
            return Ok(Found { status: ROUTED, path, nearest: None, used, near_path: Vec::new() });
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
            });
        }
        used += 1;
        if near.is_none_or(|(_, best, _)| h < best) {
            near = Some((s, h, key));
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
                let crowd = i64::from(occ[occ_k + layer * n + c2]);
                if q.legal && crowd != 0 {
                    continue;
                }
                let s2 = layer * n + c2;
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
                let g2 = add(g, cost)?;
                if memory.get(key2).is_none_or(|old| g2 < old.g) {
                    memory.put(key2, g2, run, key);
                    let h2 = h_of(s2 as u32);
                    queue.push(Reverse((g2 + h2, h2, s2 as u32, nd)));
                }
            }
        }
        if nl > 1 && free(grid.via_ok[via_k + c]) && !q.via_block[c] {
            let crowd = i64::from(occ[occ_k + nl * n + c]);
            if !(q.legal && crowd != 0) {
                let cost =
                    i128::from(p.via) * i128::from(1000 + hist[nl * n + c]) * i128::from(1000 + pres * crowd) / 1_000_000;
                let g2 = add(g, cost)?;
                for l2 in (0..nl).filter(|&l2| l2 != layer) {
                    let s2 = l2 * n + c;
                    let key2 = s2 as u64 * 9 + u64::from(NO_DIR);
                    if memory.get(key2).is_none_or(|old| g2 < old.g) {
                        memory.put(key2, g2, slot.length, key);
                        let h2 = h_of(s2 as u32);
                        queue.push(Reverse((g2 + h2, h2, s2 as u32, NO_DIR)));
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
    })
}

/// One connection of one class (`maze.search`): a trace connection first searches the box of its sources and
/// targets grown by the window margin, and doubles the margin while that finds no path, up to the board.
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
) -> Result<Found, TooLarge> {
    let (nx, ny) = (grid.nx, grid.ny);
    let n = nx * ny;
    let full = (0, nx - 1, 0, ny - 1);
    let budget = q.budget;
    if p.window <= 0 || q.pour_mask != 0 || q.targets.is_empty() || q.sources.is_empty() {
        q.bounds = full;
        return search_once(grid, p, pres, occ, hist, q, memory, queue);
    }
    let (mut bx0, mut bx1, mut by0, mut by1) = (usize::MAX, 0, usize::MAX, 0);
    for &s in q.sources.keys().chain(q.targets.keys()) {
        let c = s as usize % n;
        let (x, y) = (c % nx, c / nx);
        (bx0, bx1, by0, by1) = (bx0.min(x), bx1.max(x), by0.min(y), by1.max(y));
    }
    let mut margin = p.window as usize;
    let mut used = 0;
    loop {
        let bounds = (
            bx0.saturating_sub(margin),
            (bx1 + margin).min(nx - 1),
            by0.saturating_sub(margin),
            (by1 + margin).min(ny - 1),
        );
        q.bounds = bounds;
        q.budget = if budget < 0 { budget } else { (budget - used).max(0) };
        let mut found = search_once(grid, p, pres, occ, hist, q, memory, queue)?;
        used += found.used;
        if found.status != NO_PATH || bounds == full {
            found.used = used;
            return Ok(found);
        }
        margin = (margin * 2).min(1 << 30);
    }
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
}

impl<'a> Router<'a> {
    fn new(input: &'a Input<'a>, p: Params) -> Self {
        let n = input.nx * input.ny;
        let per_class = (input.nl + 1) * n;
        let cells = input.nk * per_class;
        Router {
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
        let mut first = pins.start;
        if pour == 0 && !pins.is_empty() {
            tree = self.pin_access(pins.start);
            first += 1;
        }
        for pin in first..pins.end {
            let goal = self.pin_access(pin);
            let budget = self.stage.left();
            let (sources, targets) = if pour != 0 { (&goal, &empty) } else { (&tree, &goal) };
            let mut query = Query {
                k,
                owner,
                sources,
                targets,
                pour_mask: pour,
                via_block: &self.via_block,
                legal,
                budget,
                bounds: (0, 0, 0, 0),
            };
            let found = search(
                &self.grid,
                &self.p,
                self.pres,
                &self.occ,
                &self.hist,
                &mut query,
                &mut self.memory,
                &mut self.queue,
            )?;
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

    /// The key of one net: its open connections and the tie-break (the base step costs along its routed
    /// paths); no HARD, soft or shape terms yet.
    fn net_key(&self, conns: &Conns) -> Key {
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
        Key { open, tie, ..Key::default() }
    }

    /// The routing key of the final routes (spec: router v2 sections 1 and 13.1): the sum of the per-net keys.
    fn key_of(&self, results: &[Conns]) -> Key {
        results.iter().fold(Key::default(), |key, conns| key + self.net_key(conns))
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

    /// The large-neighbourhood search (spec: router v2 section 6.2): blames an open (or exact-check refused)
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
                let k = self.net_key(c);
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
                conflicts.sort_by_key(|&(shared, at, _)| (Reverse(shared), at));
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
                let k = self.net_key(&results[net]);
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
                    let k = self.net_key(c);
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
        if let Some(warm) = &aux.warm {
            // the routes of an earlier round: stamped in order, stages 1 and 2 skipped
            for (net, conns) in warm.iter().enumerate() {
                results[net] = conns
                    .iter()
                    .map(|(pin, status, path)| {
                        (*pin, Found { status: *status, path: path.clone(), nearest: None, used: 0, near_path: Vec::new() })
                    })
                    .collect();
                prints[net] = Some(self.footprint(net, &results[net]));
            }
            self.stamp_all(&order, &prints);
        } else if self.p.mode == 0 {
            'iterations: for it in 1..=self.p.iterations {
                iterations_run = it;
                for &net in input.order {
                    let net = net as usize;
                    if self.p.stop_negotiate && self.stage.exhausted() {
                        overused = self.overused(&prints).len();
                        break 'iterations;
                    }
                    let old = prints[net].take();
                    if let Some(old) = &old {
                        for &i in &old.stamp {
                            self.occ[i] = self.occ[i].wrapping_sub(1);
                        }
                    }
                    let before = std::mem::take(&mut results[net]);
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
        // an unlimited run still bounds the LNS: r / 1000 of what stages 1 and 2 spent (warm rounds spent none)
        let base = units[0] + units[1];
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
                let rest: Vec<usize> = order.iter().copied().filter(|net| !failed.contains(net)).collect();
                order = failed.iter().copied().chain(rest).collect();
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
        Ok(Outcome {
            iterations_run,
            used_total: self.used_total,
            overused: overused as i64,
            units,
            lns,
            key,
            term_state: Vec::new(),
            results,
        })
    }
}

/// What a run gives back; `encode` writes it as format 1 (the v1 entry) or format 2.
struct Outcome {
    iterations_run: i64,
    used_total: i64,
    overused: i64,
    /// Units spent by the negotiate, legal and rip-up stages; they add up to `used_total`.
    units: [i64; 3],
    lns: LnsStats,
    key: Key,
    /// `(term, net, mult_q16)` per G2 multiplier, ascending; empty until terms exist.
    term_state: Vec<[i64; 3]>,
    results: Vec<Conns>,
}

impl Outcome {
    fn encode(&self, n: usize, v2: bool) -> Vec<i64> {
        let n_nets = self.results.len() as i64;
        let mut out;
        if v2 {
            out = vec![2, self.iterations_run, self.used_total, self.overused, n_nets, 9];
            // units per stage, then the LNS words (steps, accepts, lateral, refused, end, best step): LNS is off
            out.extend(self.units);
            let l = &self.lns;
            out.extend([l.steps, l.accepts, l.lateral, l.refused, l.end, l.best_step]);
            out.push(6);
            out.extend(self.key.words());
            // the term-state block: `(term, net, mult_q16)` triples; no term is built yet
            out.push(self.term_state.len() as i64 * 3);
            out.extend(self.term_state.iter().flatten());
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
    let out = Router::new(input, p).run(&Aux::default()).ok()?;
    Some(out.encode(input.nx * input.ny, false))
}

/// The output stream of `route_grid2_py` (format 2). `aux` carries the optional sections (warm start and forced
/// nets; anything else is declined).
pub fn route_grid2(input: &Input<'_>, aux: &[i64]) -> Option<Vec<i64>> {
    let p = params(input.params, true)?;
    if !valid(input) {
        return None;
    }
    let aux = parse_aux(input, aux)?;
    let out = Router::new(input, p).run(&aux).ok()?;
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
        let mut router = Router::new(&input, params(&b.params, false).unwrap());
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
        assert_eq!((two[0], two[5], two[15]), (2, 9, 6));
        assert_eq!(two[6] + two[7] + two[8], two[2], "units add up to the expansions");
        assert_eq!(&two[23..], &one[5..]);
        assert_eq!(&two[16..23], [0, 0, 0, 0, 0, two[21], 0], "six key words, then an empty term-state block");
        assert!(two[21] > 0, "the tie-break counts the routed steps");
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
    }
}
