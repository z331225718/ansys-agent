"""Offline-only native pairs, fake receipts and trusted reader snapshots."""
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from hashlib import sha256
from itertools import product
from unittest.mock import patch
import json
import sys
import tempfile
import unittest

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import test_agent_run as auto
    import test_scoring
    import test_task_removal
    import test_result_storage
    import memory_candidates as c
    import memory_v1 as m
    import result_storage
    import round_plots
    import scoring
    import workflow


def target():
    return dict(windowPs=[10, 80], targetPs=40, tolerancePs=4, resolutionPs=2, zeroPs=0,
                targetOhm=100, feature="peak", noiseOhm=.3)


def curve(peak):
    return [[i, {20:95, 40:peak, 60:95}.get(i, 100)] for i in range(101)]


def candidate(start=8, end=9):
    return dict(kind="antiPad", layer="L2", role="exit", shape="circle", objectId="P1",
                holesMm=["0", "1"], operation="resize", linked=[], bridge=False, beforeMil=start,
                afterMil=end, limitMil=12)


class Core(unittest.TestCase):
    def test_ground_patch_cannot_inherit_diameter_evidence(self):
        with self.assertRaisesRegex(ValueError, "仅适用于开窗"):
            c.eligible({}, {}, [dict(candidate(), kind="groundPatch")])
        task = dict(id="sample", cycleId=1, roundStart=0, phase=4, resumeVersion="base",
                    frozen="config", frozenHash="hash")
        lock = dict(status="open", scope=m.scope(task), baseVersion="base", frozenHash="hash",
                    snapshot="config", plannedHash="window", lockId="plan")
        task["memoryV1"] = dict(schema=1, locks={"plan": lock})
        with self.assertRaisesRegex(ValueError, "补铜不能沿用"):
            m.check_lock(task, dict(kind="groundPatch", lockId="plan"))
        self.assertEqual(lock["status"], "open")
        self.assertIs(m.check_lock(task, dict(kind="antiPad", lockId="plan")), lock)

    def test_fractional_time(self):
        a = [[i + .2, 106 if i == 29 else 100] for i in range(61)]
        for i, tol, expected in ((36, 5, "unknown"), (36, 4.9999999, "miss"),
                                 (36, 5.0000001, "unknown"), (32, 5, "hit"),
                                 (32, 4.9999999, "unknown"), (32, 5.0000001, "hit")):
            with self.subTest(i=i, tol=tol):
                b = deepcopy(a)
                b[i][1] += 3
                goal = dict(target(), windowPs=[10, 50], targetPs=29.2, tolerancePs=tol)
                self.assertEqual(m.compare(a, b, goal, dict(neighbors=[]))[0]["verdict"], expected)

    def test_two_grid_edges(self):
        a = [[i, 106 if i == 29 else 100] for i in range(51)]
        b = deepcopy(a)
        a[31][0] = 30.9999999
        b[31][1] += 3
        goal = dict(target(), windowPs=[10, 31], targetPs=29, tolerancePs=5)
        for first, second in ((a, b), (b, a)):
            with self.subTest(anchor=first[31][0]):
                loc, reason = m.compare(first, second, goal, dict(neighbors=[]))
                self.assertEqual((loc["verdict"], reason), ("unknown", "boundary"))

    def test_native_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            def read(peak):
                data = ("Time [ps],TDRZ(Diff1) [ohm]\n" + "".join(
                    f"{x},{y}\n" for x, y in curve(peak))).encode()
                key = sha256(data).hexdigest()
                m.store(folder, key, data)
                with patch.object(m.opt_curves, "evaluate", return_value={}):
                    return m.native(folder, dict(baseTdr=key, baseS4p=key), "base", {}, [])[0]
            a = read("106.00000000000005")
            for peak, expected in (("105.10000000000005", None), ("105.10000000000006", None),
                                   ("105.10000000000004", "0.254"),
                                   ("105.1000000000000499", "0.254")):
                with self.subTest(peak=peak):
                    response = dict(neighbors=[], dip=False)
                    loc, _ = m.compare(a, read(peak), target(), response)
                    self.assertEqual(loc["verdict"], "hit")
                    s = dict(verified=True, joint=False, location=loc, response=response,
                             topologyBefore="a", topologyAfter="a", parts=c.parts(candidate()))
                    saved = folder / "sample.json"
                    saved.write_text(json.dumps(s))
                    g = dict(stepMm=".1", minMm=".1", limitMm=".4")
                    self.assertEqual(c.secant(json.loads(saved.read_text()), c.parts(candidate(9, 10))[0],
                                              g, .3), expected)

    def test_grid_disagreement(self):
        a = curve(106)
        b = deepcopy(a)
        b[42] = [42.0000001, 103]
        for first, second in ((a, b), (b, a)):
            loc, reason = m.compare(first, second, target(), dict(neighbors=[]))
            self.assertEqual((loc["verdict"], reason), ("unknown", "resolution"))

    def test_csv_window_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "edge.csv"
            for unit, suffix in (("ps", ""), ("s", "e-12")):
                def read(anchor):
                    path.write_text(f"Time [{unit}],TDRZ(Diff1) [ohm]\n" + "".join(
                        f"{i}{suffix},{(106 if i == 29 else 100) + 3*(i == anchor)}\n"
                        for i in range(51)), encoding="ascii")
                    return list(m.round_curves._samples(path))
                base = read(None)
                goal = dict(target(), windowPs=[10, 31], targetPs=29, tolerancePs=5)
                for i, expected in ((9, "miss"), (10, "unknown"), (11, "miss"),
                                    (30, "hit"), (31, "unknown"), (32, "hit")):
                    with self.subTest(unit=unit, anchor=i):
                        loc, reason = m.compare(base, read(i), goal, dict(neighbors=[]))
                        self.assertEqual(loc["verdict"], expected)
                        self.assertEqual(loc["anchorsPs"], [i])
                        if expected == "unknown":
                            self.assertEqual(reason, "boundary")

    def test_compare_then_secant_noise_threshold(self):
        p = c.parts(candidate(9, 10))[0]
        g = dict(stepMm=".1", minMm=".1", limitMm=".4")
        for peak, expected in ((105.11, None), (105.1, None), (105.09, "0.254")):
            with self.subTest(peak=peak):
                response = dict(neighbors=[], dip=False)
                loc, _ = m.compare(curve(106), curve(peak), target(), response)
                self.assertEqual(loc["verdict"], "hit")
                s = dict(verified=True, joint=False, location=loc, response=response,
                         topologyBefore="a", topologyAfter="a", parts=c.parts(candidate()))
                self.assertEqual(c.secant(s, p, g, target()["noiseOhm"]), expected)

    def test_location_independent_of_gain(self):
        response = dict(neighbors=[])
        a, b = curve(106), curve(109)
        loc, reason = m.compare(a, b, target(), response)
        self.assertEqual((loc["verdict"], response["errorAfterOhm"], response["errorBeforeOhm"]),
                         ("hit", 9, 6))
        self.assertTrue(response["stable"])
        for i, result in ((43, "unknown"), (50, "miss"), (90, "miss"), (80, "unknown")):
            b = curve(106)
            b[i][1] += 3
            self.assertEqual(m.compare(a, b, target(), dict(neighbors=[]))[0]["verdict"], result)
        b[40][1] += 3
        self.assertEqual(m.compare(a,b,target(),dict(neighbors=[]))[1], "ambiguousAnchor")
        b[50][1] = 109
        self.assertEqual(m.compare(a,b,target(),dict(neighbors=[]))[1], "ambiguousFeature")
        self.assertEqual(m.compare(a,b[:-1],target(),{})[1], "grid")

    def test_units_and_joint(self):
        self.assertEqual(c.mm(20, "mil"), c.mm(.508, "mm"))
        self.assertEqual(c.mm(11, "mil"), "0.2794")
        for unit in ("", None, "inch", "mm"):
            with self.assertRaises(ValueError):
                c.parts(dict(unit="mil", perLayer=[dict(candidate(),unit=unit)]))
        parts = c.parts(dict(perLayer=[candidate(),dict(candidate(),layer="L3",unit="mm",afterMil=.5)]))
        self.assertEqual(parts[1]["afterMm"], "0.5")
        self.assertEqual(c.action(parts, ["L2","L3"]), c.action(parts[::-1], ["L2","L3"]))

    def test_secant_guards(self):
        p = c.parts(candidate(9,10))[0]
        r = dict(errorBeforeOhm=6, errorAfterOhm=4, dip=False, stable=True)
        s = dict(verified=True, joint=False, location=dict(verdict="hit"), response=r,
                 topologyBefore="a", topologyAfter="a", parts=c.parts(candidate()))
        g = dict(stepMm=".1", minMm=".1", limitMm=".4")
        self.assertEqual(c.secant(s,p,g,.3), "0.254")
        for change in (dict(joint=True), dict(topologyAfter="b"),dict(verified=False),
                       dict(response=dict(r,stable=False)), dict(response=dict(r,errorAfterOhm=-1)),
                       dict(response=dict(r,errorAfterOhm=5.1)),dict(response=dict(r,dip=True))):
            self.assertIsNone(c.secant(dict(s,**change),p,g,.3))
        for change in (dict(operation="move"),dict(bridge=True),dict(linked=["extra"]),
                       dict(kind="nfp",beforeMm="0")):
            self.assertIsNone(c.secant(s,dict(p,**change),g,.3))
        self.assertIsNone(c.secant(s,p,dict(g,stepMm=".0001"),.3))
        self.assertIsNone(c.secant(s,p,g,None))

    def test_decimal_inward_grid(self):
        old = dict(candidate(.30, .25), unit="mm", limitMil=.40, holesMm=[0, 1])
        s = dict(verified=True, joint=False, location=dict(verdict="hit"), parts=c.parts(old),
                 topologyBefore="a", topologyAfter="a", response=dict(dip=False, stable=True,
                 errorBeforeOhm=6, errorAfterOhm=3))
        for step, minimum, expected in ((.03, .1, .22), (.05, .20, .20), (.05, .200001, .21)):
            p, = c.parts(dict(candidate(.25, expected), unit="mm", limitMil=.40))
            self.assertTrue(c.same_direction([p], s["parts"]))
            for convert in (str, float):
                g = dict(stepMm=convert(step), minMm=convert(minimum), limitMm=.40)
                self.assertEqual(c.secant(s, p, g, .3), str(expected))

    def test_correction_isolation(self):
        t = dict(id="a",cycleId=1,roundStart=0)
        at = datetime.now().astimezone()
        args = dict(actor="human",op="create",kind="constraint",check="verifyExitCopper",
                    trigger=dict(feature="peak",role="exit"))
        key = m._apply_confirmed(t,request="one",**args)
        t["direction"] = "覆盖"
        self.assertEqual(len(m.effective(t,at)), 1)
        self.assertFalse(m.effective(dict(t,cycleId=2),at))
        with self.assertRaises(ValueError):
            m._apply_confirmed(t,request="one",**args)
        m._apply_confirmed(t,actor="human",request="two",op="revoke",correction=key)
        self.assertFalse(m.effective(t,at))
        m._apply_confirmed(t,request="three",expires=(at+timedelta(seconds=10)).isoformat(),**args)
        self.assertFalse(m.effective(t,at+timedelta(minutes=1)))
        self.assertEqual(len(t["correctionsV1"]["events"]),3)

    def test_removal(self):
        for files in (True,False):
            h = test_task_removal.TaskRemoval()
            h.setUp()
            self.addCleanup(h.doCleanups)
            key = sha256(b"raw").hexdigest()
            m.store(h.folder,key,b"raw")
            staged = h.remove(confirmDelete=True, removeFiles=files)
            if files:
                test_task_removal.removal.finish(staged)
            self.assertEqual(m.raw_path(h.folder,key).exists(),not files)

    def test_local_interruption(self):
        h = test_result_storage.RetentionTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        db = h.local_pair()
        key, folder, _, _ = h.local[0]
        original = Path.rmdir
        def stop(path):
            if path == folder:
                raise PermissionError()
            original(path)
        with patch.object(Path, "rmdir", stop):
            result_storage.sweep(h.wb,db)
        self.assertTrue(db["localStorage"][key]["storage"]["started"])
        db = h.wb.read()
        result_storage.sweep(h.wb,db)
        self.assertFalse(folder.exists())


