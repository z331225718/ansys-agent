"""离线合成工程归档，不调用 AEDT。"""
from copy import deepcopy
from hashlib import sha256
from html import escape
import json
import math
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

import final_report
import optimizer
import round_plots
import xml.etree.ElementTree as ET

from final_report import build_final_report_data as build, render_final_report_html as render


def step(layer, before, after, **kw):
    return dict(kind="antiPad", layer=layer, beforeMil=before, afterMil=after, **kw)


def sample():
    layers = []
    for name in ["L2", "L4", "L7"]:
        layers.append(dict(name=name, axes=[dict(label="主通孔", p=[0, 0], n=[30, 0], r=10, cap=16)],
                           pads=[dict(id="V1", x=0, y=0, net="RX_P", r=5, drillR=2, sig=True),
                                 dict(id="V2", x=30, y=0, net="RX_N", r=5, drillR=2, sig=True),
                                 dict(id="G1", x=-12, y=16, r=5, drillR=2, net="GND"),
                                 dict(id="G2", x=45, y=-20, r=5, drillR=2, net="AGND"),
                                 dict(id="D1", x=1, y=0, net="GND_SENSE"),
                                 dict(id="D2", x=29, y=0, net="VCC")]))
    rounds = [dict(number=0, version="R0", plotKey="p0")]
    for i, adj in enumerate([step("L2", 10, 11), step("L7", 10, 12), step("L4", 10, 13, bridge=True),
                             step("L7", 12, 10), step("L2", 11, 12), step("L7", 10, 14)], 1):
        rounds.append(dict(number=i, version=f"R{i}", baseVersion=f"R{i-1}", plotKey=f"p{i}",
                           submission=dict(intentId=f"p{i}", adjustment=adj)))
    task = dict(id="SI-042", name="112G 差分过孔", rounds=rounds, best=dict(version="R5", number=5),
                resumeVersion="R6", automation=dict(archive=dict(version="R5", result="两段回损达标",
                                                                reason="完成工程复核")))
    plots = {}
    for key, idx in [("p0", 0), ("p5", 1)]:
        freq = [[i/10, -24+4*math.sin(i/37)+i/60-idx*4, -.008*i+.1*math.sin(i/20)+.0009*i*idx]
                for i in range(401)]
        tdr = [[i, 90+(14-7*idx)*math.sin(i/24)*math.exp(-((i-70)/90)**2)] for i in range(-30, 251)]
        plots[key] = dict(frequency=freq, tdr=tdr, ports=[1, 2, 3, 4])
    return dict(task=task, antipadLayers=layers, roundPlots=plots, plan=dict(best=dict(version="SIM")))


