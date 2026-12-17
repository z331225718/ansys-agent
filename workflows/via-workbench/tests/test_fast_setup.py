"""原生求解设置及双侧回读。仅使用内存对象，不启动 AEDT。"""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import fast_setup


def task(**changes):
    params = dict(mode="custom", setupName="LayoutA", sweepName="LinearA",
                  startGHz="0", stopGHz="67", stepMHz="50", adaptiveGHz="5,67")
    params.update(changes)
    return {"modelInputs": {"setup": params}}


class Layout:
    def __init__(self):
        self.odesign = Mock()
        self.setups = []

    @property
    def setup_names(self):
        return [s.name for s in self.setups]

    def create_setup(self, name, props):
        obj = Obj(name=name, props=props, sweeps=[])
        self.setups.append(obj)
        return obj

    def create_linear_count_sweep(self, setup, unit, start, stop, count, **kwargs):
        data = f"LINC {start}{unit} {stop}{unit} {count}"
        sweep = Obj(name=kwargs["name"], update=Mock(return_value=True),
                    props=dict(Sweeps=dict(Data=data), FreqSweepType="k" + kwargs["sweep_type"]))
        next(s for s in self.setups if s.name == setup).sweeps.append(sweep)
        return sweep


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.app = Layout()

    def test_reference_and_reopen(self):
        result = fast_setup.apply(self.app, task())
        self.assertIn("LINC 0.0GHz 67.0GHz 1341", result["setup"])
        self.assertEqual(result["adaptiveGHz"], [5, 67])
        self.assertIn("PhiPlus", self.app.odesign.DesignOptions.call_args.args[0])
        self.assertIn(["Ext:=", "3mm", "Dim:=", True], self.app.odesign.EditHfssExtents.call_args.args[0])
        setup = self.app.setups[0]
        self.assertEqual(setup.props.pop("AdaptiveSettings")["AdaptType"], "kBroadband")
        sweep = setup.sweeps[0]
        self.assertEqual(sweep.props["MaxSolutions"], 2500)
        sweep.props["Sweeps"]["Data"] = "LINC 0Hz 67000MHz 1341"
        reopened = fast_setup.verify(self.app, task())
        self.assertNotIn("adaptiveGHz", reopened)
        json.dumps(reopened)
        sweep.props["Sweeps"]["Data"] = "LINC 0Hz 67000MHz 1340"
        with self.assertRaisesRegex(RuntimeError, "扫频范围"):
            fast_setup.verify(self.app, task())

    def test_one_and_multiple_frequencies(self):
        for values, kind in [("12.5", "kSingle"), ("5,14,28,40", "kMultiFrequencies")]:
            app = Layout()
            data = task(startGHz="0.1", stopGHz="40", adaptiveGHz=values)
            summary = fast_setup.apply(app, data)
            self.assertEqual(app.setups[0].props["AdaptiveSettings"]["AdaptType"], kind)
            self.assertIn("799", summary["setup"])
            self.assertEqual(summary["adaptiveGHz"], list(map(float, values.split(","))))
            self.assertEqual(fast_setup.apply(app, data), summary)
            app.odesign.DesignOptions.assert_called_once()
            with self.assertRaisesRegex(RuntimeError, "自适应"):
                fast_setup.verify(app, task(startGHz="0.1", stopGHz="40", adaptiveGHz="19"))

    def test_existing_is_read_only(self):
        data = task(mode="existing", adaptiveGHz="")
        with self.assertRaisesRegex(RuntimeError, "未找到 Setup"):
            fast_setup.apply(self.app, data)
        self.app.odesign.EditHfssExtents.assert_not_called()
        sweep = Obj(name="LinearA", props=dict(Sweeps=dict(Data="LIN 1GHz 9GHz 1GHz")))
        self.app.setups = [Obj(name="LayoutA", props={}, sweeps=[sweep])]
        self.assertIn("LIN 1GHz", fast_setup.apply(self.app, data)["setup"])
        self.app.odesign.DesignOptions.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "未找到 Sweep"):
            fast_setup.apply(self.app, task(mode="existing", sweepName="Missing"))

    def test_bad_configuration_does_not_touch_design(self):
        for change in [dict(adaptiveGHz="5,5"), dict(stopGHz="0"), dict(stepMHz="0"),
                       dict(stepMHz="33"), dict(startGHz="NaN"), dict(adaptiveGHz="2,")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                fast_setup.apply(self.app, task(**change))
        self.app.odesign.EditHfssExtents.assert_not_called()
        self.assertEqual(self.app.setups, [])

    def test_new_target_does_not_change_existing_design_settings(self):
        self.app.setups = [Obj(name="Another", props={}, sweeps=[])]
        fast_setup.apply(self.app, task())
        self.assertEqual(self.app.setup_names, ["Another", "LayoutA"])
        self.app.odesign.EditHfssExtents.assert_not_called()
        self.app.odesign.DesignOptions.assert_not_called()
        self.app.setups[1].props["DoAdaptive"] = False
        with self.assertRaisesRegex(RuntimeError, "自适应求解已关闭"):
            fast_setup.verify(self.app, task())

    def test_edb_verifies_intermediate_points_and_adaptive_settings(self):
        data = task(startGHz="0.05", stopGHz="0.15", adaptiveGHz="0.1")
        row = Obj(adaptive_frequency="100MHz", max_delta=0.02, max_passes=20)
        ad = Obj(adapt_type="kSingle", do_adaptive=True, adaptive_frequency_data_list=[row])
        points = ["0.05GHz", 1e8, "150MHz"]
        setup = Obj(adaptive_settings=ad, sweeps={"LinearA": Obj(_edb_object=Obj(Frequencies=points))})
        db = Obj(setups={"LayoutA": setup})
        result = fast_setup.verify_edb(db, data)
        self.assertEqual(result["adaptiveGHz"], [0.1])
        self.assertEqual(result["count"], 3)
        json.dumps(result)
        row.max_passes = 10
        with self.assertRaisesRegex(RuntimeError, "自适应"):
            fast_setup.verify_edb(db, data)
        points[1] = "120MHz"
        with self.assertRaisesRegex(RuntimeError, "实际扫频点"):
            fast_setup.verify_edb(db, data)

    def test_dotnet_broadband_defaults_require_independent_persisted_evidence(self):
        data = task(startGHz="0", stopGHz="40", stepMHz="20000", adaptiveGHz="7,34")
        extra = Obj(adaptive_frequency="10e9", max_delta=0.02, max_passes=10)
        real = [Obj(adaptive_frequency=f, max_delta=0.02, max_passes=20) for f in ("7GHz", "34GHz")]
        ad = Obj(adapt_type="kBroadband", do_adaptive=True, adaptive_frequency_data_list=[extra, extra, *real])
        sweep = Obj(_edb_object=Obj(Frequencies=["0GHz", "20GHz", "40GHz"]))
        setup = Obj(adaptive_settings=ad, sweeps={"LinearA": sweep})

        def record(rows):
            body = "\n".join(
                f"$begin 'AdaptiveFrequencyData'\nAdaptiveFrequency='{r.adaptive_frequency}'\n"
                f"MaxDelta='{r.max_delta}'\nMaxPasses={r.max_passes}\n$end 'AdaptiveFrequencyData'"
                for r in rows)
            text = ("$begin 'SimSetupInfo'\nAdaptType='kBroadband'\n$begin 'BroadbandFrequencyDataList'\n"
                    + body + "\n$end 'BroadbandFrequencyDataList'\n$end 'SimSetupInfo'")
            return b"SimSetup(id=0, n='LayoutA', t=0, v='" + text.replace("'", "\\'").encode() + b"')"

        with TemporaryDirectory() as folder:
            db = Obj(edbpath=folder, setups={"LayoutA": setup})
            path = Path(folder) / "edb.def"
            path.write_bytes(record(real))
            result = fast_setup.verify_edb(db, data)
            self.assertEqual(result["adaptiveGHz"], [7, 34])
            self.assertIn("edb.def", result["adaptiveReadback"])
            for invalid in (record([extra, extra, *real]), record(real) * 2, b"",
                            record(real).replace(b"34GHz", b"39GHz")):
                path.write_bytes(invalid)
                with self.assertRaisesRegex(RuntimeError, "edb.def"):
                    fast_setup.verify_edb(db, data)
            path.write_bytes(record(real))
            extra.max_passes = 15
            with self.assertRaisesRegex(RuntimeError, "自适应"):
                fast_setup.verify_edb(db, data)
