"""双宿主、共用临时记录库的 HTTP 验收。仅替换裁剪进程和原生建模。"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parents[1]
with patch.dict(sys.modules), patch.object(sys, "path", [str(HERE), str(HERE / "tests"), *sys.path]):
    import test_model_flow as flow

workflow = flow.workflow
fast = workflow.fast_model
call = fast.sync.call


def post(port, body):
    """区分业务冲突、服务端异常和网络故障。"""
    conn = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("POST", "/api/action", json.dumps(body).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def state(port, ident):
    return call(port, dict(action="caseState", id=ident))


def event(snapshot, action, **fields):
    ident = snapshot["caseId"]
    return dict(action=action, id=ident, caseId=ident, revision=snapshot["revision"], **fields)


def finish_cut(task):
    job = Path(task["directory"]) / "cuts" / task["cut"]["jobId"]
    source = job / "output" / "local.aedb"
    source.mkdir(parents=True)
    definition = source / "edb.def"
    definition.write_text(task["p"], encoding="ascii")
    result = dict(aedb=str(source), aedbSha256=fast.digest(definition), evidence=task["p"], verified=True)
    (job / "result.json").write_text(json.dumps(result), encoding="utf-8")


class CaseParallelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.wb = workflow.Workbench(base / "records")
        project = base / "project"
        job = project / "boards" / "b1" / "import1"
        job.mkdir(parents=True)
        nets = {f"TX{i}_{pol}": [dict(refdes=f"U{i}", pin=f"A{x}", x=x, y=i, layer="L1")]
                for i in (1, 2, 3) for x, pol in enumerate("PN", 1)}
        index = job / "index.json"
        index.write_text(json.dumps(dict(nets=nets, layers=["L1"], design="fixture", bounds=[0, 0, 5, 5])))
        db = self.wb.read()
        db["boards"]["b1"] = dict(id="b1", project="项目", projectPath=str(project), name="板",
                                  filename="fixture.brd", sha256=sha256(b"board").hexdigest(), status="ready", size=1,
                                  aedb=str(job / "board.aedb"), aedbSha256=sha256(b"aedb").hexdigest(),
                                  jobId=job.name, indexSha256=fast.digest(index))
        self.wb.write(db)
        self.act("boardOpen", boardId="b1")
        # 同名目标，A/B 准备就绪，C 模拟尚未交回裁剪结果。
        self.a, self.b, self.c = [self.target(i) for i in (1, 2, 3)]
        self.hosts = {}
        self.left, self.right = self.host(), self.host()

    def act(self, action, **fields):
        db = self.wb.read()
        return self.wb.act(dict(action=action, id=db["current"], revision=db["revision"], **fields))

    def target(self, i):
        self.act("boardTarget", boardId="b1", name=f"板端 U{i}", refdes=f"U{i}", interface="BGA",
                 p=f"TX{i}_P", n=f"TX{i}_N", pPin="A1", nPin="A2", bbox=[0, i - 1, 4, i + 1])
        self.act("stackupUpload", **flow.upload())
        with patch.object(workflow.board_jobs.subprocess, "Popen"):
            task = self.act("boardCut", boardId="b1")["task"]
        if i == 3:
            self.pending = task
        else:
            finish_cut(task)
            self.wb.state()  # 登记后台回读后重取全局版本。
            ready = self.act("modelImport", **flow.inputs(
                stackup=dict(file="layers.xml"),
                drill=dict(signalMm="0.21", groundMm="0.29", backdrill="top", toLayer="L3",
                           toolMm="0.32", stubMil="6"),
                copper=dict(mode="keep"),
                component=dict(kind="bga", d1Um="250", dmaxUm="330", heightUm="260", reference="GND"),
                trace=dict(mode="existing", impedanceOhm="95", reference="L2", trim="keep")))
            self.assertTrue(ready["nativePlan"]["available"], ready["nativePlan"])
        return task["id"]

    def host(self):
        # --dsh 仅使本机 serve.py 报告动态端口并在 stdin 关闭后退出，不启动 DSH。
        proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(HERE / "serve.py"),
                                 "--dsh", "--port", "0", "--root", str(self.wb.root)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.addCleanup(self.stop, proc)
        line = proc.stdout.readline()
        self.assertTrue(line, "本机工作台启动失败")
        port = json.loads(line)["port"]
        self.hosts[port] = proc
        return port

    @staticmethod
    def stop(proc):
        if proc.returncode is not None:
            return
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise

    def claim(self, port, ident, owner, key):
        call(port, event(state(port, ident), "caseClaim", owner=owner, claimKey=key))
        current = state(port, ident)
        self.assertEqual((current["caseId"], current["task"]["id"], current["owner"]), (ident, ident, owner))
        return current

    def reject(self, port, body):
        before = self.wb.file.read_bytes()
        status, reply = post(port, body)
        self.assertIn(status, (400, 409), reply)
        self.assertTrue(reply["error"])
        self.assertEqual(self.wb.file.read_bytes(), before)

    def test_competing_claims_and_write_guards(self):
        first = state(self.left, self.a)
        start = threading.Barrier(2, timeout=15)

        def compete(port, owner, key):
            body = event(first, "caseClaim", owner=owner, claimKey=key)
            start.wait()
            return post(port, body), owner, key

        with ThreadPoolExecutor(2) as pool:
            x = pool.submit(compete, self.left, "alpha", "a" * 64)
            y = pool.submit(compete, self.right, "beta", "b" * 64)
            winner, loser = sorted([x.result(), y.result()], key=lambda item: item[0][0])
        (status, result), owner, key = winner
        self.assertEqual(status, 200, result)
        self.assertIn(loser[0][0], (400, 409))
        # 认领成功的宿主退出后，新宿主仍需核对原有分工，不能直接抢占。
        if owner == "beta":
            self.left, self.right = self.right, self.left
        self.stop(self.hosts[self.left])
        self.left = self.host()
        page = call(self.left, dict(action="select", id=self.a, revision=result["workspaceRevision"]))
        current = state(self.right, self.a)
        self.assertEqual((current["revision"], current["owner"]), (first["revision"] + 1, owner))
        self.assertEqual(current["workspaceRevision"], page["revision"])
        listing = call(self.left, dict(action="caseList"))
        rows = {row["id"]: row for row in listing["cases"]}
        self.assertEqual(set(rows), {self.a, self.b, self.c})
        self.assertEqual(rows[self.a]["owner"], owner)
        self.assertNotIn("directory", rows[self.a])
        self.assertNotIn("history", rows[self.a])
        summary = call(self.left, dict(action="caseSummary", id=self.a))
        self.assertEqual((summary["id"], summary["revision"]), (self.a, current["revision"]))
        public = json.dumps([listing, result, page, current, summary])
        self.assertNotIn(key, self.wb.file.read_text(encoding="utf-8"))
        self.assertNotIn(key, public)
        self.assertNotIn(sha256(key.encode()).hexdigest(), public)
        # 老入口和错误凭据都应在创建工作副本前停止。
        with patch.object(fast, "build") as native:
            digest = current["task"]["modelInputHash"]
            with self.assertRaises(ValueError):
                fast.run(self.left, self.a, page["revision"], digest)
            with self.assertRaisesRegex(ValueError, "认领"):
                fast.run(self.left, self.a, page["revision"], digest, case_revision=current["revision"])
            with self.assertRaises(ValueError):
                fast.run(self.left, self.a, current["revision"], digest, claim_key=loser[2])
            native.assert_not_called()

        note = event(current, "note", detail="A 回读", claimKey=key)
        self.reject(self.left, event(current, "caseClaim", owner=loser[1], claimKey=loser[2]))
        self.reject(self.left, dict(note, id=self.b))
        self.reject(self.left, dict(note, claimKey=loser[2]))
        self.reject(self.left, dict(note, revision=page["revision"]))
        self.reject(self.left, dict(action="note", id=self.a, revision=page["revision"], detail="旧入口"))
        self.reject(self.left, event(current, "caseRelease", owner=owner, claimKey=loser[2]))
        updated = call(self.right, note)
        self.reject(self.left, note)
        released = call(self.left, event(updated, "caseRelease", owner=owner, claimKey=key))
        self.assertFalse(released["owner"])
        self.reject(self.right, dict(note, revision=released["revision"]))

    def test_explicit_steps_cannot_move_to_next_step_or_use_another_model(self):
        a = self.claim(self.left, self.a, "alpha", "a" * 64)
        fields = dict(claimKey="a" * 64, modelInputHash=a["task"]["modelInputHash"])
        for i in range(5):
            step = a["dag"]["currentStep"]
            posted = event(a, "step", stepId=step, detail=f"第 {i+2} 项已核实读回", **fields)
            a = call(self.left, posted)
            self.reject(self.right, dict(posted, revision=a["revision"]))
            self.reject(self.right, dict(posted, revision=a["revision"], stepId=a["dag"]["currentStep"]))
        self.assertEqual(a["dag"]["currentStep"], "model.setup")
        body = event(a, "step", stepId="model.setup", validated=True, version="test-a",
                     detail="最后一项已重开核验", **fields)
        wrong = Path(state(self.right, self.b)["task"]["directory"]) / "modeling/other.aedt"
        wrong.write_bytes(b"test-only")
        self.reject(self.right, dict(body, model=str(wrong)))
        own = Path(a["task"]["directory"]) / "modeling/own.aedt"
        own.write_bytes(b"test-only")
        result = call(self.right, dict(body, model=str(own)))
        self.assertEqual(result["task"]["phase"], 1)
        self.assertEqual(result["task"]["verification"], "manual")
        self.assertNotIn("signed", result["task"])

    def fake_build(self, task, out, mark):
        source, _ = fast.sources(task, out.parent.parent)
        self.assertEqual((source / "edb.def").read_text(), task["p"])
        (out / "Initial.aedt").write_text(task["id"])
        db = out / "Initial.aedb"
        db.mkdir()
        (db / "edb.def").write_text(task["p"])
        mark("并行回读 " + task["p"])
        return dict(details=list(fast.FIELDS), validated=True, solved=False)

    def test_unclaimed_build_waits_across_focus_change_and_commits_only_original_case(self):
        # B 占用本机许可时 A 开始排队，另一个宿主切换焦点并更新其他任务。
        root = self.wb.root
        (root / "capacity.local.json").write_text('{"limits":{"licenses":1}}')
        self.assertTrue(fast.capacity.acquire(root, "occupant", self.b, "solve"))
        initial = call(self.left, dict(action="select", id=self.a, revision=self.wb.read()["revision"]))
        a = state(self.left, self.a)

        def switch(_):
            self.assertIn("等待", state(self.right, self.a)["nativePlan"]["reason"])
            b = call(self.right, dict(action="select", id=self.b, revision=initial["revision"]))
            call(self.right, dict(action="note", id=self.b, revision=b["revision"], detail="B 的独立记录"))
            finish_cut(self.pending)
            fast.capacity.release(root, "occupant")

        def api(port, body=None):
            if body and body["action"] == "builtModel":
                self.assertEqual(body["revision"], initial["revision"])
                self.assertEqual(body["buildCaseRevision"], a["revision"])
                current = call(self.right)
                self.assertEqual(current["task"]["id"], self.b)
                # 模拟最后一次回读和登记之间再次切换页面。
                call(self.right, dict(action="select", id=self.c, revision=current["revision"]))
            return call(port, body)

        with patch.object(fast.time, "sleep", switch), patch.object(fast.sync, "call", api), \
                patch.object(fast, "build", self.fake_build):
            result = fast.run(self.left, self.a, initial["revision"], a["task"]["modelInputHash"])
        current = call(self.right)
        self.assertEqual(current["task"]["id"], self.c)
        self.assertTrue(current["task"]["cut"]["autoVerified"])
        self.assertEqual(result["revision"], current["revision"])
        self.assertEqual(result["caseRevision"], a["revision"] + 1)
        self.assertEqual(state(self.left, self.a)["task"]["phase"], 1)
        self.assertEqual(Path(result["model"]).read_text(), self.a)
        b = state(self.right, self.b)["task"]
        self.assertEqual((b["phase"], b["history"][-1]["detail"]), (0, "B 的独立记录"))
        self.assertFalse(fast.capacity.snapshot(root)["entries"])

    def test_dsh_snapshot_survives_switch_before_worker_starts_without_claiming(self):
        initial = call(self.left, dict(action="select", id=self.a, revision=self.wb.read()["revision"]))
        a = state(self.left, self.a)
        call(self.right, dict(action="select", id=self.b, revision=initial["revision"]))
        args = self.left, self.a, initial["revision"], a["task"]["modelInputHash"]
        with patch.object(fast, "build", self.fake_build):
            with self.assertRaises(ValueError):
                fast.run(*args)  # 旧入口仍必须先核对页面当前目标。
            result = fast.run(*args, case_revision=a["revision"])
        self.assertEqual(result["id"], self.a)
        self.assertEqual(call(self.right)["task"]["id"], self.b)
        self.assertFalse(state(self.right, self.a)["owner"])

    def parallel(self, during, *, pause=False):
        a = self.claim(self.left, self.a, "alpha", "a" * 64)
        b = self.claim(self.right, self.b, "beta", "b" * 64)
        a = call(self.left, event(a, "note", claimKey="a" * 64, detail="只属于 A"))
        b = call(self.right, event(b, "note", claimKey="b" * 64, detail="只属于 B"))
        arrived = threading.Barrier(3, timeout=20)
        resume = threading.Event()

        def build(task, out, mark):
            result = self.fake_build(task, out, mark)
            arrived.wait()
            self.assertTrue(resume.wait(30))
            return result

        with patch.object(fast, "build", build), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(fast.run, port, s["caseId"], s["revision"],
                                s["task"]["modelInputHash"], claim_key=key)
                    for port, s, key in [(self.left, a, "a" * 64), (self.right, b, "b" * 64)]]
            try:
                arrived.wait()
                during(a, b)
            finally:
                resume.set()
            if pause:
                with self.assertRaises(RuntimeError) as failed:
                    jobs[0].result()
                self.assertIsInstance(failed.exception.__cause__, ValueError)
                return None, jobs[1].result()
            return jobs[0].result(), jobs[1].result()

    def test_parallel_receipts_survive_focus_switch_and_background_cut(self):
        def during(a, b):
            c = state(self.left, self.c)
            self.assertEqual(c["task"]["cut"]["status"], "running")
            call(self.left, dict(action="select", id=self.b, revision=c["workspaceRevision"]))
            finish_cut(self.pending)
            updated = state(self.right, self.c)
            self.assertEqual(updated["revision"], c["revision"] + 1)
            self.assertTrue(updated["task"]["cut"]["autoVerified"])
            for before in (a, b):
                current = state(self.left, before["caseId"])
                self.assertTrue(current["nativePlan"]["running"])
                self.assertEqual(current["revision"], before["revision"])
                self.assertGreater(current["workspaceRevision"], before["workspaceRevision"])
            # 跨宿主以同一有效凭据重复启动，必须由该任务目录的锁拦截。
            with patch.object(fast, "build") as duplicate:
                with self.assertRaises(ValueError):
                    fast.run(self.right, self.a, a["revision"], a["task"]["modelInputHash"], claim_key="a" * 64)
                duplicate.assert_not_called()

        results = self.parallel(during)
        self.assertEqual(call(self.right)["task"]["id"], self.b)
        for ident, result, key, label in [(self.a, results[0], "a" * 64, "A"), (self.b, results[1], "b" * 64, "B")]:
            current = state(self.left, ident)
            task = current["task"]
            self.assertEqual((task["phase"], len(task["steps"]), task["used"]), (1, 7, 0))
            self.assertFalse(task.get("signed"))
            self.assertEqual([h["detail"] for h in task["history"] if h["title"] == "工作备注"], ["只属于 " + label])
            model = Path(task["model"])
            self.assertEqual(model.read_text(), ident)
            self.assertEqual(model.parents[2], Path(task["directory"]))
            self.assertEqual(result["model"], str(model))
            self.assertFalse((model.parents[1] / "build.lock").exists())
            self.assertEqual((Path(task["cut"]["aedb"]) / "edb.def").read_text(), task["p"])
            workflow.check_source(task, model)
            report = Path(result["report"])
            data = json.loads(report.read_bytes())
            self.assertEqual((data["id"], data["validated"], data["solved"]), (ident, True, False))
            self.assertEqual(data["revision"] + 1, current["revision"])
            replay = event(current, "builtModel", claimKey=key, run=report.parent.name,
                           modelInputHash=data["modelInputHash"], reportSha256=fast.digest(report))
            self.reject(self.right, dict(replay, revision=data["revision"]))
            self.reject(self.right, replay)

    def test_pause_and_manual_takeover_revoke_keys_without_blocking_peer(self):
        def during(a, b):
            paused = call(self.right, event(a, "pause", detail="等待人工检查"))
            self.assertFalse(paused["owner"])
            self.assertEqual(paused["task"]["mode"], "paused")
            self.reject(self.left, event(paused, "note", claimKey="a" * 64, detail="失效票据"))
            c = self.claim(self.right, self.c, "gamma", "c" * 64)
            manual = call(self.left, event(c, "manual", detail="人工接手"))
            self.assertFalse(manual["owner"])
            self.assertEqual(manual["task"]["mode"], "manual")
            call(self.left, event(manual, "resume", detail="已核对在途作业"))
            fresh = self.claim(self.right, self.c, "delta", "d" * 64)
            self.reject(self.left, event(fresh, "note", claimKey="c" * 64, detail="旧持有人"))
            self.assertEqual(state(self.left, self.b)["revision"], b["revision"])

        _, completed = self.parallel(during, pause=True)
        self.assertEqual(state(self.left, self.b)["task"]["model"], completed["model"])
        paused = state(self.right, self.a)
        task = paused["task"]
        self.assertEqual((task["mode"], task["phase"], len(task["steps"]), task["used"]), ("paused", 0, 1, 0))
        self.assertEqual(task["model"], task["cut"]["aedb"])
        folder = Path(task["directory"]) / "modeling"
        self.assertFalse((folder / "build.lock").exists())
        self.assertEqual(len(list(folder.glob("*/failure.txt"))), 1)
        call(self.right, event(paused, "resume", detail="已核对建模诊断"))
        fresh = self.claim(self.left, self.a, "epsilon", "e" * 64)
        self.reject(self.right, event(fresh, "note", claimKey="a" * 64, detail="旧持有人"))
        call(self.left, event(fresh, "note", claimKey="e" * 64, detail="已恢复"))