def read_archives(state, owner, donor, plan, binding):
    saved = {}

    def archive(key, plots):
        raw = json.dumps(dict(task=task["id"], key=key, plots=plots),
                         separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        saved[digest] = raw
        return digest

    def checked(path, extension):
        raw = saved[path.stem]
        file = Mock()
        file.stat.return_value.st_size = len(raw)
        file.read_bytes.return_value = raw
        return file

    task = state["task"]
    plots = state["roundPlots"]
    key = owner["plotKey"]
    other = next(r for r in task["rounds"] if r["version"] == ("R5" if key == "p0" else "R0"))
    other["plotHash"] = archive(other["plotKey"], plots[other["plotKey"]])
    wrong = deepcopy(plots["p0"])
    wrong["frequency"][0][1] = -57
    donor.update(plotKey=key, submission=dict(intentId=key), plotHash=archive(key, wrong))
    if binding != "missing":
        owner["plotHash"] = archive(key, plots[key]) if binding == "matching" else "0"*64
    with patch.object(round_plots, "_checked", side_effect=checked):
        state["roundPlots"] = round_plots.view(Path(tempfile.gettempdir()).resolve(), task, plan)


class FinalReportTests(unittest.TestCase):
    def test_ground_patch_is_bound_to_best_lineage_and_has_no_axis_radius(self):
        from test_ground_patch import VALUES, change
        state = sample()
        task = state["task"]
        task.update(frozenValues=VALUES, route="L7")
        patch_record = change()
        task["rounds"][5]["submission"]["adjustment"] = patch_record
        task["rounds"][6]["submission"]["adjustment"] = change()
        for count in (2, 1):
            patch_record["perLayer"] = patch_record["perLayer"][:count]
            report = render(state)
            self.assertEqual(report["html"].count("GND 补铜"), count)
            self.assertIn("25 × 20", report["html"])
            self.assertNotIn("该轮净增铜", report["html"])
            self.assertFalse(any("R5 adjustment/perLayer" in n for n in report["summary"]["notes"]))
        patch_record["perLayer"][0]["groundConnected"] = False
        report = render(state)
        self.assertNotIn("GND 补铜", report["html"])
        self.assertIn("补铜待核", report["html"])
        self.assertIn("补铜回读或冻结配置无效", str(report["summary"]["notes"]))

    def setUp(self):
        self.state = sample()
        self.task = self.state["task"]
        self.cache = self.state["roundPlots"]["p5"]

    def test_optimizer_mirror_evidence(self):
        for job, base, blocked in ((102, "R4", True), (101, "R0", True),
                                   (101, "R4", False), ("101", "R4", False), (None, None, False)):
            with self.subTest(job=job, base=base):
                state = sample()
                task = state["task"]
                task.update(used=6, mode="active")
                owner = task["rounds"][5]
                owner["submission"]["jobId"] = "101"
                donor = dict(version="R5", intentId="p5")
                if job is not None:
                    donor.update(jobId=job, baseVersion=base)
                plan = dict.fromkeys(optimizer.PUBLIC)
                plan.update(id=task["id"], mode="real", cycle=1, rounds=[donor], state="completed")
                read_archives(state, owner, donor, plan, "missing")
                state["optimizations"] = optimizer.rows(dict(tasks={task["id"]: task},
                                                             optimizations={task["id"]: plan}))
                self.assertEqual(state["roundPlots"]["p5"]["frequency"][0][1], -57)
                data = render(state)["data"]
                for kind, count in (("rl_il", 401), ("tdr", 281)):
                    self.assertEqual(len(data[kind]["Final"]["points"]), 0 if blocked else count)
                    self.assertNotIn("T0", data[kind])
                self.assertEqual("串轮冲突" in " ".join(data["notes"]), blocked)
                self.assertEqual([c["layer"] for c in data["changes"]], ["L4"] if blocked else ["L2", "L4"])

    def test_best_key_change_ownership(self):
        for field in ("intentId", "plotKey", "key"):
            for key, extra, blocked in (("p3", {}, True), ("p5", {}, False),
                                        ("p5", {"plotKey": "p3"}, True),
                                        ("p5", {"baseVersion": "R0"}, True),
                                        ("p5", {"jobId": 102}, True)):
                with self.subTest(field=field, key=key, extra=extra):
                    state = sample()
                    task = state["task"]
                    row = task["rounds"][5]
                    del row["plotKey"], row["submission"]["intentId"]
                    row["submission"].update(jobId="101")
                    row["submission"]["adjustment"]["afterMil"] = 16
                    task["best"].update(extra, submission={field: key})
                    data = render(state)["data"]
                    self.assertEqual([(c["layer"], c["params"]["routekeepout"]["deltaMil"])
                                      for c in data["changes"]], [("L4", 3)] if blocked else [("L2", 6), ("L4", 3)])
                    self.assertEqual(bool(data["tdr"]["Final"]["points"]), not blocked)
                    self.assertEqual("待核" in " ".join(data["notes"]), blocked)

    def test_reused_raw_files_by_kind(self):
        for root, relative in (("task_dir", "measurements/p5"), ("queue_root", "jobqueue/p5/result")):
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / relative
                folder.mkdir(parents=True)
                freq = folder / "channel.s4p"
                tdr = folder / "Diff1_TDR.csv"
                for kinds in ("t", "f", "ft"):
                    if "t" in kinds:
                        tdr.write_text("Time [ps],Diff1_TDR [ohm]\n0,13\n1,177\n", encoding="ascii")
                    if "f" in kinds:
                        freq.write_text("# GHz S RI R 50\n" + "".join(
                            str(i) + " 0.1 0"*16 + "\n" for i in (1, 40)), encoding="ascii")
                    for binding, fh, th in (("matching", None, None), ("matching", True, False),
                                            ("matching", False, True), ("matching", True, True),
                                            ("matching", None, True), ("matching", True, None),
                                            ("missing", None, None), ("wrong", None, None),
                                            ("unique", None, None)):
                        with self.subTest(root=root, kinds=kinds, binding=binding, fh=fh, th=th):
                            state = sample()
                            rows = state["task"]["rounds"]
                            for path, field, check in ((freq, "curveHash", fh), (tdr, "tdrHash", th)):
                                if path.exists() and check is not None:
                                    state["roundPlots"]["p5"][field] = (sha256(path.read_bytes()).hexdigest()
                                                                         if check else "0"*64)
                            if binding != "unique":
                                read_archives(state, rows[5], rows[6], None, binding)
                            data = render(state, **{root: tmp})["data"]
                            for tag, check, kind, count, field in (("f", fh, "rl_il", 401, "curveHash"),
                                                                   ("t", th, "tdr", 281, "tdrHash")):
                                raw = tag in kinds and (check or binding == "unique")
                                blocked = binding in ("missing", "wrong")
                                points = data[kind]["Final"]["points"]
                                self.assertEqual(len(points), 0 if blocked else 2 if raw else count)
                                if tag in kinds and not raw and not blocked:
                                    self.assertIn(field, " ".join(data["notes"]))
                                if kind == "tdr" and raw:
                                    self.assertEqual(points, [[0, 13], [1, 177]])
                    for path in (freq, tdr):
                        path.unlink(missing_ok=True)

    def test_view_competing_archives(self):
        for index in (0, 5):
            for source in ("later", "earlier", "real", "mock"):
                for binding in ("missing", "matching", "wrong"):
                    with self.subTest(index=index, source=source, binding=binding):
                        state = sample()
                        task = state["task"]
                        rows = task["rounds"]
                        owner = rows[index]
                        first = state["roundPlots"][owner["plotKey"]]["frequency"][0][1]
                        donor = dict(version="OLD", number=8)
                        plan = None
                        if source == "later":
                            donor = rows[6]
                        elif source == "earlier":
                            rows.insert(1 if index else 0, donor)
                            if not index:
                                task["roundStart"] = 1
                        else:
                            plan = dict(id=task["id"], mode=source, rounds=[donor])
                        read_archives(state, owner, donor, plan, binding)
                        if plan:
                            state["optimizations"] = [dict(plan, rounds=[dict(version="OLD", intentId=owner["plotKey"])])]
                        show = binding == "matching" and source != "earlier"
                        data = render(state)["data"]
                        for kind, count in (("rl_il", 401), ("tdr", 281)):
                            self.assertEqual(list(data[kind]), ["Final"])
                            self.assertEqual(len(data[kind]["Final"]["points"]), count if not index or show else 0)
                        if index and show:
                            self.assertEqual(data["rl_il"]["Final"]["points"][0][1], first)
                        elif index:
                            self.assertIn("Final ", " ".join(data["notes"]))
                        else:
                            self.assertNotIn("T0 ", " ".join(data["notes"]))

    def test_fallback_ownership(self):
        for i in (1, 5):
            for field in ("intentId", "plotKey", "key"):
                for duplicate in (True, False):
                    with self.subTest(i=i, field=field, duplicate=duplicate):
                        state = sample()
                        row = state["task"]["rounds"][i]
                        key = row.pop("plotKey")
                        sub = row["submission"]
                        del sub["intentId"]
                        sub[field] = "p3" if duplicate else key
                        if i == 5:
                            sub["adjustment"]["afterMil"] = 16
                        data = render(state)["data"]
                        self.assertEqual([c["params"]["routekeepout"]["deltaMil"] for c in data["changes"]],
                                         [3] if duplicate else [2 if i == 1 else 6, 3])
                        self.assertEqual(bool(data["tdr"]["Final"]["points"]), i != 5 or not duplicate)
                        self.assertEqual(bool(data["notes"]), duplicate)

    def test_plan_identity(self):
        for ident, mode, version, blocked in (("other", "real", "OLD", False),
                                               ("SI-042", "real", "R5", False),
                                               ("SI-042", "mock", "R5", True),
                                               ("SI-042", "real", "OLD", True)):
            state = sample()
            state["optimizations"] = [dict(id=ident, mode=mode, rounds=[dict(version=version, plotKey="p5")])]
            data = render(state)["data"]
            self.assertEqual(bool(data["tdr"]["Final"]["points"]), not blocked)
            self.assertNotIn("T0", data["tdr"])

    def test_nonnegative_geometry(self):
        for idx, field in ((0, "drillR"), (2, "drillR"), (1, "r"), (3, "r"),
                           (None, "pitchMm"), (None, "nfpMil")):
            for value in (-2, 0, 2):
                with self.subTest(idx=idx, field=field, value=value):
                    state = sample()
                    layer = state["antipadLayers"][0]
                    (layer["axes"][0] if idx is None else layer["pads"][idx])[field] = value
                    result = render(state)
                    for svg in re.findall(r"<svg.*?</svg>", result["html"], re.S):
                        for circle in ET.fromstring(svg).iter("circle"):
                            self.assertGreaterEqual(float(circle.attrib["r"]), 0)
                    data = result["data"]
                    self.assertEqual([c["layer"] for c in data["changes"]], ["L4"] if value < 0 else ["L2", "L4"])
                    self.assertEqual("待核：L2" in " ".join(data["notes"]), value < 0)

    def test_view_first_archive_across_history(self):
        for version, cycle in (("OLD", 1), ("R5", 2)):
            for binding in ("missing", "wrong", "matching", "best", "unique"):
                with self.subTest(version=version, binding=binding):
                    state = sample()
                    task = state["task"]
                    final = task["rounds"][5]
                    old_key = "other" if binding == "unique" else "p5"
                    saved = {}

                    def archive(key, plots):
                        raw = json.dumps(dict(task=task["id"], key=key, plots=plots),
                                         separators=(",", ":")).encode()
                        digest = sha256(raw).hexdigest()
                        saved[digest] = raw
                        return digest

                    def checked(path, extension):
                        raw = saved[path.stem]
                        file = Mock()
                        file.stat.return_value.st_size = len(raw)
                        file.read_bytes.return_value = raw
                        return file

                    cache = state["roundPlots"]
                    task["rounds"][0]["plotHash"] = archive("p0", cache["p0"])
                    old = dict(version=version, number=0, cycleId=cycle, plotKey=old_key,
                               plotHash=archive(old_key, cache["p0"]))
                    task["rounds"].insert(0, old)
                    task["roundStart"] = 1
                    if binding == "unique":
                        final["plotHash"] = archive("p5", cache["p5"])
                    elif binding != "missing":
                        target = task["best"] if binding == "best" else final
                        target["plotHash"] = (archive("p5", cache["p5"]) if binding == "wrong"
                                              else old["plotHash"])
                    with patch.object(round_plots, "_checked", side_effect=checked):
                        state["roundPlots"] = round_plots.view(Path(tempfile.gettempdir()).resolve(), task, None)
                    if binding == "unique":
                        del final["plotHash"]
                    data = render(state)["data"]
                    blocked = binding in ("missing", "wrong")
                    for kind, count in (("rl_il", 401), ("tdr", 281)):
                        self.assertNotIn("T0", data[kind])
                        self.assertEqual(len(data[kind]["Final"]["points"]), 0 if blocked else count)
                    self.assertEqual("冲突" in " ".join(data["notes"]), blocked)

    def test_historical_baseline_key_and_alias(self):
        for key in ("p0", "alias"):
            with self.subTest(key=key):
                state = sample()
                task = state["task"]
                task["rounds"].insert(0, dict(number=0, version="R0", plotKey=key))
                task["roundStart"] = 1
                state["roundPlots"][key] = state["roundPlots"]["p0"]
                data = render(state)["data"]
                self.assertNotIn("T0 曲线键", " ".join(data["notes"]))
                for kind in ("rl_il", "tdr"):
                    self.assertNotIn("T0", data[kind])
                    self.assertTrue(data[kind]["Final"]["points"])

    def test_submission_ownership_per_step(self):
        for index in (1, 5):
            for field, value in (("version", "R3"), ("cycleId", 2), ("cycleId", True),
                                 ("intentId", "p3"), ("plotKey", []), ("version", None),
                                 ("key", "p3"), ("version", [])):
                with self.subTest(index=index, field=field, value=value):
                    state = sample()
                    rows = state["task"]["rounds"]
                    rows[index]["submission"][field] = value
                    if index == 5:
                        rows[index]["submission"]["adjustment"]["afterMil"] = 16
                    data = render(state)["data"]
                    self.assertEqual([c["layer"] for c in data["changes"]], ["L4"])
                    self.assertRegex(" ".join(data["notes"]), f"待核.*R{index}.*{field}")
                    self.assertNotIn("T0", data["tdr"])
                    self.assertEqual(bool(data["tdr"]["Final"]["points"]), index != 5)

    def test_submission_legacy_and_matched(self):
        for explicit in (True, False):
            state = sample()
            for row in state["task"]["rounds"][1:]:
                if explicit:
                    row["submission"].update(version=row["version"], cycleId=1, key=row["plotKey"])
                else:
                    del row["submission"]["intentId"]
            data = render(state)["data"]
            self.assertEqual([c["params"]["routekeepout"]["deltaMil"] for c in data["changes"]], [2, 3])
            self.assertFalse(data["notes"])

    def test_geometry_records_local_failure(self):
        for field in ("pads", "voids", "points"):
            for value in (None, 0, 1, False, {}, "bad", [None], [1], [[]], [False]):
                with self.subTest(field=field, value=value):
                    state = sample()
                    layer = state["antipadLayers"][0]
                    if field == "points":
                        layer["voids"] = [dict(points=value)]
                    else:
                        layer[field] = value
                    data = render(state)["data"]
                    self.assertEqual([c["layer"] for c in data["changes"]], ["L4"])
                    self.assertIn("待核：L2", " ".join(data["notes"]))
                    self.assertTrue(data["tdr"]["Final"]["points"])

    def test_unrelated_invalid_version(self):
        for value in ([], {}, None, False, 1, " "):
            with self.subTest(value=value):
                state = sample()
                state["task"]["rounds"][6]["version"] = value
                data = render(state)["data"]
                self.assertEqual(len(data["changes"]), 2)
                self.assertIn("版本", " ".join(data["notes"]))
                for kind in ("rl_il", "tdr"):
                    self.assertEqual(list(data[kind]), ["Final"])
                    self.assertTrue(data[kind]["Final"]["points"])

    def _two_steps(self, first, last):
        rows = self.task["rounds"]
        rows[1]["adjustment"] = first
        rows[5].update(baseVersion="R1", adjustment=last)

    def test_distinct_full_names_and_ambiguous_short(self):
        for geometry in (True, False):
            for first, last in (("L02_GND", "L2_PWR"), ("L2_PWR", "L02_GND"),
                                ("TOP_L2", "BOT_L02")):
                with self.subTest(geometry=geometry, first=first):
                    state = sample()
                    if not geometry:
                        del state["antipadLayers"]
                    rows = state["task"]["rounds"]
                    rows[1]["adjustment"] = step(first, 10, 11)
                    rows[5].update(baseVersion="R1", adjustment=step(last, 11, 13))
                    data = build(state)
                    self.assertEqual([(c["layer"], c["params"]["routekeepout"]["deltaMil"])
                                      for c in data["changes"]], [(first, 1), (last, 2)])
                    rows[2]["adjustment"] = step("Layer 02", 11, 12)
                    rows[5].update(baseVersion="R2", adjustment=step(last, 12, 13))
                    data = build(state)
                    self.assertFalse(data["changes"])
                    self.assertIn("歧义", " ".join(data["notes"]))
                    rows[5]["adjustment"] = step(first.lower(), 12, 13)
                    data = build(state)
                    change, = data["changes"]
                    self.assertEqual(change["params"]["routekeepout"]["deltaMil"], 3)
                    self.assertEqual(bool(change["axis"]), geometry)

    def test_trimmed_layer_identity(self):
        for geom in ("L2 ", " layer 02 ", "\tL02", " l2 "):
            for short in ("L2", " L02 ", " layer_2 "):
                with self.subTest(geom=geom, short=short):
                    self.state["antipadLayers"][0]["name"] = geom
                    self._two_steps(step(" L02_GND ", 10, 11), step("L2_PWR ", 11, 13))
                    rows = self.task["rounds"]
                    def deltas():
                        return [(c["layer"], c["params"]["routekeepout"]["deltaMil"])
                                for c in build(self.state)["changes"]]
                    self.assertEqual(deltas(), [("L02_GND", 1), ("L2_PWR", 2)])
                    rows[2]["adjustment"] = step(short, 11, 12)
                    rows[5].update(baseVersion="R2", adjustment=step(" l2_pwr ", 12, 13))
                    self.assertEqual(deltas(), [])
                    self.assertIn("歧义", " ".join(build(self.state)["notes"]))
                    rows[5]["adjustment"] = step(" Layer02_gnd ", 12, 13)
                    self.assertEqual(deltas(), [(geom.strip(), 3)])

    def test_bad_layer_records_are_local(self):
        for bad in (None, [], "L7", {}, *({"name": n} for n in (None, "", "  ", 2, [], {}))):
            for index in (1, 2):
                with self.subTest(bad=bad, index=index):
                    state = sample()
                    state["antipadLayers"][index] = bad
                    state["task"]["rounds"][5].update(baseVersion="R0", adjustment=step("L4", 10, 13))
                    data = render(state)["data"]
                    self.assertEqual([c["layer"] for c in data["changes"]], ["L4"] if index == 2 else [])
                    self.assertIn("待核", " ".join(data["notes"]))
                    self.assertEqual(len(data["tdr"]["Final"]["points"]), 281)

    def test_bad_plot_envelopes(self):
        hashes = dict(curveHash="1"*64, tdrHash="2"*64)
        for bad in ([hashes], None, False, 1, "bad", []):
            for where in ("wrapper", "payload", "row", "best", "source", "alias"):
                with self.subTest(where=where, bad=bad):
                    state = sample()
                    task = state["task"]
                    entry = dict(task=task["id"], key="p5", plots=deepcopy(state["roundPlots"]["p0"]))
                    state["roundPlots"]["p5"] = entry
                    source = dict(version="R5")
                    state["plotSources"] = {"alias": dict(submission=source)}
                    if where == "source":
                        state["plotSources"] = {"p5": bad}
                    else:
                        target = dict(wrapper=entry, payload=entry["plots"], row=task["rounds"][5],
                                      best=task["best"], alias=source)[where]
                        target["submission"] = dict(plots=bad) if where != "row" else bad
                    data = render(state)["data"]
                    for kind in ("rl_il", "tdr"):
                        self.assertFalse(len(data[kind]["Final"]["points"]))
                        self.assertNotIn("T0", data[kind])
                    self.assertTrue(data["notes"])

    def test_nested_source_ownership(self):
        for owner in (dict(version="R5"), dict(plotKey="p5"), dict(version="R5", key="p5")):
            for fields in (["curveHash"], ["tdrHash"], ["curveHash", "tdrHash"]):
                with self.subTest(owner=owner, fields=fields):
                    state = sample()
                    entry = dict(task="SI-042", key="p5", plots=deepcopy(state["roundPlots"]["p0"]))
                    state["roundPlots"]["p5"] = entry
                    leaf = {k: "a"*64 for k in fields}
                    source = dict(submission=dict(owner, plots=leaf))
                    state["plotSources"] = dict(alias=source, s4p=True, tdr=False)
                    data = build(state)
                    for field, kind in (("curveHash", "rl_il"), ("tdrHash", "tdr")):
                        self.assertEqual(len(data[kind]["Final"]["points"]) > 0, field not in fields)
                        self.assertNotIn("T0", data[kind])
                    entry["plots"] = self.cache
                    leaf["plotHash"] = sha256(json.dumps(entry, separators=(",", ":")).encode()).hexdigest()
                    self.assertFalse(build(state)["notes"])
                    for conflict in (dict(version="R3"), dict(version="R0"), dict(intentId="p3"), dict(key=[])):
                        source.update(conflict)
                        data = build(state)
                        self.assertTrue(all(not data[k]["Final"]["points"] and "T0" not in data[k]
                                            for k in ("rl_il", "tdr")))
                        for k in conflict:
                            del source[k]

    def test_source_container_scope(self):
        for source in ([dict(version="R5")], "bad", 0, None, {"p5": {"submission": [dict(version="R0")]}},
                       {"alias": [dict(submission=dict(plotKey="p5"))]}, {"p5": dict(version="R0")}):
            with self.subTest(source=source):
                self.state["plotSources"] = source
                data = build(self.state)
                for k in ("rl_il", "tdr"):
                    self.assertFalse(len(data[k]["Final"]["points"]))
                    self.assertNotIn("T0", data[k])
                self.assertIn("plotSources", " ".join(data["notes"]))
        self.state["plotSources"] = dict(s4p=False, tdr=True, p3=dict(submission=[]))
        self.assertFalse(build(self.state)["notes"])
        self.state["plotSources"] = dict(alias=dict(submission=dict(version="R0", plots=dict(tdrHash="a"*64))))
        data = build(self.state)
        self.assertNotIn("T0", data["tdr"])
        self.assertNotIn("T0", data["rl_il"])
        self.assertTrue(data["tdr"]["Final"]["points"])

    def test_unit_inheritance_and_defaults(self):
        for top, child, valid in [({}, {}, True), ({}, {"unit": None}, False),
                                  ({"unit": None}, {"unit": None}, False),
                                  ({"unit": None}, {}, True),
                                  ({"unit": " MILS "}, {"unit": None}, True),
                                  ({"unit": "mil"}, {"unit": "mm"}, False),
                                  ({"unit": "mil"}, {"unit": ""}, False),
                                  ({}, {"unit": " MILS "}, True)]:
            for reverse in (False, True):
                with self.subTest(top=top, child=child, reverse=reverse):
                    pair = [step("L2", 10, 11, **child), step("L4", 10, 12, unit="mil")]
                    self._two_steps(dict(perLayer=pair[::-1] if reverse else pair, **top),
                                    step("L2", 11, 13))
                    data = build(self.state)
                    self.assertEqual({c["layer"]: c["params"]["routekeepout"]["deltaMil"]
                                      for c in data["changes"]}, {"L2": 3, "L4": 2} if valid else {})
                    self.assertEqual(bool(data["notes"]), not valid)
        for unit, valid in ((" MILS ", True), ("MIL", True), (None, False), ("", False)):
            with self.subTest(unit=unit):
                self._two_steps(step("L2", 10, 11, unit=unit), step("L2", 11, 13))
                data = build(self.state)
                self.assertEqual(bool(data["changes"]), valid)
                self.assertEqual(bool(data["notes"]), not valid)

    def test_invalid_axis_collections(self):
        for axes in (1, 0, None, False, {}, "A", [], [None], [1], ["A"], [{}, []]):
            with self.subTest(axes=axes):
                self.state["antipadLayers"][0]["axes"] = axes
                data = render(self.state)["data"]
                self.assertEqual([c["layer"] for c in data["changes"]], ["L4"])
                self.assertRegex(" ".join(data["notes"]), "待核.*L2.*轴")
        del self.state["antipadLayers"][0]["axes"]
        self.assertEqual([c["layer"] for c in build(self.state)["changes"]], ["L2", "L4"])

    def test_nested_hash_binding(self):
        for path in (("submission", "plots"), ("plots", "submission", "plots"),
                     ("submission", "submission", "plots", "submission")):
            for fields in (["curveHash"], ["tdrHash"], ["curveHash", "tdrHash"]):
                with self.subTest(path=path, fields=fields):
                    state = sample()
                    entry = dict(task="SI-042", key="p5", plots=deepcopy(state["roundPlots"]["p0"]))
                    state["roundPlots"]["p5"] = entry
                    source = dict(version="R5", intentId="p5")
                    state["plotSources"] = {"p5": source}
                    leaf = source
                    for field in path:
                        leaf = leaf.setdefault(field, {})
                    for field in fields:
                        leaf[field] = ("1" if field == "curveHash" else "2") * 64
                    for mixed in (False, True):
                        if mixed:
                            state["task"]["best"].update(leaf)
                        data = build(state)
                        for field, kind in (("curveHash", "rl_il"), ("tdrHash", "tdr")):
                            self.assertEqual(bool(data[kind]["Final"]["points"]), field not in fields)
                            self.assertNotIn("T0", data[kind])
                    entry["plots"] = self.cache
                    leaf["plotHash"] = sha256(json.dumps(entry, separators=(",", ":")).encode()).hexdigest()
                    data = build(state)
                    self.assertFalse(data["notes"])
                    self.assertTrue(all(data[k]["Final"]["points"] for k in ("rl_il", "tdr")))
                    leaf["version"] = "R0"
                    self.assertFalse(build(state)["tdr"]["Final"]["points"])

    def test_short_and_full_layer_chain(self):
        del self.state["antipadLayers"]
        for first, last in (("L02_GND", "L2"), ("Layer 2", "L02_GND")):
            self._two_steps(step(first, .254, 1e307, unit="mm"), step(last, 11, 10))
            data = build(self.state)
            self.assertFalse(data["changes"])
            self.assertIn("待核", " ".join(data["notes"]))
            self._two_steps(step(first, 10, 11), step(last, 11, 13))
            change, = build(self.state)["changes"]
            self.assertEqual(change["params"]["routekeepout"]["deltaMil"], 3)
        self._two_steps(step("L02_GND", .254, 1e307, unit="mm"), step("L3", 11, 10))
        change, = build(self.state)["changes"]
        self.assertEqual(change["layer"], "L3")

    def test_ambiguous_short_layer_without_geometry(self):
        del self.state["antipadLayers"]
        self.task["rounds"][1]["adjustment"] = step("L2", 10, 11)
        self.task["rounds"][2]["adjustment"] = step("L02_GND", 11, 12)
        self.task["rounds"][5].update(baseVersion="R2", adjustment=step("L2_PWR", 11, 13))
        data = build(self.state)
        self.assertFalse(data["changes"])
        self.assertIn("歧义", " ".join(data["notes"]))

    def test_joint_duplicate_layers(self):
        for a, b in (("L02", "L2"), ("L2", "L02_GND"), ("L2_GND", "Layer 2")):
            self._two_steps(dict(kind="antiPad", perLayer=[step(a, 10, 11), step(b, 11, 12)]),
                            step("L2", 12, 13))
            data = build(self.state)
            self.assertFalse(data["changes"])
            self.assertRegex(" ".join(data["notes"]), "待核.*R1.*perLayer")

    def test_joint_unit_consistency(self):
        for top in ("mm", "inch", []):
            self._two_steps(dict(kind="antiPad", unit=top, perLayer=[
                step("L2", 10, 11, unit="mil"), step("L4", 10, 12, unit="mil")]), step("L2", 11, 13))
            data = build(self.state)
            self.assertFalse(data["changes"])
            self.assertRegex(" ".join(data["notes"]), "待核.*R1.*perLayer")
        self._two_steps(dict(kind="antiPad", unit=" MILS ", perLayer=[
            step("L2", 10, 11, unit="mil"), step("L4", 10, 12, unit=None)]), step("L2", 11, 13))
        data = build(self.state)
        self.assertFalse(data["notes"])
        self.assertEqual([c["params"]["routekeepout"]["deltaMil"] for c in data["changes"]], [3, 2])

    def test_source_hash_requires_binding(self):
        for fields in (["curveHash"], ["tdrHash"], ["curveHash", "tdrHash"]):
            state = sample()
            plots = deepcopy(state["roundPlots"]["p0"])
            entry = dict(task="SI-042", key="p5", plots=plots)
            state["roundPlots"]["p5"] = entry
            source = dict(version="R5", intentId="p5")
            state["plotSources"] = {"p5": source}
            for field in fields:
                source[field] = ("1" if field == "curveHash" else "2") * 64
            for mixed in (False, True):
                if mixed:
                    state["task"]["best"].update(curveHash="1"*64, tdrHash="2"*64)
                data = build(state)
                for field, kind in (("curveHash", "rl_il"), ("tdrHash", "tdr")):
                    self.assertEqual(bool(data[kind]["Final"]["points"]), field not in fields)
                    self.assertNotIn("T0", data[kind])
                    if field in fields:
                        self.assertIn(field + " 缺原始文件", " ".join(data["notes"]))
                    elif mixed:
                        self.assertIn("未核验 " + field, " ".join(data["notes"]))
            entry["plots"] = self.cache
            source["plotHash"] = sha256(json.dumps(entry, separators=(",", ":")).encode()).hexdigest()
            data = build(state)
            self.assertFalse(data["notes"])
            for kind in ("rl_il", "tdr"):
                self.assertTrue(data[kind]["Final"]["points"])

    def test_wrapper_hash_is_not_best_only(self):
        entry = dict(task="SI-042", key="p5", plots=self.cache, curveHash="a"*64)
        self.state["roundPlots"]["p5"] = entry
        self.task["best"]["curveHash"] = "a"*64
        self.assertFalse(build(self.state)["rl_il"]["Final"]["points"])
        del entry["curveHash"]
        data = build(self.state)
        self.assertTrue(data["rl_il"]["Final"]["points"])
        self.assertIn("未核验 curveHash", " ".join(data["notes"]))

    def test_nested_source_and_bare_cache(self):
        self.task["best"]["tdrHash"] = "2"*64
        self.assertFalse(build(self.state)["tdr"]["Final"]["points"])
        self.state["roundPlots"]["p5"] = dict(task="SI-042", key="p5", plots=self.cache)
        self.state["plotSources"] = {"R5": dict(submission=dict(tdrHash="2"*64))}
        data = build(self.state)
        self.assertFalse(data["tdr"]["Final"]["points"])
        self.assertTrue(data["rl_il"]["Final"]["points"])
        self.assertIn("tdrHash 缺原始文件", " ".join(data["notes"]))

    def test_invalid_axis_labels(self):
        layer = self.state["antipadLayers"][0]
        for labels in ((1, 2), ("主孔", []), (" ", "次孔"), ({}, "次孔")):
            layer["axes"] = [dict(r=10, label=v) for v in labels]
            data = render(self.state)["data"]
            self.assertEqual([c["layer"] for c in data["changes"]], ["L4"])
            self.assertRegex(" ".join(data["notes"]), "待核.*L2.*标签")
        layer["axes"] = [dict(r=10, label="主孔"), dict(r=8, label="次孔")]
        self.assertEqual(build(self.state)["changes"][0]["axis"], "主孔")

    def test_curve_identity_and_hash_conflicts(self):
        for target, field, value in (("row", "plotKey", "p0"), ("row", "intentId", "p0"),
                                     ("cache", "key", "p0"), ("cache", "task", "other")):
            with self.subTest(target=target, field=field):
                state = deepcopy(self.state)
                row = state["task"]["rounds"][5]
                cache = state["roundPlots"]["p5"]
                (row if target == "row" else cache)[field] = value
                data = build(state)
                for kind in ("rl_il", "tdr"):
                    self.assertFalse(data[kind]["Final"]["points"])
                    self.assertNotIn("T0", data[kind])
                self.assertIn(field, " ".join(data["notes"]))
                self.assertIn("冲突", " ".join(data["notes"]))
        for field, kind, other in (("curveHash", "rl_il", "tdr"), ("tdrHash", "tdr", "rl_il")):
            state = deepcopy(self.state)
            state["task"]["rounds"][5][field] = "1"*64
            state["roundPlots"]["p5"][field] = "2"*64
            data = build(state)
            self.assertFalse(data[kind]["Final"]["points"])
            self.assertTrue(data[other]["Final"]["points"])
            self.assertIn(field, " ".join(data["notes"]))

    def test_cross_round_keys(self):
        for best, key in ((False, "p0"), (True, "p0"), (False, "p3")):
            with self.subTest(best=best, key=key):
                state = sample()
                row = state["task"]["rounds"][5]
                row["plotKey"] = key
                if best:
                    state["task"]["best"]["submission"] = dict(intentId="p5")
                    row["submission"]["intentId"] = key
                else:
                    del row["submission"]["intentId"]
                data = build(state)
                for kind in ("rl_il", "tdr"):
                    self.assertFalse(data[kind]["Final"]["points"])
                self.assertIn("冲突", " ".join(data["notes"]))

    def test_best_cache_and_source_metadata(self):
        for field, value in (("plotKey", "other"), ("number", 3), ("version", "R0"),
                             ("curveHash", "a"*64), ("tdrHash", "b"*64)):
            with self.subTest(field=field):
                state = sample()
                state["task"]["best"].update(curveHash="1"*64, tdrHash="2"*64)
                state["roundPlots"]["p5"] = dict(key="p5", task="SI-042", plots=self.cache.copy())
                if field == "curveHash":
                    state["roundPlots"]["p5"]["plots"][field] = value
                else:
                    state["plotSources"] = {"p5": {field: value}}
                data = build(state)
                self.assertEqual(bool(data["rl_il"]["Final"]["points"]), field == "tdrHash")
                self.assertEqual(bool(data["tdr"]["Final"]["points"]), field == "curveHash")
                self.assertIn("冲突", " ".join(data["notes"]))

    def test_archive_plot_hash(self):
        for idx, label in ((5, "Final"), (0, "T0")):
            key = f"p{idx}"
            for owner in ("round", "submission", "source", "wrapper"):
                with self.subTest(label=label, owner=owner):
                    state = sample()
                    row = state["task"]["rounds"][idx]
                    plots = state["roundPlots"]
                    raw = json.dumps(dict(task=self.task["id"], key=key, plots=plots[key]),
                                     allow_nan=False, separators=(",", ":")).encode()
                    digest = sha256(raw).hexdigest()
                    wrapper = dict(plots=plots[key])
                    source = dict(version=row["version"])
                    if owner == "wrapper":
                        plots[key] = wrapper
                    if owner == "round" and idx == 5:
                        state["task"]["best"]["plotHash"] = digest
                    state["plotSources"] = {key: source}
                    target = dict(round=row, submission=row.setdefault("submission", {}),
                                  source=source, wrapper=wrapper)[owner]
                    target["plotHash"] = digest
                    good = render(state)["data"]
                    replacement = deepcopy(plots[f"p{5-idx}"])
                    if owner == "wrapper":
                        wrapper["plots"] = replacement
                    else:
                        plots[key] = replacement
                    bad = build(json.loads(json.dumps(state)))
                    for kind in ("rl_il", "tdr"):
                        self.assertTrue(good[kind]["Final"]["points"])
                        self.assertEqual(bool(bad[kind]["Final"]["points"]), idx == 0)
                    self.assertEqual("plotHash" in " ".join(bad["notes"]), idx == 5)

    def test_other_plot_source_claim(self):
        for outer, field, version in (("p3", "intentId", "R5"), ("R3", "intentId", "R3"), ("R3", "key", "R5"),
                                      ("alias", "plotKey", "R3"), ("R3", "intentId", None)):
            with self.subTest(outer=outer, field=field, version=version):
                self.state["plotSources"] = {outer: {"version": version, field: "p5"}}
                data = build(self.state)
                for kind in ("rl_il", "tdr"):
                    self.assertFalse(data[kind]["Final"]["points"])
                    self.assertNotIn("T0", data[kind])
                self.assertRegex(" ".join(data["notes"]), "plotSources.*串轮冲突")

    def test_unbound_file_hashes(self):
        for keys in (("curveHash",), ("tdrHash",), ("curveHash", "tdrHash")):
            with self.subTest(keys=keys):
                state = sample()
                row = state["task"]["rounds"][5]
                plots = state["roundPlots"]
                plots["p5"] = deepcopy(plots["p0"])
                for key in keys:
                    row[key] = ("1" if key == "curveHash" else "2") * 64
                data = build(state)
                for kind, key in (("rl_il", "curveHash"), ("tdr", "tdrHash")):
                    self.assertNotIn("T0", data[kind])
                    self.assertEqual(bool(data[kind]["Final"]["points"]), key not in keys)
                    if key in keys:
                        self.assertRegex(" ".join(data["notes"]), key + ".*缺原始文件")
                plots["p5"] = self.cache
                raw = json.dumps(dict(task=self.task["id"], key="p5", plots=self.cache),
                                 separators=(",", ":")).encode()
                row["plotHash"] = sha256(raw).hexdigest()
                bound = build(state)
                for kind in ("rl_il", "tdr"):
                    self.assertTrue(bound[kind]["Final"]["points"])

    def test_malformed_per_layer(self):
        for value in ([], None, {}, "L2", [None], [step("L2", 10, 11)]):
            with self.subTest(value=value):
                self._two_steps(step("L2", .254, 1e307, unit="mm", perLayer=value),
                                step("L2", 11, 10))
                data = render(self.state)["data"]
                self.assertFalse(data["changes"])
                self.assertRegex(" ".join(data["notes"]), "待核.*L2.*perLayer")
                self._two_steps(step("L2", 10, 11, perLayer=value), step("L4", 10, 12))
                self.assertEqual([c["layer"] for c in build(self.state)["changes"]], ["L4"])

    def test_decorated_layer_without_geometry(self):
        del self.state["antipadLayers"]
        self._two_steps(step("L02_GND", .254, 1e307, unit="mm"), step("L2_GND", 11, 10))
        data = build(self.state)
        self.assertFalse(data["changes"])
        self.assertRegex(" ".join(data["notes"]), "待核.*L02_GND.*无效")
        self._two_steps(step("L02_GND", 10, 11), step("layer 2_gnd", 11, 13))
        change, = build(self.state)["changes"]
        self.assertEqual(change["params"]["routekeepout"]["deltaMil"], 3)

    def test_axis_identifiers_must_agree(self):
        self.state["antipadLayers"][0]["axes"] = [dict(id=x, label=x, r=10) for x in "AB"]
        for after in (1e307, .2794):
            for hints in (dict(axisId="A", axisLabel="B"), dict(axisId="A", axisIndex=1)):
                self._two_steps(step("L2", .254, after, unit="mm", **hints),
                                step("L2", 11, 10, axisId="A"))
                data = build(self.state)
                self.assertFalse(data["changes"])
                self.assertRegex(" ".join(data["notes"]), "待核.*L2.*轴标识.*冲突")
        self.state["antipadLayers"][0]["axes"][0]["label"] = "主孔"
        self._two_steps(step("L2", 10, 11, axisId="A", axisLabel="主孔", axisIndex=0),
                        step("L2", 11, 12, axisId="A"))
        change, = build(self.state)["changes"]
        self.assertEqual(change["axis"], "主孔")

    def test_step_domain(self):
        for kind, before, after, bridge in (("antiPad", 0, 11, False), ("antiPad", 0, 11, True),
                                            ("nfp", 0, 11, True), ("nfp", 10, 0, False)):
            self._two_steps(dict(step("L2", before, after, bridge=bridge), kind=kind),
                            dict(step("L2", after, 12 if kind == "nfp" else 10), kind=kind))
            data = build(self.state)
            self.assertFalse(data["changes"])
            self.assertRegex(" ".join(data["notes"]), "待核.*L2.*R1.*无效")
        self._two_steps(dict(step("L2", 0, 11), kind="nfp"), dict(step("L2", 11, 12), kind="nfp"))
        change, = build(self.state)["changes"]
        self.assertEqual(change["params"]["nfp"]["deltaMil"], 12)

    def test_invalid_first_step_stays_uncertain(self):
        for attrs in ({}, {"kind": "nfp"}, {"bridge": True}):
            with self.subTest(attrs=attrs):
                self._two_steps(dict(step("L2", .254, 1e307, unit="mm"), **attrs),
                                dict(step("L2", 11, 10), **attrs))
                data = build(self.state)
                self.assertFalse(data["changes"])
                self.assertRegex(" ".join(data["notes"]), "待核.*L2.*无效")

        self.state["antipadLayers"][0]["axes"].append(dict(label="次孔", r=8))
        for first in (step("L2", 10, math.nan), step("L2", 12, 11),
                      step("L2", 10, 11, axisLabel="不存在"), step("L2", 10, 11, bridge="false")):
            with self.subTest(first=first):
                self._two_steps(first, step("L2", 11, 10, axisLabel="主通孔"))
                self.assertFalse(build(self.state)["changes"])
        self._two_steps(step("L2", 10, math.inf, axisLabel="主通孔"),
                        step("L2", 8, 9, axisLabel="次孔"))
        change, = build(self.state)["changes"]
        self.assertEqual(change["axis"], "次孔")

    def test_overflow(self):
        for value in (1e307, 10**400, math.inf, -math.inf, math.nan):
            with self.subTest(value=value):
                self.task["rounds"][5].update(baseVersion="R0", adjustment=step("L2", .254, value, unit="mm"))
                report = render(self.state)
                self.assertFalse(report["data"]["changes"])
                self.assertIn("待核", " ".join(report["data"]["notes"]))
                self.assertNotRegex(report["html"], "(?i)inf|nan")

    def test_invalid_geometry_and_curve_points(self):
        for value in (10**400, math.nan, 1e307):
            state = sample()
            state["antipadLayers"][0]["pads"][0]["r"] = value
            state["roundPlots"]["p5"]["frequency"][0][1] = value
            state["roundPlots"]["p5"]["tdr"][0][0] = value
            report = render(state)
            self.assertEqual([c["layer"] for c in report["data"]["changes"]], ["L4"])
            for kind in ("rl_il", "tdr"):
                self.assertFalse(report["data"][kind]["Final"]["points"])
            self.assertNotRegex(report["html"], "(?i)inf|nan")

    def test_same_radius_bridge_waist(self):
        layer = self.state["antipadLayers"][0]
        layer["axes"][0]["n"] = [16, 0]
        self.task["rounds"][5].update(baseVersion="R0", adjustment=step("L2", 10, 10, bridge=True))
        # 沿外侧圆弧采样，在 (8, ±6) 相交。真跑道以 (0, ±10)、(16, ±10) 相连。
        for waist, count in ((12, 1), (20, 0), (None, 1)):
            with self.subTest(waist=waist):
                if waist:
                    angle = math.acos(.8) if waist == 12 else math.pi/2
                    arc = [(10*math.cos(t), 10*math.sin(t)) for i in range(65)
                           for t in [angle+(2*math.pi-2*angle)*i/64]]
                    layer["voids"] = [dict(points=arc+[(16-x, -y) for x, y in arc])]
                else:
                    layer.pop("voids")
                changes = build(self.state)["changes"]
                self.assertEqual(len(changes), count)
                if count:
                    self.assertTrue(changes[0]["params"]["routekeepout"]["bridge"])

                for target, flag in ((layer["axes"][0], "bridge"),
                                     (self.task["rounds"][5]["adjustment"], "beforeBridge")):
                    with self.subTest(flag=flag):
                        target[flag] = True
                        data = build(self.state)
                        del target[flag]
                        self.assertEqual(len(data["changes"]), count)
                        if count:
                            self.assertIn("轮廓", " ".join(data["notes"]))

    def test_layer_aliases_without_geometry(self):
        self.state.pop("antipadLayers")
        for alias in ("L2", "l02", "Layer 2"):
            self._two_steps(step("L02", 10, 12), step(alias, 12, 10))
            self.assertEqual(build(self.state)["changes"], [])
            self._two_steps(step("L02", 10, 12), step(alias, 12, 14))
            change, = build(self.state)["changes"]
            item = change["params"]["routekeepout"]
            self.assertEqual((change["layer"], item["beforeMil"], item["afterMil"]), ("L2", 10, 14))

    def test_ambiguity_invalidates_intermediate_axis(self):
        self.state["antipadLayers"][0]["axes"].append(dict(label="次孔", r=11))
        self._two_steps(step("L2", 10, 11), step("L2", 11, 12))
        data = build(self.state)
        self.assertEqual(data["changes"], [])
        for word in ("待核", "歧义", "主通孔", "次孔"):
            self.assertIn(word, " ".join(data["notes"]))

    def test_extracted_radius_rounding(self):
        axes = self.state["antipadLayers"][0]["axes"]
        axes[0]["r"] = 11.8110
        axes.append(dict(label="次孔", r=11.8110+.01/.0254))
        self.task["rounds"][5].update(baseVersion="R0", adjustment=step("L2", .3, .35, unit="mm"))
        change, = build(self.state)["changes"]
        self.assertEqual(change["axis"], "主通孔")
        self.assertAlmostEqual(change["params"]["routekeepout"]["deltaMil"], .05/.0254)
        self._two_steps(step("L2", .3, .35, unit="mm"), step("L2", .35/.0254, 11.8110))
        self.assertEqual(build(self.state)["changes"], [])

    def test_net_changes(self):
        original = deepcopy(self.state)
        report = render(self.state)
        self.assertEqual(original, self.state)
        html = report["html"]
        self.assertEqual(html.count("<article>"), 1)
        self.assertEqual(html.count("<section>"), 2)
        self.assertEqual(html.count("<svg"), 3)
        self.assertEqual(report["summary"]["layerCount"], 3)
        self.assertEqual([(r["layer"], r["radiusMil"]) for r in report["data"]["finalLayers"]],
                         [("L2", 12), ("L4", 13), ("L7", 10)])
        self.assertIn("L7", html.split('<div class="results">')[0])
        self.assertIn("grid-template-columns", html)
        self.assertIn("size:A4 landscape", html)
        self.assertNotRegex(html, "T0|净改动|基线|加桥|去桥|→|R6|R14")
        for svg in re.findall("<svg.*?</svg>", html, re.S):
            ET.fromstring(svg)
        a, b = report["data"]["changes"]
        self.assertEqual([a["layer"], b["layer"]], ["L2", "L4"])
        self.assertEqual(a["params"]["routekeepout"]["deltaMil"], 2)
        g = a["geometry"]
        self.assertEqual((g["pitchMil"], g["P"]["distanceMil"], g["N"]["distanceMil"]), (30, 20, 25))
        self.assertEqual([g[x]["id"] for x in "PN"], ["G1", "G2"])
        for word in ("Route Keepout", "R12 · 2 × Ø24", "跑道", "R13 · 56 × 26", "P/N 孔距 30",
                     "GND Via", "(-12, 16)", "(45, -20)"):
            self.assertIn(word, html)

    def test_unchanged_layer_ground_coordinates_and_nfp_are_absolute(self):
        layer = deepcopy(self.state["antipadLayers"][0])
        layer["name"] = "L03_GND"
        layer["axes"][0].update(p=[0, 0], n=[0, 40], r=13, bridge=True, nfpMil=0)
        layer["pads"].extend([dict(pin=True, x=4, y=9, net="GND", drillR=5),
                              dict(x=1, y=9, net="GND", drillR=0),
                              dict(x=-12, y=16, net="GND", drillR=3)])
        self.state["antipadLayers"].insert(1, layer)
        self.state["antipadLayers"][0]["axes"][0]["nfpMil"] = 11.5
        report = render(self.state)
        first, unchanged, other, restored = report["data"]["finalLayers"]
        self.assertEqual(unchanged["layer"], "L03_GND")
        self.assertEqual(unchanged["grounds"], [(-12, 16), (45, -20)])
        self.assertEqual(unchanged["sizeMil"], [66, 26])
        self.assertEqual((first["nfpMil"], unchanged["nfpMil"], other["nfpMil"]), (11.5, 0, None))
        self.assertEqual(restored["radiusMil"], 10)
        self.assertIn("R13 · 66 × 26", report["html"])
        self.assertIn("Ø11.5", report["html"])
        self.assertNotRegex(report["html"], "GND_SENSE|VCC|\\(4, 9\\)|\\(1, 9\\)")
        self.assertEqual(report["html"].count("(-12, 16)"), 1)

    def test_discontinuity_marks_layer_without_silently_using_signed_dimension(self):
        self.task["rounds"][5]["adjustment"] = step("L2", 18, 19)
        report = render(self.state)
        first, second, last = report["data"]["finalLayers"]
        self.assertTrue(first["pending"])
        self.assertNotIn("radiusMil", first)
        self.assertNotRegex(report["html"], "R19 ·|R11 ·")
        self.assertEqual(second["radiusMil"], 13)
        self.assertEqual(last["radiusMil"], 10)

    def test_report_uses_frozen_band_and_target_and_shows_tdr_outliers(self):
        self.task["frozenValues"] = {"目标差分阻抗": 85, "主频段门限": -12, "起始频率": 0,
                                     "分界频率": 14, "截止频率": 28}
        self.cache["tdr"] = [[-2, 85], [90, 101.324], [120, 84]]
        report = render(self.state)
        self.assertEqual(report["data"]["rl_il"]["Final"]["bands"], [(0, 14), (14, 28)])
        for label in ("IL @ 14 GHz", "RL mask -12 dB (0–14 GHz)", "参考阻抗 85 Ω",
                      "101.324 Ω @ 90 ps", 'data-min="65" data-max="105"'):
            self.assertIn(label, report["html"])
        self.assertNotIn("26.56 GHz", report["html"])

    def test_native_best_geometry_bound_to_entry_hash_and_offline(self):
        import antipad_extract
        from workflow import Workbench
        self.addCleanup(antipad_extract._CACHE.clear)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            model = root / "Best.aedt"
            model.write_bytes(b"model")
            db = root / "Best.aedb"
            db.mkdir()
            (db / "edb.def").write_bytes(b"best")
            digest = sha256(b"best").hexdigest()
            hashes = {"Best.aedb/edb.def": digest, "Best.aedt": sha256(b"model").hexdigest()}
            self.task.update(phase=5, p="RX_P", n="RX_N", route="L5")
            best = self.task["rounds"][5]
            best.update(entry=str(model), entryHash=hashes)
            best["submission"].update(entry=str(model), entryHash=hashes)
            native = deepcopy(self.state["antipadLayers"])
            for layer in native:
                layer["pads"][2].update(x=-24, y=17, pin=False)
                layer["axes"][0].update(bridge=True, r=14, nfpMil=12)
            native[0]["axes"][0].update(nfpMil=None, nfpPairMil=[10, 12])
            def worker(folder, aedb, edb_sha, key, p, n, route, project, *, final):
                self.assertTrue(final)
                self.assertEqual((aedb, edb_sha, route), (db, digest, "L5"))
                antipad_extract._write_disk(folder, key, native, edb_sha)
                return native
            wb = Workbench(root)
            request = dict(action="antipadPreview", id=self.task["id"], finalReport=True)
            record = dict(revision=2, tasks={self.task["id"]: self.task})
            with patch.object(wb, "read", return_value=record), patch.object(wb, "write") as write, \
                    patch.object(antipad_extract, "_run_subprocess", side_effect=worker) as prepare:
                self.assertFalse(render(self.state, queue_root=root)["data"]["native"])
                prepare.assert_not_called()
                self.assertEqual(wb.act(request)["state"], "loading")
                for future, _ in list(antipad_extract._CACHE.values()):
                    future.result(timeout=5)
                self.assertEqual(wb.act(request)["state"], "ready")
                write.assert_not_called()
                prepare.assert_called_once()
            (db / "edb.def").unlink()
            report = render(self.state, queue_root=root)
            self.assertTrue(report["data"]["native"])
            self.assertIn("(-24, 17)", report["html"])
            self.assertIn("Ø10 / Ø12", report["html"])
            self.assertIn("R14 · 58 × 28", report["html"])
            self.assertNotIn("(-12, 16)", report["html"])
            best["submission"]["entryHash"] = {}
            self.assertFalse(render(self.state, queue_root=root)["data"]["native"])
            best["submission"]["entryHash"] = hashes
            self.task["route"] = "L6"
            self.assertFalse(render(self.state, queue_root=root)["data"]["native"])
            self.task["phase"] = 4
            with self.assertRaises(ValueError):
                final_report.prepare_geometry(root, self.task)

    def test_joint_axes_units_bridge_nfp(self):
        self.state["antipadLayers"][0]["axes"].append(dict(label="次孔", r=8, p=[50, 0], n=[70, 0]))
        steps = [dict(kind="antiPad", perLayer=[step("L02", .254, .3048, unit="mm", proposedMil=99),
                                                 step("L4", 10, 10, bridge=True)]),
                 step("L2", 8, 9), step("L2", 12, 13), dict(kind="nfp", layer="L2", axisLabel="次孔",
                                                           beforeMil=0, afterMil=11),
                 step("L2", 13, 10.0000001)]
        for row, adj in zip(self.task["rounds"][1:], steps):
            row["adjustment"] = adj
        report = render(self.state)
        a, b = report["data"]["changes"]
        self.assertEqual(a["layer"], "L4")
        self.assertEqual(a["params"]["routekeepout"]["deltaMil"], 0)
        self.assertEqual(b["axis"], "次孔")
        self.assertEqual(b["params"]["nfp"]["afterMil"], 11)
        self.assertIn("NFP 直径", report["html"])
        self.assertIn("Ø11", report["html"])
        self.assertNotIn("R99", report["html"])
        self.assertEqual(report["data"]["finalLayers"][1]["nfpMil"], 11)
        self.assertFalse(report["data"]["notes"])

    def test_bridge_reversal_and_branch(self):
        rows = self.task["rounds"]
        rows[1]["adjustment"] = step(["L2", "L4"], 10, 10, bridge=True)
        rows[5].update(baseVersion="R1", adjustment=step("L2", 10, 10, bridge=False))
        self.assertEqual([x["layer"] for x in build(self.state)["changes"]], ["L4"])

    def test_zero_and_regrade(self):
        self.task["best"] = dict(version="R0", number=0)
        r = render(self.state)
        self.assertIn("Final R0", r["html"])
        self.assertNotRegex(r["html"], "R5|净改动|T0")
        self.assertIn("归档记录版本 R5", str(r["summary"]["notes"]))
        self.assertEqual([x["radiusMil"] for x in r["data"]["finalLayers"]], [10, 10, 10])
        self.assertEqual(list(r["data"]["rl_il"]), ["Final"])
        self.assertEqual(r["summary"]["changeCount"], 0)

    def test_invalid_best(self):
        for best in [None, dict(version="SIM"), dict(version="R5", number=4), dict(version="R5", cycleId=2)]:
            self.task["best"] = best
            self.assertFalse(build(self.state)["ok"])
            with self.assertRaises(ValueError):
                render(self.state)

    def test_series(self):
        rows = self.task["rounds"]
        rows[:0] = [dict(version="R5", number=0), dict(version="R5", number=0, cycleId=2),
                    dict(version="R5", number=1)]
        self.assertTrue(build(self.state)["ok"])
        rows.append(dict(rows[-2]))
        self.assertIn("歧义", build(self.state)["error"])
        self.task["roundStart"] = 4
        self.assertIn("T0", build(self.state)["error"])

    def test_broken_chain(self):
        for base in ("lost", "R5", "R6"):
            self.task["rounds"][5]["baseVersion"] = base
            r = render(self.state)
            self.assertIn("待核", r["html"])
            self.assertFalse(r["data"]["changes"])
            self.assertNotIn("无净改动", r["html"])

    def test_ambiguous(self):
        axes = self.state["antipadLayers"][0]["axes"]
        axes.append(dict(axes[0], label="B"))
        r = build(self.state)
        self.assertIn("无法唯一匹配", r["notes"][0])
        self.assertEqual([x["layer"] for x in r["changes"]], ["L4"])

    def test_old_geometry(self):
        layer = self.state["antipadLayers"][0]
        layer["pads"][2].pop("drillR")
        self.assertEqual(render(self.state)["data"]["finalLayers"][0]["grounds"], [(45, -20)])
        layer["pads"] = layer["pads"][-2:]
        self.assertEqual(render(self.state)["data"]["finalLayers"][0]["grounds"], [])
        self.state.pop("antipadLayers")
        self.state["antipadPlots"] = {"svg": "<svg>Fake</svg>"}
        html = render(self.state)["html"]
        self.assertIn("未记录孔位", html)
        self.assertNotIn("Fake", html)
        self.assertIn("R12 · 2 × Ø24", html)
        self.assertNotIn("10 → 12", html)

    def test_only_final_contour_and_pitch_metadata(self):
        l2, l4, _ = self.state["antipadLayers"]
        l2["voids"] = [dict(points=[[-10, -10], [40, -10], [40, 10], [-10, 10]])]
        self.task["rounds"][1]["submission"]["adjustment"]["bridge"] = False
        l4["axes"] = [dict(r=10, pitchMm=.762)]
        report = render(self.state)
        self.assertNotIn("<polygon", report["html"])
        self.assertIn("双圆", report["html"])
        self.assertIn("R13 · 56 × 26", report["html"])
        self.task["best"] = dict(version="R0")
        report = render(self.state)
        self.assertIn("<polygon", report["html"])
        self.assertIn("异形", report["html"])
        self.assertIn("50 × 20  XY", report["html"])

    def test_queue_tdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "jobqueue" / "p5" / "result"
            folder.mkdir(parents=True)
            path = folder / "Diff1_TDR.csv"
            path.write_text("Time [ns],Diff1_TDR [ohm]\n-0.1,89\n0.1,92\n", encoding="ascii")
            self.cache["tdrHash"] = sha256(path.read_bytes()).hexdigest()
            self.assertEqual(build(self.state, queue_root=tmp)["tdr"]["Final"]["low"], [-100, 89])
            self.cache["tdrHash"] = "1"*64
            rejected = build(self.state, queue_root=tmp)["tdr"]["Final"]
            self.assertFalse(rejected["points"])
            self.assertIn("摘要冲突", rejected["source"])
            self.assertIn("缓存", rejected["source"])

    def test_final_only(self):
        original = render(self.state)
        for baseline in (None, {"frequency": "broken", "tdr": []}):
            if baseline is None:
                self.state["roundPlots"].pop("p0")
            else:
                self.state["roundPlots"]["p0"] = baseline
            with patch("final_report._read", wraps=final_report._read) as read:
                report = render(self.state)
            self.assertEqual([(c.args[2]["version"], c.args[4]) for c in read.call_args_list],
                             [("R5", "frequency"), ("R5", "tdr")])
            self.assertEqual(original["summary"], report["summary"])
            self.assertEqual(original["html"], report["html"])
        results = report["html"].split('<div class="results">')[1]
        self.assertNotIn("T0", report["html"])
        self.assertIn("Final R5", report["html"])
        self.assertIn("回损 / 插损", results)
        self.assertIn("Diff1 TDR", results)
        self.assertIn("26.56</text>", results)
        self.assertIn("IL @ 26.56 GHz =", results)
        for svg, count in zip(re.findall("<svg.*?</svg>", results, re.S), (3, 2), strict=True):
            root = ET.fromstring(svg)
            curves = root.findall("./g/path")
            self.assertEqual(len(curves), count-1)
            self.assertFalse(any("stroke-dasharray" in c.attrib for c in curves))
            groups = root.findall('./g[@class="callout"]')
            self.assertEqual(len(groups), count)
            boxes = []
            for group in groups:
                rect = group.find("rect")
                x, y, w, h = (float(rect.get(k)) for k in ("x", "y", "width", "height"))
                self.assertTrue(80 < x < x+w < 880 and 44 < y < y+h < 414)
                self.assertTrue(all(x+w < a or a+c < x or y+h < b or b+d < y for a, b, c, d in boxes))
                boxes.append((x, y, w, h))
                line = group.find("polyline")
                tip = line.get("marker-end")[5:-1]
                self.assertIsNotNone(group.find(f'./defs/marker[@id="{tip}"]'))
                tx, ty = map(float, line.get("points").split()[-1].split(","))
                point = group.find("circle")
                self.assertAlmostEqual(math.hypot(tx-float(point.get("cx")), ty-float(point.get("cy"))),
                                       5, places=2)
        self.assertTrue(set(map(str, range(80, 101, 2))) <= {t.text for t in root.findall("text")})

    def test_frequency(self):
        self.cache["frequency"] = [[0, -50, -1], [26, -22, -2], [27, -17, -3], [35, .2, -4]]
        r = render(self.state)
        stats = r["data"]["rl_il"]["Final"]
        self.assertAlmostEqual(stats["il"], -2.56)
        self.assertEqual(stats["peaks"], [[26, -22], [35, .2]])
        for term in ('data-min="-50" data-max="0" data-right-min="-4" data-right-max="0"',
                     "RL mask -15 dB (0–26.56 GHz)", "26.56–35G（数据未达40G）", "异常正 dB", "基于绘图采样缓存"):
            self.assertIn(term, r["html"])

    def test_il_and_gaps(self):
        self.task["rounds"][5].pop("plotKey")
        self.cache["frequency"] = [[26.56 - 5e-13, -20, -1.5], [27, -15, None]]
        self.assertEqual(build(self.state)["rl_il"]["Final"]["il"], -1.5)
        self.cache["frequency"] = [[25, -21, -1], [26.56, -13, -2], [30, -19, -5]]
        stats = build(self.state)["rl_il"]["Final"]
        self.assertEqual(stats["peaks"], [[26.56, -13]]*2)
        self.assertEqual(stats["il"], -2)
        for x in (26, 26.56, 27):
            self.cache["frequency"][1] = [x, None, None]
            r = render(self.state)
            self.assertIsNone(r["data"]["rl_il"]["Final"]["il"])
            self.assertRegex(r["html"], r'<path d="M[\d.,]+M[\d.,]+"')
        self.cache["frequency"] = [[27, -10, -2]]
        self.assertIsNone(build(self.state)["rl_il"]["Final"]["il"])

    def test_full_sweep_and_tdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "measurements" / "p5"
            folder.mkdir(parents=True)
            path = folder / "channel.s4p"
            with path.open("w", encoding="ascii") as stream:
                stream.write("# GHz S RI R 50\n")
                for i in range(4001):
                    matrix = [0.0]*16
                    matrix[0] = {2655: .5, 2657: 1, 2658: 1.2}.get(i, .02)
                    matrix[8] = 1.6
                    stream.write(str(i/100)+" "+" ".join(f"{v} 0" for v in matrix)+"\n")
            self.cache["curveHash"] = sha256(path.read_bytes()).hexdigest()
            (folder / "Diff1_TDR.csv").write_text("Time [ps],Diff1_TDR [ohm]\n-2,103.2\n5,76.8\n", encoding="ascii")
            report = render(self.state, task_dir=tmp)
            f = report["data"]["rl_il"]["Final"]
            self.assertEqual(len(f["points"]), 4001)
            self.assertEqual([p[0] for p in f["peaks"]], [26.55, 26.58])
            self.assertAlmostEqual(f["peaks"][0][1], 20*math.log10(.25))
            self.assertAlmostEqual(f["il"], 20*math.log10(.8))
            for term in ("103.2 Ω @ -2 ps", "76.8 Ω @ 5 ps", 'data-min="75" data-max="105"',
                         '<clipPath id="tdr">', 'clip-path="url(#tdr)"'):
                self.assertIn(term, report["html"])
            self.cache["curveHash"] = "0"*64
            rejected = build(self.state, task_dir=tmp)["rl_il"]["Final"]
            self.assertFalse(rejected["points"])
            self.assertIn("摘要冲突", rejected["source"])
            self.assertIn("缓存", rejected["source"])

    def test_tdr(self):
        self.cache["tdr"] = [[-1, 89], [0, 92]]
        self.assertIn("min　89 Ω @ -1 ps", render(self.state)["html"])
        self.cache["tdr"][0][1] = 92
        self.assertIn("max = min", render(self.state)["html"])
        for cache in self.state["roundPlots"].values():
            cache.pop("tdr")
        self.assertIn("缺 TDR 数据", render(self.state)["html"])

    def test_escaping(self):
        evil = """<script>&"'"""
        self.task.update(id=evil, name=evil)
        self.task["automation"]["archive"]["reason"] = evil
        self.state["antipadLayers"][0]["axes"][0]["label"] = evil
        self.state["antipadLayers"][0]["pads"][2]["id"] = evil
        report = render(self.state)
        self.assertIn(f"<h1>{escape(evil)}</h1>", report["html"])
        self.assertNotIn("归档记录", report["html"].split("<main>")[0])
        self.assertNotRegex(report["html"], r"(?i)<script|https?://|<link|<img")
        self.assertEqual(report["filename"], "via-final-script.html")
