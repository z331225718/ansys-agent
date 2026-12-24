"""在全新目录启动隔离的 JobQueue 优化实验，默认等待桌面分派。

<jobqueue>/.venv/Scripts/python.exe -B tests/optimization_lab.py --repo <jobqueue> --dir <新目录> --serial-only [--auto]

cases.json 就绪后桌面仅连接 <新目录>/workbench。核对 lab-report.json 后创建
<新目录>/stop 退出。--auto 直接调用同一请求接口，不需要桌面，验收后自行退出。
--serial-only 只准备 C、D 和一个 Worker。不指定该参数时另准备 A、B 并发组。
"""
from __future__ import annotations

import argparse
import base64
import cmath
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import math
from pathlib import Path
import secrets
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
sys.path[:0] = [str(HERE.parent.parent), str(HERE.parent)]
import jobqueue_cluster as cluster
from jobqueue_cluster import check
from jq_client import Client


def touchstone(model):
    """合成双端差分反射与传输曲线。只依赖几何，版号和任务名不参与计算。"""
    loss = 12 * (model["radiusMil"] - model["optimumMil"]) ** 2
    pitch = model["pitchMil"]
    rows = ["! SYNTHETIC mock 1=P1 2=N1 3=P2 4=N2", "# GHz S RI R 50"]
    for i in range(1341):
        freq = i / 20
        db = min(-5, -28 + loss + .14 * freq + .1 * pitch + math.sin(freq / 4))
        gamma = 10 ** (db / 20)
        reflection = f"{gamma:.12g} 0"
        # 两条无串扰的对称链路，端口 1→3、2→4。反射矩阵两端对角相等。
        # 保证 |反射| + |传输| < 1，加入随频率增加的损耗和与节距相关的相位。
        amplitude = (1 - gamma) * 10 ** (-(.05 + .16 * math.sqrt(freq)) / 20)
        through = cmath.rect(amplitude, -math.tau * freq * pitch / 1000)
        transmission = f"{through.real:.12g} {through.imag:.12g}"
        for r in range(4):
            values = [reflection if c == r else transmission if abs(r-c) == 2 else "0 0"
                      for c in range(4)]
            rows.append((f"{freq:g} " if r == 0 else "") + " ".join(values))
    return ("\n".join(rows) + "\n").encode("ascii")


def tdr_csv(model):
    """独立合成 Diff1 的阻抗下凹和回弹，仅用于检验时域数据流。"""
    rows = ["Time [ps],TDRZ(Diff1) [ohm]"]
    depth = 2 + 5 * abs(model["radiusMil"] - model["optimumMil"])
    for i in range(321):
        ps = i / 2
        t = ps - 1.5 * model["pitchMil"]
        ohm = 100 + depth * (.55 * math.exp(-((t - 24) / 14) ** 2) - math.exp(-(t / 9) ** 2))
        rows.append(f"{ps:g},{ohm:.6f}")
    return ("\n".join(rows) + "\n").encode("ascii")


def install_model(worker):
    """只在临时 Worker 子进程中替换固定样表，保留原生取消、日志和执行时长。"""
    original = worker._run_prototype_mock_solver

    def solve(job, work_dir, emit_log, check_cancelled):
        check(job["solver_mode"] == "mock" and job["solver"] == "ansys", "仅允许合成实验")
        entry = work_dir / job["entry_file"]
        model = json.loads(entry.read_bytes())
        check(model["synthetic"] is True and
              json.loads((entry.with_suffix(".aedb") / "edb.def").read_bytes()) == model,
              "合成几何与版图不一致")
        code = original(job, work_dir, emit_log, check_cancelled)
        if code == 0:
            entry.with_suffix(".s4p").write_bytes(touchstone(model))
            (work_dir / "Diff1_TDR.csv").write_bytes(tdr_csv(model))
            emit_log(f"SYNTHETIC L2 radius={model['radiusMil']} mil, 0-67 GHz, 1341 points")
        return code

    worker._run_prototype_mock_solver = solve


class LabClient(Client):
    """使用临时账号的正常 HTTP 客户端，不注入丢包。"""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.summaries = {}

    def submit(self, archive, **kwargs):
        check(kwargs["mode"] == "mock", "实验不允许真实求解")
        return super().submit(archive, **kwargs)

    def fetch(self, job_id, destination, *, mode):
        summary = super().fetch(job_id, destination, mode=mode)
        # 非最佳轮的文件会在同一次 tick 内被回收，先在内存中留下核对节点所需的摘要。
        self.summaries[job_id] = summary
        return summary


