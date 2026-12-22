"""优化调度器与工作台联测。仅在临时目录中读写合成工程，队列全程使用内存替身。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from threading import Lock
import unittest
from unittest.mock import MagicMock, patch
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
with patch.object(sys, "path", [str(HERE), str(HERE.parent), *sys.path]):
    import optimization_lab as lab
    import opt_curves
    import optimizer
    from test_configs import config_xml
    from test_via_queue import Fake, act
    import via_queue
    import workflow


class CurveQueue(Fake):
    """从派发包实际内容生成 .s4p 与 TDR，模拟登记成功后响应丢失。"""
    def __init__(self, mode="mock"):
        super().__init__()
        self.mode = mode
        self.lock = Lock()
        self.curves = {}
        self.tdr = {}
        self.archive_sizes = {}
        self.lose_next = False

    def submit(self, archive, **kwargs):
        assert kwargs["mode"] == self.mode
        with ZipFile(archive) as z:
            model = json.loads(z.read(kwargs["entry"]))
        assert model["synthetic"] is True
        curve, tdr = lab.touchstone(model), lab.tdr_csv(model)
        with self.lock:
            job = super().submit(archive, **kwargs)
            self.curves[job["job_id"]] = curve
            self.tdr[job["job_id"]] = tdr
            self.archive_sizes[job["job_id"]] = Path(archive).stat().st_size
            for path, data in (("curve.s4p", curve), ("Diff1_TDR.csv", tdr)):
                job["returned_files"].append(dict(path=path, size=len(data), sha256=sha256(data).hexdigest()))
            if self.lose_next:
                self.lose_next = False
                raise ValueError("模拟提交成功后网络中断")
            return job

    def fetch(self, job_id, destination, *, mode):
        result = super().fetch(job_id, destination, mode=mode)
        (destination / "curve.s4p").write_bytes(self.curves[job_id])
        (destination / "Diff1_TDR.csv").write_bytes(self.tdr[job_id])
        return result


class MockPackageTests(unittest.TestCase):
    def setUp(self):
        self.entry = MagicMock()
        edb = self.entry.with_suffix.return_value
        self.paired = edb / "edb.def"
        edb.iterdir.return_value = [self.paired]
        self.entry.stat.return_value.st_size = self.paired.stat.return_value.st_size = 128
        self.adj = dict(kind="antiPad", perLayer=[
            dict(layer="L2", afterMil=10), dict(layer="L3", afterMil=11),
        ])

    def verify(self, **geometry):
        raw = json.dumps(dict(synthetic=True, **geometry)).encode()
        self.entry.read_bytes.return_value = self.paired.read_bytes.return_value = raw
        optimizer._verify_package_adjustment(self.entry, "mock", self.adj)

    def test_mapping_key_must_match_inner_layer(self):
        with self.assertRaisesRegex(ValueError, "层名冲突"):
            self.verify(layers={"L2": 10, "L4": {"layer": "L3", "radiusMil": 11}})
        self.verify(layers={"L2": 10, "L3": {"layer": " l3 ", "radiusMil": 11}})

    def test_mapping_package_metadata_names_are_layers(self):
        for container in ("layers", "antiPad", "nfp", "perLayer"):
            kind = "nfp" if container == "nfp" else "antiPad"
            for key in ("label", "version", "synthetic"):
                with self.subTest(container=container, key=key):
                    self.adj = dict(kind=kind, layer=key.upper(), afterMil=10)
                    self.verify(**{container: {"kind": kind, "unit": "mil", key: 10}})
                    with self.assertRaisesRegex(ValueError, f"层 {key}.*重复声明"):
                        self.verify(**{container: {key: 99, f" {key.upper()} ": 10}})

    def test_auxiliary_geometry_cannot_be_stubs(self):
        for key in (
            "padDiameterMil", "padDiameterMm", "proposedMil", "proposedAfterMil",
            "beforeMil", "beforeMm", "limitMil", "limitMm", "gapMil", "gapMm",
            "padDiameterGridMil", "limitGridMil", "bridge", "geometrySignature",
            "quantizationStep", "quantized", "pitchMil", "optimumMil",
        ):
            for value in (False, 10):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.verify(**{key: value})
        for key in ("padDiameterMil", "proposedMil", "quantizationStep", "geometrySignature"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.verify(layers={"L2": 10, "L3": 11}, **{key: False})
        self.verify(case={"notes": ["stub"]})
        with self.assertRaises(ValueError):
            self.verify(case=[{"padDiameterMil": False}])
        with self.assertRaises(ValueError):
            self.verify(widthMm=False)

    def test_baseline_rejects_duplicate_normalized_layers(self):
        self.adj = None
        self.verify(radiusMil=10)
        self.verify(perLayer=[{"layer": "L2", "radiusMil": 10}, {"layer": "L3", "radiusMil": 11}])
        with self.assertRaisesRegex(ValueError, "层 l2.*重复声明"):
            self.verify(perLayer=[{"layer": "L2", "radiusMil": 10}, {"layer": " l2 ", "radiusMil": 99}])
        with self.assertRaisesRegex(ValueError, "层 l2.*重复声明"):
            self.verify(layers={"L2": 10}, adjustment={"layer": " l2 ", "afterMil": 99})
        with self.assertRaisesRegex(ValueError, "缺少层名"):
            self.verify(perLayer=[{"radiusMil": 10}, {"radiusMil": 99}])
        with self.assertRaisesRegex(ValueError, "单位冲突"):
            self.verify(unit="mil", layers={"L2": {"radiusMm": 10}})
        with self.assertRaisesRegex(ValueError, "类型冲突"):
            self.verify(antiPad={"L2": {"diameterMil": 10}})

    def test_baseline_per_layer_requires_antipad(self):
        self.adj = None
        for second in (dict(diameterMil=11), dict(kind="nfp", afterMil=11)):
            with self.subTest(second=second), self.assertRaisesRegex(ValueError, "类型冲突"):
                self.verify(perLayer=[dict(layer="L2", radiusMil=10), dict(layer="L3", **second)])
        with self.assertRaisesRegex(ValueError, "类型冲突"):
            self.verify(perLayer={"L2": 10, "L3": {"diameterMm": "0.2794"}})

    def test_baseline_aux_units_and_limits(self):
        self.adj = None
        with self.assertRaisesRegex(ValueError, "单位冲突"):
            self.verify(layer="L2", unit="mil", radiusMil=10, limitMm=0.1)
        for key in ("proposedMil", "limitGridMil", "padDiameterGridMil"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "单位冲突"):
                self.verify(layer="L2", unit="mm", diameterMm=1, **{key: 10})
        for key in ("limitMm", "beforeMm", "gapMm", "proposedMm", "limitGridMm", "pitchMm",
                    "padDiameterMm", "padDiameterGridMm"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "单位冲突"):
                self.verify(unit="mil", layers={"L2": {"diameterMil": 10, key: 1}})
        for aux in (dict(limitMil=8), dict(limitMm=0.1), dict(limitMil=10, beforeMil=11),
                    dict(limitMil=10, proposedMil=11), dict(limitMm="0.253" + "9" * 40)):
            with self.subTest(aux=aux), self.assertRaisesRegex(ValueError, "上限"):
                self.verify(layer="L2", radiusMil=10, **aux)
        self.verify(layer="L2", radiusMil=10, beforeMm="0.254", limitMm="0.254")
        with self.assertRaisesRegex(ValueError, "上限"):
            self.verify(limitMil=10, perLayer={"L2": 10, "L3": 11})
        with self.assertRaisesRegex(ValueError, "上限"):
            self.verify(limitMil=10, layers={"L2": {"radiusMil": 10, "proposedAfterMil": 11}})
        with self.assertRaisesRegex(ValueError, "超出支持范围"):
            self.verify(layer="L2", radiusMil=10, limitMil="1e1000000")

    def test_baseline_nfp_pad_and_bridge(self):
        self.adj = None
        nfp = dict(kind="nfp", layer="L2", diameterMil=10)
        for aux in (dict(padDiameterMil=11), dict(padDiameterMm="0.254" + "0" * 40 + "1"),
                    dict(bridge=True), dict(bridge=1), dict(bridge=None)):
            with self.subTest(aux=aux), self.assertRaises(ValueError):
                self.verify(**nfp, **aux)
        self.verify(**nfp, padDiameterMm="0.254", beforeMil=0, bridge=False)
        for geometry in (dict(bridge=True, layers={"L2": {"diameterMil": 10}}),
                         dict(kind="nfp", bridge=True, layers={"L2": 10}),
                         dict(padDiameterMil=11, nfp={"L2": 10}),
                         dict(radiusMil=10, padDiameterMil=8),
                         dict(padDiameterGridMil=8, layers={"L2": {"radiusMil": 10}})):
            with self.subTest(geometry=geometry), self.assertRaises(ValueError):
                self.verify(**geometry)

    def test_nfp_proposal_bounds(self):
        nfp = dict(kind="nfp", layer="L2", diameterMil=10, padDiameterMil=10)
        for adj in (None, dict(kind="nfp", layer="L2", afterMil=10)):
            self.adj = adj
            for proposal in (dict(proposedMil=9.99), dict(proposedMil=10, proposedAfterMil=9.99),
                             dict(proposedMil=9.99, proposedMm="0.254"),
                             dict(proposedAfterMm="0.253" + "9" * 80, proposedAfterMil=10)):
                with self.subTest(adj=adj, proposal=proposal), self.assertRaisesRegex(ValueError, "小于 Pad 外径"):
                    self.verify(**nfp, **proposal)
            with self.subTest(adj=adj):
                self.verify(**nfp, proposedMil=10)
                self.verify(**nfp, beforeMil=0, proposedMil=10, proposedAfterMm="0.254", limitMil=10)

    def test_nfp_inherited_proposal_bounds(self):
        for adj in (None, dict(kind="nfp", layer="L2", afterMil=10)):
            self.adj = adj
            for outer, inner in (
                (dict(padDiameterMm="0.254"), dict(proposedMil=9.99)),
                (dict(padDiameterMm="0.254"), dict(padDiameterMil=9, proposedAfterMil=9.99)),
                (dict(proposedMil=9.99), dict(padDiameterMm="0.254", proposedMil=10)),
            ):
                with self.subTest(adj=adj, outer=outer, inner=inner), self.assertRaisesRegex(
                    ValueError, "小于 Pad 外径"
                ):
                    self.verify(**outer, layers={"L2": dict(diameterMil=10, **inner)})
            for outer, inner in (
                (dict(limitMm="0.254"), dict(limitMil=11, proposedAfterMil=10.01)),
                (dict(proposedMil=10.01), dict(limitMm="0.254", proposedMil=10)),
            ):
                with self.subTest(adj=adj, outer=outer, inner=inner), self.assertRaisesRegex(ValueError, "上限"):
                    self.verify(**outer, layers={"L2": dict(diameterMil=10, **inner)})
            with self.subTest(adj=adj):
                self.verify(padDiameterMm="0.254", limitMm="0.254",
                            layers={"L2": dict(diameterMil=10, proposedMil=10)})

    def test_nfp_declared_bounds(self):
        self.adj = dict(kind="nfp", layer="L2", unit="mil", beforeMil=0, padDiameterMil=10,
                        proposedMil=10, afterMil=10, limitMil=10, gapMil=4)
        for bounds in ({}, dict(padDiameterMil=9, limitMil=11)):
            nfp = dict(kind="nfp", layer="L2", diameterMil=10, **bounds)
            for field, value, error in (("proposedMil", 9.99, "小于 Pad 外径"),
                                        ("proposedAfterMil", 10.01, "上限"), ("beforeMil", 10.01, "上限")):
                with self.subTest(bounds=bounds, field=field), self.assertRaisesRegex(ValueError, error):
                    self.verify(**nfp, **{field: value})
            self.verify(**nfp, proposedMil=10, proposedAfterMil=10, beforeMil=0)

    def test_nfp_declared_bounds_across_units_and_containers(self):
        self.adj = dict(kind="nfp", layer="L2", unit="mm", afterMil=0.25, padDiameterMil=0.25, limitMil=0.254)
        layers = {"L2": dict(diameterMm=0.25, proposedMil=10, proposedAfterMm=0.25, beforeMil=0)}
        self.verify(proposedMil=10, geometry=dict(proposedAfterMm=0.25, layers=layers))
        with self.assertRaisesRegex(ValueError, "小于 Pad 外径"):
            self.verify(proposedMm="0.24" + "9" * 120, geometry=dict(proposedMm=0.25, layers=layers))
        for key in ("proposedAfterMil", "beforeMil"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "上限"):
                self.verify(geometry=dict(layers=layers, **{key: "10." + "0" * 120 + "1"}))

    def test_joint_declared_limits_by_layer(self):
        self.adj = dict(kind="antiPad", perLayer=[
            dict(layer="L2", afterMil=10, limitMil=10),
            dict(layer="L3", unit="mm", afterMil=0.30, limitMil=0.3048),
        ])
        l2 = dict(layer="L2", radiusMil=10, proposedAfterMm=0.254)
        l3 = dict(layer="L3", radiusMm=0.30, proposedMil=12)
        self.verify(perLayer=[l3, l2])
        for rows in ([l3, dict(l2, proposedMil=10.01)], [dict(l3, proposedAfterMil=12.01), l2]):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "上限"):
                self.verify(perLayer=rows)
        with self.assertRaisesRegex(ValueError, "上限"):
            self.verify(proposedMil=10.01, layers={"L3": dict(radiusMm=0.30), "L2": 10})

    def test_single_package_bridge_and_signature(self):
        sig = "antiPad:l2=0.254mm:b0"
        self.adj = dict(kind="antiPad", layer="L2", afterMil=10, bridge=False, geometrySignature=sig)
        self.verify(layer="L2", radiusMil=10, bridge=False, geometrySignature=sig)
        for markers in (dict(bridge=True), dict(geometrySignature="antiPad:l2=0.254mm:b1"),
                        dict(geometrySignature=" "), dict(geometrySignature=1)):
            with self.subTest(markers=markers), self.assertRaises(ValueError):
                self.verify(layer="L2", radiusMil=10, **markers)
            with self.subTest(nested=markers), self.assertRaises(ValueError):
                self.verify(layers={"L2": dict(radiusMm="0.254", **markers)})
        with self.assertRaises(ValueError):
            self.verify(bridge=True, layers={"L2": {"radiusMil": 10, "bridge": False}})
        self.adj["geometrySignature"] = "antiPad:l2=0.254mm:b1"
        with self.assertRaises(ValueError):
            self.verify(layer="L2", radiusMil=10)

    def test_joint_package_bridge_and_signature(self):
        sig = "antiPad[l2=0.254mm:b0,l3=0.2794mm:b1]"
        l2 = dict(layer="L2", radiusMil=10, bridge=False, geometrySignature="antiPad:l2=0.254mm:b0")
        l3 = dict(layer=" l3 ", radiusMm="0.2794", bridge=True, geometrySignature="antiPad:l3=0.2794mm:b1")
        self.adj["perLayer"][1]["bridge"] = True
        self.adj["geometrySignature"] = sig
        self.verify(perLayer=[l3, l2], geometrySignature=sig)
        self.verify(layers={"L2": 10, "L3": 11})
        for bad in (dict(l3, bridge=False), dict(l3, geometrySignature=l2["geometrySignature"]),
                    dict(l3, geometrySignature="antiPad:l3=0.2794mm:b0")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.verify(perLayer=[l2, bad], geometrySignature=sig)
        with self.assertRaises(ValueError):
            self.verify(perLayer=[l2, l3], geometrySignature=sig.replace("b1", "b0"))
        with self.assertRaises(ValueError):
            self.verify(adjustment=dict(perLayer=[l2, l3], geometrySignature=l2["geometrySignature"]))
        self.adj["perLayer"][1]["geometrySignature"] = l2["geometrySignature"]
        with self.assertRaises(ValueError):
            self.verify(perLayer=[l2, l3], geometrySignature=sig)

    def test_extreme_package_exponent_has_bounded_error(self):
        for adj in (self.adj, None):
            with self.subTest(adj=adj):
                self.adj = adj
                with self.assertRaises(ValueError) as error:
                    self.verify(layers={"L2": {"radiusMm": "1e1000000"}, "L3": 11})
                self.assertIn("L2", str(error.exception))
                self.assertLess(len(str(error.exception)), 200)

    def test_kind_and_unit_conflicts_at_every_level(self):
        for geometry in (
            dict(kind="nfp", antiPad={"L2": 10, "L3": 11}),
            dict(antiPad={"L2": {"diameterMil": 10}, "L3": 11}),
            dict(layers={"L2": {"kind": "nfp", "radiusMil": 10}, "L3": 11}),
            dict(geometry={"adjustment": {"kind": "nfp", "perLayer": {"L2": 10, "L3": 11}}}),
            dict(nfp={"L2": 10, "L3": 11}),
        ):
            with self.subTest(geometry=geometry), self.assertRaisesRegex(ValueError, "类型冲突"):
                self.verify(**geometry)
        for geometry in (
            dict(unit="mm", geometry={"unit": "mil", "layers": {"L2": 10, "L3": 11}}),
            dict(layers={"unit": "mm", "L2": {"afterMil": 0.254}, "L3": 0.2794}),
            dict(layers={"L2": {"unit": "mil", "radiusMm": 0.254}, "L3": 11}),
        ):
            with self.subTest(geometry=geometry), self.assertRaisesRegex(ValueError, "单位冲突"):
                self.verify(**geometry)
        self.verify(kind="antiPad", geometry={"unit": "MM", "antiPad": {
            "L2": {"radiusMm": "0.254"}, "L3": {"afterMm": "0.2794"},
        }})

    def test_duplicate_normalized_layers_with_inferred_kind(self):
        for geometry in (
            dict(perLayer=[{"layer": "L2", "radiusMil": 10}, {"layer": " l2 ", "afterMil": 10},
                           {"layer": "L3", "radiusMil": 11}]),
            dict(layers={"L2": 10, " l2 ": 10, "L3": 11}),
            dict(antiPad={"L2": 10, " l2 ": 10, "L3": 11}),
            dict(layers={"L2": 10, "L3": 11}, adjustment={"layer": " l2 ", "afterMil": 10}),
        ):
            with self.subTest(geometry=geometry), self.assertRaisesRegex(ValueError, "重复声明"):
                self.verify(**geometry)

    def test_duplicate_json_keys_in_either_file(self):
        for raw in (
            b'{"synthetic":true,"layers":{"L2":99,"L2":10,"L3":11}}',
            b'{"synthetic":false,"synthetic":true}',
            b'{"synthetic":true,"case":[{"x":1,"x":2}]}',
        ):
            for bad in (self.entry, self.paired):
                self.entry.read_bytes.return_value = self.paired.read_bytes.return_value = b'{"synthetic":true}'
                bad.read_bytes.return_value = raw
                with self.subTest(raw=raw, entry=bad is self.entry), self.assertRaisesRegex(
                    ValueError, "合成包 JSON 含重复键"
                ):
                    optimizer._manifest(self.entry, "mock")

    def test_invalid_sizes_cannot_be_stubs(self):
        with self.assertRaisesRegex(ValueError, "布尔值"):
            self.verify(layers={"L2": True, "L3": False})
        for bad in (True, False, None, [], {}, 0, -1, "NaN", "Infinity", "bad", float("inf")):
            for geometry in (dict(layers={"L2": bad, "L3": 11}), dict(radiusMil=bad)):
                with self.subTest(geometry=geometry), self.assertRaises(ValueError):
                    self.verify(**geometry)
        self.entry.read_bytes.return_value = b'{"synthetic":true,"radiusMil":1}'
        self.paired.read_bytes.return_value = b'{"synthetic":true,"radiusMil":true}'
        with self.assertRaisesRegex(ValueError, "布尔值"):
            optimizer._verify_package_adjustment(self.entry, "mock", dict(layer="L2", afterMil=1))

    def test_empty_or_malformed_geometry_cannot_be_stubs(self):
        self.verify(case="stub")
        for key in ("layers", "perLayer", "antiPad", "nfp", "adjustment", "adjustments", "geometry"):
            for bad in ({}, [], None, True, "unknown", [None], [{"layer": "L2"}], {"unit": "mil"}):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    self.verify(**{key: bad})
        for geometry in (
            dict(layer="L2"), dict(kind="antiPad"), dict(unit="mm"),
            dict(layers={"L2": 10, "L3": 11}, geometry={}),
            dict(layers={"L2": 10, "L3": 11, "L4": {"kind": "antiPad"}}),
            dict(layers={"L2": 10, "L3": 11}, perLayer=[{"afterMil": 10}]),
            dict(layers={"L2": 10, "L3": 11}, kind=None),
            dict(layers={"L2": 10, "L3": 11}, unit=None),
            dict(layers={"L2": 10, "L3": {"layer": "", "afterMil": 11}}),
            dict(geometry={"layers": {"L2": 10, "L3": 11}, "L4": 12}),
        ):
            with self.subTest(geometry=geometry), self.assertRaises(ValueError):
                self.verify(**geometry)


class OptimizerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "workbench"
        self.wb = workflow.Workbench(self.root)
        self.client = CurveQueue()
        self.config = self.root / "jobqueue.local.json"
        lab.write_json(self.config, dict(server=self.client.server, allowReal=False))
        self.ident, self.revision, self.plan = lab.make_case(self.wb, "A")

    def grant(self, label="A", *, child=None):
        args = (self.ident, self.revision, self.plan) if label == "A" else lab.make_case(self.wb, label)
        row = optimizer.authorize(self.root, *args)
        self.assertEqual(row["state"], "ready")
        return dict(action="optimizeRun", id=row["id"], revision=row["revision"], runId=row["runId"],
                    ownerId=child or "root", rootId="root", execution="parallel" if child else "serial")

    def request(self, body):
        return optimizer.request(self.root, body)["cases"][0]

    def current(self):
        return self.request(dict(action="optimizeStatus", ids=[self.ident]))

    def tick(self, error=False):
        failed = optimizer.tick(self.root, client=self.client)
        self.assertEqual(failed, [self.ident] if error else [],
                         [self.wb.read()["optimizations"][key].get("diagnostic") for key in failed])

    def start_candidate(self):
        body = self.grant()
        self.request(body)
        self.tick()
        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.tick()
        self.assertEqual((self.current()["best"], self.current()["used"]), ("R1", 0))
        return body

    def assert_retention(self, result):
        db = self.wb.read()
        values = db["tasks"][result["id"]]["frozenValues"]
        # 重新打开工作台，已被回收的轮次也必须有持久化图形，不能依赖内存缓存。
        plots = workflow.Workbench(self.root).state(result["id"])["roundPlots"]
        for row in result["rounds"]:
            ticket, jid = row["intentId"], row["jobId"]
            job = db["queueJobs"][ticket]
            storage = job["storage"]
            directory = self.root / "jobqueue" / ticket
            archive, folder = directory / "input.zip", directory / "result"
            self.assertEqual(job["outputHashes"]["curve.s4p"], row["curveHash"])
            self.assertEqual(job["outputHashes"]["Diff1_TDR.csv"], sha256(self.client.tdr[jid]).hexdigest())
            self.assertEqual(job["outputHashes"]["_jobqueue_run_summary.json"], row["reportHash"])
            self.assertEqual(job["archiveHash"], row["archiveHash"])
            task = db["tasks"][result["id"]]
            if result["mode"] == "real":
                import memory_v1
                sample = task["memoryV1"]["samples"][task["rounds"][jid-1]["memorySample"]]
                self.assertEqual(sample["raw"]["trialTdr"], workflow.sha(
                    memory_v1.raw_path(self.wb.locations(task)[0], sample["raw"]["trialTdr"])))
                if jid == 3:
                    self.assertEqual(sample["baseVersion"], "R2")
                    self.assertEqual(sample["grade"]["comparedVersion"], "R1")
                    self.assertEqual(sample["raw"]["baseTdr"], sha256(self.client.tdr[2]).hexdigest())
            if row["version"] == result["best"] or (
                    result["mode"] == "real" and row["version"] == task["resumeVersion"]):
                self.assertEqual(storage["state"], "kept")
                self.assertEqual(workflow.sha(archive), job["archiveHash"])
                for path, digest in job["outputHashes"].items():
                    self.assertEqual(workflow.sha(folder / path), digest)
                self.assertEqual((folder / "curve.s4p").read_bytes(), self.client.curves[jid])
                self.assertEqual((folder / "Diff1_TDR.csv").read_bytes(), self.client.tdr[jid])
            else:
                self.assertEqual(storage["state"], "removed")
                returned = self.client.jobs[jid]["returned_files"]
                self.assertEqual(storage["bytes"], self.client.archive_sizes[jid] + sum(f["size"] for f in returned))
                self.assertFalse(archive.exists())
                self.assertFalse(any(p.is_file() for p in folder.rglob("*")))
            # 无论原文件是否保留，都从队列替身的独立副本核对每一轮的记录。
            lab.check_plots(plots[ticket], self.client.curves[jid], self.client.tdr[jid],
                            "mock" if result["mode"] == "mock" else "native")
            with tempfile.TemporaryDirectory() as tmp:
                curve = Path(tmp) / "expected.s4p"
                curve.write_bytes(self.client.curves[jid])
                expected = opt_curves.evaluate(curve, values, ports=self.plan["ports"])
                for key in ("main", "high", "mainFreq", "highFreq", "mainOK", "highOK", "curveHash", "samples"):
                    self.assertEqual(row[key], expected[key])
        for item in db["optimizations"][result["id"]]["items"]:
            entry = Path(item["entry"])
            self.assertEqual(optimizer.digest(optimizer._manifest(entry, result["mode"])), item["projectHash"])

    def test_authorization_requires_frozen_version_ports_separate_inputs_and_real_opt_ins(self):
        def authorize(plan, **kwargs):
            optimizer.authorize(self.root, self.ident, self.revision, plan, **kwargs)

        self.assertEqual(self.wb.act(dict(action="optimizeStatus", ids=[self.ident])), {"cases": []})
        with self.assertRaises(ValueError):
            optimizer.authorize(self.root, self.ident, self.revision - 1, self.plan)
        with self.assertRaises(ValueError):
            authorize(dict(self.plan, ports=[1, 2, 2, 4]))
        real = dict(self.plan, mode="real")
        with self.assertRaisesRegex(ValueError, "真实"):
            authorize(real, allow_real=True)
        lab.write_json(self.config, dict(server=self.client.server, allowReal=True))
        with self.assertRaisesRegex(ValueError, "真实"):
            authorize(real)
        with self.assertRaises(ValueError):
            authorize(real, allow_real=True)
        change = self.plan["candidates"][0]
        with self.assertRaises(ValueError):
            authorize(dict(self.plan, candidates=[dict(change, entry=self.wb.read()["tasks"][self.ident]["model"])]))
        Path(change["entry"]).with_suffix(".aedb").joinpath("edb.def").write_bytes(b"{}")
        with self.assertRaises(ValueError):
            authorize(self.plan)
        self.assertEqual(optimizer.status(self.root)["cases"], [])
        self.assertFalse(self.client.jobs)

    def test_mock_queue_keeps_both_window_sizes_in_one_round(self):
        change = self.plan["candidates"][0]
        row = {k: change.pop(k) for k in ("layer", "beforeMil", "afterMil", "gapMil", "limitMil")}
        row.update(netChanged=True, validated=True, readback="本层回读通过")
        change.pop("bridge", None)
        change["perLayer"] = [row, dict(row, layer="L3", proposedMil=8.375, afterMil=8.5)]
        entry = Path(change["entry"])
        model = json.loads(entry.read_bytes())
        paired = {k: v for k, v in model.items() if k != "layer"}
        paired["layers"] = {"L2": {"radiusMil": row["afterMil"]}, "L3": {"radiusMil": 8.5}}
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, paired)
        self.start_candidate()
        self.tick()
        self.client.jobs[2]["status"] = "SUCCEEDED"
        self.tick()
        last = self.current()["rounds"][-1]
        self.assertEqual((last["version"], self.current()["used"]), (change["version"], 1))
        self.assertEqual([p["proposedMil"] for p in last["adjustment"]["perLayer"]], [row["afterMil"], 8.375])
        self.assertEqual([p["afterMil"] for p in last["adjustment"]["perLayer"]], [7.0, 8.5])
        # 7 mil = 0.1778 mm, 8.5 mil = 0.2159 mm
        self.assertEqual(last["adjustment"]["geometrySignature"], "antiPad[l2=0.1778mm:b0,l3=0.2159mm:b0]")

    def test_authorize_rejects_quantized_collision_and_off_grid_readback(self):
        first = self.plan["candidates"][0]
        entry1 = Path(first["entry"])
        model1 = json.loads(entry1.read_bytes())
        entry2 = lab.project(entry1.parent.parent / "R3", dict(model1, version="R3", radiusMil=10.30))
        # 非网格实测回读 11.953 直接授权必须被拒绝
        with self.assertRaisesRegex(ValueError, "实测回读尺寸 11.953mil 与工程步进量化目标 12mil 不一致"):
            optimizer.authorize(self.root, self.ident, self.revision,
                                dict(self.plan, candidates=[dict(first, afterMil=11.953, limitMil=12)]))
        c1 = dict(first, proposedMil=10.26, afterMil=10.5, limitMil=12, detail="连续提议 10.26")
        c2 = dict(first, version="R3", entry=str(entry2), proposedMil=10.30, afterMil=10.5, limitMil=12, detail="连续提议 10.30")
        with self.assertRaisesRegex(ValueError, "量化后几何签名.*重复"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[c1, c2]))
        # 联合开窗层序不同但量化后签名相同也应被拦截
        r_a = dict(layer="L2", beforeMil=6, proposedMil=10.26, afterMil=10.5, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L2 回读")
        r_b = dict(layer="L3", beforeMil=6, proposedMil=10.8, afterMil=11.0, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L3 回读")
        p1 = dict(version="R2", entry=first["entry"], baseVersion="R1", kind="antiPad",
                  netChanged=True, validated=True, readback="联合回读 1", detail="联合 1", perLayer=[r_a, r_b])
        p2 = dict(version="R3", entry=str(entry2), baseVersion="R1", kind="antiPad",
                  netChanged=True, validated=True, readback="联合回读 2", detail="联合 2",
                  perLayer=[dict(r_b, proposedMil=11.2, afterMil=11.0), dict(r_a, proposedMil=10.30, afterMil=10.5)])
        with self.assertRaisesRegex(ValueError, "量化后几何签名.*重复"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[p1, p2]))

    def test_authorize_binds_mock_package_geometry_to_declared_after_mil(self):
        first = self.plan["candidates"][0]
        entry = Path(first["entry"])
        model = json.loads(entry.read_bytes())
        # 包内 L2 radiusMil=11.953，申报 proposedMil=11.953, afterMil=12 -> 必须拒绝
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, dict(model, radiusMil=11.953))
        bad_change = dict(first, proposedMil=11.953, afterMil=12, limitMil=12)
        with self.assertRaisesRegex(ValueError, "实际尺寸 11.953mil.*申报回读 12mil 不一致"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[bad_change]))

        # 包内 L2 radiusMil=12 与申报 proposedMil=11.953, afterMil=12 一致 -> 通过
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, dict(model, radiusMil=12))
        row = optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[bad_change]))
        self.assertEqual(row["state"], "ready")

        # 联合开窗包内任一层不符 -> 拒绝
        joint_entry = lab.project(
            entry.parent.parent / "R3",
            dict(synthetic=True, label="A", version="R3", layers={"L2": {"radiusMil": 10}, "L3": {"radiusMil": 10.9}}),
        )
        joint_change = dict(
            version="R3",
            entry=str(joint_entry),
            baseVersion="R1",
            kind="antiPad",
            netChanged=True,
            validated=True,
            readback="联合回读",
            detail="联合开窗包内校验",
            perLayer=[
                dict(layer="L2", beforeMil=8, afterMil=10, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L2 回读"),
                dict(layer="L3", beforeMil=8, proposedMil=10.9, afterMil=11, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L3 回读"),
            ],
        )
        with self.assertRaisesRegex(ValueError, "包内层 l3 实际尺寸 10.9mil.*申报回读 11mil 不一致"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[joint_change]))

        # 最小占位合成包（不含任何几何字段）保持向后兼容
        optimizer.stop(self.root, self.ident, row["runId"], "结束前一个授权以测占位包")
        stub_entry = lab.project(entry.parent.parent / "R4", dict(synthetic=True, label="A", version="R4", case="stub"))
        stub_change = dict(first, version="R4", entry=str(stub_entry), afterMil=9, limitMil=12)
        new_rev = self.wb.read()["caseVersions"][self.ident]
        stub_row = optimizer.authorize(self.root, self.ident, new_rev, dict(self.plan, candidates=[stub_change]))
        self.assertEqual(stub_row["state"], "ready")

    def test_authorize_rejects_extra_missing_duplicate_layers_and_mapping_unit_mismatch(self):
        first = self.plan["candidates"][0]
        entry = Path(first["entry"])
        joint_base = dict(
            version="R3",
            baseVersion="R1",
            kind="antiPad",
            netChanged=True,
            validated=True,
            readback="联合回读",
            detail="联合开窗逐层绑定",
            perLayer=[
                dict(layer="L2", beforeMil=8, afterMil=10, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L2 回读"),
                dict(layer="L3", beforeMil=8, afterMil=11, limitMil=12, gapMil=4, netChanged=True, validated=True, readback="L3 回读"),
            ],
        )
        cases_bad = [
            ("extra_layer", dict(synthetic=True, label="A", version="R3", layers={"L2": 10, "L4": 99}), "不在申报层集合"),
            ("mapping_unit_mm", dict(synthetic=True, label="A", version="R3", layers={"unit": "mm", "L2": 10, "L3": 11}), "10mm.*10mil"),
            ("duplicate_layer", dict(synthetic=True, label="A", version="R3", perLayer=[
                {"layer": "L2", "radiusMil": 10}, {"layer": "L2", "radiusMil": 10},
            ]), "重复声明"),
            ("missing_layer", dict(synthetic=True, label="A", version="R3", layers={"L2": 10}), "缺少申报层"),
            ("unit_conflict", dict(synthetic=True, label="A", version="R3", layers={
                "unit": "mm", "L2": {"unit": "mil", "radiusMil": 10}, "L3": {"radiusMil": 11},
            }), "单位冲突"),
        ]
        for idx, (tag, payload, pattern) in enumerate(cases_bad, start=10):
            pkg = lab.project(entry.parent.parent / f"R{idx}", payload)
            cand = dict(joint_base, version=f"R{idx}", entry=str(pkg))
            with self.subTest(case=tag), self.assertRaisesRegex(ValueError, pattern):
                optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[cand]))

    def test_authorize_rejects_high_precision_decimal_near_miss_in_json(self):
        first = self.plan["candidates"][0]
        entry = Path(first["entry"])
        model = json.loads(entry.read_bytes())
        # JSON 数字 11.9999999999999999（默认 json.loads 会转成 float64 的 12.0）必须被 Decimal 拒绝
        raw_num_json = json.dumps(dict(model, radiusMil="__NUM__")).replace('"__NUM__"', "11.9999999999999999").encode("utf-8")
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            path.write_bytes(raw_num_json)
        decl_12 = dict(first, proposedMil=12, afterMil=12, limitMil=12)
        with self.assertRaisesRegex(ValueError, "11.9999999999999999mil.*12mil 不一致"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[decl_12]))

        # 字符串 "11." + "9"*32（跨单位或同单位）必须被拒绝
        almost_12 = "11." + "9" * 32
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, dict(model, radiusMil=almost_12))
        with self.assertRaisesRegex(ValueError, "11\\.9{32}mil.*12mil 不一致"):
            optimizer.authorize(self.root, self.ident, self.revision, dict(self.plan, candidates=[decl_12]))

        # 申报 0.3048 mm（精确等于 12 mil），包内 11.999...9 mil（32 个 9）也必须被跨单位精确比对拒绝
        with self.assertRaisesRegex(ValueError, "11\\.9{32}mil.*0.3048mm 不一致"):
            optimizer._verify_package_adjustment(
                entry, "mock", dict(kind="antiPad", layer="L2", unit="mm", afterMil=0.3048)
            )

    def test_authorize_enforces_frozen_package_limit(self):
        first = self.plan["candidates"][0]
        cap = self.wb.read()["tasks"][self.ident]["frozenValues"]["NFP 最大直径"]
        change = dict(first, kind="nfp", beforeMil=0, padDiameterMil=10, afterMil=10, limitMil=cap + 1)
        plan = dict(self.plan, candidates=[change])
        entry = Path(change["entry"])
        for proposal in (cap + 0.01, cap):
            model = dict(synthetic=True, layer="L2", diameterMil=10, proposedAfterMil=proposal)
            for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
                lab.write_json(path, model)
            if proposal > cap:
                with self.assertRaisesRegex(ValueError, "包内.*proposedAfterMil.*上限"):
                    optimizer.authorize(self.root, self.ident, self.revision, plan)
            else:
                self.assertEqual(optimizer.authorize(self.root, self.ident, self.revision, plan)["state"], "ready")

    def test_authorize_rejects_new_nfp_missing_pad_diameter(self):
        import base64
        from xml.etree import ElementTree as ET
        xml_root = ET.fromstring(config_xml())
        xml_root.find("geometry/nfp").set("enabled", "true")
        xml_root.find("geometry/nfp").set("maxDiameterMil", "12")
        upload = act(self.wb, "upload", filename="config.xml", data=base64.b64encode(ET.tostring(xml_root, encoding="utf-8")).decode())
        act(self.wb, "freeze", hash=upload["config"]["hash"])
        new_rev = self.wb.read()["caseVersions"][self.ident]
        first = self.plan["candidates"][0]
        entry = Path(first["entry"])
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, dict(synthetic=True, label="A", version="R2", diameterMil=11))
        nfp_cand = dict(first, kind="nfp", beforeMil=0, afterMil=11, limitMil=12, gapMil=4)
        nfp_cand.pop("bridge", None)
        with self.assertRaisesRegex(ValueError, "padDiameterMil"):
            optimizer.authorize(self.root, self.ident, new_rev, dict(self.plan, candidates=[nfp_cand]))

    def test_identities_stale_revision_and_replays(self):
        body = self.grant()
        for patch_body in (dict(ownerId="child"), dict(execution="parallel"), dict(execution="other"),
                           dict(ownerId="../owner", execution="parallel"), dict(rootId=""),
                           dict(id="f"*14), dict(revision=self.revision + 1), dict(runId="f"*32),
                           dict(mode="real"), dict(allowReal=True)):
            with self.subTest(patch_body=patch_body), self.assertRaises(ValueError):
                self.request({**body, **patch_body})
        self.assertEqual(self.current()["state"], "ready")
        with self.assertRaises(ValueError):
            act(self.wb, "prepare", version="R1", detail="试图绕过优化授权")
        self.assertEqual(self.wb.act(body)["cases"][0]["state"], "requested")
        with self.assertRaises(ValueError):
            self.request(body)
        with self.assertRaises(ValueError):
            self.request(dict(body, rootId="other", ownerId="other"))
        self.assertFalse(self.client.jobs)

    def test_selected_mock_case_dashboard_survives_every_candidate_transition(self):
        self.start_candidate()
        for stage in ("prepared", "submitted", "finished"):
            if stage == "submitted":
                self.tick()
            if stage == "finished":
                self.client.jobs[2]["status"] = "SUCCEEDED"
                self.tick()
            with self.subTest(stage=stage):
                view = self.wb.state()
                self.assertIsNone(view["task"]["best"])
                self.assertFalse(view["task"]["rounds"])
                self.assertTrue(view["dag"]["headline"])
                self.assertEqual(view["optimizations"][0]["best"], "R2" if stage == "finished" else "R1")
                self.assertTrue(self.wb.state(self.ident)["dag"]["detail"])

    def test_serial_block_until_settled_and_mock_scores_stay_separate(self):
        first, second = self.grant(), self.grant("B")
        self.request(first)
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(second)
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(dict(second, execution="parallel", ownerId="child"))
        for job in (1, 2):
            self.tick()
            self.assertEqual(len(self.client.jobs), job)
            with self.assertRaisesRegex(ValueError, "未收尾"):
                self.request(second)
            self.client.jobs[job]["status"] = "SUCCEEDED"
            self.tick()
        result = self.current()
        self.assertEqual((result["state"], result["settled"], result["mode"], result["best"], result["used"]),
                         ("completed", True, "mock", "R2", 1))
        self.assertEqual(result["revision"], self.revision)
        self.assertEqual([(r["version"], r["mainOK"], r["highOK"]) for r in result["rounds"]],
                         [("R1", False, False), ("R2", True, True)])
        for key in ("intentId", "jobId", "curveHash", "projectHash"):
            self.assertEqual(len({r[key] for r in result["rounds"]}), 2)
        self.assert_retention(result)
        self.assertFalse(set(result) & {"items", "settings", "ticket", "diagnostic"})
        self.assertNotIn("aedt", json.dumps(result))
        task = self.wb.read()["tasks"][self.ident]
        self.assertEqual([a["status"] for a in task["attempts"]], ["simulation", "simulation"])
        self.assertEqual((task["best"], task["rounds"], task["intent"], task["submission"]), (None, [], None, None))
        with self.assertRaises(ValueError):
            self.request(first)
        self.assertEqual(self.request(second)["state"], "requested")

    def add_worse_trial(self, *, resume):
        # R1 半径 6，R2 改差至 5，R3 再调至目标 7。真实分支从 TDR 观察版继续。
        change = self.plan["candidates"][0]
        entry = Path(change["entry"])
        model = json.loads(entry.read_bytes())
        winning = lab.project(entry.parent.parent / "R3", dict(model, version="R3"))
        for path in (entry, entry.with_suffix(".aedb") / "edb.def"):
            lab.write_json(path, dict(model, radiusMil=5))
        change.update(afterMil=5, detail="合成 L2 半径 6 → 5 mil", readback="回读 5 mil，实铜已变")
        self.plan["candidates"].append(dict(change, version="R3", entry=str(winning), baseVersion=resume,
                                            beforeMil=5 if resume == "R2" else 6, afterMil=7,
                                            detail="调至 7 mil", readback="回读 7 mil，实铜已变"))

    def test_losing_round_removed_before_next_submission_then_winner_replaces_baseline(self):
        self.add_worse_trial(resume="R1")
        self.start_candidate()
        for jid, best, state in ((2, "R1", "running"), (3, "R3", "completed")):
            self.tick()
            self.client.jobs[jid]["status"] = "SUCCEEDED"
            self.tick()
            row = self.current()
            self.assertEqual((row["best"], row["state"], len(row["rounds"])), (best, state, jid))
            self.assert_retention(row)
        self.tick()
        self.assertEqual(len(self.client.jobs), 3)
        self.assert_retention(self.current())

    def test_review_protects_unscored_files_then_observation_resumes_from_non_best_source(self):
        # 仅用内存队列替身和合成输入走人工复核分支。
        self.client = CurveQueue(mode="real")
        lab.write_json(self.config, dict(server=self.client.server, allowReal=True))
        self.add_worse_trial(resume="R2")
        for change in self.plan["candidates"]:
            change.update(preview="合成 L2 局部预览", direction="调整反焊盘")
        plan = dict(self.plan, mode="real", reviewed=True, design="ViaA", setup="Setup1")
        grant = optimizer.authorize(self.root, self.ident, self.revision, plan, allow_real=True)
        run = grant["runId"]
        self.request(dict(action="optimizeRun", id=self.ident, revision=self.revision, runId=run,
                          ownerId="root", rootId="root", execution="serial"))
        for jid, best in ((1, "R1"), (2, "R1"), (3, "R3")):
            self.tick()
            self.client.jobs[jid]["status"] = "SUCCEEDED"
            self.tick()
            pending = optimizer.details(self.root, self.ident)
            self.assertEqual((pending["state"], len(pending["rounds"])), ("blocked", jid - 1))
            evidence = pending["awaitReview"]
            folder = self.root / "jobqueue" / evidence["intentId"]
            self.tick()
            self.assertEqual(workflow.sha(folder / "input.zip"), evidence["archiveHash"])
            self.assertEqual(workflow.sha(folder / "result" / "curve.s4p"), evidence["curveHash"])
            self.assert_retention(self.current())
            review = dict(verified=True, converged=True, runId=run, jobId=jid, curveHash=evidence["curveHash"],
                          dip=False, direction="继续核验", evidence="合成曲线", result="已核对差分回损与时域",
                          tdrWindow="10–80 ps", tdrOffset=0, tdrRipple=10-jid, flatter=jid == 2)
            optimizer.review_result(self.root, self.ident, run, review)
            task = self.wb.read()["tasks"][self.ident]
            self.assertEqual((task["best"]["version"], self.current()["best"]), (best, best))
            self.assertEqual(len(task["rounds"]), jid)
            if jid == 2:
                self.assertEqual(task["resumeVersion"], "R2")
                self.assertGreater(task["observation"], 0)
            self.assert_retention(self.current())
        self.assertEqual(self.current()["state"], "completed")

    def test_first_run_lock_checks_redirects_under_an_existing_parent(self):
        parent = self.root / "optimizations"
        manager = via_queue.Manager(self.root)
        ident = "d" * 32
        original = Path.resolve
        def redirect(path, *args, **kwargs):
            if path == parent / ident:
                self.assertTrue(parent.is_dir())
                return parent / "redirected"
            return original(path, *args, **kwargs)
        with patch.object(Path, "resolve", redirect), self.assertRaisesRegex(ValueError, "不可为链接"):
            with optimizer._exclusive(manager, ident):
                self.fail("不应在重定向后的计划目录加锁")
        self.assertFalse((parent / ident).exists())

    def test_parallel_requires_distinct_owners_and_isolates_failure(self):
        a, b = self.grant(child="left"), self.grant("B", child="right")
        self.request(a)
        with self.assertRaises(ValueError):
            self.request(dict(b, ownerId="left"))
        self.request(b)
        self.tick()
        self.assertEqual(len(self.client.jobs), 2)
        for job in self.client.jobs.values():
            job["status"] = "FAILED" if "_A_" in job["entry_file"] else "SUCCEEDED"
        self.tick()
        left, right = self.wb.act(dict(action="optimizeStatus", ids=[a["id"], b["id"]]))["cases"]
        self.assertEqual((left["state"], left["settled"], left["used"]), ("failed", True, 0))
        self.assertEqual((right["state"], right["best"], right["ownerId"]), ("running", "R1", "right"))

    def test_parallel_cases_keep_separate_winners_with_identical_version_names(self):
        for label in ("A", "B"):
            self.request(self.grant(label, child=label))
        for count in (2, 4):
            self.tick()
            self.assertEqual(len(self.client.jobs), count)
            for job in self.client.jobs.values():
                job["status"] = "SUCCEEDED"
            self.tick()
        rows = optimizer.status(self.root)["cases"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r["intentId"] for case in rows for r in case["rounds"]}), 4)
        for case in rows:
            self.assertEqual((case["state"], case["best"]), ("completed", "R2"))
            self.assert_retention(case)

    def test_frozen_config_changed_before_dispatch(self):
        self.request(self.grant())
        project, _ = self.wb.locations(self.wb.read()["tasks"][self.ident])
        (project / "config.xml").write_bytes(config_xml(limit_db=-19))
        self.tick(error=True)
        self.assertEqual(self.current()["state"], "blocked")
        self.tick()
        self.assertFalse(self.client.jobs)

    def test_changed_candidate_is_never_sent(self):
        body = self.start_candidate()
        entry = Path(self.plan["candidates"][0]["entry"])
        entry.write_bytes(entry.read_bytes() + b" ")
        self.tick(error=True)
        row = self.current()
        self.assertEqual((row["state"], row["settled"], row["used"]), ("blocked", False, 0))
        self.assertEqual(len(self.client.jobs), 1)
        with self.assertRaises(ValueError):
            optimizer.stop(self.root, self.ident, body["runId"], "")
        optimizer.stop(self.root, self.ident, body["runId"], "已核实输入被修改，候选未提交")
        self.assertEqual((self.current()["state"], self.current()["settled"]), ("failed", True))
        self.assertIsNone(self.wb.read()["tasks"][self.ident]["intent"])

    def test_pause_before_binding_retires_old_authorization(self):
        old = self.grant()
        act(self.wb, "pause")
        self.assertEqual((self.current()["state"], self.current()["settled"]), ("failed", True))
        act(self.wb, "resume")
        with self.assertRaises(ValueError):
            self.request(old)
        revision = self.wb.read()["caseVersions"][self.ident]
        new = optimizer.authorize(self.root, self.ident, revision, self.plan)
        self.assertNotEqual(new["runId"], old["runId"])
        self.assertGreater(new["revision"], self.revision)
        self.assertFalse(self.client.jobs)

    def test_pause_with_live_job_requires_resume(self):
        self.request(self.grant())
        self.tick()
        act(self.wb, "pause")
        self.client.jobs[1]["status"] = "SUCCEEDED"
        self.tick()
        self.assertEqual(self.current()["state"], "paused")
        self.assertFalse(self.current()["settled"])
        self.assertEqual(self.current()["rounds"], [])
        act(self.wb, "resume", detail="已核实模拟队列")
        self.tick()
        self.assertEqual(self.current()["best"], "R1")
        self.assertEqual(len(self.client.jobs), 1)

    def test_candidate_failure_charges_once_and_safe_stop_unlocks_serial(self):
        self.start_candidate()
        second = self.grant("B")
        self.tick()
        self.client.jobs[2]["status"] = "FAILED"
        self.tick()
        self.tick()
        row = self.current()
        self.assertEqual((row["state"], row["settled"], row["used"], row["best"]), ("failed", True, 1, "R1"))
        self.assertEqual(len(self.client.jobs), 2)
        task = self.wb.read()["tasks"][self.ident]
        self.assertEqual(task["attempts"][-1]["status"], "aborted")
        self.assertIsNone(task["submission"])
        self.assertEqual(self.request(second)["state"], "requested")

    def test_lost_candidate_reply_is_reconciled_without_repeat_submission(self):
        body = self.start_candidate()
        self.client.lose_next = True
        self.tick(error=True)
        db = self.wb.read()
        ticket = db["optimizations"][self.ident]["ticket"]
        self.assertEqual(db["queueJobs"][ticket]["state"], "UNKNOWN")
        self.assertEqual((self.current()["state"], self.current()["used"]), ("blocked", 0))
        self.tick()
        with self.assertRaises(ValueError):
            self.request(body)
        with self.assertRaises(ValueError):
            optimizer.stop(self.root, self.ident, body["runId"], "未确认远端状态")
        with self.assertRaises(ValueError):
            optimizer.review_result(self.root, self.ident, body["runId"], {"verified": True})
        with self.assertRaises(ValueError):
            optimizer.retry(self.root, self.ident, "0"*32)
        optimizer.retry(self.root, self.ident, body["runId"])
        self.client.jobs[2]["status"] = "RECONCILING"
        self.tick()
        self.assertEqual((self.current()["settled"], self.current()["used"]), (False, 1))
        second = self.grant("B")
        with self.assertRaisesRegex(ValueError, "未收尾"):
            self.request(second)
        self.client.jobs[2]["status"] = "SUCCEEDED"
        self.tick()
        row = self.current()
        self.assertEqual((row["state"], row["used"], row["rounds"][-1]["intentId"]), ("completed", 1, ticket))
        self.assertEqual(len(self.client.jobs), 2)
        self.assertEqual(len(self.wb.read()["queueReceipts"]), 2)

    def test_two_dispatchers_share_one_ticket(self):
        self.request(self.grant())
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(optimizer.tick, self.root, client=self.client) for _ in range(2)]
            self.assertEqual([f.result() for f in futures], [[], []])
        self.assertEqual(len(self.client.jobs), 1)
        self.assertEqual(len(self.wb.read()["queueJobs"]), 1)

    def test_altered_curve_after_queue_fetch_blocks_collection(self):
        self.request(self.grant())
        self.tick()
        self.client.jobs[1]["status"] = "SUCCEEDED"
        manager = via_queue.Manager(self.root, client=self.client)
        self.assertEqual(manager.tick(), [])
        ticket = self.wb.read()["optimizations"][self.ident]["ticket"]
        result = self.root / "jobqueue" / ticket / "result" / "curve.s4p"
        result.write_bytes(lab.touchstone(lab.geometry("B", "R1")))
        self.tick(error=True)
        self.assertEqual(self.current()["rounds"], [])
        self.assertEqual(self.current()["state"], "blocked")
        self.assertEqual(len(self.client.jobs), 1)

    def test_mock_cannot_be_promoted_by_human_review(self):
        body = self.start_candidate()
        baseline = self.current()["rounds"][0]
        review = dict(verified=True, converged=True, runId=body["runId"], jobId=baseline["jobId"],
                      curveHash=baseline["curveHash"], dip=False)
        with self.assertRaises(ValueError):
            optimizer.review_result(self.root, self.ident, body["runId"], review)
        self.assertFalse(self.wb.read()["tasks"][self.ident]["rounds"])
        self.assertEqual(self.current()["mode"], "mock")


if __name__ == "__main__":
    unittest.main()
