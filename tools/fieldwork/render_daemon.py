# SPDX-License-Identifier: MIT
"""实拍地图本机街景服务。仅在预热或缓存未命中时启动一个后台 Blender。"""

from __future__ import annotations

import atexit
from concurrent.futures import Future
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time

if __package__:
    from .common import is_campus_xy
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import is_campus_xy


WORKER = Path(__file__).resolve().with_name("blender_streetview_worker.py")
PREFIX = b"SVJSON:"
CACHE_NAME = re.compile(r"[0-9a-f]{24}\.jpg")


def find_blender(explicit=None) -> str | None:
    """显式路径优先。只有没指定时才在 PATH 或标准安装目录寻找。"""
    if explicit is not None:
        return shutil.which(os.fspath(explicit))
    exe = shutil.which("blender")
    if not exe and os.name == "nt" and os.environ.get("ProgramFiles"):
        root = Path(os.environ["ProgramFiles"]) / "Blender Foundation"
        for path in sorted(root.glob("Blender */blender.exe"), reverse=True):
            if path.is_file():
                return str(path)
    return exe


def validate_render_params(raw: dict) -> dict:
    """只接收有限的地图参数。进程命令、请求 ID 与写入路径由服务端生成。"""
    if not isinstance(raw, dict):
        raise ValueError("渲染参数须为 JSON 对象")

    def number(name, default=None):
        value = raw.get(name, default)
        if type(value) not in (int, float) or not -sys.float_info.max <= value <= sys.float_info.max:
            raise ValueError(f"{name} 须为有限数值")
        return float(value)

    x, y = number("x"), number("y")
    if not is_campus_xy((x, y)):
        raise ValueError("x、y 须为校内平面米制坐标")
    params = {"x": x, "y": y, "yaw_deg": (number("yaw_deg") + 180) % 360 - 180}
    for name, default, low, high in (
        ("pitch_deg", -4.0, -90, 90),
        ("fov_deg", 68.0, 20, 120),
        ("eye_height", 1.6, 0.1, 10),
    ):
        value = number(name, default)
        if not low <= value <= high:
            raise ValueError(f"{name} 须在 {low} 到 {high} 之间")
        params[name] = value
    for name, default, low, high in (
        ("width", 960, 320, 1920), ("height", 540, 180, 1080), ("samples", 24, 8, 128),
    ):
        value = raw.get(name, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} 须为 {low} 到 {high} 之间的整数")
        params[name] = value
    tod = raw.get("time_of_day", "day")
    if tod not in ("day", "night"):
        raise ValueError("time_of_day 须为 day 或 night")
    params["time_of_day"] = tod
    if type(raw.get("force", False)) is not bool:
        raise ValueError("force 须为布尔值")
    params["force"] = raw.get("force", False)
    return params


