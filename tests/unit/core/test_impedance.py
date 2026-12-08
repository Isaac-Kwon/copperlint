"""Impedance and delay closed forms against published values and against each other."""

from __future__ import annotations

import pytest

from copperlint.core import impedance as imp

UM = 1000


def test_pozar_microstrip_example() -> None:
    """Pozar, Microwave Engineering, microstrip design example: er 2.2, h 1.27 mm, W/h 3.081 gives 50 ohm,
    effective permittivity 1.87 (his Wheeler-style form; Hammerstad-Jensen agrees within 1 %)."""
    z = imp.microstrip(round(3.081 * 1270 * UM), 1270 * UM, 0, 2200)
    assert abs(z.z0_ohm - 50.0) < 0.5
    assert abs(z.er_eff - 1.87) < 0.02


def test_rogers_ro4003_50_ohm_width() -> None:
    """RO4003C (er 3.55), 20 mil (0.508 mm) core: the usual 50 ohm line is about 1.1 mm wide."""
    w = imp.width_for(50_000, lambda w: imp.microstrip(w, 508 * UM, 17 * UM, 3550))
    assert w is not None and 1_050 * UM < w < 1_200 * UM


def test_microstrip_thickness_lowers_impedance() -> None:
    thin = imp.microstrip(350 * UM, 200 * UM, 0, 4500)
    thick = imp.microstrip(350 * UM, 200 * UM, 35 * UM, 4500)
    assert thick.z0_mohm < thin.z0_mohm
    assert thick.er_eff_micro < thin.er_eff_micro  # more of the field in air


def test_microstrip_monotonic_in_width_and_height() -> None:
    zs = [imp.microstrip(w * UM, 200 * UM, 35 * UM, 4300).z0_mohm for w in (100, 150, 200, 300, 500)]
    assert zs == sorted(zs, reverse=True)
    assert (
        imp.microstrip(300 * UM, 300 * UM, 35 * UM, 4300).z0_mohm
        > imp.microstrip(300 * UM, 200 * UM, 35 * UM, 4300).z0_mohm
    )


@pytest.mark.parametrize("w_over_b", [0.05, 0.1, 0.2, 0.4])
def test_wheeler_matches_cohn_at_zero_thickness(w_over_b: float) -> None:
    b = 1_000_000
    thin = imp.stripline(round(w_over_b * b), b, 100, 1000).z0_ohm  # 0.1 um strip
    exact = imp.cohn_stripline_ohm(w_over_b * b, b, 1.0)
    assert abs(thin - exact) / exact < 0.003


def test_cohn_wide_strip_limit() -> None:
    """Parallel-plate limit: Z0 -> 94.25 b / (w sqrt(er))."""
    assert abs(imp.cohn_stripline_ohm(20.0, 1.0, 4.0) - 94.25 / 2.0 / (20.0 + 0.441)) < 0.01


def test_stripline_thick_form_close_to_ipc_2141() -> None:
    """IPC-2141 stripline Z0 = 60/sqrt(er) ln(4b / (0.67 pi (0.8 w + t))), w/b < 0.35, t/b < 0.25."""
    import math

    for w, t in ((100, 18), (150, 35), (200, 35), (120, 35)):
        b = 400.0
        ipc = 60 / math.sqrt(4.2) * math.log(4 * b / (0.67 * math.pi * (0.8 * w + t)))
        ours = imp.stripline(w * UM, round(b * UM), t * UM, 4200).z0_ohm
        assert abs(ours - ipc) / ipc < 0.06


def test_stripline_delay_is_sqrt_er() -> None:
    z = imp.stripline(100 * UM, 400 * UM, 35 * UM, 4000)
    assert z.er_eff_micro == 4_000_000
    assert abs(z.delay_fs_per_mm - 2 * 3335.64) < 1  # 3.3356 ps per mm times sqrt(4)


def test_offset_stripline_between_the_centred_extremes() -> None:
    centred = imp.stripline(120 * UM, 400 * UM, 35 * UM, 4200).z0_mohm
    off = imp.offset_stripline(120 * UM, 100 * UM, 265 * UM, 35 * UM, 4200).z0_mohm
    assert off < centred
    assert imp.offset_stripline(120 * UM, 182_500, 182_500, 35 * UM, 4200).z0_mohm == centred


def test_differential_pair_coupling() -> None:
    far = imp.diff_microstrip(150 * UM, 2_000 * UM, 200 * UM, 35 * UM, 4300)
    near = imp.diff_microstrip(150 * UM, 100 * UM, 200 * UM, 35 * UM, 4300)
    assert far.z0_mohm > near.z0_mohm
    assert abs(far.z0_mohm - 2 * far.z_single_mohm) < 0.02 * far.z0_mohm  # uncoupled limit
    assert near.accuracy_pct == 10.0


def test_width_for_is_minimal_and_none_out_of_range() -> None:
    def f(w: int) -> imp.Impedance:
        return imp.microstrip(w, 200 * UM, 35 * UM, 4300)

    w = imp.width_for(50_000, f)
    assert w is not None and f(w).z0_mohm <= 50_000 < f(w - 1).z0_mohm
    assert imp.width_for(1_000, f) is None


def test_deterministic_and_integer_valued() -> None:
    a = imp.diff_stripline(100 * UM, 120 * UM, 200 * UM, 200 * UM, 35 * UM, 4200)
    assert a == imp.diff_stripline(100 * UM, 120 * UM, 200 * UM, 200 * UM, 35 * UM, 4200)
    assert all(isinstance(v, int) for v in (a.z0_mohm, a.er_eff_micro, a.delay_fs_per_mm))


def test_bad_inputs() -> None:
    with pytest.raises(ValueError):
        imp.microstrip(0, 200 * UM, 0, 4000)
    with pytest.raises(ValueError):
        imp.stripline(100 * UM, 30 * UM, 35 * UM, 4000)
