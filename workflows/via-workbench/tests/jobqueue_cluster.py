"""可选集成测试，使用 JobQueue 的 venv 和源码，在随机回环端口执行两个合成 mock 作业。

    <jobqueue>/.venv/Scripts/python.exe -B tests/jobqueue_cluster.py --repo <jobqueue>

只模拟两台机器的主机名和隔离锁。Master、派单、Worker、HTTP 传输和解包走实际实现。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from jq_client import Client


def check(ok, message):
    if not ok:
        raise AssertionError(message)


@contextmanager
def master(repo, tmp):
    # 必须先设置路径再导入 JobQueue，禁止回退到仓库 data。
    data = tmp / "master"
    os.environ.update(JOBQUEUE_DATA_DIR=str(data), JOBQUEUE_DB_PATH=str(data / "test.db"),
                      JOBQUEUE_DEMO_ROOT=str(tmp / "demos"), JOBQUEUE_HOST="127.0.0.1",
                      JOBQUEUE_PORT="0", JOBQUEUE_LICENSE_LIMITS="{}", JOBQUEUE_RAM_RESERVE_GB="0",
                      JOBQUEUE_HEARTBEAT_TIMEOUT="18", JOBQUEUE_DEAD_REQUEUE="30")
    sys.path.insert(0, str(repo))
    import uvicorn
    from server import config, db, main

    check(Path(main.__file__).resolve() == repo / "server" / "main.py"
          and config.DATA_DIR == data and db.DB_PATH == data / "test.db"
          and config.STAGING_DIR == data / "staging" and config.DEMO_ROOT == tmp / "demos",
          "临时 Master 的源码或数据路径不符")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(main.app, host=host, port=port, log_level="critical",
                                               access_log=False, lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                check(thread.is_alive() and time.monotonic() < deadline, "临时 Master 未能启动")
                time.sleep(.05)
            # 注册一次性账号，不从工作台配置、命令行或环境变量读取用户凭据。
            conn = http.client.HTTPConnection(host, port, timeout=5)
            try:
                body = json.dumps(dict(username="cluster_test", password=secrets.token_hex(16)))
                conn.request("POST", "/api/auth/register", body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                check(response.status == 200, "临时账号注册失败")
                token = json.loads(response.read())["session_token"]
            finally:
                conn.close()
            yield LostReply(f"http://{host}:{port}", token, timeout=5)
        finally:
            server.should_exit = True
            thread.join(10)
            check(not thread.is_alive(), "临时 Master 未正常退出")


class LostReply(Client):
    """在 Master 确认落库后丢弃第一份回执，模拟客户端断线。"""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lock = threading.Lock()
        self.posts = []
        self.lost = None

    def submit(self, archive, **kwargs):
        check(kwargs["mode"] == "mock", "本联测仅允许 mock")
        with self.lock:
            self.posts.append(kwargs["name"])
            check(len(set(self.posts)) == len(self.posts) <= 2, "同一意图重复提交")
        job = super().submit(archive, **kwargs)
        with self.lock:
            if self.lost is None:
                self.lost = job["job_id"]
                raise ValueError("联测模拟断线，丢弃首次提交回执")
        return job


# 独立进程模拟同一物理机上的不同节点。父进程异常退出、管道关闭后自动退出。
WORKER = """
import os, sys, threading
sys.path.insert(0, sys.argv.pop(1))
name = sys.argv.pop(1)
from worker import worker
worker._INSTANCE_NAME += "." + name
worker.socket.gethostname = lambda: name
worker.get_primary_ip = lambda: "127.0.0.1"
def watch_parent():
    sys.stdin.buffer.read(1)
    os._exit(0)
