"""快速建模的原生进程边界。只有监督进程可提交工作台回执。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import traceback

import capacity


class DesktopUnconfirmed(RuntimeError):
    """仍可能有写入。保留本批次的锁和资源，不自动重派。"""


class BuildFailure(RuntimeError):
    """已确认原生进程退出，当前批次不会提交结果。"""


# PyAEDT 默认启动等待 120 秒。母进程另行限时，以防 DLL 阻塞或退出清理挂住。
LIMITS = dict(prepare=120, preflight=60, startup=135, stackup=60, closing=45, finished=20)
DESKTOP_PHASES = ("startup", "active", "stackup", "edb")
STACKUP_PHASES = ("preflight", "stackup")
STEP_SECONDS = 300
TOTAL_SECONDS = 810  # 另有最长 300 秒排队，给宿主 20 分钟上限留出回读时间。
EXIT_GRACE = 8


class NativeWatch:
    """只在独立的建模子进程中使用。保留本次启动的系统句柄，不扫描其他 AEDT。"""

    def __init__(self, root, key, send):
        self.root, self.key, self.send = root, key, send
        self.phase = "prepare"
        self.changed = time.monotonic()
        self.pid = None
        self.process = None

    def check_deadline(self):
        if self.phase in STACKUP_PHASES and time.monotonic() - self.changed >= LIMITS[self.phase]:
            # 即使原生调用在监督超时后恢复，也不能再启动 AEDT 或继续后面的建模步骤。
            raise TimeoutError("叠层操作已超时，停止后续建模")
        if self.phase in DESKTOP_PHASES and self.process and self.process.poll() is not None:
            raise RuntimeError(f"AEDT 进程 {self.pid} 已退出")

    def step(self, name, phase):
        if phase != "closing":
            self.check_deadline()
        self.phase = phase
        self.changed = time.monotonic()
        try:
            self.send("step", [name, phase])
        except BrokenPipeError:
            if phase != "closing":
                raise

    def _track(self, pid):
        if self.pid is not None:
            if self.pid != pid:
                self.send("mismatch", pid)
                raise RuntimeError("AEDT 启动进程与连接进程不符，停止建模")
            return
        self.pid = pid
        self.send("desktop", pid)
        capacity.note_desktop(self.root, self.key, pid)

    def _wait_desktop(self):
        code = self.process.wait()
        if self.phase in ("closing", "closed") and code == 0:
            return
        try:
            self.send("crash", code)
        finally:
            # 只有刚启动的 AEDT 确已退出且其客户端仍卡在启动或 RPC 时，
            # 才让这个一次性 Python 自行结束。绝不打断独立 EDB 写入或终止 AEDT。
            time.sleep(3)
            if self.phase in ("startup", "active", "stackup"):
                os._exit(71)

    def launch(self, api, version):
        # PyAEDT 1.3 的 launch_aedt 在等待 gRPC 前丢弃 Popen 结果。仅在这个
        # 子进程的 desktop 模块构造 Desktop 时观察原调用，不改变命令或系统 subprocess。
        original = api.subprocess
        watch = self

        class LaunchObserver:
            def __getattr__(self, name):
                return getattr(original, name)

            def Popen(self, args, *rest, **options):
                target = (isinstance(args, (list, tuple)) and "-grpcsrv" in args
                          and Path(args[0]).name.lower() in ("ansysedt.exe", "ansysedt"))
                if target and watch.process is not None:
                    raise RuntimeError("本批次已启动 AEDT，禁止再次启动")
                proc = original.Popen(args, *rest, **options)
                if target:
                    watch.process = proc
                    watch._track(proc.pid)
                    threading.Thread(target=watch._wait_desktop, daemon=True).start()
                    watch.step("连接 AEDT", "startup")
                return proc

        api.subprocess = LaunchObserver()
        try:
            # 等到核准启动 PID 后，由 native_build 显式关闭本批会话。
            desktop = api.Desktop(version=version, new_desktop=True, non_graphical=True, close_on_exit=False)
        finally:
            api.subprocess = original
        if not desktop or not desktop.launched_by_pyaedt or not desktop.aedt_process_id:
            raise RuntimeError("无法确认新 AEDT 会话，请核对启动日志")
        self._track(int(desktop.aedt_process_id))
        return desktop


def worker():
    # Ansys 及其子进程的标准输出只进日志。另存不可继承的回执通道。
    channel = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    guard = threading.Lock()

    def send(name, data):
        line = json.dumps([name, data], ensure_ascii=False, allow_nan=False, default=str).encode() + b"\n"
        with guard:
            remaining = memoryview(line)
            while remaining:
                remaining = remaining[channel.write(remaining):]

    try:
        job = json.load(sys.stdin.buffer)
        t, out = job["task"], Path(job["out"])
        root, key = Path(t["resourceRoot"]), "build-" + out.name
        capacity.adopt_build(root, key, t["id"], job["supervisor"])
        send("worker", os.getpid())
        from fast_model import native_build
        watch = NativeWatch(root, key, send)
        data = native_build(t, out, watch)
        if watch.process and watch.process.wait(timeout=1) != 0:
            raise RuntimeError(f"AEDT 关闭时异常退出，退出码 {_code(watch.process.returncode)}")
        send("result", data)
        return 0
    except BaseException as exc:
        traceback.print_exc()
        send("error", f"{type(exc).__name__}: {exc}"[:1500])
        return 1


def _exchange(proc, request, events):
    # 监督线程不能阻塞在子进程的管道读写或继承的句柄上。
    try:
        with proc.stdin:
            proc.stdin.write(request)
        with proc.stdout:
            for line in proc.stdout:
                events.put(json.loads(line))
    except (OSError, ValueError) as exc:
        events.put(("channelError", str(exc)))
    finally:
        events.put(("eof", None))


def _gone(pid):
    try:
        return not capacity.running(pid)
    except (OSError, ValueError):
        return False


def _code(value):
    return f"{value} (0x{value & 0xffffffff:08X})"


def _save(out, state):
    tmp = out / "build-state.tmp"
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(out / "build-state.json")
    except OSError:
        # 诊断写入失败不能导致误放行或中断对原生进程的监视。
        pass


def _monitor(proc, events, out, mark, notify=None):
    start = changed = time.monotonic()
    state = dict(step="准备建模副本", phase="prepare")
    phase = "prepare"
    error = result = dead = ended = None
    eof = mismatch = crashed = False
    _save(out, state)
    while True:
        try:
            event, data = events.get(timeout=0.2)
        except queue.Empty:
            event = None
        now = time.monotonic()
        if event == "worker":
            state["workerPid"] = data
        elif event == "desktop":
            state["desktopPid"] = data
        elif event == "step":
            previous = phase
            name, phase = data
            changed = now
            if notify and not crashed and (phase in STACKUP_PHASES or previous in STACKUP_PHASES):
                notify(phase if phase in STACKUP_PHASES else "active")
            if phase in ("closing", "closed") and not crashed:
                dead = None  # 已收到正常关机通知，最终独立回读无需存活的桌面进程。
            if phase == "closing":
                state["lastOperation"] = state["step"]
            state.update(phase=phase, step=name)
            mark(name)
        elif event == "crash":
            state["exitCode"] = data
            state["desktopExitCode"] = data
            if dead is None:
                dead = now
        elif event == "mismatch":
            mismatch = True
        elif event in ("result", "error"):
            if event == "result":
                result = data
            else:
                error = data
            phase, changed = "finished", now
        elif event == "channelError":
            error, mismatch = "建模通信中断，" + data, True
        elif event == "eof":
            eof = True
        pid = state.get("desktopPid")
        if pid and dead is None and phase in DESKTOP_PHASES and _gone(pid):
            dead = now
        # 正常退出时可能还有排队的 closing 消息。只在明确收到崩溃事件，
        # 或 PID 已消失且通道持续静默时，才给宿主发不可撤销的崩溃通知。
        if not crashed and (event == "crash" or (not event and dead is not None and now - dead >= 1)):
            crashed = True
            if notify:
                notify("crash")
        if event:
            _save(out, state)
        code = proc.poll()
        if code is not None:
            ended = ended or now
            if eof or (not event and now - ended >= 1):
                break
        if dead is not None and now - dead >= EXIT_GRACE:
            error = f"AEDT {pid} 已意外退出，原生建模进程尚未收尾"
            break
        if now - changed >= LIMITS.get(phase, STEP_SECONDS) or now - start >= TOTAL_SECONDS:
            error = "原生进程收尾超时" if phase == "finished" else "原生调用等待超时"
            if phase in STACKUP_PHASES:
                error += f"（本阶段上限 {LIMITS[phase]} 秒），请核对源板和 XML 导体层数及原生进程，勿重复启动"
            break

    pid = state.get("desktopPid")
    worker_pid = state.get("workerPid")
    unknown = (mismatch or code is None or not eof or
               (worker_pid and not _gone(worker_pid)) or
               (not pid and state["phase"] not in ("prepare", "preflight")) or
               (pid and not _gone(pid)) or (out / "Initial.aedt.lock").exists())
    if code is not None:
        state["workerExitCode"] = code
    if "exitCode" in state:
        error = f"AEDT {pid} 意外退出，退出码 {_code(state['exitCode'])}"
    elif crashed or (state["phase"] in DESKTOP_PHASES and pid and _gone(pid)):
        error = f"AEDT {pid} 已意外退出" + (f"，{error}" if error else "")
    if not unknown and code == 0 and not error and state["phase"] == "closed" and isinstance(result, dict):
        _save(out, dict(state, phase="done"))
        return result

    if not error:
        error = "未能确认原生进程和工程锁已释放" if unknown else "未收到完整建模回执"
    if code and "exitCode" not in state:
        state["exitCode"] = code
        error += f"，Python 退出码 {_code(code)}"
    _save(out, dict(state, phase="unknown" if unknown else "failed"))
    step = state.get("lastOperation", state["step"]) if state["phase"] == "closing" else state["step"]
    message = f"「{step}」失败，{error}。请核对批次 {out.name} 的 build-state.json 和原生日志"
    if unknown:
        raise DesktopUnconfirmed(message)
    raise BuildFailure(message)


def supervise(task, out, mark):
    def notify(phase):
        # 仅监督进程输出固定的阶段与任务编号。原生标准输出始终留在 native.log。
        print("VIA_STAGE " + json.dumps(dict(id=task["id"], phase=phase)), flush=True)

    request = json.dumps(dict(task=task, out=str(out), supervisor=os.getpid()), allow_nan=False).encode()
    env = os.environ.copy()
    for name in ("VIA_JOBQUEUE_TOKEN", "VIA_CASE_CLAIM_KEY", "PYAEDT_DESKTOP_PORT", "PYAEDT_DOC_GENERATION",
                 "PYAEDT_PROCESS_ID", "PYAEDT_DESKTOP_VERSION"):
        env.pop(name, None)
    with (out / "native.log").open("xb") as log:
        proc = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-X", "faulthandler", "-u", str(Path(__file__).resolve())],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        events = queue.Queue()
        threading.Thread(target=_exchange, args=(proc, request, events), daemon=True).start()
        return _monitor(proc, events, out, mark, notify)
    except (DesktopUnconfirmed, BuildFailure):
        raise
    except BaseException as exc:
        raise DesktopUnconfirmed(f"监督中断，请核对原生建模进程，{exc}") from exc


if __name__ == "__main__":
    sys.exit(worker())
