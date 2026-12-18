# 板图原生接口

工作台在独立 Python 进程中导入 `board_native.py`。本机使用 Windows、Ansys 2026 R1、PyEDB 0.80.2 的 .NET 后端和 Ansys 自带的 `anstranslator.exe`。转换 Cadence 版图还需本机可用的 Cadence 数据提取环境。缺少依赖时查看任务日志与输出目录的 `Translator.log`。该模块不启动 AEDT、不建端口、不求解。

## 阻抗测算的本机依赖

离线包内含 `impedance_calc` 的差分计算代码、Windows x64 桥接程序与构建源码。本机需安装兼容的 AEDT，已用 2026 R1 的 `StackupCalcWrapper.dll` 验证。非标准安装可用 `IMPEDANCE_CALC_WRAPPER_DLL` 指定本机安装目录中的该文件。重编桥接程序时在装有 Visual Studio C++ 构建工具的 Windows 上运行 `native/build.ps1`。包内不分发 Ansys DLL 或示例板卡。

`boardImpedance` 只读打开整板，提取本对 Path 的直段和单区域层压板标量材料，忽略表面 0 厚 AIR 占位。圆弧不作为直线测量。若存在未解析的频变材料、填充或层厚，请核对并选择适用于目标频率的材料 XML。计算仅自动选择相邻导体作为参考面，不能判断局部开窗。可在选端前查看整对概览，只有按局部框复算通过的结果才能用于自动改宽。确认结果与板次、P/N、框、叠层摘要和图元选择绑定。裁剪副本重新测量，按选中层、网络、Path ID 设宽，核对后再切板。

## 文件与返回值

- `import_board(source: Path, output_dir: Path)` 接受非空 BRD 或 MCM。先复制成隔离目录中的 `board.brd` 或 `board.mcm`，交给 PyEDB 转换。关闭并以只读模式重新打开 `board.aedb`，返回含 `aedb` 绝对路径与 `index` 的字典。输入副本在转换步骤结束后清理，上传源文件由工作台留存。
- `read_index(aedb: Path)` 只读返回活动设计的索引。网络、导体层、器件引脚或几何范围无法确认时抛出异常。整板网表中没有器件引脚的网仍保留空列表。
- `cut_board(aedb: Path, output_dir: Path, target: dict)` 从已关闭的整板复制出 `cut.aedb`，只在副本中执行裁剪。重开核验成功后返回 `aedb` 绝对路径、`verified=True`、`evidence`、回读 `bounds` 和按网统计的 `copperCounts`。任何错误都应将任务标为失败。

两种输出均须使用新建或空目录。重试及重裁应分配独立目录。由工作台校验源文件、整板和索引哈希，并负责选择正确板次、极性、界面及器件端。切勿在 AEDT 或其他 EDB 进程写入数据库时复制它。

## 索引及目标

所有对外坐标为毫米。器件局部坐标先应用 EDB 器件变换，再从米换算为毫米。示例中的名称均为虚构。

```json
{
  "design": "board", "unit": "mm", "layers": ["TOP", "BOTTOM"],
  "bounds": [0, 0, 10, 10],
  "nets": {
    "CLK_P": [{"refdes":"U1","pin":"A1","x":2,"y":2,"layer":"TOP"}],
    "CLK_N": [{"refdes":"U1","pin":"A2","x":3,"y":2,"layer":"TOP"}],
    "GND": []
  },
  "paths": {"CLK_P": [{"layer":"TOP","points":[[2,2],[2,3]]}]},
  "vias": {"CLK_P": [{"x":2,"y":3,"start":"TOP","stop":"BOTTOM"}]},
  "previewTruncated": [], "groundComplete": true
}
```

`bounds` 是导体层非空洞图元包围框和器件引脚中心的联合范围，不代表精确板框。引脚层来自器件放置层。每网最多保留 4096 个路径点，普通网最多保留 256 个跨层非器件焊盘栈，超限网列在 `previewTruncated` 中。路径中心线以直线连接相邻端点，圆弧仅画弦。铜面、挖空、线宽和焊盘外形须到原生工程检查。

1.6.2 起，新索引完整保留按网名识别的地孔，`groundComplete` 单独标识读取是否完整。`boardGround` 只查询所选板次的裁剪框及四边外侧 0.5 mm，最多返回 1500 条跨层记录，超限时优先显示靠近边界的孔。前端合并同坐标的记录，详见[地孔图例](README.md#裁剪预览中的地孔)。

旧索引缺少过孔预览或地网可能被截断时，工作台在独立进程用 `read_ground_vias` 只读打开本次导入的整板，读取前后核对 `edb.def` 摘要。补读结果仅在服务内缓存，不改写索引和任务。`groundState` 为 `loading` 或 `partial` 时，空结果不能证明区域内没有地孔。

```json
{
  "p":"CLK_P", "n":"CLK_N", "refdes":"U1", "interface":"BGA",
  "pPin":"A1", "nPin":"A2", "bbox":[1,1,5,5]
}
```

`bbox` 顺序为左、下、右、上。两引脚中心必须严格落在框内。原生层按网名、位号、引脚名唯一匹配引脚，核对所在导体层及坐标。界面标签由任务层管理，不根据距离或网名推断 Bump/BGA。

PyEDB 0.80.2 以毫米指定闭合 `custom_extent`，在信号和参考列表均为空时裁剪全部网络，保留挖空，焊盘栈按中心判定。重开后检查设计、导体层、完整网表、两引脚及 P/N 非空铜图元，并检查回读包围框是否越界。网表包含在框外已无铜的网络，局部铜图元计数不含焊盘栈。重开回读和摘要校验通过后，工作台直接进入叠层。建模时仍需核对切边、共同平行段、扇出及回流，最终 AEDT 模型通过 Validate 后交人工审模。

## 验证

在仓库根目录运行离线测试。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s workflows/via-workbench/tests -p test_board_native.py -v
```

离线测试用临时替身检查 BRD/MCM 分支和失败路径。真实整板副本已在上述本机环境验证索引、全网裁剪、重开与源库哈希。MCM 分支尚无真实样本验证。测试板、索引和工程数据不随工作台分发。
