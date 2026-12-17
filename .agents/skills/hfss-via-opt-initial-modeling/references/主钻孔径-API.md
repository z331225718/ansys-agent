# 主钻孔径修改与复核 API

适用于 HFSS 3D Layout 的 PCB 圆形机械孔。供[初始建模第 3 步](../初始建模.md)调用。板级参数从本次确认清单读取。信号和 GND/VSS 分组，主钻直径与背钻刀径分别记录。

本例验证环境为 AEDT 2026.1、PyEDB 0.80.2 的 .NET 后端、官方 PyAEDT-MCP 与 PyAEDT 1.9.0。以下代码为调用片段，使用前绑定本次工程路径、目标设计和经确认的孔组。不同 API 后端需核实对应属性、单位与返回值。

## 1　定位实例与共用定义

关闭目标副本在 AEDT 中的工程，确认副本的 `.aedt` 和同名 `.aedb/edb.def` 成对存在。先用 `Edb(edbpath=str(copy_aedb), version=version, grpc=False, isreadonly=True)` 查清下表各项，完成后 `db.close()`。

| 用途 | 接口和判断 |
|---|---|
| 设计范围 | `db.cell_names`、`db.active_cell.GetName()`。定义可跨 Cell 共用，多 Cell 时先查全使用范围 |
| 选孔 | `db.padstacks.instances.items()`，按 `v.net_name`、`v.start_layer`、`v.stop_layer`、`v.padstack_definition` 和孔位匹配。层名取实例真实跨层，不按定义名的数字推测 |
| 精确坐标 | 无器件变换的过孔使用 `ok, pt, angle = v.core.GetPositionAndRotationValue()`，检查 ok，`pt.X.ToDouble()*1000`、`pt.Y.ToDouble()*1000` 得到 mm。本机 `v.position` 会把米值保留到小数点后六位 |
| 定义影响范围 | `d = db.padstacks.definitions[name]`，核对 `d.padstack_instances` 的全部实例 ID 与独立选定的目标集合，排除 `v.is_pin`。混有其他对象时先隔离定义并复核 |
| 孔径及覆盖 | `d.hole_type`、`d.hole_diameter_string`、`d.hole_diameter`（米）、`v.get_hole_overrides()`。实例覆盖启用时另核有效值，不直接套用下方批改 |
| 镀层和背钻 | 写前保留 `d.hole_plating_ratio`、`d.hole_plating_thickness`、`v.backdrill_parameters`。固定比例时，PyEDB 返回的等效厚度随孔径改变。背钻从 `from_bottom` 或 `from_top` 核对 `diameter`、`drill_to_layer`、`stub_length` |

## 2　只改已核准的 Padstack 定义

以下片段限定单 Cell、无实例覆盖、目标组独占定义的场景。`approved` 每项含独立核对的定义名、当前副本实例 ID 集合与工程师确认的毫米数值。先核完所有组再写。每项形如 `(definition_name, selected_ids, diameter_mm)`。不得用定义自身的全部成员生成批准集合。

```python
from math import isclose, isfinite
from pyedb import Edb

db = Edb(edbpath=str(copy_aedb), version=version, grpc=False, isreadonly=False)
try:
    if db.cell_names != [design] or db.active_cell.GetName() != design:
        raise ValueError("检查副本设计与定义范围")
    pending = {}
    for name, selected_ids, diameter_mm in approved:
        d = db.padstacks.definitions[name]
        members = d.padstack_instances
        if not members or set(members) != set(selected_ids) or name in pending:
            raise ValueError(f"{name} 的覆盖范围须复核")
        if str(d.hole_type) != "Circle" or not isfinite(diameter_mm) or diameter_mm <= 0:
            raise ValueError(f"{name} 的孔型或直径须复核")
        if any(v.is_pin or v.get_hole_overrides()[0] for v in members.values()):
            raise ValueError(f"{name} 包含引脚或实例覆盖")
        pending[name] = diameter_mm
    for name, diameter_mm in pending.items():
        db.padstacks.definitions[name].hole_diameter = f"{diameter_mm}mm"
        actual = db.padstacks.definitions[name].hole_diameter * 1000
        if not isclose(actual, diameter_mm, abs_tol=1e-7):
            raise RuntimeError(f"{name} 写后回读不符")
    if not pending or not db.save():
        raise RuntimeError("未保存有效变更")
finally:
    db.close()
```

重新以只读方式打开 AEDB，逐孔对照直径、坐标、网络、层对、镀层比例与背钻，并比对目标外的孔和引脚。完成后关闭 AEDB。保留原始工程，异常副本不要交付。

## 3　通过官方 PyAEDT-MCP 重开检查

用 `launch_aedt` 启动独立会话，`open_project` 指定副本与设计。在 `run_python_code` 中使用注入的 `odesktop`。先核实 `p.GetPath()`、`p.GetName()` 与 `design`，再调用如下接口。将 `via_name` 绑定到当前核实的孔，`csv_path` 指向本次差分对导出路径。

```python
p = odesktop.GetActiveProject()
d = p.GetActiveDesign()
ed = d.SetActiveEditor("Layout")
via_names = ed.FindObjects("Type", "via")
fields = set(ed.GetProperties("BaseElementTab", via_name))
props = {key: ed.GetPropertyValue("BaseElementTab", via_name, key)
         for key in ("Net", "Location", "Padstack Definition", "Start Layer",
                     "Stop Layer", "OverrideHoleDiameter", "HoleDiameter",
                     "Backdrill Top", "Backdrill Bottom")}
if props["Backdrill Bottom"] != "----":
    props["Bottom Offset"] = ed.GetPropertyValue("BaseElementTab", via_name, "Bottom Offset")
    key = "Backdrill Bottom Diameter"
    if key in fields:
        props[key] = ed.GetPropertyValue("BaseElementTab", via_name, key)
ex = d.GetModule("Excitations")
ports = list(ex.GetAllPortsList())
ex.SaveDiffPairsToFile(str(csv_path))
status = d.ValidateCircuit()
warnings_and_errors = list(odesktop.GetMessages("", "", 1) or [])
errors = list(odesktop.GetMessages("", "", 2) or [])
```

- 对每个目标都按网络、层对与坐标重新匹配 `via_name`，按单位比较 `HoleDiameter`。未背钻的 GND 孔可能没有背钻直径字段，直接读取会触发 `GetPropertyValue` 错误。背钻已开启却缺字段时，结合 PyEDB 核实，不能据此判为通过。
- 调用 `save_project` 后关闭该副本，再用 `open_project` 重开复核。核对两次 `ValidateCircuit()` 返回值与原生消息，逐项比较端口名、极性、阻抗和参考。仅校验时不调用求解接口。
- AEDT 保存后可能重编 `EDBAuto_TermName_*`。在 `db.ports` 中找到 `BundleWavePort`，按 `bundle.terminals` 成员名、端边、扩展因子、去嵌属性和 AEDT 配对表核实身份。器件端核对 `db.components.instances[refdes]` 的 `solder_ball_shape`、`solder_ball_diameter`、`solder_ball_height` 和 `solder_ball_material`。
