"""Characteristic impedance and propagation delay of PCB traces from closed forms.

Pure functions: integer nanometres in, integers out (impedance in milliohm, delay in femtoseconds per
millimetre, effective permittivity in millionths). No dependency, no file or network access. The only float
work is the closed forms below; results are rounded to integers so a report stays byte-identical across
platforms.

Models (all quasi-static, lossless, no dispersion):

* Microstrip, single: Hammerstad and Jensen, "Accurate models for microstrip computer-aided design",
  IEEE MTT-S Digest 1980, pp. 407-409, with their strip-thickness correction (equations as reproduced in
  the Qucs technical documentation, microstrip chapter). Stated error of the model against the quasi-static
  solution: impedance better than 0.01 % (W/h <= 1) and 0.03 % (W/h <= 1000), effective permittivity better
  than 0.2 % for er < 128 and 0.01 <= W/h <= 100.
* Stripline, centred between two planes: Wheeler's thick-strip form (Wheeler, IEEE MTT-26, 1978), which
  reduces to Cohn's exact zero-thickness solution (Cohn, IRE MTT-3, 1955, via elliptic integrals); the code
  evaluates Cohn's form with an arithmetic-geometric mean and uses it as the zero-thickness check. Against
  Cohn the thick form agrees to 0.2 % at t -> 0, against the IPC-2141 stripline form within 3 % over
  0.05 <= w/b <= 0.4, t/b <= 0.1.
* Offset stripline: two centred lines in parallel capacitance (each plane taken with its mirror image),
  Z = 2 Za Zb / (Za + Zb). An approximation; wider error than the centred case.
* Differential pairs (edge coupled): the IPC-2141 coupling factors,
  microstrip Zdiff = 2 Z0 (1 - 0.48 exp(-0.96 s/h)), stripline Zdiff = 2 Z0 (1 - 0.347 exp(-2.9 s/b)).
  Empirical fits; they ignore the pair's own thickness effect on the gap.

Accuracy against a built board is bounded by the inputs, not by the formulas: dielectric constant tolerance,
laminate thickness tolerance, etch factor, solder mask and glass weave. Solder mask over an outer-layer
trace is modelled by ``coating_rise`` below when the caller gives a ``Coat``; without one bare copper is
assumed. ``Impedance.accuracy_pct`` is the figure a report should state:
5 % for a single line and 10 % for a pair, the usual range of IPC-2141A style closed forms. A fab-supplied
width table (fab profile) beats this calculation where it applies.

Solder mask (coated microstrip). The quasi-static definition of the effective permittivity is the ratio of
the line capacitance with its dielectrics to the capacitance with all of them replaced by air, and
``Z0 = Z0_uncoated * sqrt(er_eff / er_eff_coated)`` (Pozar, Microwave Engineering, microstrip section;
Hammerstad and Jensen 1980). No closed form for the capacitance rise caused by a thin coating could be
retrieved from a primary source (Wadell, Transmission Line Design Handbook 1991, and the IPC-2141A
embedded-microstrip form were looked for and not found in readable form), so ``coating_rise`` is a power-law
fit of the relative rise ``er_eff_coated / er_eff - 1`` to a two-dimensional finite-difference solution of
Laplace's equation (conformal coating of thickness c over copper and laminate, strip thickness 18 to
70 um, substrate er 3.3 to 10.2, coating er 2.5 to 4.5, w 0.1 to 1.2 mm, c 10 to 40 um, w/h 0.5 to 6):
``rise = 0.338 (c/w)^0.693 (er_c - 1)^0.648 er^-0.202``. Residual of the fit against that solution: below
0.6 percentage points of impedance. Published rules of thumb agree in size (mask lowers a 50 ohm line by
1 to 3 ohm, 2 to 5 % rise of er_eff). Heuristic: the fit is a stated approximation, not a published formula.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from copperlint.core.units import Nm

ETA0_OHM: Final = 376.730313668
"""Impedance of free space."""
C_MM_PER_FS: Final = 299_792_458.0e3 / 1e15
"""Speed of light in mm per femtosecond (299 792 458 m/s)."""
ACCURACY_SINGLE_PCT: Final = 5.0
ACCURACY_PAIR_PCT: Final = 10.0
ACCURACY_OFFSET_PCT: Final = 8.0
MODEL_VERSION: Final = "copperlint/impedance@2"

Kind = Literal["microstrip", "stripline", "offset_stripline"]


@dataclass(frozen=True, slots=True)
class Coat:
    """A solder-mask coating over the outer-layer trace: thickness (nm) over the laminate and relative
    permittivity x 1000."""

    thickness: Nm
    er_milli: int


@dataclass(frozen=True, slots=True)
class Impedance:
    z0_mohm: int
    """Characteristic impedance (milliohm): single-ended, or differential for pair functions."""
    er_eff_micro: int
    """Effective relative permittivity x 1e6."""
    delay_fs_per_mm: int
    accuracy_pct: float
    model: str
    z_single_mohm: int = 0
    """Single-ended impedance of one line of a pair (0 for single lines)."""
    coat_rise_ppm: int = 0
    """Relative rise of the effective permittivity caused by the coating x 1e6 (0: bare copper)."""

    @property
    def z0_ohm(self) -> float:
        return self.z0_mohm / 1000.0

    @property
    def er_eff(self) -> float:
        return self.er_eff_micro / 1e6


def _delay_fs_per_mm(er_eff: float) -> int:
    return round(math.sqrt(er_eff) / C_MM_PER_FS)


def _pack(
    z: float, er_eff: float, accuracy: float, model: str, z_single: float = 0.0, rise: float = 0.0
) -> Impedance:
    return Impedance(
        round(z * 1000),
        round(er_eff * 1e6),
        _delay_fs_per_mm(er_eff),
        accuracy,
        model,
        round(z_single * 1000),
        round(rise * 1e6),
    )


def _check(**dims: int) -> None:
    for name, v in dims.items():
        if v <= 0:
            raise ValueError(f"{name} must be positive, got {v}")


# --------------------------------------------------------------------------- microstrip


def _zl1(u: float) -> float:
    """Impedance in air of a microstrip of normalised width ``u = W/h`` (H and J equations 11.4, 11.6)."""
    f = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / u) ** 0.7528))
    return ETA0_OHM / (2.0 * math.pi) * math.log(f / u + math.sqrt(1.0 + (2.0 / u) ** 2))


def _er_eff0(u: float, er: float) -> float:
    a = (
        1.0
        + math.log((u**4 + (u / 52.0) ** 2) / (u**4 + 0.432)) / 49.0
        + math.log(1.0 + (u / 18.1) ** 3) / 18.7
    )
    b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
    return (er + 1.0) / 2.0 + (er - 1.0) / 2.0 * (1.0 + 10.0 / u) ** (-a * b)


def _microstrip(w: float, h: float, t: float, er: float) -> tuple[float, float]:
    """``(Z0 ohm, er_eff)`` of a microstrip; lengths in any one unit."""
    u = w / h
    if t > 0.0:
        du1 = (t / (h * math.pi)) * math.log(
            1.0 + 4.0 * math.e / ((t / h) / math.tanh(math.sqrt(6.517 * u)) ** 2)
        )
        dur = 0.5 * du1 * (1.0 + 1.0 / math.cosh(math.sqrt(er - 1.0)))
        u1, ur = u + du1, u + dur
        eeff_r = _er_eff0(ur, er)
        z_r = _zl1(ur) / math.sqrt(eeff_r)
        eeff = eeff_r * (_zl1(u1) / _zl1(ur)) ** 2
        return z_r, eeff
    eeff = _er_eff0(u, er)
    return _zl1(u) / math.sqrt(eeff), eeff


def coating_rise(width: Nm, er_milli: int, coat: Coat) -> float:
    """Relative rise ``er_eff_coated / er_eff - 1`` of a microstrip of ``width`` under ``coat`` (see the
    module text: a fit, valid for 0.1 <= w <= 1.2 mm and 10 <= c <= 40 um; outside it the same form is
    extrapolated and the result is only indicative). Zero for a coating of no thickness or of er <= 1."""
    _check(width=width, er_milli=er_milli)
    if coat.thickness <= 0 or coat.er_milli <= 1000:
        return 0.0
    return (
        0.338
        * (coat.thickness / width) ** 0.693
        * ((coat.er_milli - 1000) / 1000.0) ** 0.648
        * (er_milli / 1000.0) ** -0.202
    )


def _coated(z: float, e: float, width: Nm, er_milli: int, coat: Coat | None) -> tuple[float, float, float]:
    """``(Z0, er_eff, rise)`` after the coating: Z0 falls with the square root of the permittivity rise."""
    if coat is None:
        return z, e, 0.0
    rise = coating_rise(width, er_milli, coat)
    return z / math.sqrt(1.0 + rise), e * (1.0 + rise), rise


def microstrip(width: Nm, height: Nm, thickness: Nm, er_milli: int, coat: Coat | None = None) -> Impedance:
    """Single microstrip: trace ``width`` and ``thickness`` over a plane at dielectric ``height``;
    ``er_milli`` is the relative permittivity x 1000; ``coat`` is the solder mask over the trace (None:
    bare copper)."""
    _check(width=width, height=height, er_milli=er_milli)
    z, e = _microstrip(width, height, max(thickness, 0), er_milli / 1000.0)
    z, e, rise = _coated(z, e, width, er_milli, coat)
    model = "microstrip: Hammerstad-Jensen with thickness"
    if coat is not None:
        model += ", solder mask fit"
    return _pack(z, e, ACCURACY_SINGLE_PCT, model, rise=rise)


def diff_microstrip(
    width: Nm, gap: Nm, height: Nm, thickness: Nm, er_milli: int, coat: Coat | None = None
) -> Impedance:
    """Edge-coupled microstrip pair: ``gap`` is the edge-to-edge spacing. ``z0_mohm`` is the differential
    impedance, ``z_single_mohm`` that of one line alone. The coating scales both by the same factor."""
    _check(width=width, gap=gap, height=height, er_milli=er_milli)
    z, e = _microstrip(width, height, max(thickness, 0), er_milli / 1000.0)
    z, e, rise = _coated(z, e, width, er_milli, coat)
    zd = 2.0 * z * (1.0 - 0.48 * math.exp(-0.96 * gap / height))
    model = "diff microstrip: Hammerstad-Jensen, IPC-2141 coupling"
    if coat is not None:
        model += ", solder mask fit"
    return _pack(zd, e, ACCURACY_PAIR_PCT, model, z, rise)


# --------------------------------------------------------------------------- stripline


def _agm(a: float, b: float) -> float:
    for _ in range(60):
        a, b = (a + b) / 2.0, math.sqrt(a * b)
    return a


def cohn_stripline_ohm(width: float, spacing: float, er: float) -> float:
    """Zero-thickness centred stripline, exact (Cohn): ``30 pi / sqrt(er) K(k) / K(k')``,
    ``k = sech(pi w / 2b)``. Used as the reference of the thick form and in the tests."""
    x = math.pi * width / (2.0 * spacing)
    k, kp = 1.0 / math.cosh(x), math.tanh(x)
    return 30.0 * math.pi / math.sqrt(er) * _agm(1.0, k) / _agm(1.0, kp)


def _stripline(w: float, b: float, t: float, er: float) -> float:
    """Centred stripline of plane spacing ``b``, Wheeler's thick-strip form."""
    if t <= 0.0:
        return cohn_stripline_ohm(w, b, er)
    m = 6.0 * (b - t) / (3.0 * b - t)
    dw = (t / math.pi) * (1.0 - 0.5 * math.log((t / (2.0 * b - t)) ** 2 + (0.0796 * t / (w + 1.1 * t)) ** m))
    ratio = (b - t) / (w + dw)
    p = 8.0 / math.pi * ratio
    return 30.0 / math.sqrt(er) * math.log(1.0 + 4.0 / math.pi * ratio * (p + math.sqrt(p * p + 6.27)))


def stripline(width: Nm, spacing: Nm, thickness: Nm, er_milli: int) -> Impedance:
    """Centred stripline: ``spacing`` is the distance between the two planes (b)."""
    _check(width=width, spacing=spacing, er_milli=er_milli)
    if thickness >= spacing:
        raise ValueError("thickness must be below the plane spacing")
    er = er_milli / 1000.0
    return _pack(
        _stripline(width, spacing, max(thickness, 0), er),
        er,
        ACCURACY_SINGLE_PCT,
        "stripline: Wheeler thick strip (Cohn at zero thickness)",
    )


def offset_stripline(width: Nm, below: Nm, above: Nm, thickness: Nm, er_milli: int) -> Impedance:
    """Stripline off centre: dielectric ``below`` and ``above`` the trace to the two planes."""
    _check(width=width, below=below, above=above, er_milli=er_milli)
    er = er_milli / 1000.0
    t = max(thickness, 0)
    za = _stripline(width, 2 * below + t, t, er)
    zb = _stripline(width, 2 * above + t, t, er)
    return _pack(
        2.0 * za * zb / (za + zb),
        er,
        ACCURACY_OFFSET_PCT,
        "offset stripline: parallel capacitance of two centred lines",
    )


def diff_stripline(width: Nm, gap: Nm, below: Nm, above: Nm, thickness: Nm, er_milli: int) -> Impedance:
    """Edge-coupled stripline pair (centred when ``below == above``). ``b`` of the coupling term is the
    plane-to-plane distance ``below + above + thickness``."""
    single = offset_stripline(width, below, above, thickness, er_milli)
    b = below + above + max(thickness, 0)
    z = single.z0_mohm / 1000.0
    zd = 2.0 * z * (1.0 - 0.347 * math.exp(-2.9 * gap / b))
    return _pack(zd, er_milli / 1000.0, ACCURACY_PAIR_PCT, "diff stripline: Wheeler, IPC-2141 coupling", z)


# --------------------------------------------------------------------------- synthesis


def width_for(
    target_mohm: int, z_of_width: Callable[[Nm], Impedance], lo: Nm = 10_000, hi: Nm = 20_000_000
) -> Nm | None:
    """Smallest width (nm) whose impedance does not exceed ``target_mohm``, by integer bisection, or None
    when the target is not between the values at ``lo`` and ``hi``. ``z_of_width`` maps a width in nm to an
    ``Impedance``; impedance falls as the width grows."""
    f = z_of_width
    if f(lo).z0_mohm < target_mohm or f(hi).z0_mohm > target_mohm:
        return None
    a, b = lo, hi  # f(a) >= target >= f(b)
    while b - a > 1:
        mid = (a + b) // 2
        if f(mid).z0_mohm > target_mohm:
            a = mid
        else:
            b = mid
    return b