class Integration(unittest.TestCase):
    def setUp(self):
        self.h = h = auto.AutoTests()
        h.setUp()
        self.addCleanup(h.doCleanups)
        self.wb = h.wb
        h.start()
        h.dispatch()
        self.record(106)
        self.t = t = self.task()
        self.folder = self.wb.locations(t)[0]
        self.base = m.sample(t,t["rounds"][0])
        self.target = dict(target(),targetOhm=t["frozenValues"]["目标差分阻抗"])
        # 40 ps 是高峰，这组联测按收窗 8→7 mil 压峰。
        self.p = p = dict(candidate(end=7),shape=t["frozenValues"]["开窗形状"])
        self.snap = dict(scope=m.scope(t), version=t["resumeVersion"], frozenHash=t["frozenHash"],
            entryHash=t["rounds"][0]["entryHash"], dependencies={}, topology="a"*64,
            grid=self.base["grid"], layers=["L2"], conditions=dict(setup="S",excitation="D",
            riseTime=12,referencePlane="P"), location=dict(target=self.target, layers=["L2"],
            evidence="source", inputs=[1,2]), geometry={"L2":dict(p, beforeMm=c.mm(8,"mil"),
            limitMm=c.mm(12,"mil"), copper=True, returnContinuous=True, adjustable=True,
            operations=["resize"], bridges=[False], clearances={})})
        self.ctx = c.context(t, 7, self.target, self.snap)
        self.key = c.action(c.parts(p), ["L2"])
        self.snap["geometry"]["L2"]["clearances"][self.key] = ".11"

    def task(self):
        return self.wb.read()["tasks"][self.h.ident]

    def data(self, peak, scale=1):
        b = self.h.measurements(scale)
        folder = Path(self.h.info()["autoNext"]["measurements"])
        (folder/"Diff1_TDR.csv").write_text("Time [ps],TDRZ(Diff1) [ohm]\n"+
            "".join(f"{x},{y}\n" for x,y in curve(peak)), encoding="ascii")
        return b, folder

    def record(self, peak, scale=1):
        return auto.act(self.wb, "autoRecord", **self.data(peak,scale)[0])

    def test_nfp_start(self):
        for before in (-1, 0, 8):
            t, snap = deepcopy(self.t), deepcopy(self.snap)
            t["frozenValues"].update({"调整 NFP": "是", "NFP 最大直径": 12})
            p = dict(self.p, kind="nfp", role="barrel", beforeMil=before, afterMil=9, padDiameterMil=7,
                     operation="resize" if before else "add")
            part, = c.parts(p)
            key = c.action([part], ["L2"])
            snap["geometry"]["L2"].update(part, operations=[p["operation"]], clearances={key: ".11"})
            ctx = c.context(t, 7, self.target, snap)
            with self.subTest(before=before, entry="query"):
                out = c.query(t, 7, ctx, self.target, snap, [dict(key="one", parts=[p])], self.folder)
                self.assertEqual(out["ranked"], [] if before < 0 else ["one"])
            with self.subTest(before=before, entry="plan"):
                m.locked(t, 7, ctx, self.target, snap, "request")
                if before < 0:
                    with self.assertRaises(ValueError):
                        m.plan_action(t, [p])
                    self.assertNotIn("plannedHash", m.active(t))
                else:
                    m.plan_action(t, [p])
                    self.assertEqual(m.active(t)["plannedHash"], key)

    def resize_history(self, old):
        return dict(verified=True, joint=False, sampleId="hit", baseHash="b"*64,
            afterHash=self.ctx["baseHash"], target=self.target, locationHash=self.ctx["locationHash"],
            topologyBefore=self.snap["topology"], topologyAfter=self.snap["topology"],
            parts=c.parts(old), location=dict(verdict="hit"), response=dict(dip=False,
            mainDb=-1, highDb=0, stable=True, errorBeforeOhm=6, errorAfterOhm=3))

    def test_effective_resize_bounds(self):
        for start, current, minimum, limit, good, bad in (
                (.30, .25, .21, .30, .21, .20),
                (.22, .27, .20, .40, .30, .32),
                (.22, .27, .20, .29, .29, .30),
                (.22, .27, .301, .304, None, .30)):
            old = dict(self.p, unit="mm", beforeMil=start, afterMil=current, limitMil=limit)
            rows = [dict(key=str(x), parts=[dict(old, beforeMil=current, afterMil=x)])
                    for x in (bad, good) if x is not None]
            keys = [c.action(c.parts(row["parts"][0]), ["L2"]) for row in rows]
            for convert, past in product((float, str), (False, True)):
                snap = deepcopy(self.snap)
                snap["noiseOhm"] = .3
                snap["geometry"]["L2"].update(beforeMm=convert(current), stepMm=convert(.05),
                    minMm=convert(minimum), limitMm=convert(limit), clearances=dict.fromkeys(keys, .11))
                t = deepcopy(self.t)
                t["frozenValues"]["Anti-pad 最大半径"] = 12
                with self.subTest(minimum=minimum, limit=limit, convert=convert, past=past), patch.object(
                        c, "evidence", return_value=[self.resize_history(old)] if past else []):
                    out = c.query(t, 7, self.ctx, self.target, snap, rows, self.folder, offline=True)
                    self.assertEqual(out["ranked"], [str(good)] if good else [])
                    self.assertEqual(out["estimateMm"], str(good) if past and good else None)
                with self.subTest(plan=bad, convert=convert, limit=limit):
                    m.locked(t, 7, self.ctx, self.target, snap, "request")
                    with self.assertRaises(ValueError):
                        m.plan_action(t, rows[0]["parts"])
                    self.assertNotIn("plannedHash", m.active(t))
                    if good:
                        m.plan_action(t, rows[1]["parts"])
                        self.assertEqual(m.active(t)["plannedHash"], keys[1])

    def test_decimal_secant_query_and_plan(self):
        old = dict(self.p, unit="mm", beforeMil=.20, afterMil=.25, limitMil=.30)
        history = self.resize_history(old)
        rows = [dict(key=str(x), parts=[dict(old, beforeMil=.25, afterMil=x)]) for x in (.30, .29)]
        keys = [c.action(c.parts(row["parts"][0]), ["L2"]) for row in rows]
        for step, minimum, limit in product((".05", .05), (".20", .20), ("0.30", .30)):
            t, snap = deepcopy(self.t), deepcopy(self.snap)
            snap["noiseOhm"] = .3
            snap["geometry"]["L2"].update(beforeMm="0.25", stepMm=step, minMm=minimum,
                limitMm=limit, clearances=dict.fromkeys(keys, .11))
            with self.subTest(step=step, minimum=minimum, limit=limit), patch.object(
                    c, "evidence", return_value=[history]):
                out = c.query(t, 7, self.ctx, self.target, snap, rows, self.folder, offline=True)
                self.assertEqual(out["ranked"], ["0.3", "0.29"])
                self.assertEqual(out["estimateMm"], "0.3")
                m.locked(t, 7, self.ctx, self.target, snap, "request")
                m.plan_action(t, rows[0]["parts"])
                self.assertEqual(m.active(t)["plannedHash"], keys[0])

    def test_decimal_snapshot_query_and_plan(self):
        p = dict(self.p, kind="nfp", role="barrel", beforeMil=0, afterMil=9, padDiameterMil=7, operation="add")
        part, = c.parts(p)
        key = c.action([part], ["L2"])
        for change, ok in ((dict(padDiameterMm="0.1778"), True), (dict(padDiameterMm=.1778), True),
                           (dict(padDiameterMm="0.17780"), True), (dict(padDiameterMm=.177801), False),
                           (dict(beforeMm=0), True), (dict(beforeMm="0.001"), False),
                           (dict(holesMm=[0, "1.00"]), True), (dict(holesMm=[1, 0]), False)):
            t, snap = deepcopy(self.t), deepcopy(self.snap)
            t["frozenValues"].update({"最小铜间距": 4, "调整 NFP": "是", "NFP 最大直径": 12})
            g = snap["geometry"]["L2"]
            g.update(part, operations=["add"], clearances={key: .1016})
            g.update(change)
            with self.subTest(change=change, entry="query"):
                out = c.query(t, 7, self.ctx, self.target, snap, [dict(key="one", parts=[p])], self.folder)
                self.assertEqual(out["ranked"], ["one"] if ok else [])
            with self.subTest(change=change, entry="plan"):
                m.locked(t, 7, self.ctx, self.target, snap, "request")
                if ok:
                    m.plan_action(t, [p])
                    self.assertEqual(m.active(t)["plannedHash"], key)
                else:
                    with self.assertRaises(ValueError):
                        m.plan_action(t, [p])
                    self.assertNotIn("plannedHash", m.active(t))

    def test_decimal_clearance(self):
        nfp = dict(self.p, kind="nfp", role="barrel", beforeMil=0, afterMil=9, padDiameterMil=7, operation="add")
        anti = dict(self.p, unit="mm", beforeMil=.20, afterMil=.25, limitMil=.30, gapMil=.11)
        for p, distance, ok in ((nfp, "0.1016", True), (nfp, "0.101599", False),
                                (anti, "0.11", True), (anti, "0.109999", False)):
            for clearance in (float(distance), distance):
                t, snap = deepcopy(self.t), deepcopy(self.snap)
                t["frozenValues"].update({"最小铜间距": 4, "调整 NFP": "是", "NFP 最大直径": 12})
                part, = c.parts(p)
                key = c.action([part], ["L2"])
                g = snap["geometry"]["L2"]
                g.update(part, operations=[p["operation"]], clearances={key: clearance})
                if p is anti and isinstance(clearance, float):
                    g["limitMm"] = float(part["limitMm"])
                ctx = c.context(t, 7, self.target, snap)
                with self.subTest(clearance=clearance, entry="query"):
                    out = c.query(t, 7, ctx, self.target, snap, [dict(key="one", parts=[p])], self.folder)
                    self.assertEqual(out["ranked"], ["one"] if ok else [])
                with self.subTest(clearance=clearance, entry="plan"):
                    m.locked(t, 7, ctx, self.target, snap, "request")
                    if ok:
                        m.plan_action(t, [p])
                        self.assertEqual(m.active(t)["plannedHash"], key)
                    else:
                        with self.assertRaises(ValueError):
                            m.plan_action(t, [p])
                        self.assertNotIn("plannedHash", m.active(t))

    def test_original_size_query_and_plan(self):
        for measured, cap in ((12, 10), (10, 12)):
            for before in (10, 11):
                t, snap = deepcopy(self.t), deepcopy(self.snap)
                t["frozenValues"]["Anti-pad 最大半径"] = cap
                p = dict(self.p, beforeMil=before, limitMil=measured)
                key = c.action(c.parts(p), ["L2"])
                snap["geometry"]["L2"].update(beforeMm=c.mm(before, "mil"),
                    limitMm=c.mm(measured, "mil"), clearances={key: ".11"})
                ctx = c.context(t, 7, self.target, snap)
                with self.subTest(measured=measured, before=before, entry="query"):
                    out = c.query(t, 7, ctx, self.target, snap, [dict(key="one", parts=[p])], self.folder)
                    self.assertEqual(out["ranked"], ["one"] if before == 10 else [])
                with self.subTest(measured=measured, before=before, entry="plan"):
                    m.locked(t, 7, ctx, self.target, snap, "request")
                    if before == 10:
                        m.plan_action(t, [p])
                        self.assertEqual(m.active(t)["plannedHash"], key)
                    else:
                        with self.assertRaises(ValueError):
                            m.plan_action(t, [p])
                        self.assertNotIn("plannedHash", m.active(t))

    def record_bound_trial(self, edge=False):
        db = self.wb.read()
        t = db["tasks"][self.h.ident]
        args = t,7,self.ctx,self.target,self.snap,"request"
        lock = m.locked(*args)
        self.assertEqual(m.locked(*args),lock)
        with self.assertRaises(ValueError):
            m.locked(t,7,self.ctx,dict(self.target,tolerancePs=5),self.snap,"request")
        m.plan_action(t,[self.p])
        self.wb.write(db)
        with self.assertRaises(ValueError):
            self.h.trial("wrong", lockId="another")
        with self.assertRaisesRegex(ValueError,"锁定的峰谷方向"):
            self.h.trial("expansion")
        self.h.trial(afterMil=7)
        self.h.dispatch()
        b, folder = self.data(109,1.05)
        if edge:
            (folder/"Diff1_TDR.csv").write_text("Time [s],TDRZ(Diff1) [ohm]\n" +
                "".join(f"{x}e-12,{y + 3*(x == 31)}\n" for x, y in curve(106)), encoding="ascii")
        db = self.wb.read()
        t = db["tasks"][self.h.ident]
        sub = t["submission"]
        self.assertEqual(sub["lockId"],lock)
        raw = dict(baseTdr=self.base["raw"]["trialTdr"],baseS4p=self.base["raw"]["trialS4p"],
                   trialTdr=workflow.sha(folder/"Diff1_TDR.csv"),trialS4p=workflow.sha(folder/"channel.s4p"))
        proof = dict(intentId=sub["intentId"], receiptHash=sub["queueReportHash"],
            baseReceiptHash=self.base["receiptHash"], raw=raw, entryHash=sub["entryHash"],
            dependencies={}, topology="a"*64, baseHash=self.ctx["baseHash"], extraChanges=[],
            conditions=self.snap["conditions"],baseConditions=self.snap["conditions"],parts=[self.p])
        m.attach_readback(t,proof)
        self.wb.write(db)
        state = auto.act(self.wb,"autoRecord",**b)
        self.assertNotIn("memoryV1",state["task"])
        t = self.task()
        return t, lock, proof, sub

    def test_window_edge_never_blocks_repeat(self):
        self.target.update(windowPs=[31, 60], tolerancePs=12)
        self.ctx = c.context(self.t, 7, self.target, self.snap)
        t, _, _, _ = self.record_bound_trial(edge=True)
        s = m.sample(t, t["rounds"][-1])
        self.assertEqual((s["location"]["verdict"], s["reason"]), ("unknown", "boundary"))
        self.assertFalse(s["verified"])
        self.assertEqual(s["actionHash"], self.key)
        out = c.query(t, 7, self.ctx, self.target, self.snap, [dict(key="one", parts=[self.p])], self.folder)
        self.assertEqual((out["duplicates"], out["ranked"]), ([], ["one"]))

    def test_bound_and_read_only_query(self):
        t, lock, proof, sub = self.record_bound_trial()
        s = m.sample(t,t["rounds"][-1])
        self.assertTrue(s["verified"],s)
        self.assertEqual(s["location"]["verdict"],"hit")
        self.assertEqual(s["response"]["dipSource"],"submitted")
        self.assertEqual(t["resumeVersion"],self.ctx["baseVersion"])
        snapshot = self.wb.file.read_bytes(),deepcopy(t)
        query = lambda: c.query(t,7,self.ctx,self.target,self.snap,
                                 [dict(key="one",parts=[self.p])], self.folder)
        self.assertEqual(query()["duplicates"],["one"])
        self.assertEqual(snapshot,(self.wb.file.read_bytes(),t))
        with self.assertRaises(ValueError):
            c.query(t,8,self.ctx,self.target,self.snap,[],self.folder)
        self.snap["geometry"]["L2"]["copper"] = False
        self.assertEqual(query()["duplicates"],[])
        self.snap["geometry"]["L2"]["copper"] = True
        self.snap["entryHash"] = None
        self.ctx = c.context(t,7,self.target,self.snap)
        self.assertFalse(query()["duplicates"])
        self.assertEqual(query()["checks"],["补证据"])
        proof["extraChanges"] = ["move"]
        bad = deepcopy(t["memoryV1"]["locks"][lock])
        bad["readback"] = proof
        self.assertFalse(c.verified_action(bad,s,t["rounds"][0],sub,self.base))

    def test_ranking_conflicts_and_miss(self):
        t = self.t
        snap = self.snap
        def evidence(sign, verdict="hit"):
            return dict(sampleId=str(sign),baseHash=self.ctx["baseHash"],afterHash="b"*64,
                actionHash="h"*64, target=self.target, locationHash=self.ctx["locationHash"],
                topologyBefore=snap["topology"],topologyAfter=snap["topology"],
                parts=c.parts(self.p),location=dict(verdict=verdict),
                response=dict(dip=False,mainDb=-1,highDb=0,stable=True,
                              errorBeforeOhm=6,errorAfterOhm=6-sign*3))
        def query(signs):
            rows = [dict(key=str(x),parts=[dict(self.p,afterMil=x)]) for x in (9,7)]
            for row in rows:
                key = c.action(c.parts(dict(perLayer=row["parts"])),snap["layers"])
                snap["geometry"]["L2"]["clearances"][key] = ".11"
            with patch.object(c,"evidence",return_value=signs):
                return c.query(t,7,self.ctx,self.target,snap,rows,self.folder)
        self.assertEqual(query([evidence(1)])["ranked"],["7","9"])
        self.assertEqual(query([evidence(-1)])["ranked"],["9","7"])
        tradeoff = evidence(1)
        tradeoff["response"]["flatness"] = "tradeoff"
        self.assertEqual(query([tradeoff])["matches"][0]["reason"], "flatness")
        self.assertIn("核查相反响应",query([evidence(1),evidence(-1)])["checks"])
        self.assertIn("重新定位峰谷",query([evidence(1,"miss")])["checks"])
        self.assertEqual(query([dict(evidence(1),baseHash="f"*64)])["matches"],[])
        snap["geometry"]["L2"]["returnContinuous"] = False
        self.assertFalse(query([evidence(1)])["ranked"])

    def test_interrupt_before_and_after_commit(self):
        self.h.trial(afterMil=7)
        self.h.dispatch()
        b,_ = self.data(109,1.05)
        with patch.object(self.wb,"_save_records",side_effect=OSError("A")), self.assertRaises(OSError):
            auto.act(self.wb,"autoRecord",**b)
        self.assertEqual(len(self.task()["rounds"]),1)
        with patch.object(result_storage,"sweep",side_effect=OSError("B")), self.assertRaises(OSError):
            auto.act(self.wb,"autoRecord",**b)
        db = self.wb.read()
        t = db["tasks"][self.h.ident]
        s = m.sample(t,t["rounds"][-1])
        self.assertEqual(s["coverage"],"paired")
        self.assertEqual(s["location"]["verdict"],"unknown")
        self.assertTrue(all(m.read_raw(self.folder,k) for k in s["raw"].values()))
        versions = db["caseVersions"].copy()
        before = deepcopy(t)
        result_storage.recover(self.wb,db)
        result_storage.recover(self.wb,db)
        self.assertEqual(versions,self.wb.read()["caseVersions"])
        self.assertEqual(before,self.task())
        self.assertEqual(len(t["memoryV1"]["samples"]),2)
        self.assertTrue(m.releasable(self.wb,t,s["intentId"]))
        t["resumeVersion"] = "R2"
        self.assertFalse(m.releasable(self.wb,t,s["intentId"]))
        t["resumeVersion"] = "R1"
        m.raw_path(self.folder,s["raw"]["baseTdr"]).unlink()
        with self.assertRaises(ValueError):
            m.releasable(self.wb,t,s["intentId"])

    def test_observation_regrade_and_replay(self):
        h = test_scoring.ScoringTests()
        h.setUp()
        t = h.task
        t.update(id=self.h.ident, cycleId=1, roundStart=0, frozenValues=h.values,
                 projectPath=self.t["projectPath"], model="", local=False, signed="A")
        folder = self.folder
        base = (folder/"a.s4p")
        csv = (folder/"a.csv")
        csv.write_text("Time [ps],TDRZ(Diff1) [ohm]\n0,90\n10,96\n20,91\n")
        for n,(v,level) in enumerate(zip("ABC",[-14,-12,-13])):
            amp = 10**(level/20)
            base.write_text("# GHz S RI R 50\n"+"".join(
                str(freq)+" "+" ".join(f"{amp if i%5==0 else 0} 0" for i in range(16))+"\n"
                for freq in (0,10,28,32,40)))
            _,pair = round_plots._pair(base,csv,[1,2,3,4])
            row = h.add(v,level,level,flatter=n==1,**h.tdr(10-n))
            sid = m.register(self.wb,t,pair,{},"manual")
            self.assertEqual(m.register(self.wb,t,pair,{},"manual"),sid)
            with self.assertRaises(ValueError):
                m.register(self.wb,t,pair,dict(direction="different"),"manual")
        s = m.sample(t,row)
        self.assertEqual((s["baseVersion"],s["grade"]["comparedVersion"]),("B","A"))
        self.assertAlmostEqual(s["response"]["mainDb"],-1)
        self.assertAlmostEqual(s["response"]["highDb"],-1)
        scoring.annotate_reflections(t["rounds"])
        self.assertIn("变差 1.000",row["reflectionChange"])
        before = deepcopy(t["memoryV1"])
        h.change("other",主频段门限=-13)
        self.assertEqual(before,t["memoryV1"])

    def test_hints_and_abort(self):
        t = self.t
        m.locked(t,7,self.ctx,self.target,self.snap,"r")
        t["frozenHash"] = "f"*64
        m.reconcile(t)
        self.assertIsNone(m.active(t))
        t["direction"] = "原文 11mil"
        row = t["rounds"][-1]
        s = m.sample(t,row)
        s.update(verified=True, target=self.target, parts=[self.p], location=dict(verdict="miss"))
        s["response"]["dip"] = True
        row["memoryDigest"] = m.digest(s)
        hints = m.hints(t)
        self.assertEqual([x["check"] for x in hints],["核查回流","重新定位峰谷"])
        self.assertNotIn("11",json.dumps(hints,ensure_ascii=False))

    def test_legacy_one_hop(self):
        db = self.wb.read()
        t = db["tasks"][self.h.ident]
        del t["memoryV1"]
        for row in (t["rounds"][0],t["best"]):
            del row["memorySample"],row["memoryDigest"]
            row.pop("tdrFlatness", None)
        self.wb.write(db)
        self.h.trial()
        self.h.dispatch()
        self.record(105,.95)
        t = self.task()
        self.assertEqual(t["resumeVersion"],"R2")
        s = m.sample(t,t["rounds"][-1])
        self.assertEqual(s["coverage"],"legacyGap")
        self.assertIsNone(s["raw"]["baseTdr"])
        self.h.trial("R3",beforeMil=9,afterMil=8)
        self.h.dispatch()
        self.record(104,.9)
        t = self.task()
        after = m.sample(t,t["rounds"][-1])
        self.assertEqual(after["coverage"],"paired")
        self.assertEqual(after["raw"]["baseTdr"],s["raw"]["trialTdr"])
