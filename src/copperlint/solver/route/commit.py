"""Kernel inputs, and the commit of its paths: every segment and via passes the exact check or is not made.

Nets are committed in routing order. A rejected element is blocked on the grid and the net alone is routed
again against everything committed so far.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

import numpy as np

from copperlint.copper.kernels import idist
from copperlint.copper.values import PadRef
from copperlint.core.model import BoardStatic, Placement, Track, Via
from copperlint.solver.route import maze
from copperlint.solver.route.budget import SHARES, Budget, Stage
from copperlint.solver.route.cleanup import Seg, chamfer, drop_dangling, merge_edges
from copperlint.solver.route.grid import Grid, Pt
from copperlint.solver.route.key import Key
from copperlint.solver.route.obstacles import BLOCKED, Raster, disc_vs_segment, stamp
from copperlint.solver.route.plan import POUR, PlanNet
from copperlint.solver.route.tree import Access, Group, access_points
from copperlint.solver.wire import Obstacles

NS_ROUTE: Final = uuid.UUID("8d1b6c3e-2f4a-4e7b-b1c9-5a0e7d3f9c26")
MAX_RETRIES: Final = 4
"""Heuristic: reroutes of one net after an exact-check rejection."""


@dataclass(frozen=True, slots=True)
class Unrouted:
    net: str
    from_pin: str
    to_pin: str
    reason: str
    nearest_nm: int | None = None
    """Distance from the closest point the search reached to the target pin."""
    blockers: tuple[str, ...] = ()


@dataclass(slots=True)
class NetWork:
    plan: PlanNet
    k: int
    owner: int
    groups: list[Group]
    """In connection order; for a pour net only the groups that need a drop."""
    pour_mask: int
    terminals: frozenset[PadRef]


@dataclass(slots=True)
class NetDone:
    segments: list[Seg] = field(default_factory=lambda: [])
    vias: list[Pt] = field(default_factory=lambda: [])
    unrouted: list[Unrouted] = field(default_factory=lambda: [])


@dataclass(frozen=True, slots=True)
class _Conn:
    pin: int
    status: int
    path: tuple[tuple[int, int], ...]
    nearest: tuple[int, int]


@dataclass(slots=True)
class _Pins:
    """The kernel pins of one net: the groups that have an access, and the ones that have none."""

    groups: list[Group]
    access: list[list[Access]]
    missing: list[tuple[Group, str]]


@dataclass(slots=True)
class Session:
    static: BoardStatic
    placement: Placement
    obs: Obstacles
    grid: Grid
    raster: Raster
    nets: list[NetWork]
    layer_mult: list[int]
    stencil_off: np.ndarray  # type: ignore[type-arg]
    stencil_idx: np.ndarray  # type: ignore[type-arg]
    costs: list[int]
    """``params[:16]`` of the kernel with mode 0."""
    allow_in_pads: frozenset[PadRef] = frozenset()
    banned: set[tuple[PadRef, int, int]] = field(default_factory=lambda: set())
    iterations_run: int = 0
    expansions: int = 0
    overused: int = 0
    exact_rejects: int = 0
    retries: int = 0
    refused: int = 0
    """Connections the exact check refused (all passes)."""
    shares: Mapping[str, int] = field(default_factory=lambda: dict(SHARES))
    """Stage -> share of the units left, in thousandths."""
    budget: Budget = field(init=False)
    """The run's units (``costs[10]``, 0 is unlimited) less what the stages spent."""
    units: dict[str, int] = field(default_factory=lambda: dict.fromkeys(SHARES, 0))
    """Units spent per stage; ``joins`` is spent by the caller's repair calls."""
    key: Key = Key(0)
    """The routing key of the last ``commit_all``: the kernel's, plus the connections the exact check
    refused."""

    def __post_init__(self) -> None:
        self.budget = Budget(self.costs[10] if self.costs[10] else -1)

    # ------------------------------------------------------------------ kernel

    def _pins(self, work: NetWork) -> _Pins:
        out = _Pins([], [], [])
        net = work.plan.name
        for group in work.groups:
            found: list[Access] = []
            reason = ""
            for pin in group.pins:
                acc, why = access_points(
                    self.static,
                    self.placement,
                    self.obs,
                    self.grid,
                    self.raster.layers,
                    self.raster.blk[work.k],
                    pin,
                    net,
                    work.owner,
                    work.terminals,
                    work.plan.width,
                    self.obs.rules.min_width,
                    maze.ORTH,
                    self.banned,
                )
                found += acc
                reason = reason or why
            if found:
                out.groups.append(group)
                out.access.append(found)
            else:
                out.missing.append((group, reason))
        return out

    def run(
        self, indices: Sequence[int], mode: int, stage: Stage | None = None, *, staged: bool = True
    ) -> list[tuple[_Pins, list[_Conn]]]:
        """One kernel call for the nets ``indices`` (in routing order). ``staged``: the v2 kernel, the units
        coming out of ``stage`` (default: the whole budget; the kernel splits them over its stages in mode 0).
        Not staged: the v1 kernel with the one pool of ``costs[10]`` (``count_unrouted``)."""
        pins = [self._pins(self.nets[i]) for i in indices]
        rows: list[tuple[int, int, int]] = []
        pin_ptr, net_ptr = [0], [0]
        for entry in pins:
            for acc in entry.access:
                rows += [(a.layer, a.cell, a.g0) for a in acc]
                pin_ptr.append(len(rows))
            net_ptr.append(len(pin_ptr) - 1)
        meta = [(self.nets[i].k, self.nets[i].owner, self.nets[i].pour_mask, 0) for i in indices]
        nk, nl = len(self.raster.classes), len(self.raster.layers)
        params = list(self.costs)
        params[11] = mode
        own = staged and stage is None
        share = self.budget.split(1000) if own else (stage or Stage(-1))
        if not staged:
            if params[10]:  # the run's expansion budget, less what is spent
                params[10] = max(params[10] - self.expansions, 1)
        else:
            if share.exhausted():  # 0 left must not reach the kernel, where 0 means unlimited
                if own:
                    self.budget.give_back(share)
                return self._starved(indices, pins, mode)
            params[10] = share.left() if share.cap >= 0 else 0
            # mode 1 is the retry stage alone: it takes its units whole
            cuts = (
                (1000, 1000, 1000) if mode else tuple(self.shares[k] for k in ("negotiate", "legal", "ripup"))
            )
            params += [2, *cuts, 0, 0, 4, 64, 65536, 15, 10_000, 0, 0, 0, 0, 0]
        args = (
            self.grid.nx,
            self.grid.ny,
            nl,
            nk,
            self.raster.blk,
            self.raster.via_ok,
            np.array(self.layer_mult, dtype=np.int64),
            self.stencil_off,
            self.stencil_idx,
            np.array(rows, dtype=np.int64).reshape(-1, 3),
            np.array(pin_ptr, dtype=np.int64),
            np.array(net_ptr, dtype=np.int64),
            np.array(meta, dtype=np.int64).reshape(-1, 4),
            np.arange(len(indices), dtype=np.int64),
            np.zeros((2, nk, nl + 1, self.grid.ny, self.grid.nx), dtype=np.uint16),
            np.array(params, dtype=np.int64),
        )
        stream = maze.route_grid2(*args, np.zeros(0, dtype=np.int64)) if staged else maze.route_grid(*args)
        if stream is None:
            if own:
                self.budget.give_back(share)
            raise ValueError("the routing kernel does not support this input (more than 16 rule classes?)")
        data: list[int] = np.frombuffer(stream, dtype=np.int64).tolist()  # pyright: ignore[reportUnknownMemberType]
        fmt, iterations, used, overused, count = data[:5]
        at = 5
        spent: dict[str, int] = {"retry": used} if mode else {}
        if fmt == 2:  # [.., len, per-stage units and LNS words.., len, key words..]
            end = 6 + data[5]
            if not mode:
                spent = dict(zip(("negotiate", "legal", "ripup"), data[6:9], strict=True))
                self.key = Key(*data[end + 1 : end + 6])
            at = end + 1 + data[end]
        if staged:
            share.spend(used)
            if own:
                self.budget.give_back(share)
        if mode == 0:
            self.iterations_run, self.overused = iterations, overused
        for name, n in spent.items():
            self.units[name] += n
        self.expansions += used
        out: list[tuple[_Pins, list[_Conn]]] = []
        base = 0
        for k in range(count):
            n_conn = data[at + 1]
            at += 2
            conns: list[_Conn] = []
            for _ in range(n_conn):
                pin, status, n = data[at : at + 3]
                at += 3
                path = tuple((data[at + 2 * j], data[at + 2 * j + 1]) for j in range(n))
                at += 2 * n
                conns.append(_Conn(pin - base, status, path, (data[at], data[at + 1])))
                at += 2
            base += len(pins[k].groups)
            out.append((pins[k], conns))
        return out

    def _starved(
        self, indices: Sequence[int], pins: list[_Pins], mode: int
    ) -> list[tuple[_Pins, list[_Conn]]]:
        """The answer of a stage with no units left: every connection is BUDGET, nothing was spent."""
        out: list[tuple[_Pins, list[_Conn]]] = []
        total = 0
        for i, entry in zip(indices, pins, strict=True):
            first = 0 if self.nets[i].pour_mask else 1
            conns = [_Conn(j, maze.BUDGET, (), (-1, -1)) for j in range(first, len(entry.groups))]
            total += len(conns)
            out.append((entry, conns))
        if not mode:
            self.key = Key(total)
        return out

    # ------------------------------------------------------------------ commit

    def reserve(self) -> int:
        """Reserve each pin's best access cell and its stub cells for the pin's net, in pin-key order, so that
        no other net routes through them. Returns the number of pins reserved."""
        order = sorted(
            (
                (pin.key, i, pin)
                for i, work in enumerate(self.nets)
                for group in work.groups
                for pin in group.pins
            ),
            key=lambda t: t[:2],
        )
        rules = self.obs.rules
        count = 0
        for _key, i, pin in order:
            work = self.nets[i]
            acc, _why = access_points(
                self.static,
                self.placement,
                self.obs,
                self.grid,
                self.raster.layers,
                self.raster.blk[work.k],
                pin,
                work.plan.name,
                work.owner,
                work.terminals,
                work.plan.width,
                rules.min_width,
                maze.ORTH,
                self.banned,
            )
            if not acc:
                continue
            best = min(acc, key=lambda a: (a.g0, a.layer, a.cell))
            own = rules.for_net(work.plan.name).clearance
            slack = -(-self.grid.p // 2)
            for kk, cls in enumerate(self.raster.classes):
                c = max(cls.clearance, own) + rules.margin
                for a, b in zip(best.points, best.points[1:], strict=False):
                    hit = disc_vs_segment(self.grid, a, b, cls.width + 2 * (c + slack) + best.width)
                    stamp(self.raster.blk[kk, best.layer], hit, work.owner)
                    near = disc_vs_segment(self.grid, a, b, cls.via + 2 * c + best.width)
                    stamp(self.raster.via_ok[kk], near, work.owner)
            count += 1
        return count

    def commit_all(self) -> list[NetDone]:
        self.reserve()
        first = self.run(range(len(self.nets)), 0) if self.nets else []
        retry = self.budget.split(self.shares["retry"])
        out: list[NetDone] = []
        for index, work in enumerate(self.nets):
            pins, conns = first[index]
            done, rejected = self._check(work, pins, conns)
            for _ in range(MAX_RETRIES):
                if not rejected or retry.exhausted():
                    break
                self.retries += 1
                ((pins, conns),) = self.run([index], 1, retry)
                done, rejected = self._check(work, pins, conns)
            self._add(work, done)
            out.append(done)
        self.budget.give_back(retry)
        # open connections of the committed copper (the kernel's after the exact check and the retries);
        # a pin without an access is not a kernel connection and is left out
        opened = sum(not u.reason.startswith("no access:") for d in out for u in d.unrouted)
        self.key = self.key._replace(open=opened)
        return out

    def _name(self, ref: PadRef) -> str:
        fp = self.static.footprints[ref.fp]
        return f"{fp.ref}.{fp.pads[ref.pad].number}"

    def _blocker(self, work: NetWork, layer: int, a: Pt, b: Pt, width: int) -> str | None:
        return self.obs.blocker(
            self.raster.layers[layer],
            (a, b),
            width,
            work.plan.name,
            work.terminals,
            own_net_holes=True,
        )

    def _via_spacing(self, work: NetWork, at: Pt, others: Sequence[Pt]) -> str | None:
        need = work.plan.drill + self.obs.rules.hole_to_hole
        for q in others:
            if q != at and (at[0] - q[0]) ** 2 + (at[1] - q[1]) ** 2 <= need**2:
                return "a via of the same net: hole to hole distance"
        return None

    def _check(self, work: NetWork, pins: _Pins, conns: Sequence[_Conn]) -> tuple[NetDone, bool]:
        """Exact-check the connections in order. Returns what passes and whether anything was rejected (the
        rejected elements are then blocked on the grid)."""
        g = self.grid
        k = work.k
        pour = work.plan.method == POUR
        net = work.plan.name
        layers = tuple(range(len(self.obs.model.layers)))
        done = NetDone()
        rejected = False
        edges: list[tuple[int, Pt, Pt]] = []
        stubs: set[Seg] = set()
        anchors: set[Pt] = set()
        tree: set[tuple[int, int]] = set()
        connected: list[int] = [] if pour or not pins.groups else [0]

        root = pins.groups[0].pins[0].ref if pins.groups else None
        if root is None and work.groups:
            root = work.groups[0].pins[0].ref
        for group, why in pins.missing:
            ref = group.pins[0].ref
            start = self._name(root) if root is not None and not pour else ""
            done.unrouted.append(Unrouted(net, start, self._name(ref), f"no access: {why}"))

        for conn in conns:
            target = pins.groups[conn.pin].pins[0]
            source = "" if pour or root is None else self._name(root)

            def fail(reason: str, **kw: object) -> None:
                done.unrouted.append(Unrouted(net, source, self._name(target.ref), reason, **kw))  # type: ignore[arg-type]  # noqa: B023

            if conn.status != maze.ROUTED:
                nearest, blockers, gap = conn.nearest, (), None
                if nearest[0] >= 0:
                    at = g.center(nearest[1])
                    gap = idist(at, target.center)
                    why = self._blocker(work, nearest[0], at, target.center, work.plan.width)
                    blockers = (why,) if why else ()
                if conn.status == maze.BUDGET:
                    reason = "budget"
                elif pour:
                    reason = "no drop via within 2 mm"
                else:
                    reason = "blocked: no path on the grid"
                fail(reason, nearest_nm=gap, blockers=blockers)
                continue

            path = conn.path
            ends: list[Access] = []
            if path[0] not in tree:
                owners = [conn.pin] if pour else connected
                options = [a for p in owners for a in pins.access[p] if (a.layer, a.cell) == path[0]]
                if not options:
                    self.refused += 1
                    fail("depends on a rejected connection")
                    continue
                ends.append(min(options, key=lambda a: a.g0))
            if not pour:
                options = [a for a in pins.access[conn.pin] if (a.layer, a.cell) == path[-1]]
                ends.append(min(options, key=lambda a: a.g0))

            why_first = ""
            moves: list[tuple[int, Pt, Pt]] = []
            new_vias: list[Pt] = []
            run: list[tuple[int, int]] = []

            def check_run() -> None:
                nonlocal why_first
                if len(run) < 2:  # noqa: B023
                    return
                layer = run[0][0]  # noqa: B023
                a, b = g.center(run[0][1]), g.center(run[-1][1])  # noqa: B023
                why = self._blocker(work, layer, a, b, work.plan.width)
                if why is None:
                    return
                why_first = why_first or why  # noqa: B023
                self.exact_rejects += 1
                blk = self.raster.blk[k, layer]
                for (_, c0), (_, c1) in zip(run, run[1:], strict=False):  # noqa: B023
                    if self._blocker(work, layer, g.center(c0), g.center(c1), work.plan.width):
                        for c in (c0, c1):
                            i, j = g.ij(c)
                            blk[j, i] = BLOCKED

            for s, t in zip(path, path[1:], strict=False):
                if s[0] != t[0]:
                    check_run()
                    run.clear()
                    new_vias.append(g.center(s[1]))
                    continue
                if len(run) >= 2:
                    i0, j0 = g.ij(run[-2][1])
                    i1, j1 = g.ij(run[-1][1])
                    i2, j2 = g.ij(t[1])
                    if (i1 - i0, j1 - j0) != (i2 - i1, j2 - j1):
                        check_run()
                        del run[:-1]
                if not run:
                    run.append(s)
                run.append(t)
                moves.append((s[0], g.center(s[1]), g.center(t[1])))
            check_run()

            for at in new_vias:
                why = self._via_spacing(work, at, done.vias + new_vias) or self.obs.via_blocker(
                    at, work.plan.via, work.plan.drill, layers, net, self.allow_in_pads
                )
                if why is not None:
                    why_first = why_first or why
                    self.exact_rejects += 1
                    j = (at[1] - g.y0) // g.p
                    i = (at[0] - g.x0) // g.p
                    self.raster.via_ok[k, j, i] = BLOCKED

            for acc in ends:
                for a, b in zip(acc.points, acc.points[1:], strict=False):
                    why = self._blocker(work, acc.layer, a, b, acc.width)
                    if why is not None:
                        why_first = why_first or why
                        self.exact_rejects += 1
                        self.banned.add((acc.pad, acc.layer, acc.cell))
                        break

            if why_first:
                rejected = True
                self.refused += 1
                fail(why_first, blockers=(why_first,))
                continue
            edges += moves
            done.vias += [v for v in new_vias if v not in done.vias]
            tree |= set(path)
            if not pour:
                connected.append(conn.pin)
            for acc in ends:
                anchors.add(acc.points[-1])
                for a, b in zip(acc.points, acc.points[1:], strict=False):
                    if a != b:
                        stubs.add(Seg(acc.layer, a, b, acc.width))
            anchors |= {g.center(path[0][1]), g.center(path[-1][1])}

        anchors |= set(done.vias)
        merged = merge_edges(edges, anchors, work.plan.width)
        merged = chamfer(
            merged,
            anchors,
            g.p,
            lambda s: self._blocker(work, s.layer, s.a, s.b, s.width) is None,
        )
        pads = {self.obs.model.pad(r).center for r in work.terminals}
        done.segments = drop_dangling(merged + sorted(stubs), pads | set(done.vias))
        return done, rejected

    def _add(self, work: NetWork, done: NetDone) -> None:
        before = len(self.obs.items)
        for t in self.tracks_of(work, done, (0, 0)):
            self.obs.add_track(t)
        for v in self.vias_of(work, done, (0, 0)):
            self.obs.add_via(v)
        self.raster.add(self.obs, range(before, len(self.obs.items)))

    # ------------------------------------------------------------------ board items

    def tracks_of(self, work: NetWork, done: NetDone, origin: Pt) -> list[Track]:
        """Tracks of ``done`` (board-local); ids come from board coordinates (``origin`` added)."""
        net = work.plan.name
        ox, oy = origin
        out: list[Track] = []
        for s in done.segments:
            a, b = sorted((s.a, s.b))
            layer = self.obs.model.layers[self.raster.layers[s.layer]]
            key = f"track|{net}|{layer}|{a[0] + ox},{a[1] + oy}|{b[0] + ox},{b[1] + oy}|{s.width}"
            out.append(Track(a, b, s.width, layer, net, str(uuid.uuid5(NS_ROUTE, key))))
        return out

    def vias_of(self, work: NetWork, done: NetDone, origin: Pt) -> list[Via]:
        net = work.plan.name
        copper = self.obs.model.layers
        size, drill = work.plan.via, work.plan.drill
        out: list[Via] = []
        for x, y in sorted(done.vias):
            key = f"via|{net}|{x + origin[0]},{y + origin[1]}|{size}|{drill}"
            uid = str(uuid.uuid5(NS_ROUTE, key))
            out.append(Via((x, y), size, drill, (copper[0], copper[-1]), net=net, uuid=uid))
        return out
