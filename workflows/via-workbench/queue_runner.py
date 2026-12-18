"""当前工作台进程的显式优化轮询。不开启授权，不接管手工入队的作业。"""
from __future__ import annotations

from pathlib import Path
import threading

from jq_client import Client, normalize_server


_INTERVAL = 2
_STOPPED = "优化调度已停止。远端作业不会被取消。"
_RUNNING = "只推进已授权且由 DSH 分派的优化计划。"


class Runner:
    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._closed = False
        self._state = "stopped"
        self._message = "优化调度未启动。"

    def _view(self):
        return dict(state=self._state, message=self._message)

    def status(self):
        with self._lock:
            return self._view()

    def start(self, root: Path, project_root: Path | None, server: str):
        """调用者须在工作台记录锁内确认工程师的启动请求和配置版本。"""
        import queue_config

        with self._lock:
            if self._closed:
                raise ValueError("工作台正在退出，不能启动调度。")
            if self._state in ("running", "stopping"):
                raise ValueError("本工作台已有优化调度在运行或收尾。")
            server = normalize_server(server)
            try:
                stamp = queue_config.stamp(root)
                # 固定本次运行的服务和凭据。即使配置在单轮期间变化，也不能给新地址发送旧令牌。
                client = Client(server, queue_config.saved_token(root, server))
            except (ValueError, OSError, RuntimeError):
                raise ValueError("请核对服务器和当前用户保存的令牌，再启动优化调度。") from None
            self._stop.clear()
            self._state, self._message = "running", _RUNNING
            try:
                thread = threading.Thread(target=self._watch, name="via-optimization-watch", daemon=True,
                                          args=(root, project_root, client, stamp))
                thread.start()
                self._thread = thread
            except RuntimeError:
                self._state, self._message = "failed", "无法启动优化调度。"
                raise ValueError(self._message) from None
            return self._view()

    def stop(self):
        with self._lock:
            if self._state == "running":
                self._state, self._message = "stopping", "正在结束当前轮询。远端作业不会被取消。"
                self._stop.set()
            return self._view()

    def close(self):
        """服务退出时封闭新启动入口，已进入当前轮次的派发仍需保留回执。"""
        with self._lock:
            self._closed = True
            thread = self._thread
        self.stop()
        if thread is not None:
            thread.join()

    def _watch(self, root, project_root, client, stamp):
        state, message = "stopped", _STOPPED
        try:
            import optimizer
            import queue_config
            from serve import record_lock

            while not self._stop.is_set():
                with record_lock(root):
                    if queue_config.stamp(root) != stamp:
                        state, message = "failed", "队列配置或凭据已变化，调度已停止。请核对后重新启动。"
                        break
                if self._stop.is_set():
                    break
                # tick 逐案加锁、校验授权和队列地址，已提交的意图仅对账。
                errors = optimizer.tick(root, client=client, project_root=project_root)
                if errors:
                    with self._lock:
                        if self._state == "running":
                            self._message = "有计划待核对，请查看「多案例优化」。其他计划继续轮询。"
                if self._stop.wait(_INTERVAL):
                    break
        except Exception:
            # 绝不把异常原文、服务器响应或凭据送往面板或后台线程日志。
            state, message = "failed", "优化调度已停止，请核对配置、记录和在途作业。"
        with self._lock:
            self._state, self._message = state, message
