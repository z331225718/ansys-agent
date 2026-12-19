"""用原生接口替身核实指定 Layout 扫频。禁止启动 AEDT。"""
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import solve_probe


class Vector(list):
    def __bool__(self):
        raise AssertionError("不允许对整列 NumPy 数据求真值")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.samples = Mock(return_value=(Vector([0, 50, 67000]), Vector([-.1, 0, .1])))
        self.data = Obj(primary_sweep="Freq", units_sweeps={"Freq": "MHz"}, number_of_variations=1,
                        get_expression_data=self.samples)
        self.post = Obj(
            available_report_quantities=Mock(return_value=["TDRZ(Diff1)", "Z(1,1)", "S(P1,P1)"]),
            get_solution_data=Mock(return_value=self.data))
        self.app = Obj(post=self.post)

    def probe(self):
        return solve_probe.verify(self.app, "Setup1", "Sweep1")

    def test_named_sweep_reads_only_frequency_domain_network_samples(self):
        expected = dict(solution="Setup1 : Sweep1", expression="S(P1,P1)", points=3, startGHz=0., stopGHz=67.)
        self.assertEqual(json.loads(json.dumps(self.probe(), allow_nan=False)), expected)
        self.post.available_report_quantities.assert_called_once_with(
            report_category="Standard", display_type="Rectangular Plot", solution="Setup1 : Sweep1",
            quantities_category=None, differential_pairs=False)
        self.post.get_solution_data.assert_called_once_with(
            expressions=["S(P1,P1)"], setup_sweep_name="Setup1 : Sweep1", report_category="Standard",
            domain="Sweep", primary_sweep_variable="Freq", context=None)
        self.samples.assert_called_once_with("S(P1,P1)", formula="real")

    def test_nominal_variables_and_native_frequency_axis(self):
        # 1.11.0 在 variations 未指定时保留设计变量。原生对象有真实 Freq 时无需依赖包装层主轴。
        raw = Obj(GetSweepNames=lambda: ["Freq"], GetDataExpressions=lambda: ["S(P1,P1)"],
                  GetSweepValues=lambda axis, si: Vector([0., 5e7, 67e9]),
                  GetSweepUnits=lambda axis: "Hz", GetRealDataValues=lambda expr, si: Vector([.02]*3),
                  GetImagDataValues=lambda expr, si: Vector([-.1]*3))
        self.data.nominal_variation = raw
        self.data.primary_sweep = "v"
        self.post.get_solution_data.side_effect = lambda **q: None if q.get("variations") else self.data
        self.assertEqual(self.probe()["stopGHz"], 67.)
        self.samples.assert_not_called()
        for bad in (dict(GetImagDataValues=lambda *args: [.1, .2]),
                    dict(GetRealDataValues=lambda *args: [float("nan")]*3),
                    dict(GetDataExpressions=lambda: ["S(Other,Other)"]),
                    dict(GetSweepNames=lambda: ["Time"])):
            with patch.object(self.data, "nominal_variation", Obj(**{**vars(raw), **bad})), self.assertRaises(ValueError):
                self.probe()

    def test_next_quantity_and_detailed_empty_result_diagnostics(self):
        self.post.available_report_quantities.return_value = ["S(A,A)", "S(B,B)", "S(C,C)"]
        self.post.get_solution_data.side_effect = [False, self.data]
        self.assertEqual(self.probe()["expression"], "S(B,B)")
        self.post.get_solution_data.reset_mock()
        self.post.get_solution_data.side_effect = [None, False, False, None]
        self.app.odesign = Obj(GetModule=lambda name: Obj(GetAllSolutionNames=lambda: ["Other : W"]))
        with self.assertRaisesRegex(ValueError, "返回 None.*返回 False.*Other : W"):
            self.probe()
        self.assertEqual(len(self.post.get_solution_data.call_args_list), 4)
        for call in self.post.get_solution_data.call_args_list:
            self.assertEqual(call.kwargs["setup_sweep_name"], "Setup1 : Sweep1")

    def test_touchstone_proves_original_sweep_without_report_and_is_removed(self):
        self.app.project_file = "Origin.aedt"
        self.app.design_name = "Board"
        raw = (b"! File: Origin.aedt\n! Project: Origin\n! Design: Board\n# MHz S MA R 50\n"
               + b"".join(str(freq).encode() + (b" 0.2 -10"*4 + b"\n")*4 for freq in (0, 50, 67000)))
        def export(**kwargs):
            dest = Path(kwargs["output_file"])
            self.assertFalse(dest.exists())
            dest.write_bytes(raw)
            return str(dest).replace("\\", "/")
        self.app.export_touchstone = Mock(side_effect=export)
        result = self.probe()
        self.assertEqual(result["sha256"], sha256(raw).hexdigest())
        self.assertEqual((result["points"], result["startGHz"], result["stopGHz"]), (3, 0., 67.))
        self.assertEqual(result["method"], "export_touchstone")
        self.assertFalse(Path(self.app.export_touchstone.call_args.kwargs["output_file"]).exists())
        self.post.get_solution_data.assert_not_called()

    def test_filename_without_file_is_not_evidence_and_report_can_still_work(self):
        self.app.export_touchstone = Mock(side_effect=lambda **q: q["output_file"])
        self.assertEqual(self.probe()["expression"], "S(P1,P1)")
        self.post.get_solution_data.return_value = False
        with self.assertRaisesRegex(ValueError, "未生成临时 S4P.*返回 False"):
            self.probe()
        self.app.export_touchstone.side_effect = RuntimeError("原生导出失败")
        with self.assertRaisesRegex(ValueError, "原生导出失败.*返回 False"):
            self.probe()

    def test_corrupt_or_conflicting_export_must_stop(self):
        self.app.project_file = "Origin.aedt"
        self.app.design_name = "Board"
        def export(**kwargs):
            path = Path(kwargs["output_file"])
            path.write_bytes(payload)
            return result or str(path)
        self.app.export_touchstone = Mock(side_effect=export)
        header = b"# GHz S RI R 50\n"
        matrix = b" 0.1 0"*16 + b"\n"
        two = header + b"0" + matrix + b"1" + matrix
        for payload, result in ((two, "stale.s4p"), (b"! Design: Other\n"+two, None),
                                (b"! File: Other.aedt\n"+two, None), (b"! Project: Other\n"+two, None),
                                (header, None), (header + b"0"+matrix, None), (two + b"2 0 0\n", None),
                                (two.replace(b"0.1", b"inf", 1), None), (two + b"1" + matrix, None)):
            with self.subTest(data=payload[:32]), self.assertRaises(ValueError):
                self.probe()
        self.post.get_solution_data.assert_not_called()

    def test_non_network_category_does_not_mask_terminal_s(self):
        self.post.available_quantities_categories = Mock(return_value=["Voltage", "S Parameter"])
        self.post.available_report_quantities.side_effect = lambda **q: (
            ["St(TX_P,TX_N)"] if q["quantities_category"] == "S Parameter" else ["V(TX_P)"])
        self.assertEqual(self.probe()["expression"], "St(TX_P,TX_N)")
        self.assertEqual(self.post.available_quantities_categories.call_args.kwargs["solution"], "Setup1 : Sweep1")

    def test_differential_context_keeps_original_sweep(self):
        for expr in ("S(Diff1,Diff1)", "Sdd(Diff2, Diff1)"):
            self.post.available_report_quantities.side_effect = lambda **q: [expr] if q["differential_pairs"] else []
            self.assertEqual(self.probe()["expression"], expr)
            query = self.post.get_solution_data.call_args.kwargs
            self.assertEqual((query["context"], query["setup_sweep_name"]), ("Differential Pairs", "Setup1 : Sweep1"))

    def test_reports_or_adaptive_solutions_alone_are_insufficient(self):
        self.app.existing_analysis_sweeps = ["Setup1 : Sweep1", "Other : Sweep1"]
        for value in (None, False, [], ["Z(P1,P1)", "TDRZ(Diff1)", "S(,)", "Power", "dB(S(P1,P1))"]):
            self.post.available_report_quantities.return_value = value
            with self.subTest(quantities=value), self.assertRaisesRegex(ValueError, "没有可读"):
                self.probe()
        self.post.get_solution_data.assert_not_called()
        for setup, sweep in (("", "Sweep1"), ("Setup1", ""), ("Setup1 : Sweep1", "Other")):
            with self.assertRaises(ValueError):
                solve_probe.verify(self.app, setup, sweep)

    def test_invalid_sample_grids_and_nonfinite_responses(self):
        for samples in (([], []), ([1], [.1]), ([0, 1], []), ([0, 1], [0, None]), ([0, 1], [0, True]),
                        ([0, 1], [0, float("nan")]), ([0, 1], [0, float("inf")]),
                        ([0, float("nan")], [0, .2]), ([-1, 2], [0, .2]), ([0, 0], [.1, .2]),
                        ([2, 1], [.1, .2]), (None, None), None, False):
            self.samples.return_value = samples
            with self.subTest(samples=samples), self.assertRaisesRegex(ValueError, "Setup1 : Sweep1"):
                self.probe()

    def test_missing_or_ambiguous_result_and_original_error_are_preserved(self):
        for data in (None, False, Obj(**dict(vars(self.data), primary_sweep="Time")),
                     Obj(**dict(vars(self.data), number_of_variations=2)),
                     Obj(**dict(vars(self.data), units_sweeps={"Freq":"ns"}))):
            self.post.get_solution_data.return_value = data
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.probe()
        self.post.get_solution_data.side_effect = RuntimeError("原生报告通信故障")
        with self.assertRaisesRegex(ValueError, "原生报告通信故障"):
            self.probe()