@contextmanager
def lab_cluster(repo, directory, workers):
    bootstrap = f"import runpy\nrunpy.run_path({str(HERE)!r})['install_model'](worker)\nworker.main()"
    check(cluster.WORKER.count("worker.main()") == 1, "请核对集群 Worker 启动入口")
    names = [f"lab-{secrets.token_hex(4)}-{i}" for i in range(1, workers+1)]
    with tempfile.TemporaryDirectory(dir=directory, prefix="jq-") as isolated, ExitStack() as stack:
        tmp = Path(isolated)
        with patch.object(cluster, "LostReply", LabClient):
            client = stack.enter_context(cluster.master(repo, tmp))
        with patch.object(cluster, "WORKER", cluster.WORKER.replace("worker.main()", bootstrap)):
            procs = [stack.enter_context(cluster.worker(repo, tmp, client.server, name)) for name in names]
        yield client, procs, {name: tmp / name for name in names}


def write_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def geometry(label, version):
    index = "ABCD".index(label)
    return dict(synthetic=True, label=label, version=version, layer="L2", pitchMil=24+index,
                optimumMil=7+index, radiusMil=6+index+int(version == "R2"))


def project(folder, model):
    folder.mkdir(parents=True)
    entry = folder / f"via_{model['label']}_{model['version']}.aedt"
    write_json(entry, model)
    edb = entry.with_suffix(".aedb")
    edb.mkdir()
    write_json(edb / "edb.def", model)
    return entry


def make_case(wb, label):
    from test_configs import config_xml
    from test_via_queue import act

    external = wb.root.parent / "projects" / label
    baseline, candidate = geometry(label, "R1"), geometry(label, "R2")
    model = project(external / "R1", baseline)
    state = act(wb, "new", name=f"合成通道 {label}", project=f"实验板 {label}",
                projectPath=str(external), refdes=f"U{1+'ABCD'.index(label)}", interface="BGA",
                p=f"TEST_{label}_P", n=f"TEST_{label}_N", route="L7", pins="A1,A2",
                design=f"Via{label}", model=str(model), version="R1", reviewed=True,
                evidence=f"隔离实验 {label} 合成签收，仅用于 mock")
    ident = state["task"]["id"]
    upload = act(wb, "upload", filename="config.xml", data=base64.b64encode(config_xml()).decode())
    frozen = act(wb, "freeze", hash=upload["config"]["hash"])
    directory = Path(frozen["task"]["directory"])
    entry = project(directory / "candidates" / "R2", candidate)
    before, after = baseline["radiusMil"], candidate["radiusMil"]
    change = dict(version="R2", entry=str(entry), baseVersion="R1", kind="antiPad", layer="L2",
                  detail=f"合成 {label} 调整 L2 反焊盘半径 {before} → {after} mil",
                  beforeMil=before, afterMil=after, limitMil=10, gapMil=4, netChanged=True,
                  validated=True, readback=f"合成回读 {label} L2 半径 {after} mil，模拟实铜变化和校验")
    return ident, wb.read()["caseVersions"][ident], dict(mode="mock", ports=[1, 2, 3, 4], candidates=[change])


def prepare_lab(root, server, workers):
    import optimizer
    from workflow import Workbench

    wb = Workbench(root)
    write_json(root / "jobqueue.local.json", dict(server=server, allowReal=False))
    write_json(root / "capacity.local.json", dict(limits=dict(solve=workers), solve=dict(cores=1, memoryGB=1)))
    cases = []
    for label in ("CD" if workers == 1 else "ABCD"):
        ident, revision, plan = make_case(wb, label)
        # 隔离 Master 同时覆盖主动确认暂存和默认不改服务端两种策略。
        row = optimizer.authorize(root, ident, revision, plan, purge_staging=label in "AC")
        check(row["id"] == ident and row["state"] == "ready", "预授权失败")
        cases.append(dict(id=ident, revision=row["revision"], label=label, runId=row["runId"]))
    write_json(root.parent / "cases.json", [{k: c[k] for k in ("label", "id", "revision")} for c in cases])
    return cases


