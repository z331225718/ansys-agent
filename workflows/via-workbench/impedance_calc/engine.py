"""Native Ansys engine adapter.

Exact numerical compatibility is achieved by calling the same Ansys
``StackupCalcWrapper`` engine that Ansys ships with Electronics Desktop.  The
thin bridge executable loads that DLL dynamically from the local installation;
no Ansys binaries are bundled with this project.

Unit contract at this boundary:
  * lengths in metres
  * frequencies in hertz
  * impedances in ohms
Ansys returns quantities such as ``"49.2677083502949ohm"`` / ``"0.13mm"``;
they are parsed into SI floats while the raw response is retained verbatim.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from .stackup import NO_REFERENCE, StackupDocument, StackupError
from .units import UnitError, parse_engine_quantity

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_BRIDGE = ROOT_DIR / "native" / "bin" / "impedance_engine_bridge.exe"

_VERSION_LABELS = {
    "v261": "2026.1",
    "v252": "2025.2",
    "v251": "2025.1",
    "v242": "2024.2",
    "v241": "2024.1",
}


class EngineUnavailableError(RuntimeError):
    """The bridge or local Ansys engine could not be found/loaded."""


class EngineProtocolError(RuntimeError):
    """The native engine returned an unexpected payload."""


class CalculationError(RuntimeError):
    """The native engine ran but could not produce a valid result."""

    def __init__(self, message: str, *, feedback: list[str] | None = None, raw_output: str = "", raw_response: Any = None):
        super().__init__(message)
        self.feedback = feedback or []
        self.raw_output = raw_output
        self.raw_response = raw_response


# ---------------------------------------------------------------------------
# Discovery / health
# ---------------------------------------------------------------------------

def find_bridge() -> Path:
    env = os.environ.get("IMPEDANCE_CALC_BRIDGE")
    if env:
        path = Path(env).expanduser().resolve()
        if not path.is_file():
            raise EngineUnavailableError(f"IMPEDANCE_CALC_BRIDGE points to a missing file: {path}")
        return path
    if not DEFAULT_BRIDGE.is_file():
        raise EngineUnavailableError(
            f"native bridge not found at {DEFAULT_BRIDGE}; run native/build.ps1 with MSVC Build Tools"
        )
    return DEFAULT_BRIDGE


def find_wrapper_dll() -> Path:
    env = os.environ.get("IMPEDANCE_CALC_WRAPPER_DLL")
    if env:
        path = Path(env).expanduser().resolve()
        if not path.is_file():
            raise EngineUnavailableError(f"IMPEDANCE_CALC_WRAPPER_DLL points to a missing file: {path}")
        return path

    candidates: list[Path] = []
    for var in ("ANSYSEM_ROOT261", "ANSYSEM_ROOT252", "ANSYSEM_ROOT251", "ANSYSEM_ROOT242"):
        root = os.environ.get(var)
        if root:
            candidates.append(Path(root) / "StackupCalcWrapper.dll")
    program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    ansys = program_files / "ANSYS Inc"
    if ansys.is_dir():
        for version_dir in sorted(ansys.glob("v*"), reverse=True):
            candidates.append(version_dir / "AnsysEM" / "StackupCalcWrapper.dll")
    for path in candidates:
        if path.is_file():
            return path.resolve()
    raise EngineUnavailableError(
        "Ansys StackupCalcWrapper.dll was not found. Install Ansys Electronics Desktop "
        "(tested with 2026 R1) or set IMPEDANCE_CALC_WRAPPER_DLL."
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class EngineInfo:
    bridge_path: Path
    wrapper_dll: Path
    ansys_version: str
    backend: str
    wrapper_sha256: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": True,
            "backend": self.backend,
            "ansys_version": self.ansys_version,
            "bridge_path": str(self.bridge_path),
            "wrapper_dll": str(self.wrapper_dll),
            "wrapper_sha256": self.wrapper_sha256,
        }


def engine_info() -> EngineInfo:
    bridge = find_bridge()
    dll = find_wrapper_dll()
    version_guess = _VERSION_LABELS.get(dll.parent.parent.name.lower(), dll.parent.parent.name)
    return EngineInfo(
        bridge_path=bridge,
        wrapper_dll=dll,
        ansys_version=version_guess,
        backend="ansys_stackupcalc_wrapper",
        wrapper_sha256=_sha256(dll),
    )


# ---------------------------------------------------------------------------
# Low-level invocation
# ---------------------------------------------------------------------------

@dataclass
class RawCall:
    ok: bool
    output: str
    diagnostics: list[str]
    parsed: Any


class AnsysEngine:
    """Thread-safe by process isolation: every call is a fresh bridge process."""

    def __init__(self, bridge: Path | None = None, wrapper_dll: Path | None = None, timeout_s: float = 120.0):
        self.bridge = Path(bridge) if bridge else find_bridge()
        self.wrapper_dll = Path(wrapper_dll) if wrapper_dll else find_wrapper_dll()
        self.timeout_s = timeout_s
        self.info = EngineInfo(
            bridge_path=self.bridge,
            wrapper_dll=self.wrapper_dll,
            ansys_version=_VERSION_LABELS.get(self.wrapper_dll.parent.parent.name.lower(), self.wrapper_dll.parent.parent.name),
            backend="ansys_stackupcalc_wrapper",
            wrapper_sha256=_sha256(self.wrapper_dll),
        )

    def call(self, method: str, request: dict[str, Any]) -> RawCall:
        if method not in {"compute", "synthesize"}:
            raise ValueError(f"unknown engine method {method!r}")
        # Some Windows accounts can create their own files in %TEMP% but the
        # isolated bridge cannot. Give both the wrapper and bridge a private
        # scratch directory. Fall back to OS temp for read-only installations.
        try:
            scratch = tempfile.TemporaryDirectory(prefix="impedance_calc_", dir=ROOT_DIR)
        except OSError:
            scratch = tempfile.TemporaryDirectory(prefix="impedance_calc_")
        with scratch as temp_dir:
            req_path = Path(temp_dir) / "request.json"
            rsp_path = Path(temp_dir) / "response.json"
            req_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
            try:
                completed = subprocess.run(
                    [str(self.bridge), method, str(req_path), str(rsp_path), str(self.wrapper_dll)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_s,
                    cwd=temp_dir,
                    env=dict(os.environ, TEMP=temp_dir, TMP=temp_dir),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except subprocess.TimeoutExpired as exc:
                raise CalculationError(f"native engine timed out after {self.timeout_s:g} s") from exc
            except OSError as exc:
                raise EngineUnavailableError(f"could not start native bridge: {exc}") from exc
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                raise EngineUnavailableError(
                    f"native engine bridge exited with code {completed.returncode}"
                    + (f": {detail}" if detail else "")
                )
            if not rsp_path.is_file():
                raise EngineProtocolError("native bridge produced no response file")
            try:
                envelope = json.loads(rsp_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise EngineProtocolError(f"cannot read native bridge response: {exc}") from exc
        if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
            raise EngineProtocolError("invalid native bridge response")
        output = envelope.get("output", "")
        parsed: Any = None
        if isinstance(output, str) and output.strip():
            try:
                parsed = json.loads(output)
            except json.JSONDecodeError:
                parsed = None
        return RawCall(
            ok=bool(envelope.get("ok", False)),
            output=output if isinstance(output, str) else "",
            diagnostics=list(envelope.get("diagnostics") or []),
            parsed=parsed,
        )


# ---------------------------------------------------------------------------
# Request construction
# ---------------------------------------------------------------------------

def resolve_references(
    stackup: StackupDocument,
    layer_name: str,
    top_reference: str | None = None,
    bottom_reference: str | None = None,
) -> tuple[str | None, str | None]:
    """Resolve top/bottom reference values.

    None, empty and ``"auto"`` mean nearest conductor in that physical
    direction (above = earlier in the XML; below = later in the XML).
    ``"none"``/``"null"``/``"-"`` explicitly mean no reference. Anything else
    must name a conductor layer.
    """
    layer = stackup.conductor(layer_name)
    auto_top, auto_bottom = stackup.auto_references(layer.name)

    def resolve_one(value: str | None, fallback: str | None) -> str | None:
        if value is None:
            return fallback
        text = str(value).strip()
        low = text.lower()
        if low in {"", "auto"}:
            return fallback
        if low in {"none", "null", "-", "no", "off"}:
            return None
        return stackup.conductor(text).name

    return resolve_one(top_reference, auto_top), resolve_one(bottom_reference, auto_bottom)


def _base_params(
    stackup: StackupDocument,
    layer_name: str,
    top_reference: str | None,
    bottom_reference: str | None,
    frequency_hz: float,
) -> tuple[dict[str, Any], Any, str | None, str | None]:
    layer = stackup.conductor(layer_name)
    top_ref, bottom_ref = resolve_references(stackup, layer.name, top_reference, bottom_reference)
    if not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise ValueError("frequency must be a positive finite value in hertz")
    return {
        "mComputeMode": 0,
        "mConfig": 1,
        "mCurrLayer": layer.name,
        "mLayerAbove": top_ref if top_ref is not None else "None",
        "mLayerBelow": bottom_ref if bottom_ref is not None else "None",
        "mNumFreqs": 1,
        "mThickness": float(layer.thickness_m),
        "mTraceWidth": 0.000127,
        "mPitch": 0.0003048,
        "mRequiredZVal": 50.0,
        "mIsDiffPair": False,
        "mRequestZComm": False,
        "mSynthesizeWidth": False,
        "mIsSweepLogScale": False,
        "mRunNexximTransient": False,
        "mExportFileType": "xml",
        "mFreqs": [float(frequency_hz)],
        "mDiffPairLoc": [0, 1],
    }, layer, top_ref, bottom_ref


def _wrap_request(stackup: StackupDocument, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "mTLineImpedanceComputeParams": params,
        "mFileContents": {
            "mImportFileType": "xml",
            "StackupData": stackup.xml_text,
        },
    }


def _positive(name: str, value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite value")
    return float(value)


def _feedback(parsed: Any) -> list[str]:
    if not isinstance(parsed, dict):
        return []
    feedback = parsed.get("Feedback")
    if isinstance(feedback, str):
        return [feedback]
    if isinstance(feedback, list):
        return [str(item) for item in feedback if str(item).strip()]
    return []


def _raise_for_engine_failure(parsed: Any, raw_output: str, what: str) -> None:
    feedback = _feedback(parsed)
    keys = {k: v for k, v in (parsed or {}).items() if k != "Feedback"} if isinstance(parsed, dict) else {}
    sentinel = any(isinstance(v, str) and v.strip().startswith("-1") for v in keys.values())
    if feedback or sentinel or not keys:
        message = feedback[0] if feedback else f"Ansys engine could not {what}"
        raise CalculationError(message, feedback=feedback, raw_output=raw_output, raw_response=parsed)


# ---------------------------------------------------------------------------
# Public operations (SI inputs/outputs)
# ---------------------------------------------------------------------------

def analyze_diff(
    engine: AnsysEngine,
    stackup: StackupDocument,
    *,
    layer: str,
    top_reference: str | None = None,
    bottom_reference: str | None = None,
    frequency_hz: float = 10e9,
    width_m: float = 0.000127,
    pitch_m: float = 0.0003048,
) -> dict[str, Any]:
    width_m = _positive("trace width", width_m)
    pitch_m = _positive("trace pitch", pitch_m)
    if pitch_m <= width_m:
        raise ValueError("trace pitch must be greater than trace width for a differential pair")
    params, layer_obj, top_ref, bottom_ref = _base_params(stackup, layer, top_reference, bottom_reference, frequency_hz)
    params["mTraceWidth"] = width_m
    params["mPitch"] = pitch_m
    params["mIsDiffPair"] = True
    params["mRequestZComm"] = True
    params["mSynthesizeWidth"] = False
    params["mComputeMode"] = 0
    raw = engine.call("compute", _wrap_request(stackup, params))
    if not isinstance(raw.parsed, dict):
        raise CalculationError("Ansys engine returned no structured impedance result", raw_output=raw.output)
    _raise_for_engine_failure(raw.parsed, raw.output, "compute differential impedance")
    try:
        zdiff = parse_engine_quantity(raw.parsed["ZDiff"], "impedance")
        zcomm = parse_engine_quantity(raw.parsed["ZComm"], "impedance")
    except (KeyError, UnitError) as exc:
        raise CalculationError(f"unexpected native result payload: {raw.parsed!r}", raw_output=raw.output, raw_response=raw.parsed) from exc
    if zdiff <= 0 or zcomm <= 0:
        raise CalculationError("Ansys engine returned a non-positive impedance", raw_output=raw.output, raw_response=raw.parsed)
    selection: dict[str, Any] = {
        "layer": layer_obj.name,
        "top_reference": top_ref,
        "bottom_reference": bottom_ref,
        "frequency_hz": float(frequency_hz),
        "width_m": width_m,
        "pitch_m": pitch_m,
        "trace_cross_section": "rectangle",
    }
    return {
        "operation": "analyze_diff",
        "selection": selection,
        "result": {"zdiff_ohm": zdiff, "zcomm_ohm": zcomm},
        "engine": {"ok": raw.ok, "raw_output": raw.output, "raw": raw.parsed},
    }


def _parse_synthesized(raw: RawCall, expected_key: str, what: str) -> float:
    if not isinstance(raw.parsed, dict):
        raise CalculationError(f"Ansys engine returned no structured {what} result", raw_output=raw.output)
    _raise_for_engine_failure(raw.parsed, raw.output, what)
    if expected_key not in raw.parsed:
        raise CalculationError(f"unexpected native synthesis payload: {raw.parsed!r}", raw_output=raw.output, raw_response=raw.parsed)
    try:
        value_m = parse_engine_quantity(raw.parsed[expected_key], "length")
    except UnitError as exc:
        raise CalculationError(f"cannot parse native {expected_key}: {exc}", raw_output=raw.output, raw_response=raw.parsed) from exc
    if value_m <= 0:
        raise CalculationError(f"Ansys engine returned a non-positive {what}", raw_output=raw.output, raw_response=raw.parsed)
    return value_m


def synthesize_diff(
    engine: AnsysEngine, stackup: StackupDocument, *, layer: str, top_reference: str | None,
    bottom_reference: str | None, frequency_hz: float, target_ohm: float,
    fixed_pitch_m: float, initial_width_m: float,
) -> dict[str, Any]:
    """Only synthesize the width of a differential pair at constant center pitch."""
    params, _, _, _ = _base_params(stackup, layer, top_reference, bottom_reference, frequency_hz)
    params.update(
        mRequiredZVal=_positive("required impedance", target_ohm),
        mIsDiffPair=True,
        mRequestZComm=False,
        mTraceWidth=_positive("initial width", initial_width_m),
        mPitch=_positive("fixed pitch", fixed_pitch_m),
        mSynthesizeWidth=True,
    )
    raw = engine.call("synthesize", _wrap_request(stackup, params))
    width = _parse_synthesized(raw, "Width", "compute trace width")
    return {"result": {"width_m": width}, "engine": {"ok": raw.ok}}
