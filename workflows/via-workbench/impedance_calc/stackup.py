"""Parser and validation for Ansys stackup XML (``<c:Control>`` schema 1.0).

The XML file is kept verbatim and forwarded to the installed Ansys engine.
This module only builds a safe, UI/CLI-friendly model of the same file: layer
order, colours, materials, thicknesses, and a list of valid conductor layers
and reference planes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
import xml.etree.ElementTree as ET
from typing import Any

from .units import LENGTH_TO_METERS

MAX_XML_BYTES = 4 * 1024 * 1024
AUTO_REFERENCE = "auto"
NO_REFERENCE = "none"


class StackupError(ValueError):
    """Raised when an XML document is not a usable Ansys stackup."""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, child_name: str) -> str | None:
    for child in element:
        if _local(child.tag) == child_name:
            return (child.text or "").strip()
    return None


def _property_numbers(element: ET.Element, name: str) -> list[float]:
    for child in element:
        if _local(child.tag) != name:
            continue
        values: list[float] = []
        try:
            raw = (child.text or "").strip()
            if raw:
                values.extend(float(part) for part in raw.replace(",", " ").split())
            for sub in child.iter():
                if sub is child:
                    continue
                if _local(sub.tag) == "Double" and (sub.text or "").strip():
                    values.append(float((sub.text or "").strip()))
        except ValueError as exc:
            raise StackupError(f"non-numeric value inside <{name}>") from exc
        if not all(map(math.isfinite, values)):
            raise StackupError(f"non-finite value inside <{name}>")
        return values
    return []


@dataclass(frozen=True)
class Material:
    name: str
    permittivity: list[float] = field(default_factory=list)
    permeability: list[float] = field(default_factory=list)
    conductivity: list[float] = field(default_factory=list)
    dielectric_loss_tangent: list[float] = field(default_factory=list)
    magnetic_loss_tangent: list[float] = field(default_factory=list)

    @property
    def permittivity_value(self) -> float | None:
        return self.permittivity[0] if self.permittivity else None

    @property
    def loss_tangent_value(self) -> float | None:
        return self.dielectric_loss_tangent[0] if self.dielectric_loss_tangent else None

    @property
    def conductivity_value(self) -> float | None:
        return self.conductivity[0] if self.conductivity else None

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "permittivity": self.permittivity[0] if len(self.permittivity) == 1 else self.permittivity or None,
            "permeability": self.permeability[0] if len(self.permeability) == 1 else self.permeability or None,
            "conductivity_s_per_m": self.conductivity[0] if len(self.conductivity) == 1 else self.conductivity or None,
            "dielectric_loss_tangent": (
                self.dielectric_loss_tangent[0]
                if len(self.dielectric_loss_tangent) == 1
                else self.dielectric_loss_tangent or None
            ),
            "magnetic_loss_tangent": (
                self.magnetic_loss_tangent[0]
                if len(self.magnetic_loss_tangent) == 1
                else self.magnetic_loss_tangent or None
            ),
        }


@dataclass(frozen=True)
class Layer:
    index: int
    name: str
    type: str
    color: str | None
    thickness_value: float
    thickness_m: float
    material: str | None
    fill_material: str | None
    roughness_um: tuple[float | None, float | None, float | None] = (None, None, None)

    @property
    def is_conductor(self) -> bool:
        return self.type in {"conductor", "signal", "power", "ground", "plane"}

    @property
    def is_dielectric(self) -> bool:
        return self.type in {"dielectric", "prepreg", "core"}

    @property
    def render_kind(self) -> str:
        if self.is_conductor:
            return "conductor"
        if self.is_dielectric:
            return "dielectric"
        return self.type or "other"

    def summary(self, unit: str, elevation_m: float | None = None) -> dict[str, Any]:
        item: dict[str, Any] = {
            "index": self.index,
            "name": self.name,
            "type": self.type,
            "kind": self.render_kind,
            "is_conductor": self.is_conductor,
            "color": self.color,
            "thickness": self.thickness_m / LENGTH_TO_METERS[unit],
            "thickness_m": self.thickness_m,
            "thickness_display": f"{self.thickness_m / LENGTH_TO_METERS[unit]:.6g} {unit}",
            "thickness_mm": self.thickness_m * 1e3,
            "material": self.material,
            "fill_material": self.fill_material,
        }
        if elevation_m is not None:
            item["elevation_m"] = elevation_m
        if any(v is not None for v in self.roughness_um):
            item["roughness_um"] = {
                "top": self.roughness_um[0],
                "bottom": self.roughness_um[1],
                "side": self.roughness_um[2],
            }
        return item


@dataclass
class StackupDocument:
    xml_text: str
    schema_version: str | None
    length_unit: str
    materials: dict[str, Material]
    layers: list[Layer]
    warnings: list[str] = field(default_factory=list)

    @property
    def conductors(self) -> list[Layer]:
        return [layer for layer in self.layers if layer.is_conductor]

    @property
    def dielectrics(self) -> list[Layer]:
        return [layer for layer in self.layers if layer.is_dielectric]

    @property
    def total_thickness_m(self) -> float:
        return sum(layer.thickness_m for layer in self.layers if layer.type != "outline")

    def conductor(self, name: str) -> Layer:
        for layer in self.layers:
            if layer.name == name and layer.is_conductor:
                return layer
        known = ", ".join(layer.name for layer in self.conductors)
        raise StackupError(f"unknown conductor layer {name!r}; available conductor layers: {known}")

    def auto_references(self, layer_name: str) -> tuple[str | None, str | None]:
        """Return nearest conductor above (lower index) and below (higher index)."""
        idx = next((i for i, layer in enumerate(self.layers) if layer.name == layer_name), None)
        if idx is None or not self.layers[idx].is_conductor:
            return None, None
        above = next((self.layers[j].name for j in range(idx - 1, -1, -1) if self.layers[j].is_conductor), None)
        below = next((self.layers[j].name for j in range(idx + 1, len(self.layers)) if self.layers[j].is_conductor), None)
        return above, below

    def resolve_reference(self, value: str | None, kind: str = "reference") -> str | None:
        """Normalize a caller-supplied reference.

        ``None`` / ``""`` / ``"auto"`` select the nearest conductor in that
        direction. ``"none"``, ``"-"``, or ``"null"`` mean no reference.
        Explicit names are validated against conductor layers.
        """
        if value is None:
            return AUTO_REFERENCE
        text = str(value).strip()
        low = text.lower()
        if low in {"none", "null", "-", "no", "off"}:
            return None
        if low in {"auto", ""}:
            return AUTO_REFERENCE
        layer = self.conductor(text)
        return layer.name

    def summary(self) -> dict[str, Any]:
        unit = self.length_unit
        cursor = 0.0
        layers_out: list[dict[str, Any]] = []
        for layer in self.layers:
            if layer.type == "outline":
                layers_out.append(layer.summary(unit, None))
                continue
            layers_out.append(layer.summary(unit, cursor))
            cursor += layer.thickness_m
        return {
            "schema_version": self.schema_version,
            "length_unit": unit,
            "total_thickness_m": self.total_thickness_m,
            "total_thickness_display": f"{self.total_thickness_m / LENGTH_TO_METERS[unit]:.6g} {unit}",
            "layer_count": len(self.layers),
            "conductor_count": len(self.conductors),
            "dielectric_count": len(self.dielectrics),
            "layers": layers_out,
            "conductors": [
                {
                    "index": layer.index,
                    "name": layer.name,
                    "material": layer.material,
                    "thickness_m": layer.thickness_m,
                    "thickness_display": f"{layer.thickness_m / LENGTH_TO_METERS[unit]:.6g} {unit}",
                    "color": layer.color,
                }
                for layer in self.conductors
            ],
            "materials": [material.summary() for material in self.materials.values()],
            "warnings": list(self.warnings),
        }


def _parse_float(value: str | None, what: str) -> float:
    if value is None:
        raise StackupError(f"missing numeric value for {what}")
    try:
        number = float(value)
    except ValueError as exc:
        raise StackupError(f"invalid number {value!r} for {what}") from exc
    if not math.isfinite(number):
        raise StackupError(f"non-finite number for {what}")
    return number


def _parse_roughness(layer_el: ET.Element) -> tuple[float | None, float | None, float | None]:
    names = {
        "GroissSurfaceRoughness": 0,
        "GroissBottomSurfaceRoughness": 1,
        "GroissSideSurfaceRoughness": 2,
    }
    out: list[float | None] = [None, None, None]
    for child in layer_el:
        local = _local(child.tag)
        if local not in names:
            continue
        raw = child.attrib.get("Roughness")
        if raw is None:
            continue
        match = re.match(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(um|µm|μm|nm|mm|mil)?\s*$", raw, re.I)
        if not match:
            # Keep parsing the stackup; roughness units are interpreted by Ansys.
            continue
        val = float(match.group(1))
        unit = (match.group(2) or "um").lower().replace("μ", "u").replace("µ", "u")
        factor = {"um": 1.0, "nm": 1e-3, "mm": 1e3, "mil": 25.4}[unit]
        out[names[local]] = val * factor
    return out[0], out[1], out[2]


def parse_stackup_xml(xml_text: str | bytes) -> StackupDocument:
    if isinstance(xml_text, bytes):
        try:
            xml_text = xml_text.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise StackupError("XML must be UTF-8 encoded") from exc
    if not isinstance(xml_text, str):
        raise StackupError("XML must be supplied as text")
    if not xml_text.strip():
        raise StackupError("empty XML document")
    if len(xml_text.encode("utf-8")) > MAX_XML_BYTES:
        raise StackupError(f"XML exceeds the {MAX_XML_BYTES // (1024 * 1024)} MiB limit")
    if re.search(r"<!DOCTYPE|<!ENTITY", xml_text, re.I):
        raise StackupError("DOCTYPE / ENTITY declarations are not accepted in stackup input")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise StackupError(f"invalid XML: {exc}") from exc

    stackup_el: ET.Element | None = None
    if _local(root.tag) == "Stackup":
        stackup_el = root
    else:
        for element in root.iter():
            if _local(element.tag) == "Stackup":
                stackup_el = element
                break
    if stackup_el is None:
        raise StackupError("no <Stackup> element found; expected an Ansys stackup XML")

    schema_version = stackup_el.attrib.get("schemaVersion")
    materials: dict[str, Material] = {}
    materials_el = next((c for c in stackup_el if _local(c.tag) == "Materials"), None)
    if materials_el is not None:
        for mat_el in materials_el:
            if _local(mat_el.tag) != "Material":
                continue
            name = mat_el.attrib.get("Name")
            if not name:
                continue
            materials[name] = Material(
                name=name,
                permittivity=_property_numbers(mat_el, "Permittivity"),
                permeability=_property_numbers(mat_el, "Permeability"),
                conductivity=_property_numbers(mat_el, "Conductivity"),
                dielectric_loss_tangent=_property_numbers(mat_el, "DielectricLossTangent"),
                magnetic_loss_tangent=_property_numbers(mat_el, "MagneticLossTangent"),
            )

    layers_el = next((c for c in stackup_el if _local(c.tag) == "Layers"), None)
    if layers_el is None:
        raise StackupError("no <Layers> element found in stackup XML")
    length_unit = (layers_el.attrib.get("LengthUnit") or "mil").strip().lower()
    unit_lookup = {k.lower(): v for k, v in LENGTH_TO_METERS.items()}
    if length_unit not in unit_lookup:
        raise StackupError(f"unsupported Layers LengthUnit {length_unit!r}")
    unit_factor = unit_lookup[length_unit]

    warnings: list[str] = []
    layers: list[Layer] = []
    seen_names: set[str] = set()
    raw_layers = [c for c in layers_el if _local(c.tag) == "Layer"]
    if not raw_layers:
        raise StackupError("stackup contains no layers")
    for idx, layer_el in enumerate(raw_layers):
        name = layer_el.attrib.get("Name")
        if not name:
            name = f"Layer_{idx}"
            warnings.append(f"layer at index {idx} had no Name; using {name}")
        if name in seen_names:
            warnings.append(f"duplicate layer name {name!r}; later layers cannot be addressed uniquely")
        seen_names.add(name)
        layer_type = (layer_el.attrib.get("Type") or "unknown").strip().lower()
        if layer_type in {"outline", "document", "user", "solder_mask"} and layer_el.attrib.get("Thickness") is None:
            thickness_value = 0.0
        else:
            thickness_value = _parse_float(layer_el.attrib.get("Thickness"), f"Thickness of layer {name!r}")
        if thickness_value < 0:
            raise StackupError(f"negative thickness on layer {name!r}")
        material = layer_el.attrib.get("Material")
        fill_material = layer_el.attrib.get("FillMaterial")
        # Unknown material references are left for Ansys to resolve; expose a warning.
        for mat in {material, fill_material}:
            if mat and mat not in materials:
                warnings.append(f"layer {name!r} references material {mat!r} that is not declared in <Materials>")
        layers.append(
            Layer(
                index=idx,
                name=name,
                type=layer_type,
                color=layer_el.attrib.get("Color"),
                thickness_value=thickness_value,
                thickness_m=thickness_value * unit_factor,
                material=material,
                fill_material=fill_material,
                roughness_um=_parse_roughness(layer_el),
            )
        )

    if not any(layer.is_conductor for layer in layers):
        raise StackupError("stackup has no conductor layers (Type=\"conductor\")")
    if not any(layer.is_dielectric for layer in layers):
        raise StackupError("stackup has no dielectric layers (Type=\"dielectric\")")
    return StackupDocument(
        xml_text=xml_text,
        schema_version=schema_version,
        length_unit=length_unit,
        materials=materials,
        layers=layers,
        warnings=warnings,
    )
