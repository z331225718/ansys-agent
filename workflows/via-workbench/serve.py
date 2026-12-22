"""Serve one local via workbench on the IPv4 loopback interface."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import math
import re
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import configs
from workflow import Workbench


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/report.js": ("report.js", "text/javascript"),
    "/dag.js": ("dag.js", "text/javascript"),
    "/dag.css": ("dag.css", "text/css"),
    "/style.css": ("style.css", "text/css"),
    "/geometry.js": ("geometry.js", "text/javascript"),
    "/geometry.css": ("geometry.css", "text/css"),
    "/model-inputs.js": ("model-inputs.js", "text/javascript"),
    "/model-inputs.css": ("model-inputs.css", "text/css"),
    "/boards.js": ("boards.js", "text/javascript"),
    "/boards.css": ("boards.css", "text/css"),
    "/queue-settings.js": ("queue-settings.js", "text/javascript"),
    "/queue-settings.css": ("queue-settings.css", "text/css"),
}
MAX_BODY = 6 * 1024 * 1024
XML = "application/xml; charset=utf-8"
JSON = "application/json; charset=utf-8"


def fingerprint(files):
    """Compare an unpacked release and a Windows checkout without exposing local paths."""
    digest = sha256()
    for file in files:
        data = file.read_bytes()
        digest.update(data if file.suffix.lower() == ".exe" else data.replace(b"\r\n", b"\n"))
        digest.update(b"\0")
    return digest.hexdigest()[:12]


def ui_stamp():
    return fingerprint(WEB / name for name in sorted({asset[0] for asset in ASSETS.values()}))


def disk_build():
    plugin = ROOT / "dsh"
    version = json.loads((plugin / "package.json").read_bytes())["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][\w.-]+)?", version):
        raise ValueError("工作台版本格式错误")
    backend = [*sorted(ROOT.glob("*.py")), ROOT / "serdes_112g.json", *sorted(ROOT.glob("impedance_calc/*.py"))]
    for file in ("native/build.ps1", "native/engine_bridge.cpp", "native/bin/impedance_engine_bridge.exe"):
        path = ROOT / file
        if path.is_file():
            backend.append(path)
    return dict(version=version, backend=fingerprint(backend),
                plugin=fingerprint(plugin / name for name in ("index.js", "client.js", "package.json")))


@contextmanager
def record_lock(root: Path):
    """Serialize initialization and read/modify/write across DSH and standalone hosts."""
    root.mkdir(parents=True, exist_ok=True)
    # Closing the handle also releases the lock after an unexpected host exit.
    with (root / ".workbench.lock").open("a+b") as lease:
        if sys.platform == "win32":
            import msvcrt
            # LK_LOCK sleeps a full second on every collision. Poll briefly instead.
            deadline = time.monotonic() + 12.0
            pause = 0.01
            while True:
                lease.seek(0)
                try:
                    msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(pause)
                    pause = min(pause * 1.5, 0.1)
        else:
            import fcntl
            fcntl.flock(lease, fcntl.LOCK_EX)
        yield


def _finite_number(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("数值超出范围")
    return number


def pick_project_path():
    """独立进程承载 Windows 目录对话框，避免占用工作台锁或跨线程共享 Tk。"""
    if sys.platform != "win32":
        raise ValueError("请直接填写项目的本机绝对路径")
    import subprocess

    try:
        chosen = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--pick-folder"],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=300,
            creationflags=subprocess.CREATE_NO_WINDOW)
        return chosen.stdout.decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("目录选择器不可用或已超时，请直接填写项目路径") from exc


def _folder_dialog():
    import tkinter as tk
    from tkinter import filedialog

    window = tk.Tk()
    window.withdraw()
    try:
        window.attributes("-topmost", True)
        path = filedialog.askdirectory(parent=window, title="选择本项目的独立目录", mustexist=True)
        if path:
            print(Path(path))
    finally:
        window.destroy()


class SelectedWorkbench(Workbench):
    """单次请求的显示位置或已交接任务，不持久化窗口或会话。"""
    def __init__(self, source, selection, *, target=None):
        self.root, self.file, self.project_root = source.root, source.file, source.project_root
        self.selection, self.target = selection, target

    def read(self):
        db = super().read()
        self.original = db["current"], db["boardId"]
        if self.selection == "current":
            self.previous = self.original
            return db
        kind, _, ident = self.selection.partition("/")
        task = db["tasks"].get(ident) if kind == "task" else None
        if self.target and (not task or task["id"] != self.target):
            raise ValueError("原任务不存在，已停止，请核对原任务编号")
        db["current"] = task["id"] if task else None
        db["boardId"] = task.get("boardId") if task else (
            ident if kind == "board" and ident in db["boards"] else None)
        self.previous = db["current"], db["boardId"]
        return db

    def _save_records(self, db):
        # 背景写入不得把正在查看 B 的用户拉回 A。仅显式导航或创建改变默认位置。
        selected = db["current"], db["boardId"]
        task, board = self.original
        if selected == self.previous or self.target:
            saved = dict(db, current=task if task in db["tasks"] else None,
                         boardId=board if board in db["boards"] else None)
        else:
            saved = db
        super()._save_records(saved)
        if selected != self.previous:
            self.selection = ("task/" + selected[0] if selected[0] else
                              "board/" + selected[1] if selected[1] else "home")


class WorkbenchServer(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR could let two processes bind the same port.
    allow_reuse_address = False
    # index.html fetches 13+ assets concurrently; CPython's default backlog (5) drops SYNs on Windows.
    request_queue_size = 128
    workbench: Workbench

    def __init__(self, port: int):
        from queue_runner import Runner
        self.build = disk_build()
        self.lock = threading.Lock()
        self.picker = threading.Lock()
        self.queue_probe = threading.Lock()
        self.runner = Runner()
        super().__init__(("127.0.0.1", port), Handler)

    def server_close(self):
        self.runner.close()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: WorkbenchServer
    timeout = 15
    server_version = "ViaWorkbench"
    sys_version = ""

    def _local(self) -> bool:
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        suffix = f":{self.server.server_port}" if self.server.server_port != 80 else ""
        return (
            len(hosts) == 1
            and hosts[0] in ("127.0.0.1" + suffix, "localhost" + suffix)
            and (not origins or origins == ["http://" + hosts[0]])
        )

    def _send(self, status: int, data: bytes, mime: str, *, download: str = ""):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        try:
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionError, TimeoutError):
            pass  # The browser closed the connection before the response arrived.

    def _error(self, status: int, message: str):
        data = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
        self._send(status, data, JSON)

    def _state(self, body: dict | None = None, *, compact=False):
        with self.server.lock, record_lock(self.server.workbench.root):
            workbench = self.server.workbench
            try:
                target = self.headers.get("X-Via-Task")
                selection = self.headers.get("X-Via-Selection")
                if target:
                    if (not getattr(self.server, "dsh", False) or not self._from_panel()
                            or not re.fullmatch(r"[0-9a-f]{14}", target)
                            or (body is None and not compact)):
                        raise ValueError("请从原 DSH 任务交接核对状态")
                    workbench = SelectedWorkbench(workbench, "task/" + target, target=target)
                elif selection:
                    if not re.fullmatch(r"current|home|(?:board|task)/[A-Za-z0-9_-]{1,80}", selection):
                        raise ValueError("显示位置无效，请重新选择任务")
                    workbench = SelectedWorkbench(workbench, selection)
                    workbench.task_drafts = getattr(self.server, "dsh", False)
                    version = self.headers.get("X-Via-Revision")
                    if version is not None:
                        if not re.fullmatch(r"[0-9]{1,16}", version):
                            raise ValueError("页面任务版本无效，请刷新")
                        workbench.view_revision = int(version)
                state = workbench.state() if body is None else workbench.act(body)
                if compact:
                    from sync import summary
                    state = summary(state)
                    if target:
                        state["workspaceRevision"] = state["revision"]
                        state["revision"] = state["caseRevision"]
                elif isinstance(state.get("queue"), dict):
                    state["queue"]["runner"] = self.server.runner.status()
            except ValueError as exc:
                status, state = 400, {"error": str(exc) or "操作参数无效"}
            else:
                status = 200
            # Capture mutable state before allowing another request to modify it.
            data = json.dumps(state, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(status, data, JSON)

    def _final_report(self):
        import antipad_extract
        import round_plots
        from final_report import render_final_report_html

        selections = self.headers.get_all("X-Via-Selection", [])
        if len(selections) != 1 or not re.fullmatch(r"task/[A-Za-z0-9_-]{1,80}", selections[0]):
            return self._error(400, "请先选择要导出的归档任务")
        ident = selections[0].split("/")[1]
        wb = self.server.workbench
        try:
            # Read a snapshot without state() refreshing unrelated board jobs.
            with self.server.lock, record_lock(wb.root):
                db = wb.read()
            task = db["tasks"].get(ident)
            if not task or task.get("id") != ident:
                return self._error(404, "找不到这个任务，请刷新后重新选择")
            if task.get("phase") != 5:
                return self._error(400, "任务尚未归档，无法导出 Final 报告")
            folder, _ = wb.locations(task)
            plans = db.get("optimizations", {})
            state = dict(task=task, optimizations=plans, plotSources=round_plots.sources(db, task),
                         antipadLayers=task.get("layers") or antipad_extract.cached_layers(wb.root, task),
                         roundPlots=round_plots.view(wb.root, task, plans.get(ident)))
            report = render_final_report_html(state, task_dir=folder, queue_root=wb.root)
        except ValueError as exc:
            return self._error(400, str(exc) or "归档数据不可用")
        except (OSError, RuntimeError):
            return self._error(500, "无法读取归档，请检查项目目录和文件权限")
        self._send(200, report["html"].encode("utf-8"), "text/html; charset=utf-8",
                   download=report["filename"])

    def _from_panel(self):
        host = self.server
        if getattr(host, "dsh", False):
            trusted = bool(getattr(host, "host_key", None)) and self.headers.get("X-Via-Host") == host.host_key
        else:
            trusted = self.headers.get("X-Via-Workbench") == "1"
        return trusted and self.headers.get("Sec-Fetch-Site") != "cross-site"

    def _queue_settings(self, body):
        """Human panel only. Keep credentials out of task actions, state, summaries and logs."""
        from queue_config import read, save, probe
        host = self.server
        if not self._from_panel():
            return self._error(403, "请从本机工作台配置 JobQueue")
        op = body["action"]
        wb = host.workbench
        try:
            if op == "queueConfigProbe":
                # Never hold the workspace or record lock across the remote GET.
                if not host.queue_probe.acquire(blocking=False):
                    return self._error(409, "正在测试连接，请稍后重试")
                try:
                    result = probe(wb.root, body)
                finally:
                    host.queue_probe.release()
            elif op == "queueConfigStop":
                result = host.runner.stop()
            elif op == "queueConfigStatus":
                result = host.runner.status()
            else:
                with host.lock, record_lock(wb.root):
                    if op == "queueConfigRead":
                        result = dict(read(wb.root), runner=host.runner.status())
                    elif op == "queueConfigSave":
                        runner = host.runner.status()
                        result = dict(save(wb.root, wb.read(), body,
                                           scheduler_running=runner["state"] in ("running", "stopping")),
                                      runner=runner)
                    elif op == "queueConfigStart":
                        data = read(wb.root)
                        if (not data["configured"] or not data["tokenSaved"] or body.get("confirm") is not True
                                or body.get("stamp") != data["stamp"] or body.get("server") != data["config"]["server"]):
                            raise ValueError("请先保存服务器和令牌，重新核对配置并确认启动")
                        result = host.runner.start(wb.root, wb.project_root, data["config"]["server"])
                    else:
                        return self._error(400, "未知的 JobQueue 配置操作")
        except ValueError as exc:
            return self._error(400, str(exc))
        except (OSError, RuntimeError):
            return self._error(500, "无法完成 JobQueue 操作，请核对记录目录权限和本机调度状态")
        self._send(200, json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8"), JSON)

    def _memory(self, body):
        from contextlib import contextmanager
        import memory_host
        if (not self._from_panel() or self.headers.get("X-Via-Task") and not getattr(self.server,"dsh",False)):
            return self._error(403, "仅接受本机授权请求")
        host = self.server

        @contextmanager
        def guard():
            with host.lock, record_lock(host.workbench.root):
                yield
        try:
            result = memory_host.execute(host.workbench, body, self.headers.get("X-Via-Task"),
                                         self.headers.get("X-Via-Selection"), guard)
        except PermissionError:
            return self._error(403, "任务归属或独立用户确认无效")
        except memory_host.Conflict:
            return self._error(409, "任务版本、上下文或请求已变化，请重新读取")
        except memory_host.MISSING:
            return self._error(400, "请核对任务、目标和候选证据")
        self._send(200, json.dumps(result, allow_nan=False).encode(), JSON)

    def _action(self, *, memory=False):
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            return self._error(415, "仅接受 application/json 格式的请求")
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1:
            return self._error(400, "请求必须提供唯一的 Content-Length")
        size = lengths[0]
        if not size.isascii() or not size.isdecimal():
            return self._error(400, "请求长度无效")
        if len(size) > 10 or int(size) > MAX_BODY:
            return self._error(413, "请求过大，最多允许 6 MiB")
        try:
            raw = self.rfile.read(int(size))
        except TimeoutError:
            return self._error(408, "请求超时")
        if len(raw) != int(size):
            return self._error(400, "请求内容不完整")
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_finite_number, parse_float=_finite_number)
        except (ValueError, RecursionError):
            return self._error(400, "请求内容必须为有效的 UTF-8 JSON")
        if not isinstance(body, dict) or not isinstance(body.get("action"), str) or not body["action"].strip():
            return self._error(400, "请在请求中提供操作名称 action")
        if memory:
            return self._memory(body)
        if body["action"] == "releaseInterrupted" and not self._from_panel():
            return self._error(403, "请从当前工作台解除中断")
        if body["action"] == "renameTask" and not self._from_panel():
            return self._error(403, "请从任务总控修改任务名称")
        if body["action"].startswith("queueConfig"):
            if len(raw) > 16384:
                return self._error(413, "JobQueue 配置过大")
            return self._queue_settings(body)
        if body["action"] == "optimizeRun" and (not getattr(self.server, "dsh", False) or
                self.headers.get("X-Via-Host") != self.server.host_key):
            return self._error(403, "请由 DSH 根会话或其专用子会话发起")
        if body["action"] == "pickProjectPath":
            if not self.server.picker.acquire(blocking=False):
                return self._error(409, "请先关闭已打开的目录选择器")
            try:
                path = pick_project_path()
                return self._send(200, json.dumps({"projectPath": path}).encode(), JSON)
            except ValueError as exc:
                return self._error(400, str(exc))
            finally:
                self.server.picker.release()
        self._state(body)

    def _dispatch(self):
        if not self._local():
            return self._error(403, "只允许本机同源访问")
        path = self.path.partition("?")[0]
        if self.command == "POST":
            if path == "/api/memory":
                return self._action(memory=True)
            if path == "/api/action":
                return self._action()
        elif path == "/api/version":
            # No task reads, paths or environment variables in the diagnostic payload.
            info = dict(running=self.server.build, disk=disk_build(), ui=ui_stamp())
            return self._send(200, json.dumps(info).encode(), JSON)
        elif path == "/api/state":
            return self._state()
        elif path == "/api/summary":
            return self._state(compact=True)
        elif path == "/api/final-report":
            return self._final_report()
        elif path == "/api/template":
            return self._send(200, configs.template_path().read_bytes(), XML, download="config.example.xml")
        elif path in ASSETS:
            filename, mime = ASSETS[path]
            data = (WEB / filename).read_bytes()
            if filename == "index.html" and b"__VIA_UI__" in data:
                data = data.replace(b"__VIA_UI__", ui_stamp().encode())
                data = data.replace(b"__VIA_RELEASE__", self.server.build["version"].encode())
            return self._send(200, data, mime + "; charset=utf-8")
        self._error(404, "找不到请求的资源")

    def _handle_request(self):
        try:
            self._dispatch()
        except Exception:
            self._error(500, "工作台处理请求时发生错误")

    do_GET = do_POST = _handle_request


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="启动本机过孔工作台")
    parser.add_argument("--root", type=Path, default=Path(".via-workbench"), help="本地记录目录")
    parser.add_argument("--project-root", type=Path, help="允许在此目录内自动读取签收工程旁的 config.xml")
    parser.add_argument("--context", type=Path, help="本地上下文 JSON 文件")
    parser.add_argument("--port", type=int, default=8770, help="监听端口，默认 8770")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--dsh", action="store_true", help="由本机 DSH 管理服务生命周期")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("端口号必须在 0 到 65535 之间")
    try:
        server = WorkbenchServer(args.port)
        server.dsh = args.dsh
    except OSError:
        parser.error(f"无法监听 127.0.0.1:{args.port}，请确认端口未被占用或用 --port 指定其他端口")
    with server:
        try:
            root = args.root.resolve()
            with record_lock(root):
                server.workbench = Workbench(root, args.context.resolve() if args.context else None,
                                             project_root=args.project_root)
        except (OSError, ValueError) as exc:
            parser.error(f"无法打开本地工作台，{exc}")
        url = f"http://127.0.0.1:{server.server_port}/"
        if args.dsh:
            server.host_key = secrets.token_hex(32)
            def parent_monitor():
                sys.stdin.buffer.read()
                server.shutdown()
            threading.Thread(target=parent_monitor, daemon=True).start()
            print(json.dumps({"service":"via-workbench", "port":server.server_port,
                              "hostKey":server.host_key}), flush=True)
        else:
            print(f"工作台已启动 {url}  按 Ctrl+C 停止服务", flush=True)
        if not args.dsh and not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    if sys.argv[1:] == ["--pick-folder"]:
        _folder_dialog()
    else:
        main()
