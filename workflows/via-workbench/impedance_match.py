"""裁剪前的矩形差分线阻抗校核。仅调用本机阻抗引擎，不打开或改写板卡。"""
import math
import re
import subprocess
import sys
import time

from evidence import require
import layer_names
from impedance_calc import engine, stackup
from model_inputs import parse_xml, stackup_counts


TOLERANCE_OHM = 0.1


def _document(xml_text):
    require(isinstance(xml_text, (bytes, str)), "请提供 UTF-8 叠层 XML 内容")
    raw = xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text
    require(len(raw) <= stackup.MAX_XML_BYTES, "阻抗计算的叠层 XML 不能超过 4 MiB")
    counts = stackup_counts(parse_xml(raw))
    try:
        document = stackup.parse_stackup_xml(raw)
    except stackup.StackupError:
        raise ValueError("请核对叠层 XML 的介质、材料和层厚。Layers 需指定长度单位，Thickness 填写数值") from None
    require(len(document.conductors) == counts["signal"], "阻抗引擎与工作台识别的导体层数不一致")
    # Ansys 导出允许表面零厚度空气占位层。
    require(all(el.thickness_m > 0 for el in document.conductors), "请核对导体层的正厚度")
    return document


def conductors(xml_text):
    """按 XML 自上而下列出导体，供调用方与已核实的 BRD 层序对应。"""
    return [item.name for item in _document(xml_text).conductors]


def _positive(value, label):
    require(type(value) in (int, float) and 0 < value <= sys.float_info.max, label + "须为有限正数")
    return float(value)


def _layers(document, layer, top, bottom):
    entries = document.conductors
    names = {item.name.strip().casefold(): item for item in entries}

    def lookup(value):
        resolved = layer_names.resolve(value, (item.name for item in entries), label="导体层名")
        return names[resolved.strip().casefold()]

    signal = lookup(layer)
    auto_top, auto_bottom = document.auto_references(signal.name)

    def reference(value, fallback, above):
        if value is None or isinstance(value, str) and value.strip().casefold() == "auto":
            return fallback
        if isinstance(value, str) and value.strip().casefold() == "none":
            return None
        item = lookup(value)
        require(item.index < signal.index if above else item.index > signal.index,
                "参考层应位于信号层对应的上方或下方")
        return item.name

    upper = reference(top, auto_top, True)
    lower = reference(bottom, auto_bottom, False)
    require(upper or lower, "差分阻抗计算至少需要一个参考层")
    return signal.name, upper, lower


def calculate(xml_text, layer, width_mm, pitch_mm, target_ohm=None, frequency_ghz=10.0, *,
              top_reference=None, bottom_reference=None, timeout_s=20.0):
    """先分析当前单根宽度。指定目标时固定中心距求宽度，并用同一叠层复算。

    参考层默认采用最近导体，可指定 XML 层名或 "none"。超时覆盖整次计算。
    返回值只含量测、单位明确的输入和引擎标识，不含原始 XML、请求或本机路径。
    """
    width = _positive(width_mm, "单根线宽")
    pitch = _positive(pitch_mm, "差分中心距")
    frequency = _positive(frequency_ghz, "频率")
    target = None if target_ohm is None else _positive(target_ohm, "差分目标阻抗")
    require(0 < width / 1000 < pitch / 1000, "差分中心距必须大于单根线宽")
    require(math.isfinite(frequency * 1e9), "频率换算超出范围")
    deadline = time.monotonic() + _positive(timeout_s, "阻抗计算时限")
    document = _document(xml_text)
    name, top, bottom = _layers(document, layer, top_reference, bottom_reference)
    params = dict(layer=name, top_reference=top or "none", bottom_reference=bottom or "none",
                  frequency_hz=frequency * 1e9)
    try:
        solver = engine.AnsysEngine(timeout_s=timeout_s)
    except (engine.EngineUnavailableError, OSError):
        raise ValueError("本机缺少阻抗计算桥或 StackupCalcWrapper.dll，请核对 AEDT 安装与引擎配置") from None

    def run(stage, operation, **kwargs):
        solver.timeout_s = deadline - time.monotonic()
        require(solver.timeout_s > 0, "阻抗计算超时，请核对本机引擎")
        try:
            data = operation(solver, document, **params, **kwargs)
        except (engine.EngineUnavailableError, engine.EngineProtocolError, engine.CalculationError,
                OSError, ValueError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, subprocess.TimeoutExpired) or isinstance(exc.__cause__, subprocess.TimeoutExpired):
                raise ValueError("阻抗计算超时，请核对本机引擎") from None
            raise ValueError(stage + "失败，请检查本机阻抗引擎、叠层、参考层和几何范围") from None
        require(data["engine"]["ok"] is True, stage + "未获原生引擎确认")
        return data["result"]

    def analyze(stage, value):
        result = run(stage, engine.analyze_diff, width_m=value / 1000, pitch_m=pitch / 1000)
        return _positive(result["zdiff_ohm"], "差分阻抗"), _positive(result["zcomm_ohm"], "共模阻抗")

    zdiff, zcomm = analyze("原线宽分析", width)
    suggestion = verified = error = None
    if target is not None:
        suggestion, verified = width, zdiff
        if abs(zdiff - target) > TOLERANCE_OHM:
            result = run("固定中心距反算线宽", engine.synthesize_diff,
                         target_ohm=target, fixed_pitch_m=pitch / 1000, initial_width_m=width / 1000)
            suggestion = _positive(result["width_m"], "反算线宽") * 1000
            require(suggestion < pitch, "反算线宽达到或超过差分中心距，不能应用")
            verified, _ = analyze("建议线宽复算", suggestion)
        error = verified - target
        require(abs(error) <= TOLERANCE_OHM, f"复算阻抗为 {verified:.6g} Ω，超出目标 ±0.1 Ω，不能应用")
    version = solver.info.ansys_version
    return dict(layer=name, topReference=top, bottomReference=bottom, frequencyGHz=frequency,
                pitchMm=pitch, widthMm=width, zdiffOhm=zdiff, zcommOhm=zcomm, targetOhm=target,
                suggestedWidthMm=suggestion, verifiedOhm=verified, errorOhm=error,
                engine="StackupCalcWrapper", ansysVersion=version if re.fullmatch(r"20\d\d\.\d", version) else None)
