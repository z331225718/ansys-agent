"""用临时项目演练建模输入、原生回读登记与审模交接，不启动 AEDT。"""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    for name in ("workflow", "configs", "dag", "sync", "scoring", "model_inputs"):
        sys.modules.pop(name, None)
    import plot_fixture
    import workflow
    import sync


STACKUP = b'<Control><Stackup><Layers><Layer Name="L1" Type="conductor"/></Layers></Stackup></Control>'
GROUPS = ("cut", "stackup", "drill", "copper", "component", "trace", "setup")


def upload(raw=STACKUP, filename="layers.xml"):
    return dict(filename=filename, data=base64.b64encode(raw).decode("ascii"))


def inputs(**groups):
    root = ET.Element("viaModel", version="1")
    for key, fields in groups.items():
        ET.SubElement(root, key, fields)
    return upload(ET.tostring(root, encoding="utf-8"), "model-inputs.xml")


class ModelFlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.project = base / "测试项目"
        self.wb = workflow.Workbench(base / "工作台")
        self.new("近端")
        self.local = self.project / "local.aedb"
        self.local.mkdir()
        (self.local / "edb.def").write_bytes(b"local fixture")
        self.cut = dict(model=str(self.local))

    def act(self, action, **fields):
        db = self.wb.read()
        body = dict(action=action, id=db["current"], revision=db["revision"])
        return self.wb.act({**body, **fields})

    def new(self, name):
        return self.act("new", project="项目", projectPath=str(self.project),
                        name=name, refdes="U1", interface="BGA", p="TX_P", n="TX_N")

    def reject(self, action, **fields):
        before = self.wb.read()
        with self.assertRaises(ValueError):
            self.act(action, **fields)
        self.assertEqual(self.wb.read(), before)

    def step(self, detail, **fields):
        current = self.wb.state()["task"]
        return self.act("step", detail=detail, modelInputHash=current["modelInputHash"], **fields)

    def complete_inputs(self):
        state = self.act("modelImport", **inputs(
            cut=self.cut, stackup=dict(file="layers.xml"),
            drill=dict(signalMm="0.22", groundMm="0.26", backdrill="none"),
            copper=dict(mode="keep"),
            component=dict(kind="bga", d1Um="250", dmaxUm="330", heightUm="260", reference="GND"),
            trace=dict(mode="existing", impedanceOhm="95", reference="L2", trim="keep"),
            setup=dict(mode="existing", setupName="Setup1", sweepName="Sweep1")))
        self.assertEqual(state["modelPlan"]["nextKey"], "stackup")
        return self.act("stackupUpload", **upload())

    def test_default_setup_in_new_task_and_legacy_xml_without_disk_migration(self):
        state = self.wb.state()
        self.assertEqual(state["task"]["modelInputs"]["setup"]["mode"], "serdes112g")
        self.assertIn("112G SerDes", sync.summary(state)["configHint"])
        self.assertFalse(Path(state["modelPlan"]["xmlPath"]).exists())
        self.complete_inputs()
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        del task["modelInputs"]["setup"]
        xml = Path(state["modelPlan"]["xmlPath"])
        old = workflow.model_inputs._xml(task["modelInputs"], False).encode()
        xml.write_bytes(old)
        task["modelInputsSha256"] = hashlib.sha256(old).hexdigest()
        self.wb.write(db)
        before = self.wb.file.read_bytes()
        restored = self.wb.state()
        info = sync.summary(restored)
        self.assertEqual(info["modelInputs"]["setup"]["mode"], "serdes112g")
        self.assertTrue(info["modelPlan"]["ready"])
        self.assertNotEqual(info["modelInputHash"], task["modelInputHash"])
        self.assertEqual(self.wb.file.read_bytes(), before)
        self.assertEqual(xml.read_bytes(), old)
        self.reject("step", detail="旧参数回读", modelInputHash=task["modelInputHash"])
        self.assertEqual(self.step("局部模型回读")["task"]["steps"], ["局部模型回读"])

    def test_partial_import_merges_attributes_and_persists_without_progress(self):
        initial = self.wb.state()["modelPlan"]
        self.assertEqual(initial["nextKey"], "cut")
        self.assertEqual(ET.fromstring(initial["template"]).tag, "viaModel")
        partial = self.act("modelInputs", key="drill", values=dict(signalMm="0.21"))
        self.assertTrue(partial["modelPlan"]["issues"]["drill"])
        state = self.act("modelImport", **inputs(cut=self.cut, drill=dict(groundMm="0.25", backdrill="none")))
        task, plan = state["task"], state["modelPlan"]
        self.assertEqual(task["steps"], [])
        self.assertFalse(plan["ready"])
        self.assertEqual(plan["nextKey"], "stackup")
        self.assertIn("drill", plan["readyKeys"])
        self.assertEqual(task["modelInputs"]["drill"]["signalMm"], "0.21")
        xml = Path(plan["xmlPath"])
        self.assertEqual(xml.name, "model-inputs.xml")
        self.assertTrue(xml.is_relative_to(Path(task["directory"])))
        for root in (ET.parse(xml).getroot(), ET.fromstring(plan["xml"])):
            self.assertEqual((root.tag, root.get("version")), ("viaModel", "1"))
            self.assertEqual(root.find("drill").get("groundMm"), "0.25")
            self.assertEqual(root.find("cut").get("model"), str(self.local))
        restored = workflow.Workbench(self.wb.root).state()
        self.assertEqual(restored["task"]["modelInputs"], task["modelInputs"])
        self.assertEqual(restored["task"]["modelInputHash"], task["modelInputHash"])
        self.assertEqual(restored["modelPlan"]["nextKey"], "stackup")

    def test_current_group_and_hash_required_but_future_groups_can_wait(self):
        first = self.act("modelInputs", key="cut", values=self.cut)
        stale = first["task"]["modelInputHash"]
        self.assertTrue(stale)
        self.reject("step", detail="缺少本次输入摘要")
        current = self.act("modelInputs", key="cut", values=dict(self.cut, route="L3"))
        self.assertNotEqual(current["task"]["modelInputHash"], stale)
        self.reject("step", detail="旧输入回执", modelInputHash=stale)
        state = self.step("合成回读：局部工程引脚核对")
        self.assertEqual(len(state["task"]["steps"]), 1)
        self.assertEqual((state["task"]["model"], state["task"]["route"]), (str(self.local), "L3"))
        self.assertEqual(state["task"]["history"][-1]["modelInputHash"], current["task"]["modelInputHash"])
        self.reject("step", detail="叠层尚无文件", modelInputHash=state["task"]["modelInputHash"])
        self.reject("modelInputs", key="cut", values=dict(self.cut, route="L5"))
        self.reject("modelImport", **inputs(cut=dict(route="L5")))

    def test_external_xml_edit_requires_reimport_before_recording_results(self):
        state = self.complete_inputs()
        xml = Path(state["modelPlan"]["xmlPath"])
        edited = xml.read_bytes().replace(b'Sweep1', b'Sweep2')
        xml.write_bytes(edited)
        self.assertFalse(self.wb.state()["modelPlan"]["ready"])
        self.reject("step", detail="配置已改动", modelInputHash=state["task"]["modelInputHash"])
        self.reject("modelInputs", key="copper", values=dict(mode="inspect"))
        self.assertEqual(xml.read_bytes(), edited)
        restored = self.act("modelImport", **upload(edited, xml.name))
        self.assertTrue(restored["modelPlan"]["ready"])
        self.assertEqual(restored["task"]["modelInputs"]["setup"]["sweepName"], "Sweep2")
        self.assertEqual(restored["task"]["steps"], [])

    def board_target(self, refdes="U1", interface="BGA"):
        db = self.wb.read()
        pins = {net: [dict(refdes=refdes, pin=number, x=x, y=1, layer="L1")]
                for net, number, x in (("TX_P", "A1", 1), ("TX_N", "A2", 2),
                                       ("RX_P", "B1", 1.5), ("RX_N", "B2", 2.5))}
        raw = json.dumps(dict(nets=pins, layers=["L1"], design="fixture", bounds=[0, 0, 5, 5])).encode()
        job = self.project / "boards" / "b1" / "import1"
        job.mkdir(parents=True)
        (job / "index.json").write_bytes(raw)
        db["boards"]["b1"] = dict(id="b1", project="项目", projectPath=str(self.project), name="板",
                                  filename="fixture.brd", sha256="a" * 64, status="ready", size=1,
                                  aedb=str(job / "board.aedb"), aedbSha256="b" * 64,
                                  jobId=job.name, indexSha256=hashlib.sha256(raw).hexdigest())
        self.wb.write(db)
        self.act("boardOpen", boardId="b1")
        return self.act("boardTarget", boardId="b1", name=f"板端 {refdes}", refdes=refdes, interface=interface,
                        p="TX_P", n="TX_N", pPin="A1", nPin="A2", bbox=[0, 0, 4, 4])

    def test_stackup_uses_board_index_and_rejects_bad_replacement_atomically(self):
        # 旧板记录只有带摘要的 index.json，板记录上未缓存 layers。
        self.board_target()
        raw = STACKUP.replace(b'L1', b'L01').replace(
            b'</Layers>', b'<Layer Name="D" Type="dielectric"/><Layer Name="Edge" Type="outline"/></Layers>')
        state = self.act("stackupUpload", **upload(raw))
        plan = state["modelPlan"]
        self.assertEqual(plan["boardSignalCount"], 1)
        self.assertEqual(plan["stackupCounts"], dict(entries=3, signal=1, dielectric=1))
        attachment = Path(state["task"]["stackupFile"]["path"])
        config = Path(plan["xmlPath"])
        original = (self.wb.file.read_bytes(), config.read_bytes(), set(attachment.parent.iterdir()))
        wrong = raw.replace(b'Type="dielectric"', b'Type="signal"')
        with self.assertRaisesRegex(ValueError, "导体层数不匹配"):
            self.act("stackupUpload", **upload(wrong))
        self.assertEqual((self.wb.file.read_bytes(), config.read_bytes(), set(attachment.parent.iterdir())), original)
        self.assertEqual(attachment.read_bytes(), raw)

    def test_board_with_unverifiable_index_cannot_skip_layer_check(self):
        self.board_target()
        index = self.project / "boards" / "b1" / "import1" / "index.json"
        index.write_bytes(index.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "无法确认.*导体层数"):
            self.act("stackupUpload", **upload())
        self.assertFalse(self.wb.state()["task"].get("stackupFile"))

    def test_connector_target_keeps_identity_across_port_selection_and_handoff(self):
        initial = self.board_target(refdes="J13", interface="连接器")
        self.assertNotIn("component", initial["modelPlan"]["readyKeys"])
        bga = dict(kind="bga", d1Um="250", dmaxUm="330", heightUm="260", reference="GND")
        bump = dict(kind="bump", d1Um="85", heightUm="70", reference="GND")
        hashes = []
        for port in (bga, bump):
            if port == bga:
                state = self.act("modelImport", **inputs(component=dict(bga, model="")))
            else:
                state = self.act("modelInputs", key="component", values=bump)
            info = sync.summary(workflow.Workbench(self.wb.root).state())
            self.assertEqual((info["id"], info["refdes"], info["interface"]),
                             (initial["task"]["id"], "J13", "连接器"))
            self.assertEqual(info["modelInputs"]["component"], port)
            self.assertIn("component", info["modelPlan"]["readyKeys"])
            self.assertIn("component.kind", info["configHint"])
            xml = ET.parse(state["modelPlan"]["xmlPath"]).find("component")
            self.assertEqual({k: v for k, v in xml.attrib.items() if v}, port)
            self.assertFalse(state["task"]["steps"])
            hashes.append(info["modelInputHash"])
        self.assertNotEqual(*hashes)

    def test_board_target_accepts_inputs_without_bypassing_native_cut(self):
        state = self.board_target()
        self.assertIsNone(ET.fromstring(state["modelPlan"]["template"]).find("cut"))
        self.reject("modelImport", **inputs(cut=self.cut))
        self.reject("modelInputs", key="cut", values=self.cut)
        state = self.act("stackupUpload", **upload())
        self.assertEqual(state["dag"]["currentStep"], "model.cut")
        self.assertEqual(state["task"]["steps"], [])
        self.reject("step", detail="手填裁剪结果", modelInputHash=state["task"]["modelInputHash"])

    def test_target_correction_rechecks_anchor_and_keeps_task_identity(self):
        first = self.board_target()["task"]
        target = {k: first[k] for k in ("boardId", "name", "refdes", "interface", "p", "n", "pPin", "nPin", "bbox")}
        self.reject("editTarget", **dict(target, nPin="A1"))
        self.reject("editTarget", **dict(target, bbox=[0, 0, 1, 1]))
        self.act("pause")
        self.reject("editTarget", **target)
        self.act("resume")
        self.reject("editTarget", **dict(target, p="TX_N", n="TX_P", pPin="A2", nPin="A1"))
        updated = self.act("editTarget", **dict(target, p="RX_P", n="RX_N", pPin="B1", nPin="B2", route="L1"))["task"]
        self.assertEqual((updated["id"], updated["directory"]), (first["id"], first["directory"]))
        self.assertEqual((updated["pPin"], updated["nPin"], updated["route"]), ("B1", "B2", "L1"))
        self.assertEqual([p["pin"] for p in updated["anchorPins"]], ["B1", "B2"])

    def test_confirmed_stackup_rename_is_bound_to_saved_name(self):
        self.act("modelImport", **inputs(stackup=dict(file="old.xml")))
        self.reject("stackupUpload", replaceExpected="wrong.xml", **upload())
        task = self.act("stackupUpload", replaceExpected="old.xml", **upload())["task"]
        self.assertEqual(task["modelInputs"]["stackup"]["file"], task["stackupFile"]["name"])

    def test_stackup_requires_matching_file_and_rechecks_its_contents(self):
        self.act("modelImport", **inputs(cut=self.cut, stackup=dict(file="layers.xml")))
        self.step("局部工程回读")
        self.reject("stackupUpload", **upload(filename="other.xml"))
        state = self.act("stackupUpload", **upload())
        task = state["task"]
        self.assertEqual(len(task["steps"]), 1)
        meta = task["stackupFile"]
        self.assertEqual((meta["name"], meta["size"]), ("layers.xml", len(STACKUP)))
        self.assertEqual(meta["sha256"], hashlib.sha256(STACKUP).hexdigest())
        path = Path(meta["path"])
        self.assertTrue(path.is_relative_to(Path(task["directory"])))
        self.assertEqual(path.read_bytes(), STACKUP)
        self.assertIn("stackup", state["modelPlan"]["readyKeys"])
        path.write_bytes(STACKUP.replace(b"L1", b"L2"))
        changed = self.wb.state()
        self.assertTrue(changed["modelPlan"]["issues"]["stackup"])
        self.reject("step", modelInputHash=task["modelInputHash"], detail="旧叠层回读")
        self.act("stackupUpload", **upload())
        replacement = self.act("stackupUpload", **upload(raw=STACKUP.replace(b"L1", b"L2")))
        self.assertNotEqual(replacement["task"]["modelInputHash"], task["modelInputHash"])
        self.reject("step", modelInputHash=task["modelInputHash"], detail="同名旧文件回读")
        self.assertEqual(len(self.step("合成叠层 L2 已回读")["task"]["steps"]), 2)
        self.reject("stackupUpload", **upload(raw=STACKUP.replace(b"L1", b"L3")))

    def test_stale_paused_and_wrong_task_actions_do_not_write(self):
        state = self.complete_inputs()
        task = state["task"]
        files = [Path(state["modelPlan"]["xmlPath"]), Path(task["stackupFile"]["path"])]
        saved = [path.read_bytes() for path in files]
        actions = [
            ("modelInputs", dict(key="copper", values=dict(mode="inspect"))),
            ("modelImport", inputs(drill=dict(signalMm="0.31"))),
            ("stackupUpload", upload(raw=STACKUP.replace(b"L1", b"L3"))),
            ("step", dict(detail="过期回执", modelInputHash=task["modelInputHash"])),
        ]

        def reject_changes(case, **controls):
            for op, fields in actions:
                with self.subTest(op=op, case=case):
                    self.reject(op, **fields, **controls)

        self.act("note", detail="修订号更新")
        reject_changes("旧修订号", revision=state["revision"])
        self.act("pause")
        reject_changes("暂停")
        self.act("resume")
        self.act("manual")
        reject_changes("人工接手")
        self.act("resume", detail="交接已完成")
        self.new("远端")
        reject_changes("另一任务", id=task["id"])
        other = self.act("stackupUpload", **upload(raw=STACKUP.replace(b"L1", b"L2")))["task"]
        self.assertNotEqual(other["stackupFile"]["path"], str(files[1]))
        self.assertEqual([path.read_bytes() for path in files], saved)
        restored = self.act("select", id=task["id"])["task"]
        self.assertEqual(restored["modelInputHash"], task["modelInputHash"])
        self.assertEqual(restored["steps"], [])

    def test_ready_inputs_handoff_and_final_validation_stop_at_human_review(self):
        state = self.complete_inputs()
        plan, task = state["modelPlan"], state["task"]
        self.assertTrue(plan["ready"], plan["issues"])
        self.assertCountEqual(plan["readyKeys"], GROUPS)
        self.assertEqual((plan["nextKey"], task["steps"]), ("", []))
        info = sync.summary(state)
        for key in ("modelInputs", "modelInputHash", "stackupFile"):
            self.assertEqual(info[key], task[key])
        for key in ("ready", "readyKeys", "nextKey", "issues", "xmlPath"):
            self.assertEqual(info["modelPlan"][key], plan[key])
        self.assertNotIn("xml", info["modelPlan"])
        self.assertNotIn("template", info["modelPlan"])
        for index, key in enumerate(GROUPS[:-1], 1):
            task = self.step(f"合成回读 {key}")["task"]
            self.assertEqual((task["phase"], len(task["steps"])), (0, index))
        final = dict(model="review.aedt", version="R1", validated=True)
        for invalid in (dict(model=str(self.local)), dict(version=""), dict(validated=False)):
            self.reject("step", modelInputHash=task["modelInputHash"], detail="送审",
                        **dict(final, **invalid))
        with patch.object(workflow.configs, "freeze_config") as freeze, \
                patch.object(workflow.board_jobs.subprocess, "Popen") as spawn:
            review = self.step("合成回读 Setup1 / Sweep1，Validate 通过", **final)["task"]
            freeze.assert_not_called()
            spawn.assert_not_called()
        self.assertEqual((review["phase"], len(review["steps"])), (1, 7))
        for key in ("signed", "frozen", "intent", "submission", "rounds"):
            self.assertFalse(review.get(key))
        self.reject("modelInputs", key="setup", values=dict(mode="custom"))
        self.reject("modelImport", **inputs(copper=dict(mode="inspect")))
        self.reject("stackupUpload", **upload())
        self.reject("prepare", version="R1", detail="仍待人工审模")

    def test_rework_reopens_only_returned_steps_and_preserves_previous_evidence(self):
        self.complete_inputs()
        for key in GROUPS[:-1]:
            self.step(f"原版回读 {key}")
        previous = self.step("原版 Validate", model="one.aedt", version="R1", validated=True)["task"]
        rework = self.act("return", step=6, detail="更换扫频配置")["task"]
        self.assertEqual(rework["steps"], previous["steps"][:6])
        self.assertNotEqual(rework["modelInputHash"], previous["modelInputHash"])
        self.reject("step", version="R2", model="two.aedt", validated=True,
                    modelInputHash=previous["modelInputHash"], detail="旧周期回执")
        self.reject("modelInputs", key="trace", values=dict(mode="synthesize"))
        setup = dict(mode="existing", setupName="Setup1", sweepName="Sweep2")
        task = self.act("modelInputs", key="setup", values=setup)["task"]
        for key in ("steps", "modelInputs", "modelInputHash", "stackupFile"):
            self.assertEqual(task["reviewHistory"][-1][key], previous[key])
        self.assertNotEqual(task["modelInputHash"], rework["modelInputHash"])
        final = dict(model="two.aedt", validated=True, detail="第二版 Validate")
        self.reject("step", version="R2", modelInputHash=rework["modelInputHash"], **final)
        self.reject("step", version="R1", modelInputHash=task["modelInputHash"], **final)
        current = self.step(version="R2", **final)["task"]
        self.assertEqual((current["phase"], current["version"]), (1, "R2"))
        self.reject("approve", **{k: previous[k] for k in ("model", "version", "cycleId")})

    def test_back_reopens_completed_model_steps_and_rejects_stale_results(self):
        self.complete_inputs()
        self.reject("back")
        for name in GROUPS[:4]:
            state = self.step(f"合成回读 {name}")
        old = state["task"]
        for invalid in (-1, 4, True, 1.5, "2"):
            with self.subTest(step=invalid):
                self.reject("back", step=invalid)
        self.reject("back", revision=state["revision"] - 1)
        self.act("pause")
        self.reject("back")
        self.act("resume")
        last = self.act("back")["task"]
        self.assertEqual(last["steps"], old["steps"][:-1])
        self.assertNotEqual(last["modelInputHash"], old["modelInputHash"])
        self.reject("step", detail="旧铜皮回读", modelInputHash=old["modelInputHash"])
        self.reject("modelInputs", key="drill", values=dict(signalMm="0.33"))
        reopened = self.act("back", step=1)["task"]
        self.assertEqual((reopened["phase"], reopened["steps"]), (0, old["steps"][:1]))
        self.assertEqual(reopened["history"][:len(old["history"])], old["history"])
        for key in ("modelInputs", "stackupFile"):
            self.assertEqual(reopened[key], old[key])
        self.assertEqual(Path(reopened["stackupFile"]["path"]).read_bytes(), STACKUP)
        self.act("modelInputs", key="drill", values=dict(signalMm="0.33"))
        self.assertEqual(self.act("back", step=0)["task"]["steps"], [])
        self.reject("back")

    def test_running_cut_blocks_deletion_and_completed_cut_can_be_redone(self):
        self.board_target()
        self.act("stackupUpload", **upload())
        with patch.object(workflow.board_jobs.subprocess, "Popen"):
            task = self.act("boardCut", boardId="b1")["task"]
        self.assertEqual(task["cut"]["status"], "running")
        self.assert_job_protected()
        job = Path(task["directory"]) / "cuts" / task["cut"]["jobId"]
        local = job / "output" / "local.aedb"
        local.mkdir(parents=True)
        (local / "edb.def").write_bytes(b"local")
        (job / "result.json").write_text(json.dumps(dict(
            aedb=str(local), aedbSha256=hashlib.sha256(b"local").hexdigest(),
            evidence="合成裁剪回读", verified=True)))
        ready = self.wb.state()["task"]
        self.assertEqual(len(ready["steps"]), 1)
        back = self.act("back", boardId="b1")["task"]
        self.assertEqual((back["steps"], back["model"], back["cut"]), ([], "", None))
        self.assertEqual(back["cutHistory"][-1], ready["cut"])
        self.assertEqual(back["stackupFile"], ready["stackupFile"])
        self.assertNotEqual(back["modelInputHash"], ready["modelInputHash"])
        self.assertEqual((local / "edb.def").read_bytes(), b"local")
        self.reject("step", detail="旧裁剪结果不能复用", modelInputHash=ready["modelInputHash"])
        state = self.act("deleteTask", boardId="b1", confirmDelete=True)
        self.assertIsNone(state["task"])
        self.assertIn("b1", self.wb.read()["boards"])
        self.assertTrue((self.project / "boards" / "b1" / "import1" / "index.json").is_file())

    def freeze_synthetic_config(self):
        self.complete_inputs()
        for key in GROUPS[:-1]:
            self.step(f"合成回读 {key}")
        review = self.step("合成 Validate", model="review.aedt", version="R1", validated=True)["task"]
        self.act("approve", **{key: review[key] for key in ("version", "model", "cycleId")})
        root = ET.parse(workflow.configs.template_path()).getroot()
        root.find("bands/primary").set("limitDb", "-17")
        root.find("geometry").set("minCopperGapMil", "4")
        root.find("geometry/nfp").set("maxDiameterMil", "15")
        root.find("budget").attrib.update(maxTrials="1", patience="0")
        config = self.act("upload", **upload(ET.tostring(root), "config.xml"))["config"]
        return self.act("freeze", hash=config["hash"])["task"]

    def test_back_through_configuration_review_and_final_model_step(self):
        frozen = self.freeze_synthetic_config()
        self.assertEqual(frozen["phase"], 3)
        config = self.act("back")["task"]
        self.assertEqual((config["phase"], config["signed"]), (2, "R1"))
        self.assertFalse(config["frozen"])
        self.reject("prepare", version="R1", detail="已撤销配置确认")
        review = self.act("back")["task"]
        self.assertEqual((review["phase"], review["model"], review["version"]), (1, "review.aedt", "R1"))
        self.assertFalse(review.get("signed"))
        task = self.act("back")["task"]
        self.assertEqual((task["phase"], task["steps"]), (0, frozen["steps"][:6]))
        self.assertNotEqual(task["modelInputHash"], frozen["modelInputHash"])
        self.assertEqual(task["modelInputs"], frozen["modelInputs"])
        self.assertEqual(task["history"][:len(frozen["history"])], frozen["history"])
        self.reject("step", model="new.aedt", version="R2", validated=True,
                    detail="过期回读", modelInputHash=frozen["modelInputHash"])
        corrected = self.step("重新 Validate", model="new.aedt", version="R2", validated=True)["task"]
        self.assertEqual((corrected["phase"], corrected["version"]), (1, "R2"))

    def assert_job_protected(self):
        self.reject("back")
        self.reject("deleteTask", confirmDelete=True)
        self.reject("deleteTask", confirmDelete=True, removeFiles=True)
        self.assertTrue(Path(self.wb.state()["task"]["stackupFile"]["path"]).is_file())

    def test_back_or_delete_cannot_discard_pending_jobs_or_refund_trial_budget(self):
        self.freeze_synthetic_config()
        intent = self.act("prepare", version="R1", detail="合成基线派发意图")["task"]["intent"]
        self.assert_job_protected()
        self.act("submit", version="R1", intentId=intent["intentId"], jobId="synthetic-0", detail="合成回执")
        self.assert_job_protected()
        baseline = self.act("record", version="R1", verified=True, main=-15, mainFreq=20, high=-11,
                            highFreq=38, result="合成基线", evidence="临时数据", direction="检查回流",
                            plotInputs=plot_fixture.inputs())["task"]
        self.assertEqual(baseline["phase"], 4)
        self.act("step", detail="检查回流")
        self.act("step", detail="预览 L2 开窗")
        change = dict(kind="antiPad", layer="L2", beforeMil=8, afterMil=9, limitMil=10,
                      gapMil=4, netChanged=True, validated=True, readback="合成回读 L2 半径 9 mil")
        trial = self.act("step", detail="局部实铜变化", **change)["task"]
        back = self.act("back")["task"]
        self.assertEqual(back["trial"], trial["trial"][:2])
        self.assertIsNone(back["adjustment"])
        self.assertEqual((back["used"], back["rounds"]), (0, baseline["rounds"]))
        self.act("step", detail="更正后回读", **change)
        intent = self.act("prepare", version="R2", detail="合成试调派发意图")["task"]["intent"]
        self.assert_job_protected()
        self.act("submit", version="R2", intentId=intent["intentId"], jobId="synthetic-1", detail="合成回执")
        self.assert_job_protected()
        self.act("step", detail="已取数待登记")
        self.assert_job_protected()
        aborted = self.act("abort", detail="合成中断")["task"]
        self.assertEqual(aborted["used"], 1)
        self.reject("back")
        self.reject("step", detail="不可绕过试调预算")

    def test_delete_requires_explicit_confirmation_current_selection_and_fresh_revision(self):
        state = self.complete_inputs()
        target = state["task"]
        attachment = Path(target["stackupFile"]["path"])
        for flag in (False, 1, "true", None):
            with self.subTest(confirmDelete=flag):
                self.reject("deleteTask", confirmDelete=flag, removeFiles=True)
        self.reject("deleteTask", removeFiles=True)
        self.reject("deleteTask", confirmDelete=True, removeFiles="false")
        self.new("远端")
        other = self.act("step", detail="合成局部工程回读")["task"]
        self.reject("deleteTask", id=target["id"], confirmDelete=True, removeFiles=True)
        self.reject("back", id=target["id"])
        self.act("select", id=target["id"])
        self.reject("deleteTask", revision=state["revision"], confirmDelete=True, removeFiles=True)
        paused = self.act("pause")
        deleted = self.act("deleteTask", confirmDelete=True)
        self.assertEqual(deleted["revision"], paused["revision"] + 1)
        self.assertIsNone(deleted["task"])
        self.assertEqual([row["id"] for row in deleted["tasks"]], [other["id"]])
        self.assertEqual(attachment.read_bytes(), STACKUP)
        db = workflow.Workbench(self.wb.root).read()
        self.assertIsNone(db["current"])
        self.assertNotIn(target["id"], db["tasks"])
        self.reject("select", id=target["id"])
        self.assertEqual(self.act("select", id=other["id"])["task"], other)

    def test_delete_archived_task_with_files_keeps_other_task_and_external_model(self):
        first = self.complete_inputs()["task"]
        self.new("远端")
        second = self.complete_inputs()["task"]
        self.act("finish", detail="结束合成任务")
        self.reject("back")
        deleted = self.act("deleteTask", confirmDelete=True, removeFiles=True)
        self.assertIsNone(deleted["task"])
        self.assertNotIn(second["id"], self.wb.read()["tasks"])
        self.assertFalse(Path(second["directory"]).exists())
        self.assertEqual(Path(first["stackupFile"]["path"]).read_bytes(), STACKUP)
        self.assertEqual((self.local / "edb.def").read_bytes(), b"local fixture")
        self.act("select", id=first["id"])
        empty = self.act("deleteTask", confirmDelete=True)
        self.assertEqual((empty["task"], empty["tasks"]), (None, []))
        self.assertEqual(workflow.Workbench(self.wb.root).read()["tasks"], {})

    def test_delete_restores_task_files_if_workbench_write_fails(self):
        state = self.complete_inputs()
        before = self.wb.read()
        with patch.object(self.wb, "write", side_effect=OSError("模拟工作台记录保存失败")):
            with self.assertRaisesRegex(OSError, "模拟工作台记录保存失败"):
                self.act("deleteTask", confirmDelete=True, removeFiles=True)
        reopened = workflow.Workbench(self.wb.root)
        self.assertEqual(reopened.read(), before)
        self.assertEqual(Path(state["task"]["stackupFile"]["path"]).read_bytes(), STACKUP)
        self.assertTrue(reopened.state()["modelPlan"]["ready"])

    def test_legacy_steps_need_no_hash_until_inputs_are_saved(self):
        db = self.wb.read()
        task = db["tasks"][db["current"]]
        for key in ("modelInputs", "modelInputHash", "stackupFile"):
            task.pop(key, None)
        self.wb.write(db)
        self.wb = workflow.Workbench(self.wb.root)
        self.act("step", detail="旧版局部工程已回读")
        state = self.act("stackupUpload", **upload())
        self.assertEqual(state["modelPlan"]["nextKey"], "drill")
        self.reject("step", detail="未带叠层摘要")
        self.assertEqual(len(self.step("合成回读 L1")["task"]["steps"]), 2)


if __name__ == "__main__":
    unittest.main()