def auto_request(root, cases, rows, owner):
    import optimizer

    for case in cases:
        ident = case["id"]
        item = rows[ident]
        serial = case["label"] in "CD"
        if item["state"] == "completed":
            continue
        if serial and any(rows[c["id"]]["state"] != "completed" for c in cases if c["label"] in "AB"):
            return
        if item["state"] == "ready":
            optimizer.request(root, dict(action="optimizeRun", id=ident, revision=case["revision"],
                                         runId=case["runId"], ownerId=owner if serial else uuid4().hex,
                                         rootId=owner, execution="serial" if serial else "parallel"))
        if serial:
            return


def check_plots(plot, curve, tdr, source):
    """从独立的合成原始字节核对降采样后的两张图。仅适用本实验的对称无串扰 RI 矩阵。"""
    check(plot["source"] == source, "曲线来源标记不符")
    frequency, time_domain = plot["frequency"], plot["tdr"]
    lines = curve.splitlines()[2::4]
    check(2 < len(frequency) < len(lines) and frequency[0][0] == 0 and frequency[-1][0] == 67,
          "频域降采样缺少内部样点或端点")
    for point in frequency:
        # 对称且无串扰，SDD11 = S11、SDD21 = S13。读取每频点的第一行。
        f, r, _, _, _, re, im, *_ = map(float, lines[round(point[0] * 20)].split())
        expected = (f, 20 * math.log10(r), 20 * math.log10(math.hypot(re, im)))
        check(len(point) == 3 and all(math.isclose(x, y, abs_tol=.001) for x, y in zip(point, expected)),
              "频域曲线与合成 S4P 不符")
    # 321 个时域样点无需降采样，连同 0 ps 和 160 ps 两端逐点比对。
    check(time_domain == [list(map(float, row.split(b","))) for row in tdr.splitlines()[1:]],
          "时域曲线与 Diff1 TDR 不符")


def verify_round(wb, db, jobs, case, version, result, values):
    from opt_curves import evaluate
    from workflow import sha

    label, ident = case["label"], case["id"]
    jid = int(result["jobId"])
    job = jobs[jid]
    ticket = result["intentId"]
    row = db["queueJobs"][ticket]
    key = json.dumps([row["server"], jid], separators=(",", ":"))
    receipt = db["queueReceipts"][key]
    check(result["version"] == receipt["version"] == row["version"] == version
          and receipt["intentId"] == ticket
          and receipt["caseId"] == row["id"] == ident and row["jobId"] == jid
          and row["fetched"] and row["closed"] and row["name"] == job["job_name"]
          and receipt["createdAt"] == str(job["created_at"]), f"{label}/{version} 回执串案")
    model = geometry(label, version)
    project_dir = wb.root.parent / "projects" / label
    source = project_dir / "R1" if version == "R1" else wb.locations(db["tasks"][ident])[0] / "candidates" / version
    entry = source / f"via_{label}_{version}.aedt"
    edb = entry.with_suffix(".aedb") / "edb.def"
    check(all(json.loads(f.read_bytes()) == model for f in (entry, edb)), "合成模型与预期几何不同")
    manifest = {f.relative_to(source).as_posix(): dict(sha256=sha(f), size=f.stat().st_size) for f in (entry, edb)}
    encoded = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    project_hash = sha256(encoded).hexdigest()
    check(job["entry_file"] == entry.name and job["input_manifest"] == row["manifest"] == manifest
          and result["projectHash"] == project_hash
          and job["status"] == "SUCCEEDED" and job["solver_mode"] == "mock" and job["cleanup_verified"]
          and job["req_cores"] == job["req_ram_gb"] == 1, f"{label}/{version} 上传、资源或清理不符")
    directory = wb.root / "jobqueue" / ticket
    folder, archive = directory / "result", directory / "input.zip"
    curve = folder / entry.with_suffix(".s4p").name
    expected, tdr = touchstone(model), tdr_csv(model)
    storage = row["storage"]
    check(row["outputHashes"][curve.name] == sha256(expected).hexdigest() == result["curveHash"]
          and row["outputHashes"]["Diff1_TDR.csv"] == sha256(tdr).hexdigest(),
          f"{label}/{version} 回传曲线摘要与几何不符")
    if version == "R2":
        check(storage["state"] == "kept" and sha(archive) == row["archiveHash"]
              and all(sha(folder / name) == digest for name, digest in row["outputHashes"].items()),
              f"{label}/{version} 保留版的作业文件不完整")
        check(curve.read_bytes() == expected, f"{label}/{version} 返回结果与输入不符")
        score = evaluate(curve, values, ports=[1, 2, 3, 4])
    else:
        check(storage["state"] == "removed" and storage["bytes"] > len(expected)
              and not archive.exists() and not any(p.is_file() for p in folder.rglob("*")),
              f"{label}/{version} 已淘汰版仍有作业文件")
        # 按已核查的输入几何独立重算，不能把临时曲线写回作业目录。
        with tempfile.TemporaryDirectory() as tmp:
            reference = Path(tmp) / curve.name
            reference.write_bytes(expected)
            score = evaluate(reference, values, ports=[1, 2, 3, 4])
    check_plots(wb.state(ident)["roundPlots"][ticket], expected, tdr, "mock")
    check(score["mainOK"] == score["highOK"] == (version == "R2") and score["curveHash"] == result["curveHash"]
          and all(math.isclose(result[k], score[k], abs_tol=1e-6) for k in ("main", "high", "mainFreq", "highFreq")),
          f"{label}/{version} 冻结门限或回读分数错误")
    return dict(label=label, id=ident, version=version, jobId=jid, intentId=ticket,
                worker=job["assigned_worker_id"], created=job["created_at"],
                started=job["started_at"], finished=job["finished_at"],
                radiusMil=model["radiusMil"], projectHash=project_hash, curveHash=score["curveHash"],
                storage=storage["state"], freedBytes=storage.get("bytes", 0),
                main=score["main"], high=score["high"], passed=score["mainOK"] and score["highOK"])


