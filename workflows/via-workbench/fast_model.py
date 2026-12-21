"""从已回读的板级裁剪建立独立初始工程。只 Validate，不提交求解。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import traceback
import uuid

import capacity
from build_watch import BuildFailure, DesktopUnconfirmed, supervise
import sync
from model_inputs import setup_defaults

VERSION = "2026.1"
FIELDS = ("stackup", "drill", "copper", "component", "trace", "setup")
WAIT_SECONDS = 300
INTERRUPTED = "建模中断，进程或工程锁待核对，请勿重复启动"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def plan(task, inputs):
    def no(reason):
        return dict(available=False, reason=reason)

    if not task or task["mode"] != "active" or task["phase"] != 0:
        return no("仅在初始建模阶段使用")
    cut = task.get("cut") or {}
    if not task.get("boardId"):
        return no("已有局部工程请沿用逐步建模")
    if len(task["steps"]) > 1:
        return no("已完成部分原生步骤，请从当前步骤继续。要重新自动生成可退回叠层步骤")
    if not (len(task["steps"]) == 1 and cut.get("status") == "ready" and cut.get("autoVerified")
            and cut.get("verified") and cut.get("aedbSha256") and task["model"] == cut.get("aedb")):
        return no("请先完成局部裁剪并等待回读")
    values = task.get("modelInputs") or {}
    kind = values.get("component", {}).get("kind")
    if kind and kind not in ("bga", "bump"):
        return no("请在第 5 步选择 BGA 焊球或 Bump 凸点")
    if task.get("stackupFile") and inputs and inputs.get("issues", {}).get("stackup"):
        return no("；".join(inputs["issues"]["stackup"]))
    if not kind or not inputs or not inputs["ready"] or not task.get("modelInputHash") or not task.get("stackupFile"):
        return no("请补齐建模参数并上传叠层 XML")
    if values["copper"]["mode"] != "keep":
        return no("需检查或修改铜皮，请按步骤核对连接")
    if values["trace"]["mode"] != "existing" or not (task.get("route") or values["drill"].get("toLayer")):
        return no("快速建模请在第 6 步选择「使用现有走线」并明确出线层，沿用裁剪后的线宽")
    setup_mode = setup_defaults(values.get("setup", {})).get("mode")
    if values["drill"]["signalMm"] == "na" or setup_mode not in ("serdes112g", "custom"):
        return no("快速建模需信号深孔，并选用内置 112G SerDes 或自定义求解设置")
    return dict(available=True, reason="可一次完成叠层、深孔、焊球、端口、求解设置和 Validate，完成后等待审模")


def progress(folder):
    """进度只用于展示，不会把运行中的步骤计为已完成。"""
    lock = folder / "modeling" / "build.lock"
    if not lock.is_file():
        return ""
    message = "已锁定建模目录，请勿重复启动"
    try:
        if lock.resolve() == lock and lock.stat().st_size < 4096:
            lines = lock.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2 and re.fullmatch("[0-9a-f]{12}", lines[0]):
                message = lines[-1]
    except (OSError, UnicodeError):
        pass
    return message


def digest(path):
    with path.open("rb") as fp:
        h = hashlib.sha256()
        for part in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(part)
        return h.hexdigest()


def sources(t, folder):
    aedb = Path(t["cut"]["aedb"])
    xml = Path(t["stackupFile"]["path"])
    for path, sha in [(aedb / "edb.def", t["cut"]["aedbSha256"]), (xml, t["stackupFile"]["sha256"])]:
        require(path.is_relative_to(folder) and path.resolve() == path and path.is_file() and digest(path) == sha,
                f"{path.name} 的路径或摘要有变化，请重新核对")
    return aedb, xml


def artifacts(out):
    hashes = {}
    for name in ("Initial.aedt", "Initial.aedb/edb.def"):
        path = out / name
        require(path.resolve() == path and path.is_file() and path.stat().st_size, f"缺少生成的 {name}")
        hashes[name] = digest(path)
    return hashes


@contextmanager
def workspace(folder):
    root = folder / "modeling"
    require(folder.is_absolute() and root.resolve() == root and folder.is_dir(), "任务工作目录不可用")
    root.mkdir(exist_ok=True)
    lock = root / "build.lock"
    try:
        stream = lock.open("x", encoding="ascii")
    except FileExistsError:
        raise ValueError("任务正在建模，禁止重复启动。异常中断请确认进程已退出再清理 build.lock") from None
    keep = False
    identity = os.fstat(stream.fileno())
    try:
        with stream:
            out = root / uuid.uuid4().hex[:12]
            stream.write(out.name)
            stream.flush()
            out.mkdir()
            yield out
    except DesktopUnconfirmed:
        keep = True
        raise
    finally:
        if not keep and lock.is_file() and os.path.samestat(identity, lock.lstat()):
            lock.unlink()


def _admitted_build(root, t, out, mark, current):
    key = "build-" + out.name
    deadline = time.monotonic() + WAIT_SECONDS
    admitted = capacity.acquire(root, key, t["id"], "build")
    keep = False
    try:
        if not admitted:
            mark("等待本机建模资源，请在任务总控查看容量")
        while not admitted:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "本机资源等待超时，已撤回排队，本次未启动 AEDT")
            time.sleep(min(1, remaining))
            current()
            admitted = capacity.acquire(root, key, t["id"], "build")
        # 等待时不持有工作台记录锁或 SQLite 事务。真正启动前再次核对归属和输入。
        current()
        return build(dict(t, resourceRoot=str(root)), out, mark)
    except DesktopUnconfirmed:
        keep = True
        raise
    finally:
        if not keep:
            capacity.release(root, key)


def build(t, out, mark):
    # 不将工作台会话、任务历史或认领凭据交给 Ansys。
    fields = ("id", "resourceRoot", "design", "p", "n", "refdes", "pPin", "nPin",
              "route", "bbox", "modelInputs", "cut", "stackupFile")
    inputs = {k: t[k] for k in fields if k in t}
    if t.get("impedance"):
        require(t["impedance"]["stackupSha256"] == t["stackupFile"]["sha256"], "综合后叠层变化，请重新测算")
        # 应用 XML 后的端口和背钻在 XML 层名下查找。
        inputs["route"] = t["impedance"]["xmlLayer"]
    return supervise(inputs, out, mark)


def _import_stackup(app, stackup, expected_sha, watch):
    watch.step("导入叠层", "stackup")
    editor = app.modeler.oeditor
    require(digest(stackup) == expected_sha, "预检后叠层文件发生变化，已停止导入")
    # 取得编辑器也可能阻塞在 RPC 上。恢复时先确认本阶段仍有效。
    watch.check_deadline()
    require(editor.ImportStackupXML(str(stackup)) is not False, "叠层导入失败")
    watch.step("核对叠层材料", "active")


def native_build(t, out, watch):
    from board_jobs import prepare_native_runtime
    watch.step("初始化 PyAEDT", "prepare")
    runtime = prepare_native_runtime(out.parents[3], desktop=True)
    import fast_edb

    watch.step("准备建模副本", "prepare")
    source, xml = sources(t, out.parent.parent)
    project = out / "Initial.aedt"
    db = project.with_suffix(".aedb")
    stackup = out / "stackup.xml"
    db.mkdir()
    for src, dst, sha in [(source / "edb.def", db / "edb.def", t["cut"]["aedbSha256"]),
                          (xml, stackup, t["stackupFile"]["sha256"])]:
        shutil.copyfile(src, dst)
        require(digest(dst) == sha, "复制期间输入发生了变化")
    watch.step("只读核对裁剪板与 XML 导体层数", "preflight")
    preflight = fast_edb.preflight_stackup(db, stackup, t["design"], VERSION)
    watch.step("载入器件与走线端口", "prepare")
    import fast_ports
    import fast_setup
    from ansys.aedt.core import Hfss3dLayout, settings
    from ansys.aedt.core import desktop as desktop_api
    settings.aedt_log_file = str((runtime or out) / "desktop.log")

    watch.step("启动 AEDT " + VERSION, "startup")
    desktop = watch.launch(desktop_api, VERSION)
    pid = int(desktop.aedt_process_id)

    def check(current):
        require(current and current.desktop_class.aedt_process_id == pid
                and Path(current.project_file).resolve() == project and current.design_name == t["design"],
                "AEDT 工程或 Design 与裁剪记录不符")

    def save_close(current):
        check(current)
        require(current.save_project(), "保存 AEDT 工程失败")
        desktop.odesktop.CloseProject(current.project_name)
        require(not project.with_suffix(".aedt.lock").exists(), "AEDT 未释放工程文件")

    def reopen():
        desktop.odesktop.OpenProject(str(project))
        current = Hfss3dLayout(project=str(project), design=t["design"], version=VERSION, non_graphical=True,
                               new_desktop=False, aedt_process_id=desktop.aedt_process_id)
        check(current)
        return current

    try:
        watch.step("打开局部副本", "active")
        app = Hfss3dLayout(project=str(db), version=VERSION, new_desktop=False,
                           non_graphical=True, aedt_process_id=pid)
        check(app)
        _import_stackup(app, stackup, t["stackupFile"]["sha256"], watch)
        solder = app.oproject.GetDefinitionManager().GetManager("Material").GetData("solder")
        require(solder and "conductivity" in str(list(solder)).lower(), "未找到 solder 的电导率")
        watch.step("保存并关闭叠层工程", "active")
        save_close(app)
        watch.step("写入并复核深孔、背钻和焊球", "edb")
        initial = fast_edb.apply(db, t, VERSION)
        watch.step("重开工程设置端口", "active")
        app = reopen()
        watch.step("设置器件端、双 Edge 走线端和差分对", "active")
        fast_ports.apply(app, t)
        watch.step("应用求解设置", "active")
        fast_setup.apply(app, t)
        watch.step("保存端口与求解设置", "active")
        save_close(app)
        watch.step("重开复核端口、求解设置并执行 Validate", "active")
        app = reopen()
        # 让 AEDT 自身刷新首次保存的延迟端口类型，避免重写 HFSS Type 破坏自动参考面。
        if b"HFSSPortType='Invalid'" in project.read_bytes():
            save_close(app)
            app = reopen()
        require(b"HFSSPortType='Invalid'" not in project.read_bytes(), "保存的端口类型无效")
        ports = fast_ports.verify(app, t)
        setup = fast_setup.verify(app, t)
        status = app.odesign.ValidateCircuit()
        messages = list(app.odesktop.GetMessages("", "", 1) or [])
        errors = list(app.odesktop.GetMessages("", "", 2) or [])
        require(status == 1 and not errors, f"Validate 未通过，返回 {status}，{(errors or messages)[-4:]}")
    finally:
        try:
            require(capacity.running(pid), f"AEDT 进程 {pid} 已意外退出")
            watch.step("关闭 AEDT", "closing")
            require(desktop.release_desktop(close_projects=True, close_on_exit=True), "关闭 AEDT 失败")
            deadline = time.monotonic() + 10
            while capacity.running(pid) and time.monotonic() < deadline:
                time.sleep(0.2)
            require(not capacity.running(pid) and not project.with_suffix(".aedt.lock").exists(),
                    "AEDT 或工程锁尚未释放")
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            raise DesktopUnconfirmed(f"请核对 AEDT 进程 {pid}，{exc}") from exc
    watch.step("独立回读最终 AEDB", "closed")
    saved = fast_edb.verify(db, t, VERSION)
    require(saved["design"] == t["design"] and saved["ball"] == initial["ball"]
            and saved["holes"] == initial["holes"], "重开后 Design、深孔或焊球发生变化")
    bundle = fast_ports.verify_bundle(ports, saved, t)
    details = [saved["stackup"], saved["drill"], saved["copper"],
               saved["component"] + "。" + ports["component"], ports["trace"],
               saved["setupReadback"]["setup"] + f"。重开 Validate 通过，{len(messages)} 条提示，未求解"]
    return dict(details=details, edb=saved, ports=ports, bundle=bundle, setup=setup, stackupPreflight=preflight,
                messages=messages, validated=True, solved=False)


def report_for(task, folder, body):
    """服务端仅接受当前目标目录的已落盘回读，成功后一次提交六步。"""
    run = body.get("run")
    require(isinstance(run, str) and re.fullmatch("[0-9a-f]{12}", run), "建模批次无效")
    out = folder / "modeling" / run
    report = out / "readback.json"
    require(report.resolve() == report and report.is_file() and digest(report) == body.get("reportSha256"),
            "建模回读文件缺失或已变化")
    data = json.loads(report.read_text(encoding="utf-8"))
    require(isinstance(data, dict) and data.get("cutSha256") == task["cut"]["aedbSha256"]
            and data.get("xmlSha256") == task["stackupFile"]["sha256"] and data.get("id") == task["id"] and data.get("revision") == body["revision"]
            and data.get("buildCaseRevision") == body.get("buildCaseRevision")
            and data.get("modelInputHash") == body.get("modelInputHash") == task.get("modelInputHash")
            and data.get("validated") is True and data.get("solved") is False
            and isinstance(data.get("details"), list) and len(data["details"]) == len(FIELDS)
            and data.get("sha256") == artifacts(out), "回读与当前目标、参数或工程不匹配")
    sources(task, folder)
    return data, report


def run(port, ident, revision, input_hash, *, claim_key=None, case_revision=None):
    require(type(revision) is int and revision >= 0, "建模版本无效")
    require(case_revision is None or (claim_key is None and type(case_revision) is int and case_revision >= 0),
            "请核对建模任务版本，不能与认领凭据混用")
    start = time.monotonic()
    timeline = []

    def mark(step):
        with (folder / "modeling" / "build.lock").open("a", encoding="utf-8") as log:
            log.write("\n" + step)
        elapsed = round(time.monotonic() - start, 2)
        timeline.append(dict(step=step, seconds=elapsed))
        print(f"[{elapsed:g}s] {step}", file=sys.stderr, flush=True)

    def current():
        nonlocal case_revision
        if claim_key is not None:
            state = sync.call(port, dict(action="caseState", id=ident, claimKey=claim_key))
            require(state.get("caseId") == ident and state.get("ownsClaim") is True,
                    "任务归属已变化，请核对工作台记录")
            expected = revision
        elif case_revision is None:
            # 旧入口只给出页面快照，必须在同一次读取中核实当前任务并绑定其独立版本。
            state = sync.call(port)
            case_revision = next((row["revision"] for row in state["cases"] if row["id"] == ident), None)
            require(type(case_revision) is int and case_revision >= 0, "请核对建模任务版本")
            expected = revision
        else:
            # DSH 已核实目标，后续排队、启动和回读均不跟随页面切换。
            state = sync.call(port, dict(action="caseState", id=ident))
            require(state.get("caseId") == ident and state["workspaceRevision"] >= revision,
                    "任务或工作台版本已改变，请重新读取状态")
            expected = case_revision
        if claim_key is None:
            require(not state.get("owner"), "该任务已由其他会话认领")
        task = state.get("task") or {}
        if state.get("caseId") == ident and state["revision"] != expected:
            raise ValueError(f"任务版本已改变，请重新读取状态。当前 caseRevision={state['revision']}，"
                             f"modelInputHash={task.get('modelInputHash') or '未设置'}")
        require((task.get("id"), state["revision"], task.get("modelInputHash")) == (ident, expected, input_hash),
                "任务、配置或工作台版本已改变，本次不登记，请重新读取状态")
        eligibility = plan(task, state.get("modelPlan"))
        require(eligibility["available"], eligibility["reason"])
        path = state.get("resourceRoot")
        require(isinstance(path, str) and Path(path).is_absolute(), "未提供资源记录目录，请先升级工作台服务")
        return task, Path(path)

    t, root = current()
    folder = Path(t["directory"])

    def recheck():
        task, resource_root = current()
        require(root == resource_root and task["directory"] == str(folder), "资源记录目录或工作目录已变更")

    with workspace(folder) as out:
        report = out / "readback.json"
        try:
            data = _admitted_build(root, t, out, mark, recheck)
            mark("完成重开检查")
            recheck()
            data.update(id=ident, revision=revision, modelInputHash=input_hash, timings=timeline,
                        sha256=artifacts(out), cutSha256=t["cut"]["aedbSha256"], xmlSha256=t["stackupFile"]["sha256"])
            if claim_key is None:
                data["buildCaseRevision"] = case_revision
            report.write_text(json.dumps(data, ensure_ascii=False, default=str, indent=2, allow_nan=False), encoding="utf-8")
            event = dict(action="builtModel", id=ident, revision=revision, modelInputHash=input_hash,
                         run=out.name, reportSha256=digest(report))
            if claim_key is not None:
                event.update(caseId=ident, claimKey=claim_key)
            else:
                event.update(buildCaseRevision=case_revision)
            state = sync.call(port, event)
            task = state["task"]
            require(task["id"] == ident and task["phase"] == 1 and task["model"] == str(out / "Initial.aedt"),
                    "请在工作台核对审模状态")
            result = dict(ok=True, id=ident, revision=state["revision"], model=task["model"], report=str(report),
                          warnings=data.get("messages", [])[:5], validated=True, solved=False, elapsed=round(time.monotonic() - start, 2))
            if claim_key is None:
                require(state.get("caseId") == ident and state["revision"] == case_revision + 1
                        and state["workspaceRevision"] > revision, "请核对原任务的建模回执和版本")
                result.update(revision=state["workspaceRevision"], caseRevision=state["revision"])
            return result
        except Exception as exc:
            failure = out / "failure.txt"
            try:
                failure.write_text(traceback.format_exc(), encoding="utf-8")
            except OSError as diagnostic:
                failure = f"未写入，{diagnostic}"
            if isinstance(exc, DesktopUnconfirmed):
                try:
                    mark(INTERRUPTED)
                except OSError:
                    pass
                raise DesktopUnconfirmed(f"{exc}。已保留 build-{out.name} 占位和建模锁。诊断文件 {failure}") from exc
            if isinstance(exc, BuildFailure):
                raise RuntimeError(f"{exc}。本批次已停止，未登记建模结果。诊断文件 {failure}") from exc
            raise RuntimeError(f"{timeline[-1]['step'] if timeline else '预检'}失败，{exc}。诊断文件 {failure}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--hash", required=True)
    args = parser.parse_args()
    try:
        # Consume before starting AEDT so neither the secret nor a command line reaches the solver.
        key = os.environ.pop("VIA_CASE_CLAIM_KEY", None)
        bound = os.environ.pop("VIA_BUILD_CASE_REVISION", None)
        result = run(args.port, args.id, args.revision, args.hash, claim_key=key,
                     case_revision=int(bound) if bound is not None else None)
    except Exception as exc:
        result = dict(ok=False, id=args.id, error=str(exc))
    print("VIA_RESULT " + json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
