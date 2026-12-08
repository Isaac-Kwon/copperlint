"""Interface profiles: sugar that expands into ordinary intent entries.

An ``interfaces`` entry names a versioned profile (``builtin:usb2@1``), binds nets to its roles and gives
the implementation values the profile cannot know. Expansion produces plain ``net_classes``, ``diff_pairs``,
``limits`` and ``constraints`` entries, every one ``status: proposed`` with provenance ``policy`` and the
profile's citations, so the approval path is the usual one and nothing a profile writes is in force until a
person approves it.

Two kinds of value, kept apart:

* protocol values (an impedance, a capacitor window) ship in the profile with a citation and a confidence
  label (``primary`` / ``secondary`` / ``practice``);
* implementation values (skew windows, distances, tolerances the sources disagree on) are required inputs
  from the interface entry's ``params``. A missing one is listed as "profile incomplete"; it is never
  replaced by a guess. Inputs under ``optional`` are used when given and are not reported when absent.

A ``limit_values`` list sets a rule parameter on every bound net with its own citations (the return-via
radius of a multi-gigabit class, for example). A required or optional input with a ``matched_group`` field
proposes one ``matched_groups`` entry over the positive nets of the bound pairs (the lane group whose delay
skew TIMING-DELAY judges).

An ``esd`` section marks the bound nets as lines that leave the board: the expansion proposes a per-net
``ESD-FIRST.check_unprotected`` limit for each, so a connector pad on such a net with no protection part on
its net is reported. Bind the nets as they are at the connector (before a series part or a choke).

Pure: the parsed profile data is passed in (``copperlint.io.profile_loader`` reads the packaged files).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, cast

PROFILE_SCHEMA: Final = "copperlint/profile@0"
REF_RE: Final = re.compile(r"^builtin:([a-z][a-z0-9_]*)@([0-9]+)$")
_ID_RE: Final = re.compile(r"[^A-Za-z0-9_-]")


class ProfileError(ValueError):
    """A profile reference or interface entry that cannot be expanded."""


def _map(x: object) -> Mapping[str, Any]:
    return cast("Mapping[str, Any]", x) if isinstance(x, Mapping) else {}


def _list(x: object) -> list[Any]:
    return cast("list[Any]", x) if isinstance(x, list) else []


def parse_ref(ref: str) -> tuple[str, int]:
    m = REF_RE.match(ref)
    if m is None:
        raise ProfileError(f"profile reference {ref!r} is not of the form builtin:<name>@<version>")
    return m.group(1), int(m.group(2))


@dataclass(frozen=True, slots=True)
class Expansion:
    entries: Mapping[str, list[dict[str, Any]]]
    """Section name to proposed entries."""
    incomplete: tuple[str, ...]
    """One line per required input the interface entry did not give."""
    notes: tuple[str, ...] = field(default=())

    def draft(self, project_name: str) -> dict[str, Any]:
        """A draft intent document holding only the expansion, ready for ``intent propose-merge``."""
        doc: dict[str, Any] = {"schema": "copperlint/intent@0", "project": {"name": project_name}}
        for section in sorted(self.entries):
            if self.entries[section]:
                doc[section] = self.entries[section]
        return doc


def _cites(items: Sequence[Any]) -> list[dict[str, Any]]:
    keep = ("title", "url", "ref_text", "quote")
    return [{k: c[k] for k in keep if k in c} for c in (_map(i) for i in items)][:5]


def _id(*parts: str) -> str:
    s = _ID_RE.sub("-", "-".join(parts))
    return s if s[:1].isalpha() else "i" + s


def _prov(profile: Mapping[str, Any], iface: str, why: str) -> dict[str, Any]:
    return {
        "by": "policy",
        "source": f"profile:{profile['name']}@{profile['version']}",
        "evidence": f"interface {iface}: {why}"[:300],
    }


def _bound_nets(bind: Mapping[str, Any]) -> tuple[list[tuple[str, str]], list[str]]:
    pairs: list[tuple[str, str]] = []
    for p in _list(bind.get("pairs")):
        pm = _map(p)
        if isinstance(pm.get("p"), str) and isinstance(pm.get("n"), str):
            pairs.append((str(pm["p"]), str(pm["n"])))
    nets = [str(n) for n in _list(bind.get("nets"))]
    for p, n in pairs:
        nets.extend((p, n))
    return pairs, sorted(set(nets))


def expand(
    profile: Mapping[str, Any],
    interface: Mapping[str, Any],
    *,
    known_nets: frozenset[str],
    existing_pairs: frozenset[frozenset[str]] = frozenset(),
) -> Expansion:
    """Proposed entries for one ``interfaces`` entry. ``profile`` is the parsed profile file."""
    if profile.get("schema") != PROFILE_SCHEMA:
        raise ProfileError(f"profile schema {profile.get('schema')!r} is not {PROFILE_SCHEMA}")
    iid = str(interface.get("id", ""))
    if not iid:
        raise ProfileError("interface entry without id")
    pairs, nets = _bound_nets(_map(interface.get("bind")))
    roles = _map(profile.get("roles"))
    uses_pairs = "pairs" in roles
    if not nets:
        raise ProfileError(f"interface {iid}: nothing bound ({'pairs' if uses_pairs else 'nets'} expected)")
    missing = [n for n in nets if n not in known_nets]
    if missing:
        raise ProfileError(f"interface {iid}: not nets of the board: {', '.join(missing)}")
    params = _map(interface.get("params"))
    values = _map(profile.get("values"))
    required = _map(profile.get("required"))
    entries: dict[str, list[dict[str, Any]]] = {}
    incomplete: list[str] = []
    notes: list[str] = []

    def add(section: str, entry: dict[str, Any]) -> None:
        entries.setdefault(section, []).append(entry)

    # protocol values and the net class
    nc: dict[str, Any] = {
        "id": _id(iid, "class"),
        "provenance": _prov(profile, iid, str(profile.get("title", ""))),
        "status": "proposed",
        "nets": nets,
        "kind": "high_speed",
    }
    cites: list[Any] = []
    for key in ("diff_impedance_ohm", "impedance_tol_pct"):
        v = _map(values.get(key))
        if "value" in v:
            nc[key] = v["value"]
            cites.extend(_list(v.get("citations")))
            if v.get("note"):
                notes.append(f"{iid}: {key}: {v['note']}")
    if "diff_impedance_ohm" in nc and not pairs:
        nc.pop("diff_impedance_ohm")
        nc.pop("impedance_tol_pct", None)
    for key, req in required.items():
        spec = _map(req)
        given = params.get(key)
        if given is None:
            incomplete.append(
                f"{iid}: profile {profile['name']} incomplete: needs {key} ({spec.get('why', '')})"
            )
            continue
        if spec.get("net_class_field"):
            nc[str(spec["net_class_field"])] = given
    nc["citations"] = _cites(cites)
    if not nc["citations"]:
        nc.pop("citations")
    add("net_classes", nc)
    # pairs
    for p, n in pairs:
        if frozenset((p, n)) in existing_pairs:
            continue
        add(
            "diff_pairs",
            {
                "id": _id(iid, p, n),
                "provenance": _prov(profile, iid, "bound pair"),
                "status": "proposed",
                "p": p,
                "n": n,
            },
        )
    # limits from required inputs and protocol windows
    seq = 0

    def limit(rule: str, param: str, value: Any, net: str, why: str, cites_: Sequence[Any] = ()) -> None:
        nonlocal seq
        seq += 1
        e: dict[str, Any] = {
            "id": _id(iid, "lim", str(seq)),
            "provenance": _prov(profile, iid, why),
            "status": "proposed",
            "rule": rule,
            "param": param,
            "value": value,
            "on": {"net": net},
        }
        if cites_:
            e["citations"] = _cites(cites_)
        add("limits", e)

    esd = _map(profile.get("esd"))
    if esd.get("unprotected") is True:
        for net in nets:
            limit(
                "ESD-FIRST",
                "check_unprotected",
                True,
                net,
                "the line leaves the board: it needs a protection part on its net at the connector",
                _list(esd.get("citations")),
            )
    # protocol-class limit values (a rule parameter the interface class sets, with its citations)
    for lv in _list(profile.get("limit_values")):
        lvm = _map(lv)
        for net in nets:
            limit(
                str(lvm["rule"]),
                str(lvm["param"]),
                lvm["value"],
                net,
                str(lvm.get("why", "interface class value")),
                _list(lvm.get("citations")),
            )
    optional = _map(profile.get("optional"))
    for key, req in [*required.items(), *optional.items()]:
        spec = _map(req)
        given = params.get(key)
        if given is None:
            continue
        grp = _map(spec.get("matched_group"))
        if grp:
            members = sorted({p for p, _ in pairs}) if pairs else nets
            add(
                "matched_groups",
                {
                    "id": _id(iid, "delay"),
                    "provenance": _prov(profile, iid, f"{key} given by the interface entry"),
                    "status": "proposed",
                    "nets": members,
                    str(grp["field"]): given,
                },
            )
        for target in _list(spec.get("limits")):
            t = _map(target)
            for net in nets:
                limit(str(t["rule"]), str(t["param"]), given, net, f"{key} given by the interface entry")
        con = _map(spec.get("constraint"))
        if con:
            for net in nets:
                add(
                    "constraints",
                    {
                        "id": _id(iid, "len", net),
                        "provenance": _prov(profile, iid, f"{key} given by the interface entry"),
                        "status": "proposed",
                        "kind": con["kind"],
                        "purpose": f"{profile['title']}: length budget of {net}"[:300],
                        "net": net,
                        str(con["field"]): given,
                    },
                )
    windows = _map(profile.get("ac_cap_windows_nf"))
    if windows:
        gen = params.get("gen")
        win: Mapping[str, Any] = _map(windows.get(str(gen))) if gen is not None else {}
        if not win:
            incomplete.append(f"{iid}: profile {profile['name']} incomplete: needs gen ({sorted(windows)})")
        else:
            cite: list[Any] = [{k: win[k] for k in ("url", "ref_text", "quote") if k in win}]
            for net in nets:
                limit(
                    "ACCAP-POS", "min_cap_nf", win["min"], net, f"generation {gen} AC capacitor window", cite
                )
                limit(
                    "ACCAP-POS", "max_cap_nf", win["max"], net, f"generation {gen} AC capacitor window", cite
                )
    return Expansion(entries, tuple(incomplete), tuple(notes))
