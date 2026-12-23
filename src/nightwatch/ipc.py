# -*- coding: utf-8 -*-
"""Local IPC for the desktop pet / other tools: tiny HTTP API on 127.0.0.1 only."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import IPC_FILE

MAX_BODY_BYTES = 64 * 1024  # POST 请求体上限，避免异常/恶意本地请求一次性读入超大 body


def _as_bool(value, default: bool = True) -> bool:
    """严格把 JSON/字符串布尔值转成 bool：避免 body {"on": "false"} 被 Python 当成真值。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        server_version = "NightWatch/0.1"

        def _send(self, code: int, payload: dict):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict:
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > MAX_BODY_BYTES:
                    return {}
                data = json.loads(self.rfile.read(n).decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def log_message(self, fmt, *args):  # silence default stderr logging
            return

        def do_GET(self):
            if self.path.rstrip("/") in ("/state", "/"):
                self._send(200, {"ok": True, "data": engine.status()})
            elif self.path.rstrip("/") == "/doctor":
                self._send(200, {"ok": True, "data": getattr(engine, "compat", {})})
            elif self.path.rstrip("/") == "/ping":
                self._send(200, {"ok": True, "app": "NightWatch"})
            else:
                self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0].rstrip("/")
            body = self._body()
            if getattr(engine, "read_only", False) and path in ("/toggle", "/switch", "/tier", "/restore"):
                self._send(409, {"ok": False, "error": "只读模式：未写入硬件，已拒绝该操作"})
                return
            try:
                if path == "/toggle":
                    on = engine.toggle()
                    self._send(200, {"ok": True, "switch_on": on, "data": engine.status()})
                elif path == "/switch":
                    on = engine.switch(_as_bool(body.get("on", True)))
                    self._send(200, {"ok": True, "switch_on": on, "data": engine.status()})
                elif path == "/tier":
                    engine.set_manual_tier(int(body["id"]))
                    self._send(200, {"ok": True, "manual_tier": engine.cfg["manual_tier"]})
                elif path == "/night":
                    enabled = body.get("enabled")
                    if enabled is not None:
                        enabled = _as_bool(enabled)
                    engine.set_night(enabled=enabled, start=body.get("start"), end=body.get("end"), tier=body.get("tier"))
                    self._send(200, {"ok": True, "night": engine.cfg["night"]})
                elif path == "/restore":
                    engine.restore_full()
                    self._send(200, {"ok": True, "data": engine.status()})
                else:
                    self._send(404, {"ok": False, "error": "not found"})
            except (ValueError, KeyError, TypeError) as e:
                self._send(400, {"ok": False, "error": f"参数错误：{e}"})
            except Exception as e:
                self._send(500, {"ok": False, "error": str(e)})

    return Handler


class IpcServer:
    def __init__(self, engine, port: int = 47653):
        self.engine = engine
        self.port = int(port)
        self._srv: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            self._srv = ThreadingHTTPServer(("127.0.0.1", self.port), make_handler(self.engine))
            self.port = int(self._srv.server_address[1])
        except OSError:
            return False
        self._thread = threading.Thread(target=self._srv.serve_forever, name="nw-ipc", daemon=True)
        self._thread.start()
        try:
            IPC_FILE.parent.mkdir(parents=True, exist_ok=True)
            IPC_FILE.write_text(json.dumps({"port": self.port, "url": f"http://127.0.0.1:{self.port}", "app": "NightWatch"}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return True

    def stop(self):
        had_srv = self._srv is not None
        if self._srv:
            try:
                self._srv.shutdown()
                self._srv.server_close()
            except Exception:
                pass
        if not had_srv:
            return
        # 只清理本实例写出的 ipc.json，避免误删另一个正在运行实例的文件
        try:
            if IPC_FILE.exists():
                data = json.loads(IPC_FILE.read_text(encoding="utf-8"))
                if int(data.get("port", -1)) == int(self.port):
                    IPC_FILE.unlink()
        except Exception:
            pass