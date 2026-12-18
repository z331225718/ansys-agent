"""Unit parsing and formatting helpers.

The public API and native Ansys bridge use SI units internally (metres, hertz,
ohms).  Humans and agents can write compound values such as ``0.127mm`` or
``1GHz`` on the CLI and in the web UI.
"""
from __future__ import annotations

import math
import re

LENGTH_TO_METERS: dict[str, float] = {
    "m": 1.0,
    "meter": 1.0,
    "meters": 1.0,
    "mm": 1e-3,
    "millimeter": 1e-3,
    "millimeters": 1e-3,
    "cm": 1e-2,
    "um": 1e-6,
    "µm": 1e-6,
    "μm": 1e-6,
    "micron": 1e-6,
    "microns": 1e-6,
    "nm": 1e-9,
    "mil": 2.54e-5,
    "mils": 2.54e-5,
    "in": 0.0254,
    "inch": 0.0254,
    "inches": 0.0254,
}

FREQUENCY_TO_HZ: dict[str, float] = {
    "hz": 1.0,
    "khz": 1e3,
    "mhz": 1e6,
    "ghz": 1e9,
    "thz": 1e12,
}

# Human-facing dimensions from the Ansys tool are millimetres.
DEFAULT_LENGTH_UNIT = "mm"
DEFAULT_FREQUENCY_UNIT = "GHz"
DEFAULT_IMPEDANCE_UNIT = "ohm"


class UnitError(ValueError):
    """Raised for malformed or unsupported compound values."""


_NUM_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zµμΩω]+)?\s*$"
)


def _parse_number_and_unit(text: str | int | float) -> tuple[float, str | None]:
    if isinstance(text, (int, float)):
        value = float(text)
        if not math.isfinite(value):
            raise UnitError("value must be finite")
        return value, None
    if not isinstance(text, str):
        raise UnitError(f"expected a number or string, got {type(text).__name__}")
    match = _NUM_RE.match(text)
    if not match:
        raise UnitError(f"cannot parse numeric value: {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise UnitError("value must be finite")
    return value, match.group(2)


def _clean(value: float) -> float:
    """Strip binary floating-point fuzz from human unit conversions.

    For example 200 * 1e-6 otherwise becomes 0.00019999999999999998 m while
    200e-6 is 0.0002 m; Ansys' iterative solver preserves that input difference
    in the last digits of its output. 15 significant digits matches the
    vendor's response precision and keeps CLI/API inputs deterministic.
    """
    return float(f"{value:.15g}")


def length_to_m(value: str | int | float, default_unit: str = DEFAULT_LENGTH_UNIT) -> float:
    number, unit = _parse_number_and_unit(value)
    unit = (unit or default_unit).lower().replace("μ", "u").replace("µ", "u")
    if unit not in LENGTH_TO_METERS:
        raise UnitError(f"unsupported length unit {unit!r}; use mm, mil, um, in, or m")
    return _clean(number * LENGTH_TO_METERS[unit])


def frequency_to_hz(value: str | int | float, default_unit: str = DEFAULT_FREQUENCY_UNIT) -> float:
    number, unit = _parse_number_and_unit(value)
    unit = (unit or default_unit).lower()
    if unit not in FREQUENCY_TO_HZ:
        raise UnitError(f"unsupported frequency unit {unit!r}; use Hz, MHz, GHz, or THz")
    return _clean(number * FREQUENCY_TO_HZ[unit])


def impedance_to_ohm(value: str | int | float) -> float:
    number, unit = _parse_number_and_unit(value)
    unit = (unit or DEFAULT_IMPEDANCE_UNIT).lower()
    if unit not in {"ohm", "ohms", "Ω", "ω", "r"}:
        # The regex only admits letters, so Ω never reaches here; kept for clarity.
        raise UnitError(f"unsupported impedance unit {unit!r}; use ohm")
    return _clean(number)


def parse_engine_quantity(text: str, kind: str) -> float:
    """Parse an Ansys response quantity such as ``49.2ohm`` or ``0.15mm``.

    The vendor wrapper returns decimal strings with a unit suffix and uses
    ``-1`` as a failure sentinel for synthesis.
    """
    if not isinstance(text, str):
        raise UnitError(f"unexpected engine quantity type: {type(text).__name__}")
    s = text.strip()
    if not s:
        raise UnitError("empty engine quantity")
    match = re.match(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zµμ]*)$", s)
    if not match:
        raise UnitError(f"cannot parse engine quantity: {text!r}")
    value = float(match.group(1))
    unit = match.group(2).lower().replace("μ", "u").replace("µ", "u")
    if not math.isfinite(value):
        raise UnitError("engine returned a non-finite value")
    if value < 0:
        raise UnitError(f"engine returned a negative {kind}: {text!r}")
    if kind == "impedance":
        if unit and unit not in {"ohm", "ohms"}:
            raise UnitError(f"unexpected impedance unit: {unit!r}")
        return value
    if kind == "length":
        if unit in LENGTH_TO_METERS:
            return value * LENGTH_TO_METERS[unit]
        if not unit:
            # The vendor synthesis response is always in mm; be conservative.
            return value * 1e-3
        raise UnitError(f"unexpected length unit: {unit!r}")
    raise UnitError(f"unknown quantity kind: {kind!r}")


def format_length_m(meters: float, unit: str = DEFAULT_LENGTH_UNIT) -> str:
    unit_l = unit.lower()
    if unit_l not in LENGTH_TO_METERS:
        raise UnitError(f"unsupported output length unit: {unit}")
    value = meters / LENGTH_TO_METERS[unit_l]
    return f"{value:.15g} {unit_l}"


def format_frequency_hz(hz: float) -> str:
    if hz >= 1e9 and hz % 1e9 == 0:
        return f"{hz / 1e9:g} GHz"
    if hz >= 1e9:
        return f"{hz / 1e9:.12g} GHz"
    if hz >= 1e6:
        return f"{hz / 1e6:.12g} MHz"
    if hz >= 1e3:
        return f"{hz / 1e3:.12g} kHz"
    return f"{hz:.12g} Hz"
