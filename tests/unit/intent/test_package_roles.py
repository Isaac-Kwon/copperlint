"""Package class and part role tables against names from the committed boards and KiCad libraries."""

from pathlib import Path

import pytest

from copperlint.intent.components import (
    PACKAGE_CLASSES,
    PART_ROLES,
    classify_package,
    classify_role,
    package_table_from_data,
    role_table_from_data,
)
from copperlint.io.component_loader import load_tables, scan_board_models

PACKAGES, ROLES = load_tables()
FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "boards"

PACKAGE_CASES = [
    ("Capacitor_SMD:C_0201_0603Metric", "chip_0201"),
    ("Resistor_SMD:R_0402_1005Metric", "chip_0402"),
    ("Capacitor_SMD:C_0603_1608Metric", "chip_0603"),
    ("Resistors_SMD:R_0603", "chip_0603"),
    ("LED_SMD:LED_0603_1608Metric", "chip_0603"),
    ("Resistor_SMD:R_0805_2012Metric_Pad1.20x1.40mm_HandSolder", "chip_0805"),
    ("Capacitor_SMD:C_1206_3216Metric", "chip_1206plus"),
    ("Capacitor_SMD:C_1210_3225Metric_Pad1.33x2.70mm_HandSolder", "chip_1206plus"),
    ("Resistor_SMD:R_2512_6332Metric", "chip_1206plus"),
    ("Package_TO_SOT_SMD:SOT-23", "sot"),
    ("Package_TO_SOT_SMD:SOT-23-5_HandSoldering", "sot"),
    ("Package_TO_SOT_SMD:SOT-223-3_TabPin2", "sot"),
    ("SMD_Packages:SOD-523", "sot"),
    ("Package_TO_SOT_THT:TO-92L_HandSolder", "tht_generic"),
    ("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "soic"),
    ("Package_SO:SOIC-28W_7.5x17.9mm_P1.27mm", "soic"),
    ("Housings_SOIC:SOIC-14_3.9x8.7mm_Pitch1.27mm", "soic"),
    ("Package_SO:TSSOP-20_4.4x6.5mm_P0.65mm", "ssop_tssop"),
    ("Package_SO:SSOP-16_3.9x4.9mm_P0.635mm", "ssop_tssop"),
    ("Package_SO:MSOP-10_3x3mm_P0.5mm", "ssop_tssop"),
    ("Package_DFN_QFN:QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm", "qfn_dfn"),
    ("Package_DFN_QFN:DFN-8-1EP_3x3mm_P0.65mm_EP1.55x2.4mm", "qfn_dfn"),
    ("Package_DFN_QFN:VQFN-16-1EP_3x3mm_P0.5mm", "qfn_dfn"),
    ("Package_QFP:LQFP-48_7x7mm_P0.5mm", "qfp"),
    ("Package_QFP:TQFP-32_7x7mm_P0.8mm", "qfp"),
    ("Package_BGA:BGA-256_17.0x17.0mm_Layout16x16_P1.0mm", "bga"),
    ("Package_CSP:WLCSP-12_1.403x1.555mm_P0.4mm", "bga"),
    ("Capacitor_SMD:CP_Elec_6.3x5.4", "electrolytic"),
    ("Capacitor_THT:CP_Radial_D10.0mm_P5.00mm", "electrolytic"),
    ("Inductor_SMD:L_Bourns_SRR1260", "inductor_power"),
    ("Inductor_SMD:L_Taiyo-Yuden_NR-6045", "inductor_power"),
    ("Inductor_SMD:L_0805_2012Metric", "chip_0805"),
    ("Crystal:Crystal_HC18-U_Vertical", "crystal"),
    ("Crystals:Crystal_SMD_3225-4pin_3.2x2.5mm", "crystal"),
    ("Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal", "connector"),
    ("Connector_RJ:RJ45_Amphenol_54602-x08_Horizontal", "connector"),
    ("Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm_Vertical", "connector"),
    ("Pin_Headers:Pin_Header_Straight_1x08_Pitch2.54mm", "connector"),
    ("TerminalBlock:TerminalBlock_bornier-3_P5.08mm", "connector"),
    ("Connector_JST:JST_XH_B2B-XH-A_1x02_P2.50mm_Vertical", "connector"),
    ("Diode_SMD:D_SMB_Handsoldering", "diode_power"),
    ("Package_TO_SOT_SMD:TO-252-2", "dpak"),
    ("Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal", "tht_generic"),
    ("Capacitor_THT:C_Disc_D3.8mm_W2.6mm_P2.50mm", "tht_generic"),
    ("LED_THT:LED_D3.0mm", "tht_generic"),
    ("Package_DIP:DIP-8_W7.62mm", "tht_generic"),
    ("MountingHole:MountingHole_3.5mm", "mechanical"),
    ("Symbol:OSHW-Logo_11.4x12mm_SilkScreen", "mechanical"),
    ("HASwitchPlate:ACDC-Converter_MeanWell-IRM-03-x", "module"),
    ("Something:Totally_Unknown_Thing", "unknown"),
]


@pytest.mark.parametrize(("lib_id", "expected"), PACKAGE_CASES)
def test_package_class(lib_id: str, expected: str) -> None:
    assert classify_package(lib_id, PACKAGES) == expected


def test_bare_name_and_case() -> None:
    assert classify_package("c_0402_1005metric", PACKAGES) == "chip_0402"


def test_every_table_class_is_known() -> None:
    assert {r.cls for r in PACKAGES.rules} <= set(PACKAGE_CLASSES)
    assert {r.role for r in ROLES.rules} <= set(PART_ROLES)


def test_committed_boards_have_no_unknown_package() -> None:
    entries = [
        e for f in sorted(FIXTURES.glob("*/*.kicad_pcb")) for e in scan_board_models(f.read_text("utf-8"))
    ]
    assert len(entries) > 60
    unknown = [e.lib_id for e in entries if classify_package(e.lib_id, PACKAGES) == "unknown"]
    assert unknown == []


ROLE_CASES = [
    ({"symbol_lib_id": "Regulator_Linear:AMS1117-3.3"}, "ldo"),
    ({"symbol_lib_id": "Regulator_Switching:LM2596S-5"}, "buck"),
    ({"symbol_lib_id": "Regulator_Linear:LM317_TO-220"}, "ldo"),
    ({"symbol_lib_id": "Regulator_Current:LM334"}, "regulator"),
    ({"symbol_lib_id": "MCU_ST_STM32F1:STM32F103C8Tx"}, "mcu"),
    ({"value": "ATtiny84A-SSU"}, "mcu"),
    ({"symbol_lib_id": "Amplifier_Operational:LM358"}, "opamp"),
    ({"value": "TL072"}, "opamp"),
    ({"symbol_lib_id": "Analog_ADC:ADS1115IDGS"}, "adc"),
    ({"symbol_lib_id": "Analog_DAC:MCP4725xxx-xCH"}, "dac"),
    ({"symbol_lib_id": "Device:Crystal_GND24"}, "crystal"),
    ({"value": "16MHz", "ref": "Y1"}, "crystal"),
    ({"symbol_lib_id": "Oscillator:ASE-xxxMHz"}, "oscillator"),
    ({"symbol_lib_id": "Connector:USB_C_Receptacle"}, "connector"),
    ({"symbol_lib_id": "Connector_Generic:Conn_01x04"}, "connector"),
    ({"symbol_lib_id": "Power_Protection:USBLC6-2SC6"}, "esd_tvs"),
    ({"value": "SMBJ5.0A", "ref": "D3"}, "esd_tvs"),
    ({"symbol_lib_id": "Device:LED"}, "led"),
    ({"symbol_lib_id": "Device:R_Small_US"}, "resistor"),
    ({"symbol_lib_id": "Device:C_Polarized"}, "capacitor"),
    ({"symbol_lib_id": "Device:L"}, "inductor"),
    ({"symbol_lib_id": "Device:FerriteBead"}, "ferrite"),
    ({"symbol_lib_id": "Device:Q_NMOS_GSD"}, "mosfet"),
    ({"value": "2N7002", "ref": "Q1"}, "mosfet"),
    ({"symbol_lib_id": "Device:D_Schottky"}, "diode"),
    ({"value": "1N4148", "ref": "D1"}, "diode"),
    ({"ref": "R12"}, "resistor"),
    ({"ref": "C7"}, "capacitor"),
    ({"pintypes": ["power_in", "power_out", "passive"]}, "regulator"),
    ({"value": "mystery", "ref": "U1"}, "other"),
    ({}, "other"),
]


@pytest.mark.parametrize(("evidence", "expected"), ROLE_CASES)
def test_part_role(evidence: dict[str, object], expected: str) -> None:
    assert classify_role(ROLES, **evidence) == expected  # pyright: ignore[reportArgumentType]


def test_committed_board_roles() -> None:
    text = (FIXTURES / "i2c-moisture-sensor" / "i2c-moist-sensor.kicad_pcb").read_text("utf-8")
    roles = {
        e.ref: classify_role(ROLES, value=e.value, ref=e.ref, footprint_lib_id=e.lib_id)
        for e in scan_board_models(text)
    }
    assert roles["R1"] == "resistor"
    assert roles["C1"] == "capacitor"
    assert roles["X1"] == "crystal"
    assert roles["D1"] == "diode"
    assert roles["IC1"] == "mcu"


def test_bad_tables_rejected() -> None:
    with pytest.raises(ValueError):
        package_table_from_data({"package_classes": [{"class": "nope", "pattern": "x"}]})
    with pytest.raises(ValueError):
        role_table_from_data({"part_roles": [{"role": "ldo"}]})