def check_intervals(groups):
    for label, (first, second) in groups.items():
        check(first["created"] <= first["started"] < first["finished"]
              <= second["created"] <= second["started"] < second["finished"],
              f"{label} 的基线与候选时间区间异常")
    gap = groups["D"][0]["started"] - groups["C"][1]["finished"]
    check(groups["D"][0]["created"] >= groups["C"][1]["finished"], "D 案未等待 C 案完成")
    overlap = []
    if "A" in groups:
        for a, b in zip(groups["A"], groups["B"]):
            seconds = min(a["finished"], b["finished"]) - max(a["started"], b["started"])
            check(seconds > 0 and a["worker"] != b["worker"], "A/B 两案未在独立节点上并发")
            overlap.append(round(seconds, 3))
    return dict(serialGapSeconds=round(gap, 3), parallelOverlapSeconds=overlap)


def verify_lab(root, client, paths, cases, rows):
    import capacity
    from workflow import Workbench

    wb = Workbench(root)
    db = wb.read()
    jobs = {j["job_id"]: j for j in client._request("/api/jobs")["jobs"]}
    workers = client._request("/api/workers")["workers"]
    check(len(jobs) == len(db["queueJobs"]) == len(db["queueReceipts"]) == 2 * len(cases),
          "作业与回执数量不符")
    for jid, job in jobs.items():
        summary = client.summaries[jid]
        row = next(j for j in db["queueJobs"].values() if j["jobId"] == jid)
        purge = row["purgeStaging"] and row["version"] == "R1"
        staged = next(iter(paths.values())).parent / "master" / "staging" / str(jid) / "result.zip"
        check(staged.is_file() == (not purge)
              and row["storage"].get("staging") == ("acknowledged" if purge else None),
              f"作业 {jid} 的服务端暂存与授权不符")
        check(summary["execution_engine"] == "PROTOTYPE_MOCK" and summary["status"] == "SUCCEEDED"
              and summary["job_id"] == jid and summary["compute_host"] == job["assigned_worker_host"],
              f"作业 {jid} 返回结果与节点不符")
    check(set(paths) == {w["worker_id"] for w in workers} == {j["assigned_worker_id"] for j in jobs.values()}
          and all(j["assigned_worker_host"] == j["assigned_worker_id"] for j in jobs.values()),
          "分配节点与实验 Worker 不一致")
    view = capacity.snapshot(root)
    check(not any(view["used"].values()) and not view["entries"]
          and all(not w["allocated_cores"] and not w["allocated_ram_gb"] for w in workers)
          and all(not any(p.iterdir()) for p in paths.values()), "资源或工作目录未清理")
    owners, groups = {}, {}
    for case in cases:
        ident, label = case["id"], case["label"]
        row = rows[ident]
        task = db["tasks"][ident]
        check(row["runId"] == case["runId"] and row["revision"] == case["revision"]
              and row["state"] == "completed" and row["settled"] and row["mode"] == "mock"
              and row["best"] == "R2" and len(row["rounds"]) == 2 and row["used"] == 1
              and not task["rounds"] and not task["submission"] and not task["intent"],
              f"{label} 计划、收尾、选版或模拟结果隔离异常")
        owners[label] = {k: row[k] for k in ("execution", "ownerId", "rootId")}
        groups[label] = [verify_round(wb, db, jobs, case, v, r, task["frozenValues"])
                         for v, r in zip(("R1", "R2"), row["rounds"])]
        check(all(groups[label][0][k] > groups[label][1][k] for k in ("main", "high")), "候选未改善")
    check(owners["C"] == owners["D"] and owners["C"]["execution"] == "serial"
          and owners["C"]["ownerId"] and owners["C"]["ownerId"] == owners["C"]["rootId"],
          "串行任务未归属同一根会话")
    if "A" in owners:
        a, b = owners["A"], owners["B"]
        check(a["execution"] == b["execution"] == "parallel" and a["rootId"] == b["rootId"]
              and len({a["rootId"], a["ownerId"], b["ownerId"]}) == 3, "并发归属有误")
    rounds = [r for pair in groups.values() for r in pair]
    check(all(len({r[k] for r in rounds}) == len(jobs)
              for k in ("jobId", "intentId", "curveHash", "projectHash")), "作业或结果重复")
    return dict(engine="PROTOTYPE_MOCK", jobs=rounds, workers=sorted(paths), owners=owners, cases=cases,
                cleanupVerified=True, **check_intervals(groups))