def render_cache_key(params: dict) -> str:
    """只量化缓存桶。渲染仍用第一次传入的精确机位，正西两侧共用同一桶。"""
    values = validate_render_params(params)
    values.pop("force")
    for name, step in (("x", 0.5), ("y", 0.5), ("yaw_deg", 2), ("pitch_deg", 2)):
        value = values[name] / step
        bucket = math.floor(abs(value) + 0.5)
        values[name] = -bucket if value < 0 else bucket
    values["yaw_deg"] %= 180
    payload = json.dumps(values, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()[:24]


def _read_messages(stream, messages):
    """持续排空 Blender 的日志，避免输出管道写满阻塞渲染。"""
    try:
        for line in stream:
            if not line.startswith(PREFIX):
                continue
            try:
                message = json.loads(line[len(PREFIX):])
            except (UnicodeError, ValueError):
                continue
            if isinstance(message, dict):
                messages.put(message)
    finally:
        messages.put(None)


def _send(process, message):
    # 使用 ASCII 转义，兼容 Windows 的非 UTF-8 控制台和中文缓存目录。
    process.stdin.write((json.dumps(message, ensure_ascii=True) + "\n").encode("ascii"))
    process.stdin.flush()


class StreetviewRenderDaemon:
    """一个线程独占子进程。HTTP 线程可并发调用，队列只保留最后一个等待者。"""

    def __init__(self, blend_file, cache_dir, blender_exe=None, idle_timeout_sec=900):
        self.blend_file = Path(blend_file).resolve() if blend_file else None
        self.cache_dir = Path(cache_dir).resolve()
        self.blender_exe = find_blender(blender_exe)
        self.idle_timeout_sec = float(idle_timeout_sec)
        if not math.isfinite(self.idle_timeout_sec) or self.idle_timeout_sec <= 0:
            raise ValueError("闲置超时须为正数")
        self._condition = threading.Condition()
        self._thread = None
        self._pending = None
        self._closed = False
        self._last_use = 0.0
        self.device = self.error = None
        if not self.blender_exe:
            self.error = "未找到 Blender"
        elif not self.blend_file or not self.blend_file.is_file():
            self.error = "未找到校园 Blender 底本"
        self.state = "disabled" if self.error else "idle"

    def status(self) -> dict:
        count = sum(1 for p in self.cache_dir.glob("*.jpg")
                    if CACHE_NAME.fullmatch(p.name) and p.is_file())
        with self._condition:
            return {"available": self.state != "disabled", "state": self.state,
                    "device": self.device, "error": self.error, "cache_count": count}

    def _start_locked(self):
        self._last_use = time.monotonic()
        if self.state in ("idle", "error"):
            self.state, self.error = "loading", None
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="streetview", daemon=True)
            self._thread.start()
            atexit.register(self.close)
        self._condition.notify_all()

    def warmup(self) -> dict:
        """非阻塞预热，轮询 status() 查看进度。"""
        with self._condition:
            if self.state != "disabled":
                self._start_locked()
        return self.status()

    def render(self, params: dict, force: bool = False) -> dict:
        """同步等待当前请求，缓存和被替换的请求立即返回。"""
        params = validate_render_params(params)
        key = render_cache_key(params)
        path = self.cache_dir / (key + ".jpg")
        refresh = params.pop("force") or force
        with self._condition:
            if self._closed:
                return {"ok": False, "error": "渲染服务已关闭"}
            self._last_use = time.monotonic()
            if self._pending:
                self._pending[1].set_result({"ok": False, "superseded": True})
                self._pending = None
            if not refresh and path.is_file() and path.stat().st_size:
                return {"ok": True, "key": key, "path": str(path), "cached": True,
                        "elapsed_ms": 0, "device": self.device}
            if self.state == "disabled":
                return {"ok": False, "error": self.error}
            result = Future()
            self._pending = (dict(params, id=key, out_path=str(path)), result)
            self._start_locked()
        return result.result()

    def close(self):
        """可重复调用，包括还在加载、渲染或长时间闲置时。"""
        with self._condition:
            self._closed = True
            self.state = "disabled"
            if self._pending:
                self._pending[1].set_result({"ok": False, "error": "渲染服务已关闭"})
                self._pending = None
            self._condition.notify_all()
        if self._thread:
            self._thread.join()
            atexit.unregister(self.close)

    def _receive(self, messages, expected, timeout):
        deadline = time.monotonic() + timeout
        while not self._closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Blender 响应超时")
            try:
                message = messages.get(timeout=min(0.5, remaining))
            except queue.Empty:
                continue
            if message is None:
                raise RuntimeError("Blender 意外退出，请检查底本及可用内存")
            if message.get("event") == expected:
                return message
        raise RuntimeError("渲染服务已关闭")

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._closed or self.state == "loading")
                if self._closed:
                    return
            try:
                self._session()
            except (OSError, RuntimeError, ValueError) as exc:
                with self._condition:
                    if self._closed:
                        return
                    self.state = "error"
                    self.error = str(exc) if isinstance(exc, RuntimeError) else "Blender 进程通信失败"
                    if self._pending:
                        self._pending[1].set_result({"ok": False, "error": self.error})
                        self._pending = None

    def _session(self):
        """独占进程直到闲置、关闭或协议异常。回收完成前不会启动下一个进程。"""
        command = [self.blender_exe, "--factory-startup", "-b", "--disable-autoexec",
                   str(self.blend_file), "--python-exit-code", "1", "-P", str(WORKER), "--"]
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        messages = queue.Queue()
        reader = threading.Thread(target=_read_messages, args=(proc.stdout, messages), daemon=True)
        reader.start()
        try:
            ready = self._receive(messages, "ready", 600)
            with self._condition:
                if self._closed:
                    return
                self.device, self.state = ready.get("device"), "ready"
                self._last_use = time.monotonic()
            while True:
                with self._condition:
                    while not self._closed and not self._pending:
                        remaining = self.idle_timeout_sec - (time.monotonic() - self._last_use)
                        if remaining <= 0:
                            self.state = "idle"
                            return
                        if proc.poll() is not None:
                            raise RuntimeError("Blender 意外退出")
                        self._condition.wait(min(remaining, 2))
                    if self._closed:
                        return
                    request, future = self._pending
                    self._pending = None
                    self.state, self.error = "rendering", None
                try:
                    _send(proc, request)
                    reply = self._receive(messages, "done", 900)
                    if reply.get("id") != request["id"]:
                        raise RuntimeError("街景请求 ID 不匹配")
                    if reply.get("ok") and not Path(request["out_path"]).is_file():
                        raise RuntimeError("Blender 未生成图片")
                except (OSError, RuntimeError, ValueError):
                    future.set_result({"ok": False, "error": "Blender 未完成渲染"})
                    raise
                with self._condition:
                    self._last_use = time.monotonic()
                    self.device = reply.get("device", self.device)
                    self.error = reply.get("error")
                    if not self._closed:
                        self.state = "ready"
                    reply.pop("event", None)
                    reply.pop("id", None)
                    future.set_result(dict(reply, key=request["id"], cached=False,
                                           path=request["out_path"]))
        finally:
            try:
                _send(proc, {"cmd": "quit"})
                proc.wait(timeout=12)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            try:
                proc.stdin.close()
            except OSError:
                pass
            reader.join()
            try:
                proc.stdout.close()
            except OSError:
                pass
            with self._condition:
                self.device = None