threading.Thread(target=watch_parent, daemon=True).start()
worker.main()
"""


@contextmanager
def worker(repo, tmp, server, name):
    config = tmp / f"{name}.json"
    # 不设 exe、环境变量或搜索模式，Worker 无法发现或启动商业求解器。
    config.write_text(json.dumps({"solvers": {"ansys": {}}, "heartbeat_interval_sec": .5}))
    env = {k: os.environ[k] for k in ("SystemRoot", "PATH", "LANG") if k in os.environ}
    env.update(TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp))
    # Worker 只依赖标准库，直启同版本解释器，避免在 Windows 上留下 venv 启动器的子进程。
    proc = subprocess.Popen(
        [sys._base_executable, "-I", "-B", "-c", WORKER, str(repo), name,
         "--server", server, "--worker-id", name, "--config", str(config),
         "--scratch", str(tmp / name), "--cores", "1", "--poll-interval", "0.2"],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=tmp, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        yield proc
    finally:
        proc.stdin.close()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)


def exercise(repo, tmp, client):
    from via_queue import Manager
    from test_via_queue import prepared

    root = tmp / "workbench"
    root.mkdir()
    (root / "jobqueue.local.json").write_text(json.dumps({"server": client.server}))
    (root / "capacity.local.json").write_text(json.dumps({"solve": {"cores": 1, "memoryGB": 1}}))
    first = prepared(root, "A")
    manager = Manager(root, client=client)
    tickets = {manager.enqueue(*first, mode="mock")}
    tickets.add(manager.enqueue(*prepared(root, "B"), mode="mock"))
    check(len(tickets) == 2, "两次派发意图应不同")
    missing = manager.tick(dispatch=True)
    pending = manager.status()
    check(client.lost is not None and len(client.posts) == 2 and len(missing) == 1
          and [j["intentId"] for j in pending["jobs"] if j["state"] == "UNKNOWN" and j["jobId"] is None]
          == missing and pending["used"]["solve"] == 2, "丢失回执后应保留未决记录及两份资源占用")
    manager = Manager(root, client=client)
    check(not manager.tick(), "找回回执时同步失败")
    bound = manager.status()["jobs"]
    check(len(bound) == 2 and all(j["jobId"] for j in bound)
          and client.lost in {int(j["jobId"]) for j in bound}, "重建 Manager 后未找回丢失的回执")

    names = {f"test-{secrets.token_hex(4)}-{i}" for i in (1, 2)}
    with ExitStack() as stack:
        procs = [stack.enter_context(worker(repo, tmp, client.server, name)) for name in names]
        deadline = time.monotonic() + 45
        while True:
            check(all(p.poll() is None for p in procs), "隔离 Worker 提前退出")
            manager.tick()
            view = manager.status()
            rows = view["jobs"]
            if len(rows) == 2 and all(r["fetched"] for r in rows):
                break
            check(time.monotonic() < deadline, "未在期限内收回两个作业的结果")
            time.sleep(.25)

        jobs = client._request("/api/jobs")["jobs"]
        workers = client._request("/api/workers")["workers"]
        ids = {j["job_id"] for j in jobs}
        check(len(client.posts) == len(jobs) == len(ids) == 2
              and ids == {int(r["jobId"]) for r in rows}
              and {r["intentId"] for r in rows} == tickets, "提交或作业绑定并非一一对应")
        check({j["assigned_worker_id"] for j in jobs} == names == {w["worker_id"] for w in workers}
              and {j["assigned_worker_host"] for j in jobs} == names, "没有分配到两个独立节点")
        check(all(j["status"] == "SUCCEEDED" and j["solver_mode"] == "mock" and j["cleanup_verified"]
                  and j["req_cores"] == j["req_ram_gb"] == 1
                  and set(j["input_manifest"]) == {"test.aedt", "test.aedb/edb.def"} for j in jobs),
              "作业状态、资源申请、上传范围或清理确认不符")
        overlap = min(j["finished_at"] for j in jobs) - max(j["started_at"] for j in jobs)
        check(overlap > 0, "两个作业没有同时运行")
        check(not any(view["used"].values()) and not view["entries"]
              and all(not w["allocated_cores"] and not w["allocated_ram_gb"] for w in workers)
              and all(not any((tmp / name).iterdir()) for name in names), "本地或远端资源未归还")
        for row in rows:
            folder = root / "jobqueue" / row["intentId"] / "result"
            report = json.loads((folder / "_jobqueue_run_summary.json").read_bytes())
            job = next(j for j in jobs if j["job_id"] == int(row["jobId"]))
            check(report["execution_engine"] == "PROTOTYPE_MOCK" and report["status"] == "SUCCEEDED"
                  and report["job_id"] == job["job_id"] and report["compute_host"] == job["assigned_worker_host"]
                  and any(folder.glob("*.s4p")), "结果摘要、引擎或返回文件不符")
        return dict(jobs=sorted(ids), workers=len(workers), overlapSeconds=round(overlap, 3),
                    engine="PROTOTYPE_MOCK", posts=len(client.posts), recovered=client.lost,
                    cleanupVerified=True)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    repo = parser.parse_args().repo.resolve()
    check((repo / "server" / "main.py").is_file() and (repo / "worker" / "worker.py").is_file(),
          "请提供 JobQueue 源码根目录")
    check(Path(sys.prefix).resolve() == (repo / ".venv").resolve(), "请用 JobQueue 的 .venv 运行本脚本")
    with tempfile.TemporaryDirectory(prefix="via-jq-") as folder:
        tmp = Path(folder).resolve()
        with master(repo, tmp) as client:
            result = exercise(repo, tmp, client)
    check(not tmp.exists(), "临时目录未清理")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    run()