def exercise(repo, directory, *, auto, serial_only):
    import optimizer

    root = directory / "workbench"
    owner = uuid4().hex if auto else None
    deadline = time.monotonic() + (180 if auto else 45*60)
    stop = directory / "stop"
    with lab_cluster(repo, directory, 1 if serial_only else 2) as (client, procs, paths):
        cases = prepare_lab(root, client.server, len(paths))
        print(f"ready {directory / 'cases.json'}", flush=True)
        while not stop.exists():
            check(time.monotonic() < deadline, "优化实验等待超时")
            check(all(p.poll() is None for p in procs), "隔离 Worker 提前退出")
            rows = {r["id"]: r for r in optimizer.status(root)["cases"]}
            check(set(rows) == {c["id"] for c in cases}, "预授权列表变化")
            if all(r["state"] == "completed" and r["settled"] for r in rows.values()):
                report = verify_lab(root, client, paths, cases, rows)
                report["requestSource"] = "auto" if auto else "external"
                write_json(directory / "lab-report.json", report)
                print(f"verified {len(report['jobs'])} mock jobs", flush=True)
                while not auto and not stop.exists() and time.monotonic() < deadline:
                    time.sleep(.5)
                return
            if auto:
                check(not any(r["state"] in ("failed", "blocked", "paused") for r in rows.values()),
                      "优化中断，请查看实验工作台")
                auto_request(root, cases, rows, owner)
            optimizer.tick(root, client=client)
            time.sleep(.25)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--auto", action="store_true", help="本地模拟请求，无需桌面")
    parser.add_argument("--serial-only", action="store_true", help="仅 C、D 串行组，一个 Worker")
    args = parser.parse_args()
    repo, directory = args.repo.resolve(), args.dir.resolve()
    check(Path(sys.prefix).resolve() == repo / ".venv" and (repo / "server/main.py").is_file()
          and (repo / "worker/worker.py").is_file(), "请用指定 JobQueue 源码的 .venv 运行")
    check(not directory.is_relative_to(repo) and not args.dir.is_symlink(), "实验目录须独立于 JobQueue 仓库")
    directory.mkdir(parents=True, exist_ok=False)
    exercise(repo, directory, auto=args.auto, serial_only=args.serial_only)


if __name__ == "__main__":
    run()
