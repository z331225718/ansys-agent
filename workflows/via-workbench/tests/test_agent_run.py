"""单案自动优化合成联测。不连接服务器、启动 AEDT 或使用真实板卡。"""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    from test_via_queue import act, fixture, Fake, Manager, config_xml, plot_fixture
    from test_ground_patch import change as patch_change
    import workflow
    import sync
    import agent_run
    import ground_patch_edb
    import local_solve


class AutoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "records"
        self.wb = workflow.Workbench(self.root)
        self.entry = self.root / "signed" / "test.aedt"
        fixture(self.entry)
        project = self.root.parent / "projects"
        project.mkdir()
        s = act(self.wb, "new", name="合成", project="测试", projectPath=str(project),
                refdes="J1", interface="BGA", p="TEST_P", n="TEST_N", route="L7", pins="A1,A2",
                design="Test", model=str(self.entry), version="R1", reviewed=True, evidence="合成测试签收")
        self.ident = s["task"]["id"]
        self.client = Fake()
        self.config = self.root / "jobqueue.local.json"
        self.config.write_text(json.dumps(dict(server=self.client.server, allowReal=True)))
        self.manager = Manager(self.root, client=self.client)
        self.freeze()

    def freeze(self, limit=-20, budget=4):
        data = base64.b64encode(config_xml(limit_db=limit, max_trials=budget)).decode()
        upload = act(self.wb, "upload", filename="config.xml", data=data)
        act(self.wb, "freeze", hash=upload["config"]["hash"])

    def info(self):
        return sync.summary(self.wb.state())

    def event(self, queue=True):
        plan = self.wb.state()["baselinePlan"]
        self.assertTrue(plan["available"])
        draft = plan["queuePrompt" if queue else "prompt"]
        event = json.JSONDecoder().raw_decode(draft[draft.index('{"action"'):])[0]
        return dict(event, design="Test", setup="Setup1", sweep="Sweep")

    def start(self, queue=True):
        return self.wb.act(self.event(queue))

    def dispatch(self):
        info = self.info()
        ticket = info["intent"]["intentId"]
        self.assertEqual(info["autoNext"]["argv"][-1], ticket)
        run = self.manager.baseline
        self.assertEqual(run(self.ident, ticket)["state"], "PREPARED")
        self.assertEqual(run(self.ident, ticket, dispatch=True)["state"], "QUEUED")
        count = len(self.client.jobs)
        self.assertEqual(run(self.ident, ticket, dispatch=True)["state"], "QUEUED")
        self.assertEqual(len(self.client.jobs), count)
        self.client.jobs[count]["status"] = "SUCCEEDED"
        self.assertTrue(run(self.ident, ticket)["fetched"])
        self.assertEqual(self.info()["autoNext"]["action"], "check")

    def measurements(self, scale=1):
        info = self.info()
        pending = info["submission"]
        folder = Path(info["autoNext"]["measurements"])
        folder.mkdir(parents=True, exist_ok=True)
        plots = plot_fixture.inputs()
        s4p = base64.b64decode(plots["s4p"]).decode()
        if scale != 1:
            lines = s4p.splitlines()
            for i in range(1, len(lines)):
                row = lines[i].split()
                col = [1, 2, 4, 6][(i-1) % 4]
                row[col] = str(float(row[col]) * scale)
                lines[i] = " ".join(row)
            s4p = "\n".join(lines) + "\n"
        (folder / "channel.s4p").write_text(s4p, encoding="ascii")
        (folder / "Diff1_TDR.csv").write_bytes(base64.b64decode(plots["tdr"]))
        return dict(autoRunId=info["automation"]["runId"], intentId=pending["intentId"], jobId=pending["jobId"],
                    verified=True, converged=True, dip=False, evidence="合成收敛回执", result="合成观察窗已核实",
                    direction="核对回流", tdrWindowPs=[10, 80], plotInputs=dict(folder=folder.name, ports=plots["ports"]))

    def trial(self, version="R2", **override):
        next_step = self.info()["autoNext"]
        entry = Path(next_step["candidates"]) / version / "variant.aedt"
        fixture(entry)
        (entry.with_suffix(".aedb") / "edb.def").write_bytes(version.encode())
        args = dict(autoRunId=next_step["autoRunId"], baseVersion=next_step["baseVersion"], version=version,
                    entry=str(entry), direction="调整开窗", preview="合成净距", detail="合成回读",
                    kind="antiPad", layer="L2", beforeMil=8, afterMil=9, limitMil=10, gapMil=4,
                    netChanged=True, validated=True, readback="合成回读与校验")
        if "perLayer" in override:
            for key in ("layer", "beforeMil", "afterMil", "limitMil", "gapMil"):
                del args[key]
        return act(self.wb, "autoTrial", **dict(args, **override))

    def test_ground_patch_requires_base_trace_in_route_window_and_costs_one_round(self):
        self.assertIn("参考地变远", self.wb.state()["baselinePlan"]["prompt"])
        self.start()
        self.dispatch()
        data = self.measurements()
        path = Path(self.info()["autoNext"]["measurements"]) / "Diff1_TDR.csv"
        path.write_text(path.read_text().replace("40,94", "40,98"))
        state = act(self.wb, "autoRecord", **data)
        self.assertEqual(state["autoNext"]["groundPatch"]["peaksPsOhm"], [[40, 98]])
        self.assertIn("memoryHints", state["autoNext"])
        status = self.info()
        status["autoNext"]["groundPatch"]["peaksPsOhm"] = [[100, 120]]
        proposal = dict(patch_change(), baseVersion="R1", version="R2")
        with patch.object(ground_patch_edb.board_native, "_open") as op, \
                patch.object(ground_patch_edb, "_check_design"), patch.object(ground_patch_edb, "_inspect"):
            with self.assertRaisesRegex(ValueError, "峰值"):
                ground_patch_edb.candidate(status, dict(proposal, routePeakOhm=99))
            op.assert_not_called()
            self.assertEqual(len(ground_patch_edb.candidate(status, proposal)["preview"]), 2)
            op.assert_called_once_with(self.entry.with_suffix(".aedb"), readonly=True)
        before = self.wb.read()
        for index, changes in enumerate((dict(routeWindowPs=[60, 80]), dict(routePeakOhm=99),
                                         dict(routeWindowPs=[-200, 40]), dict(cause="viaBarrel"))):
            with self.assertRaises(ValueError):
                self.trial(f"rejected{index}", **dict(patch_change(), **changes))
            self.assertEqual(self.wb.read(), before)
        self.trial(**patch_change())
        info = self.info()
        self.assertEqual(info["intent"]["adjustment"]["routePeakPs"], 40)
        self.assertIn("L06_GND · GND 补铜", info["trialContext"]["geometry"])
        self.dispatch()
        source = act(self.wb, "autoRecord", **self.measurements(.5))["task"]
        self.assertEqual((source["used"], source["best"]["version"]), (1, "R2"))
        task = self.wb.read()["tasks"][self.ident]
        sample = task["memoryV1"]["samples"][task["rounds"][-1]["memorySample"]]
        self.assertTrue(sample["joint"])
        self.assertEqual([(p["kind"], p["layer"]) for p in sample["parts"]],
                         [("groundPatch", "L06_GND"), ("groundPatch", "L8")])
        self.assertEqual(sample["coverage"], "paired")
        self.assertFalse(sample["verified"])
        self.assertIsNone(sample["actionHash"])
        self.assertNotIn("memoryV1", source)
        source.update(boardId="same", sourceSha256="a"*64)
        target = dict(source, id="d"*14, route="L9")
        refs = agent_run._references(target, {source["id"]: source})
        self.assertEqual(refs[0]["adjustments"], [])

    def test_in_band_peak_requires_real_focus_and_evidence(self):
        self.start()
        self.dispatch()
        state = act(self.wb, "autoRecord", **self.measurements())
        self.assertTrue(state["autoNext"]["groundPatch"]["available"])
        targets = state["autoNext"]["tdrPlan"]["targets"]
        valley = next(x for x in targets if x["feature"] == "valley")
        peak = next(x for x in targets if x["feature"] == "peak")
        self.assertEqual((peak["timePs"], peak["ohm"], peak["outside"]), (40, 94, False))
        with self.assertRaisesRegex(ValueError, "高阻"):
            self.trial(**patch_change())
        with self.assertRaisesRegex(ValueError, "动作与压峰"):
            self.trial("wrong", tdrFocus=peak["key"])
        with self.assertRaisesRegex(ValueError, "局部高峰"):
            self.trial("wrong_patch", **dict(patch_change(), routePeakOhm=94, tdrFocus=valley["key"]))
        proposal = dict(patch_change(), baseVersion="R1", version="correct", routePeakOhm=94, tdrFocus=peak["key"])
        with patch.object(ground_patch_edb.board_native,"_open") as opened, \
                patch.object(ground_patch_edb,"_check_design"), patch.object(ground_patch_edb,"_inspect"):
            self.assertEqual(len(ground_patch_edb.candidate(self.info(),proposal)["preview"]),2)
            opened.assert_called_once_with(self.entry.with_suffix(".aedb"),readonly=True)
        self.trial("correct", **dict(patch_change(), routePeakOhm=94, tdrFocus=peak["key"]))
        self.assertEqual(self.info()["intent"]["adjustment"]["tdrFocus"]["feature"], "peak")

    def test_existing_native_round_uses_originals_without_writing_on_status(self):
        self.start()
        self.dispatch()
        act(self.wb, "autoRecord", **self.measurements())
        db = self.wb.read()
        row = db["tasks"][self.ident]["rounds"][0]
        targets = row.pop("tdrFlatness")["targets"]
        self.wb.write(db)
        before = self.wb.file.read_bytes()
        self.assertEqual(self.info()["autoNext"]["tdrPlan"]["targets"],targets)
        self.assertEqual(before,self.wb.file.read_bytes())
        self.trial(tdrFocus=targets[0]["key"])
        self.assertEqual(self.info()["intent"]["adjustment"]["tdrFocus"]["aim"],"抬谷")

    def test_return_loss_keeps_winner_even_when_tdr_misses_peak(self):
        def record(height, depth, scale):
            b = self.measurements(scale)
            path = Path(self.info()["autoNext"]["measurements"]) / "Diff1_TDR.csv"
            path.write_text("Time [ps],TDRZ(Diff1) [ohm]\n" + "".join(
                f"{x},{90+height*max(0,1-abs(x-30)/8)-depth*max(0,1-abs(x-60)/8)}\n"
                for x in range(101)), encoding="ascii")
            return act(self.wb, "autoRecord", tdrNoiseOhm=.05, tdrResolutionPs=1, **b)

        self.start()
        self.dispatch()
        a = record(4,3,1)["autoNext"]["tdrPlan"]
        self.assertEqual(a["targets"][0]["aim"], "压峰")
        with self.assertRaisesRegex(ValueError,"首要目标"):
            self.trial("wrong")
        self.trial(afterMil=7,tdrFocus=a["targets"][0]["key"])
        self.dispatch()
        b = record(4,1,.95)
        response = b["autoNext"]["tdrPlan"]["lastTrial"]
        self.assertEqual(b["task"]["best"]["version"],"R2")
        self.assertEqual((response["code"],response["maxChangePs"],response["gainOhm"]),("miss",60,0))
        self.assertFalse(response["canExtrapolate"])
        updated = self.info()["autoNext"]["tdrPlan"]
        self.assertEqual(updated["version"],"R2")
        self.trial("R3",layer="L3",afterMil=7,tdrFocus=updated["targets"][0]["key"])
        self.dispatch()
        c = record(2,1,1.2)
        self.assertEqual(c["task"]["best"]["version"],"R2")
        check = c["task"]["rounds"][-1]["tdrFlatness"]["response"]
        self.assertEqual((check["code"],check["gainOhm"]),("improved",2))
        self.assertFalse(check["canExtrapolate"])
        self.assertEqual(c["tdrPlan"]["version"],c["task"]["resumeVersion"])

    def test_entry_priority_and_two_layer_trial_follow_the_winner_across_routes(self):
        for key in ("prompt", "queuePrompt"):
            self.assertIn("BGA/Bump 入口低阻", self.wb.state()["baselinePlan"][key])
        self.start()
        self.dispatch()
        state = act(self.wb, "autoRecord", **self.measurements())
        hint = state["autoNext"]["detail"]
        for phrase in ("GND 过孔铜外缘", "正下相邻层", "零点几 dB", "perLayer"):
            self.assertIn(phrase, hint)
        parts = [dict(layer="L02", beforeMil=8, proposedMil=10.625, afterMil=10.5, limitMil=10.625, gapMil=4.2,
                      readback="L02 已回读", netChanged=True, validated=True),
                 dict(layer="L03", beforeMil=8, afterMil=12, limitMil=12, gapMil=4.2,
                      readback="L03 已回读", netChanged=True, validated=True)]
        self.trial(perLayer=parts)
        self.dispatch()
        source = act(self.wb, "autoRecord", **self.measurements(.5))["task"]
        self.assertEqual((source["used"], len(self.client.jobs)), (1, 2))
        task = self.wb.read()["tasks"][self.ident]
        sample = task["memoryV1"]["samples"][task["rounds"][-1]["memorySample"]]
        self.assertTrue(sample["joint"])
        self.assertEqual(len(sample["parts"]), 2)
        self.assertFalse(any("response" in p for p in sample["parts"]))
        source.update(boardId="same", sourceSha256="a"*64)
        target = dict(source, id="d"*14, route="L9")
        refs = agent_run._references(target, {source["id"]: source})
        self.assertEqual([(x["layer"], x["afterMil"], x["proposedMil"]) for x in refs[0]["adjustments"]],
                         [("L02", 10.5, 10.625), ("L03", 12.0, 12)])
        # 历史记录（无 quantizationStep）中的原始 10.625 与 proposedMil 绝不能被 _best_reference 重新量化覆盖
        legacy_source = json.loads(json.dumps(source))
        legacy_parts = legacy_source["rounds"][-1]["submission"]["adjustment"]["perLayer"]
        for lp in legacy_parts:
            lp.pop("quantizationStep", None)
        legacy_parts[0]["afterMil"] = 10.625
        legacy_parts[0]["proposedMil"] = 10.625
        legacy_ref = agent_run._best_reference(target, legacy_source)
        self.assertEqual([(x["layer"], x["afterMil"], x["proposedMil"]) for x in legacy_ref["adjustments"]],
                         [("L02", 10.625, 10.625), ("L03", 12, 12)])

    def test_legacy_active_job_survives_upgrade_and_next_trial_is_quantized(self):
        self.start()
        self.dispatch()
        db = self.wb.read()
        task = db["tasks"][self.ident]
        for field in ("policy", "frozenValues"):
            task[field].update({"Anti-pad 半径步长": 1, "NFP 直径步长": .5})
        self.wb.write(db)
        self.wb = workflow.Workbench(self.root)
        info = self.info()
        for key in ("submission", "frozen", "frozenHash", "used"):
            self.assertEqual(info[key], task[key])
        self.assertFalse(any("步长" in k for k in info["frozenValues"]))
        self.assertFalse(any("步长" in k for k in self.wb.read()["tasks"][self.ident]["policy"]))
        s = act(self.wb, "autoRecord", **self.measurements())
        detail = s["autoNext"]["detail"]
        for phrase in ("0.5 mil", "0.01 mm", "ROUND_FLOOR", "ROUND_CEILING", "proposedMil"):
            self.assertIn(phrase, detail)
        self.assertNotIn("无固定步长", detail)
        with self.assertRaisesRegex(ValueError, "尺寸无变化"):
            self.trial("Rnoop", proposedMil=8.0375, afterMil=8.0)
        self.trial(proposedMil=8.375, afterMil=8.5)
        adj = self.info()["intent"]["adjustment"]
        self.assertEqual((adj["proposedMil"], adj["afterMil"]), (8.375, 8.5))
        self.assertTrue(adj["quantized"])
        # 8.5 mil * 0.0254 = 0.2159 mm
        self.assertEqual(adj["geometrySignature"], "antiPad:l2=0.2159mm:b0")
        self.dispatch()
        s = act(self.wb, "autoRecord", **self.measurements(.5))
        self.assertEqual((s["task"]["phase"], s["task"]["used"], len(self.client.jobs)), (5, 1, 2))

    def test_baseline_trial_archive_without_manual_events(self):
        self.assertIn("负差为改善", self.wb.state()["baselinePlan"]["prompt"])
        self.assertIn("越小越好", self.wb.state()["baselinePlan"]["queuePrompt"])
        s = self.start()
        self.assertIn("越负越好", s["autoNext"]["detail"])
        self.assertEqual(s["task"]["intent"]["number"], 0)
        self.assertEqual(s["task"]["used"], 0)
        self.dispatch()
        s = act(self.wb, "autoRecord", **self.measurements(), main=-99, high=-99)
        self.assertEqual(s["task"]["phase"], 4)
        self.assertGreater(s["task"]["best"]["main"], -20)
        self.assertEqual(s["autoNext"]["baseEntry"], str(self.entry))
        self.assertEqual(s["task"]["used"], 0)
        self.trial()
        self.dispatch()
        s = act(self.wb, "autoRecord", **self.measurements(.5))
        self.assertEqual(s["dag"]["status"], "archived")
        self.assertEqual(s["autoNext"]["action"], "done")
        t = s["task"]
        self.assertEqual((t["phase"], t["used"], t["automation"]["archive"]["version"]), (5, 1, "R2"))
        self.assertEqual(len(self.client.jobs), 2)
        self.assertEqual([r["number"] for r in t["rounds"]], [0, 1])
        info = self.info()
        self.assertIn("负差为改善", info["reflectionRule"])
        self.assertIn("主段改善", info["rounds"][-1]["reflectionChange"])
        self.assertNotIn("reflectionChange", self.wb.read()["tasks"][self.ident]["rounds"][-1])
        for r in t["rounds"]:
            self.assertTrue((self.root / "round-plots" / (r["plotHash"]+".json")).is_file())

    def test_local_auto_baseline_then_candidate_keeps_only_best_copy_results_and_both_plots(self):
        def solve(entry, row, mark, recheck):
            recheck()
            mark(desktopPid=123456789, step="合成求解")
            entry.write_bytes(b"saved solved copy")
            result = entry.with_suffix(".aedtresults")
            (result / "nested").mkdir(parents=True)
            (result / "data").write_bytes(b"synthetic")

        def dispatch():
            ticket = self.info()["intent"]["intentId"]
            args = self.wb, self.ident, ticket
            self.assertEqual(local_solve.run(*args, dispatch=True)["state"], "RUNNING")
            self.assertEqual(local_solve._worker(*args), 0)
            return ticket

        with patch.object(local_solve, "_spawn", return_value=os.getpid()) as spawn, \
             patch.object(local_solve, "_native", side_effect=solve), \
             patch.object(local_solve.capacity, "running", side_effect=lambda pid: pid == os.getpid()):
            self.start(queue=False)
            baseline = dispatch()
            state = act(self.wb, "autoRecord", **self.measurements())
            self.assertEqual(state["resultStorage"][baseline]["state"], "kept")
            self.assertEqual(state["task"]["used"], 0)
            self.trial()
            trial = dispatch()
            import result_storage
            import memory_v1
            data = self.measurements(.5)
            with patch.object(self.wb, "_save_records", side_effect=OSError("A")), self.assertRaises(OSError):
                act(self.wb, "autoRecord", **data)
            with patch.object(result_storage, "sweep", side_effect=OSError("B")), self.assertRaises(OSError):
                act(self.wb, "autoRecord", **data)
            db = self.wb.read()
            task = db["tasks"][self.ident]
            self.assertEqual(len(task["memoryV1"]["samples"]), 2)
            pair = memory_v1.sample(task, task["rounds"][-1])
            self.assertEqual(pair["coverage"], "paired")
            self.assertEqual(db["localStorage"][baseline]["storage"]["state"], "kept")
            result_storage.sweep(self.wb, db)
            self.assertEqual(self.wb.read()["caseVersions"], db["caseVersions"])
            for key in pair["raw"].values():
                self.assertTrue(memory_v1.read_raw(self.wb.locations(task)[0], key))
            state = self.wb.state()
            self.assertEqual(spawn.call_count, 2)
        self.assertFalse(self.client.jobs)
        self.assertEqual(state["dag"]["status"], "archived")
        self.assertEqual(state["task"]["automation"]["archive"]["version"], "R2")
        self.assertEqual(state["resultStorage"][baseline]["state"], "removed")
        self.assertEqual(state["resultStorage"][trial]["state"], "kept")
        self.assertEqual(set(state["roundPlots"]), {baseline, trial})
        for row in state["task"]["rounds"]:
            entry = Path(row["solveEntry"])
            self.assertTrue(entry.is_file() and Path(row["entry"]).is_file())
            self.assertEqual(entry.with_suffix(".aedtresults").exists(), row["version"] == "R2")

    def test_successful_baseline_needs_zero_trials(self):
        self.start()
        self.dispatch()
        t = act(self.wb, "autoRecord", **self.measurements(.5))["task"]
        self.assertEqual((t["phase"], t["used"], t["best"]["version"]), (5, 0, "R1"))

    def test_pause_and_manual_revoke(self):
        s = self.start(False)
        t = s["task"]
        self.assertIn("local_solve.py", str(self.info()["autoNext"]["argv"]))
        with self.assertRaises(ValueError):
            act(self.wb, "submit", intentId=t["intent"]["intentId"], version="R1", jobId="fake", detail="合成")
        act(self.wb, "pause")
        self.assertEqual(self.info()["autoNext"]["action"], "stop")
        act(self.wb, "resume")
        self.assertEqual(self.info()["intent"], t["intent"])
        act(self.wb, "manual")
        act(self.wb, "resume", detail="人工复核")
        self.assertNotIn("autoNext", self.info())
        with self.assertRaises(ValueError):
            act(self.wb, "autoRecord", autoRunId=t["automation"]["runId"])
        act(self.wb, "abort", notSubmitted=True, detail="未提交")
        self.assertEqual(self.wb.state()["baselinePlan"]["kind"], "start")

    def test_source_config_and_wrong_run_block(self):
        event = self.event()
        with self.assertRaises(ValueError):
            self.wb.act(dict(event, signed="other"))
        self.config.write_text(json.dumps(dict(server=self.client.server, queue="high", allowReal=True)))
        with self.assertRaises(ValueError):
            self.wb.act(event)
        self.start()
        with self.assertRaises(ValueError):
            act(self.wb, "autoRecord", autoRunId="old")
        self.dispatch()
        data = self.measurements()
        self.entry.write_text("changed")
        with self.assertRaisesRegex(ValueError, "签收工程"):
            act(self.wb, "autoRecord", **data)
        self.assertFalse(self.info()["rounds"])

    def test_missing_or_reused_data_does_not_score_or_retry(self):
        self.start()
        self.dispatch()
        data = self.measurements()
        for change in (dict(jobId="wrong"), dict(converged=False), dict(dip=True), dict(verified=False)):
            with self.assertRaises(ValueError):
                act(self.wb, "autoRecord", **dict(data, **change))
        act(self.wb, "autoRecord", **data)
        with self.assertRaises(ValueError):
            act(self.wb, "autoRecord", **data)
        with self.assertRaises(ValueError):
            self.trial("Rbad", validated=False)
        self.trial()
        self.dispatch()
        with self.assertRaisesRegex(ValueError, "相同"):
            act(self.wb, "autoRecord", **self.measurements())
        with self.assertRaisesRegex(ValueError, "观察窗"):
            act(self.wb, "autoRecord", **dict(self.measurements(.7), tdrWindowPs=[20, 80]))
        self.assertEqual(self.info()["used"], 1)
        self.assertEqual(len(self.client.jobs), 2)
        self.assertEqual(self.info()["best"], "R1")

    def test_budget_archives_best_without_claiming_target(self):
        self.freeze(budget=3)
        self.start()
        for i in range(4):
            if i:
                self.trial("V"+str(i))
            self.dispatch()
            t = act(self.wb, "autoRecord", **self.measurements([1, .9, 1.2, 1.3][i]))["task"]
        self.assertEqual((t["phase"], t["best"]["version"], t["used"]), (5, "V1", 3))
        self.assertIn("未达标", t["automation"]["archive"]["result"])

    def test_existing_baseline_is_never_resubmitted(self):
        act(self.wb, "record", version="R1", verified=True, main=-15, mainFreq=20, high=-9, highFreq=33,
            result="合成基线", direction="复核回流", evidence="合成结果", plotInputs=plot_fixture.inputs())
        s = self.start()
        self.assertEqual(s["autoNext"]["action"], "autoTrial")
        self.assertEqual(s["task"]["attempts"], [])
        s = act(self.wb, "autoFinish", autoRunId=s["task"]["automation"]["runId"], reason="limit",
                evidence="合成间距已达上限", detail="无可用候选")
        self.assertEqual(s["task"]["phase"], 5)
        self.assertEqual(len(self.client.jobs), 0)

    def test_same_board_trial_only_exposes_best_lineage_without_switching_tasks(self):
        self.start()
        self.dispatch()
        act(self.wb, "autoRecord", **self.measurements())
        for version, layer, scale in (("V1", "L1", .9), ("discard", "L4", 1.3),
                                      ("V3", "L2", .85), ("V4", "L1", .5)):
            changes = {"beforeMil": 9, "afterMil": 10} if version == "V4" else {}
            self.trial(version, layer=layer, readback="源工程内部备注", **changes)
            self.dispatch()
            act(self.wb, "autoRecord", **self.measurements(scale))
        origin = self.ident
        s = act(self.wb, "new", name="目标", project="测试", projectPath=str(self.root.parent / "projects"),
                refdes="J1", interface="BGA", p="P2", n="N2", route="L9", pins="B1,B2",
                design="Test", model=str(self.entry), version="R1", reviewed=True, evidence="合成测试签收")
        self.ident = s["task"]["id"]
        self.freeze()
        db = self.wb.read()
        db["boardId"] = "same"
        for task in db["tasks"].values():
            task.update(boardId="same", sourceSha256="a"*64)
        self.wb.write(db)
        self.assertNotIn("references", self.start()["autoNext"])
        self.dispatch()
        self.assertNotIn("references", self.info()["autoNext"])
        act(self.wb, "autoRecord", **self.measurements())
        before = self.wb.read()
        info = self.info()
        nxt = info["autoNext"]
        self.assertEqual((info["id"], nxt["action"], nxt["baseVersion"]), (self.ident, "autoTrial", "R1"))
        self.assertIn("孔中心距", nxt["referenceHint"])
        self.assertEqual(nxt["references"], [dict(
            id=origin, version="V4", route="L7", mainOK=True, highOK=True,
            taskFolder="合成", modelRef="candidates/V4/variant.aedt", entryHash=before["tasks"][origin]["best"]["entryHash"],
            adjustments=[dict(layer="L1", kind="antiPad", afterMil=10.0, bridge=False, proposedMil=10, unit="mil"),
                         dict(layer="L2", kind="antiPad", afterMil=9.0, bridge=False, proposedMil=9, unit="mil")])])
        scoped = self.wb.act(dict(action="caseSummary", id=self.ident))
        self.assertNotIn(origin, json.dumps(scoped))
        self.assertNotIn("autoNext", scoped)
        self.assertEqual(self.wb.read(), before)
        self.assertEqual(len(self.client.jobs), 6)

    def test_reference_scope_malformed_history_and_external_paths(self):
        self.start()
        self.dispatch()
        act(self.wb, "autoRecord", **self.measurements())
        self.assertIn("padDiameterMil", self.info()["autoNext"]["detail"])
        before = self.wb.read()
        for version, original, fields in (("missing", 0, {}), ("small", 0, {"padDiameterMil": 9.5}),
                                          ("shrink", 10, {"padDiameterMil": 9.5}),
                                          ("invalid", 0, {"padDiameterMil": True})):
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "功能 Pad 外径"):
                self.trial(version, kind="nfp", beforeMil=original, afterMil=9, **fields)
            self.assertEqual(before, self.wb.read())
        peak = next(f for f in self.info()["autoNext"]["tdrPlan"]["targets"] if f["feature"] == "peak")
        self.trial(kind="nfp", beforeMil=0, afterMil=9, padDiameterMil=9, tdrFocus=peak["key"])
        self.assertEqual(self.info()["intent"]["adjustment"]["padDiameterMil"], 9)
        self.dispatch()
        source = act(self.wb, "autoRecord", **self.measurements(.5))["task"]
        source.update(boardId="same", sourceSha256="a"*64)
        target = dict(source, id="d"*14, route="L9")
        def lookup(**override):
            return agent_run._references(target, {source["id"]: dict(source, **override)})
        self.assertEqual(lookup()[0]["adjustments"][0]["kind"], "nfp")
        for change in (dict(boardId="other"), dict(sourceSha256="b"*64), dict(sourceSha256=""),
                       dict(project="different"), dict(refdes="J2"), dict(interface="Bump"),
                       dict(phase=4), dict(signed=""), dict(route="l09"), dict(cycleId=2), dict(roundStart=1),
                       dict(best=dict(source["best"], verified=False)), dict(best=dict(source["best"], dip=True)),
                       dict(rounds=[source["rounds"][0], dict(source["best"], baseVersion="broken")])):
            with self.subTest(change=list(change)):
                self.assertEqual(lookup(**change), [])
        self.assertNotIn("modelRef", lookup(projectPath="external")[0])
        target["modelInputs"] = dict(component=dict(kind="bga"))
        self.assertEqual(lookup(modelInputs=dict(component=dict(kind="bump"))), [])
        sub = source["rounds"][-1]["submission"]
        sub["queueMode"] = "mock"
        self.assertEqual(lookup(), [])
        sub["queueMode"] = "real"
        source["rounds"][-1]["entry"] = str(self.entry)
        self.assertNotIn("modelRef", lookup()[0])
        source["rounds"][-1]["submission"]["adjustment"]["layer"] = "../private"
        self.assertEqual(lookup(), [])

    def test_baseline_reference_only_in_own_modeling_folder_with_paired_hashes(self):
        db = self.wb.read()
        t = db["tasks"][self.ident]
        batch = "abcdef123456"
        entry = self.wb.locations(t)[0] / "modeling" / batch / "Initial.aedt"
        fixture(entry)
        t.update(model=str(entry), version="Build-" + batch, signed="Build-" + batch)
        self.wb.write(db)
        self.start()
        self.dispatch()
        source = act(self.wb, "autoRecord", **self.measurements(.5))["task"]
        source.update(boardId="same", sourceSha256="a"*64)
        target = dict(source, id="d"*14, route="L9")
        def lookup():
            return agent_run._references(target, {source["id"]: source})
        with patch.object(agent_run, "digest", side_effect=AssertionError("不得访问参考工程")):
            ref, = lookup()
        self.assertEqual(ref["modelRef"], "modeling/" + batch + "/Initial.aedt")
        self.assertEqual(ref["adjustments"], [])
        row = source["rounds"][0]
        row["entryHash"] = row["submission"]["entryHash"] = {"Initial.aedt": "a"*64}
        self.assertEqual(lookup(), [])
