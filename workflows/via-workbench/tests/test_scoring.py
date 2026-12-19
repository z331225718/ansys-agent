"""用合成的分段极值和时域记录复现工程约定 A5、A6、A7。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


here = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(here), *sys.path]):
    import scoring


class ScoringTests(unittest.TestCase):
    def setUp(self):
        self.values = {
            "起始频率": 0, "分界频率": 28, "截止频率": 40,
            "主频段门限": -15, "高频段门限": -10, "主频段比较符": "<", "高频段比较符": "≤",
            "最大试调轮数": 8, "回退等待轮数": 2, "目标差分阻抗": 90, "TDR 允许偏差": 0.05,
        }
        self.task = dict(signed="A", phase=3, frozen="初次配置", used=0, rounds=[],
                         trial=[], best=None, observation=None, history=[])

    def result(self, version, main=-20, high=-12, **extra):
        return dict(version=version, main=main, high=high, mainFreq=20, highFreq=40,
                    verified=True, evidence="回损与 TDR 对比图", direction="核查第二层避让",
                    result="已核对端口、收敛和频率覆盖", **extra)

    def add(self, version, *args, **extra):
        t = self.task
        if t["phase"] == 4:
            t["used"] += 1
            t["trial"] = ["主段低阻", "顶层开窗", "已回读并 Validate", "已取数"]
        scoring.record(t, self.result(version, *args, **extra), {"values": self.values})
        return t["rounds"][-1]

    def change(self, snapshot, **changes):
        self.values.update(changes)
        scoring.regrade(self.task, {"values": self.values, "snapshot": snapshot})
        self.task["frozen"] = snapshot
        return self.task["regrades"][-1]

    def tdr(self, ripple, offset=0):
        return dict(tdrWindow="10–20 ps", tdrRipple=ripple, tdrOffset=offset)

    def test_improved_negative_reflection_can_still_miss_limits(self):
        self.add("A", -7.1, -5.9)
        trial = self.add("B", -7.8, -6.4)
        self.assertFalse(trial["mainOK"] or trial["highOK"])
        self.assertEqual(trial["decision"], "更新保留版")
        worse = self.add("C", -7.1, -6.4)
        other = dict(worse, cycleId=2, version="D")
        scoring.annotate_reflections([*self.task["rounds"], other])
        self.assertEqual(trial["reflectionChange"], "较 A，主段改善 0.700 dB，高段改善 0.500 dB")
        self.assertEqual(worse["reflectionChange"], "较 B，主段变差 0.700 dB，高段持平")
        self.assertNotIn("reflectionChange", other)
        self.assertEqual(self.task["best"]["version"], "B")

    def test_placeholder_baseline_cannot_be_kept_or_regraded(self):
        for value in ("TBD", " t.b.d ", "待确认"):
            with self.assertRaisesRegex(ValueError, "占位"):
                self.add(value)
        self.assertEqual(self.task["rounds"], [])
        self.add("A")["version"] = "TBD"  # 旧数据
        self.assertIn("占位", self.change("复核")["gaps"][0])
        self.assertIsNone(self.task["best"])

    def test_passed_candidates_need_evidence_even_if_both_maxima_decrease(self):
        self.add("A")
        for version, main, high in (("B", -20, -12.00001), ("C", -20.00001, -12),
                                    ("D", -20.00001, -12.00001), ("E", -20, -12)):
            r = self.add(version, main, high, bandBetter=True)
            self.assertIn("全带", r["reason"])
            self.assertEqual(self.task["best"]["version"], "A")
        self.add("F", -20, -12, bandBetter=True, bandEvidence="相对 A 平均反射功率降低，高段宽峰缩窄")
        self.assertEqual(self.task["best"]["version"], "F")
        self.add("G", -23, -15, bandEvidence="对照 F，整带与高段改善均超过本次网格复核波动")
        self.assertEqual(self.task["best"]["version"], "G")
        self.add("H", -24, -14, bandBetter=True, bandEvidence="整带平均反射功率降低")
        self.assertEqual(self.change("重评")["bestVersion"], "G")

    def test_shared_endpoint_cannot_exceed_either_maximum(self):
        for main, high, fm, fh in ((-16, -10, 20, 28), (-10, -16, 28, 40),
                                   (-16, -10, 28, 28), (-10, -16, 28, 28)):
            with self.subTest(main=main, high=high, fm=fm, fh=fh):
                data = dict(main=main, high=high, mainFreq=fm, highFreq=fh)
                with self.assertRaisesRegex(ValueError, "分界点"):
                    scoring.metrics(data, self.values)
        for fm, fh, main, high in ((28, 40, -16, -10), (20, 28, -15, -16), (28, 28, -15, -15)):
            data = dict(main=main, high=high, mainFreq=fm, highFreq=fh)
            m = scoring.metrics(data, self.values)
            self.assertEqual(m["mainOK"], main < -15)
            self.assertTrue(m["highOK"])

    def test_small_improvement_at_expense_of_main_requires_band_evidence(self):
        self.add("A")
        for version, flags in (("B", {}), ("C", {"bandBetter": True}),
                               ("D", {"bandEvidence": "整带平均反射功率降低"})):
            r = self.add(version, -15.1, -12.00001, **flags)
            self.assertEqual(r["worst"], -12.00001)
            self.assertEqual(self.task["best"]["version"], "A")
            self.assertIn("全带", r["reason"])
        r = self.add("E", -15.1, -12.00001, bandBetter=True, bandEvidence="A 与 E 叠图，宽峰收窄",
                     tdrWindow="18–42 ps", tdrOffset=-1, tdrRipple=0, dip=False, flatter=True)
        self.assertEqual(self.task["best"]["version"], "E")
        self.assertEqual((r["tdrOffset"], r["tdrRipple"], r["tdrWindow"]), (-1, 0, "18–42 ps"))
        self.assertTrue(r["bandBetter"] and r["flatter"] and not r["dip"])
        self.assertIn("宽峰", r["bandEvidence"])
        self.assertEqual(r["comparedVersion"], "A")

    def test_prioritize_hard_limits_then_worst_and_never_adopt_dip(self):
        self.add("A", -15, -14)
        for version, main, high, expected in (("B", -16.5, -9.8, "B"), ("C", -16, -10, "C"),
                                              ("D", -17, -9.9, "C"), ("E", -15, -18, "C"),
                                              ("F", -17, -12, "F")):
            kwargs = {"bandEvidence": "对照 C，整带与高段改善超过网格波动"} if version == "F" else {}
            self.add(version, main, high, **kwargs)
            self.assertEqual(self.task["best"]["version"], expected)
        self.add("G", -21, -20, dip=True, flatter=True)
        self.assertEqual(self.task["resumeVersion"], "F")
        self.assertIsNone(self.task["observation"])
        self.assertEqual(self.change("严格", 主频段门限=-19)["bestVersion"], "F")

    def test_wait_count_uses_actual_starting_version_and_returns_to_best(self):
        self.add("A", **self.tdr(4))
        for version, base, ripple, resume, wait in (("B", "A", 3, "B", 2),
                                                   ("C", "B", 2, "C", 1),
                                                   ("D", "C", 1, "A", None)):
            r = self.add(version, -14, flatter=True, **self.tdr(ripple))
            self.assertTrue(r["tdrComparable"])
            self.assertEqual((r["baseVersion"], r["resumeVersion"]), (base, resume))
            self.assertEqual((self.task["resumeVersion"], self.task["observation"]), (resume, wait))
            self.assertEqual(self.task["best"]["version"], "A")

    def test_tdr_data_contradicting_flatter_cannot_extend_wait(self):
        self.add("A", **self.tdr(1))
        for version, kwargs in (("B", dict(self.tdr(0), tdrWindow="20–30 ps")), ("C", self.tdr(1)),
                                ("D", self.tdr(0, -4.51)), ("E", self.tdr(0, 5))):
            r = self.add(version, -14, flatter=True, **kwargs)
            self.assertEqual(r["resumeVersion"], "A")
            self.assertIn("TDR", r["reason"])
            self.assertEqual(r["tdrComparable"], version != "B")
        self.assertEqual(self.add("F", -14, flatter=True, **self.tdr(0, -4.5))["resumeVersion"], "F")

    def test_missing_tdr_never_extends_wait_or_resumes_an_old_wait(self):
        base = self.add("A")
        r = self.add("B", -14, flatter=True)
        self.assertFalse(r["tdrComparable"])
        self.assertIsNone(self.task["observation"])
        self.assertEqual(self.add("C", -14, flatter=True, **self.tdr(1))["resumeVersion"], "A")
        base.update(self.tdr(2))
        for key in ("tdrWindow", "tdrOffset", "tdrRipple"):
            data = self.tdr(1)
            del data[key]
            self.assertEqual(self.add(key, -14, flatter=True, **data)["resumeVersion"], "A")
        self.task.update(observation=1, resumeVersion="tdrRipple")
        self.change("重评旧观察期")
        self.assertIsNone(self.task["observation"])
        self.assertEqual(self.task["resumeVersion"], "A")

    def test_window_mismatch_flagged_even_if_selected_by_return_loss(self):
        self.add("A", -14, **self.tdr(2))
        r = self.add("B", -16, tdrWindow="20–30 ps", tdrOffset=5, tdrRipple=1)
        self.assertFalse(r["tdrComparable"])
        self.assertIn("观察窗", r["reason"])
        self.assertEqual(self.task["best"]["version"], "B")
        self.assertIn("观察窗", self.change("重评")["results"][-1]["tdrIssue"])

    def test_invalid_or_inconsistent_evidence_cannot_create_a_round(self):
        self.add("A")
        t = self.task
        t.update(used=1, trial=["步骤"] * 4, submission=dict(version="B", baseVersion="A"))
        original = deepcopy(t)
        for kwargs in (dict(version="C"), dict(tdrRipple=-1), dict(tdrOffset=False), dict(dip="否"),
                       dict(tdrOffset=float("nan")), dict(bandEvidence=123), dict(tdrWindow=[]),
                       dict(main=10**400), dict(evidence="待确认"), dict(bandEvidence="TBD")):
            with self.assertRaises(ValueError):
                scoring.record(t, {**self.result("B"), **kwargs}, {"values": self.values})
            self.assertEqual(original, t)
        scoring.record(t, self.result("B"), {"values": self.values})
        self.assertEqual(t["rounds"][-1]["submission"], original["submission"])
        self.assertNotIn("tdrOffset", t["rounds"][-1])

    def test_repeated_grading_across_budget_and_comparator_changes_keeps_old_evidence(self):
        self.add("A", -15, -14)
        self.task["frozen"] = "只改预算"
        self.values["最大试调轮数"] = 10
        self.add("B", -16, -9.8)
        original = deepcopy(self.task["rounds"])
        first = self.change("含等号", 主频段比较符="≤")
        self.assertEqual(first["bestVersion"], "A")
        self.assertTrue(first["results"][0]["mainOK"])
        self.assertEqual(self.task["best"]["snapshot"], "初次配置")
        self.assertEqual(self.task["best"]["gradedSnapshot"], "含等号")
        second = self.change("门限收紧", 主频段门限=-16)
        self.assertEqual(second["bestVersion"], "B")
        self.assertEqual(self.task["resumeVersion"], "B")
        self.assertEqual(self.task["rounds"], original)
        self.assertEqual(self.task["used"], 1)
        self.assertEqual(len(self.task["regrades"]), 2)
        self.assertEqual(self.task["regrades"][0]["bestVersion"], "A")

    def test_regrade_does_not_retarget_band_evidence(self):
        self.values["主频段门限"] = -15.5
        self.add("A", -16, -11)
        self.add("B", -15.4, -13, bandBetter=True, bandEvidence="对照 A 的整带叠图")
        self.add("C", -15.2, -14, bandBetter=True, bandEvidence="对照 A 的整带叠图")
        # 旧门限下 B 未达标，C 对照 A。新门限下 B 胜过 A，C 若相对 B 有退化须补证据。
        self.assertEqual(self.change("放宽", 主频段门限=-15)["bestVersion"], "B")

    def test_wait_does_not_restart_during_regrade(self):
        self.add("A", -16, -11, **self.tdr(3))
        self.add("B", -15, -12, flatter=True, **self.tdr(2))
        self.add("C", -15, -13, flatter=True, **self.tdr(1))
        self.task.pop("resumeVersion")  # 兼容旧版正在等待的任务。
        self.change("主段仍未过", 主频段门限=-15.5)
        self.assertEqual((self.task["observation"], self.task["resumeVersion"]), (1, "C"))
        self.change("高段收紧", 高频段门限=-12.5, 主频段门限=-14)
        self.assertEqual(self.task["best"]["version"], "C")
        self.assertIsNone(self.task["observation"])
        self.assertEqual(self.task["resumeVersion"], "C")

    def test_only_current_cycle_can_be_regraded_even_if_version_names_repeat(self):
        self.add("A", -30, -20)
        self.add("B", -31, -21)
        self.task.update(roundStart=2, best=None, phase=3)
        self.assertFalse(self.change("返工")["results"])
        self.assertEqual(self.task["phase"], 3)
        self.add("A", -16, -11)
        self.add("B", -15, -12)
        self.task.pop("roundStart")  # 旧版记录也以最近的基线为界。
        review = self.change("新周期", 主频段门限=-16)
        self.assertEqual(len(review["results"]), 2)
        self.assertEqual((review["bestVersion"], self.task["best"]["main"]), ("A", -16))

    def test_cycle_id_filters_old_baseline_even_with_same_snapshot_and_no_start(self):
        self.add("A")
        self.task.update(cycleId=2, best=None, phase=3, frozenHash="原文摘要")
        self.assertEqual(scoring.current_rounds(self.task), [])
        r = self.add("A", -13, -10)
        self.assertEqual((r["cycleId"], r["frozenHash"]), (2, "原文摘要"))
        review = self.change("初次配置")
        self.assertEqual(review["cycleId"], 2)
        self.assertEqual([x["main"] for x in review["results"]], [-13])
        self.assertFalse(self.task["best"]["mainOK"])

    def test_same_cycle_and_snapshot_regrade_records_each_baseline_start(self):
        self.task["cycleId"] = 3
        self.add("R0", -20)
        first = self.change("复用快照")
        self.task.update(roundStart=len(self.task["rounds"]), phase=3, best=None)
        self.add("R0", -13)
        second = self.change("复用快照")
        self.assertEqual([(r["cycleId"], r["roundStart"]) for r in self.task["regrades"]],
                         [(3, 0), (3, 1)])
        self.assertTrue(first["results"][0]["mainOK"])
        self.assertFalse(second["results"][0]["mainOK"])

    def test_bad_legacy_data_leaves_actionable_gaps(self):
        a = self.add("A")
        b = self.add("B", -19, -11, dip=True)
        b.pop("dip")
        b.pop("verified")
        self.add("C", -20, -11)["highFreq"] = 28
        review = self.change("兼容旧版", 主频段门限=-16)
        self.assertEqual(review["bestVersion"], "A")
        self.assertIn("插损", review["gaps"][0])
        self.assertIn("分界点", review["gaps"][1])
        a["verified"] = False
        self.assertIn("收敛", self.change("需复核")["gaps"][0])
        self.assertEqual(self.task["phase"], 3)
        self.assertIsNone(self.task["best"])


if __name__ == "__main__":
    unittest.main()
