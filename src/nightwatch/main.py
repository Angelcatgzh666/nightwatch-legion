# -*- coding: utf-8 -*-
"""NightWatch entry point.

Usage:
  python -m nightwatch                 # tray app (needs Administrator)
  python -m nightwatch status          # print current state (IPC if running, else one-shot read)
  python -m nightwatch toggle|on|off   # flip the one-click switch (via running instance)
  python -m nightwatch tier 2          # set manual tier
  python -m nightwatch night on|off    # night schedule on/off
  python -m nightwatch restore         # 回出厂设置（恢复出厂功耗基线）
  python -m nightwatch doctor          # 环境自检：管理员/机型/WMI/电池/功率/IPC；--json 输出机器可读报告
  python -m nightwatch snapshot        # raw hardware snapshot JSON
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

from . import doctor, helper
from .config import IPC_FILE, LOG_FILE, load_config


def _acquire_single_instance():
    """Windows 命名互斥体：保证同一时间只有一个守夜人引擎在跑。
    第二个实例若也启动引擎，两个引擎会同时读写 WMI/热模式并争抢 IPC 端口，导致写入失败。
    返回句柄（需在进程存活期间持有）表示拿到；返回 False 表示已有实例在运行。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    h = k32.CreateMutexW(None, False, "Local\\NightWatch_SingleInstance")
    if not h:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k32.CloseHandle(h)
        return False
    return h


def _ipc_base() -> str | None:
    try:
        return json.loads(IPC_FILE.read_text(encoding="utf-8"))["url"]
    except Exception:
        return None


def _http(method: str, path: str, payload: dict | None = None, timeout: float = 3.0) -> dict | None:
    base = _ipc_base()
    if not base:
        return None
    req = urllib.request.Request(base + path, method=method,
                                 data=(json.dumps(payload).encode("utf-8") if payload is not None else None),
                                 headers={"Content-Type": "application/json"})
    # 127.0.0.1 请求必须绕开系统代理，否则开着代理软件时本地 IPC 会莫名其妙失败
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": f"HTTP {e.code}"}
    except Exception:
        return None


def _print_status(st: dict):
    print("夜间静音:", "开启" if st.get("engaged") else "关闭", "| 生效档位:", st.get("tier_name") or "无")
    if st.get("read_only"):
        print("运行模式: 只读（未写入硬件）|", "；".join(st.get("read_only_reasons") or []))
    print("夜间时段:", st.get("night"), "| 当前在时段内:", st.get("night_active"))
    print("开关:", st.get("switch_on"), "| 手动档位:", st.get("manual_tier"))
    print("温度 CPU %s℃ / GPU %s℃ | 风扇 CPU %s RPM / GPU %s RPM (目标 ≤ %s)" % (
        st.get("cpuTemp"), st.get("gpuTemp"), st.get("cpuFan"), st.get("gpuFan"), st.get("fan_cap_rpm")))
    print("功耗墙 PL1 %sW PL2 %sW TGP %sW | 热模式 %s | CPU 频率上限 %s MHz | CPU 最大核心 %s" % (
        st.get("cpuPl1"), st.get("cpuPl2"), st.get("gpuTgp"), st.get("smartFanMode"),
        st.get("cpuFreqCap") if st.get("cpuFreqCap") else "不限",
        (str(st.get("cpuCoresCap")) + "%") if st.get("cpuCoresCap") else "不限"))
    print("电池:", st.get("battery"), "| 充电模式:", st.get("batt_charge_mode"))


def _one_shot_status():
    s = helper.snapshot()
    from .controller import read_battery
    b = read_battery()
    try:
        bm = helper.batt_read().get("state")
    except Exception as e:
        bm = f"读取失败: {e}"
    return {
        "engaged": None, "tier_name": None, "fan_cap_rpm": None, "night": load_config()["night"], "night_active": None,
        "switch_on": load_config().get("switch_on"), "manual_tier": load_config().get("manual_tier"),
        "cpuTemp": s.get("cpuTemp"), "gpuTemp": s.get("gpuTemp"), "cpuFan": s.get("cpuFan"), "gpuFan": s.get("gpuFan"),
        "cpuPl1": s.get("cpuPl1"), "cpuPl2": s.get("cpuPl2"), "gpuTgp": s.get("gpuTgp"), "smartFanMode": s.get("smartFanMode"),
        "battery": b, "batt_charge_mode": bm,
    }


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0].lower() if argv else "tray"

    if cmd == "doctor":
        # 守夜人正在运行时，优先读它启动时的自检结果（计划任务以管理员启动，与实际写入环境一致）；
        # 未运行时才在本进程即时探测。
        live = _http("GET", "/doctor")
        report = (live or {}).get("data") if live and live.get("ok") else None
        source = "运行中的守夜人实例（管理员启动环境）" if report and report.get("checks") else "本机即时探测"
        if not report or not report.get("checks"):
            report = doctor.probe_compat()
        if "--json" in argv[1:]:
            print(json.dumps({"source": source, "data": report}, ensure_ascii=False, indent=2))
        else:
            print(f"来源：{source}\n" + doctor.format_report(report))
        return 0 if report.get("ok") else 1
    if cmd == "snapshot":
        print(json.dumps(helper.snapshot(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "status":
        r = _http("GET", "/state")
        if r:
            _print_status(r["data"])
            return 0
        try:
            _print_status(_one_shot_status())
        except Exception as e:
            print(f"守夜人未在运行；直接读取硬件失败（需要管理员权限）：{e}")
            return 1
        return 0
    if cmd in ("toggle", "on", "off", "tier", "night", "restore"):
        if cmd == "toggle":
            payload = {}
            path = "/toggle"
        elif cmd in ("on", "off"):
            payload = {"on": cmd == "on"}
            path = "/switch"
        elif cmd == "tier":
            if len(argv) < 2:
                print("用法：python -m nightwatch tier <档位id，例如 2>")
                return 2
            try:
                tid = int(argv[1])
            except ValueError:
                print(f"档位 id 必须是整数：{argv[1]!r}")
                return 2
            payload = {"id": tid}
            path = "/tier"
        elif cmd == "night":
            if len(argv) < 2:
                print("用法：python -m nightwatch night on|off")
                return 2
            word = argv[1].strip().lower()
            if word not in ("on", "off", "1", "0", "true", "false", "yes", "no"):
                print(f"夜间开关参数应为 on|off：{argv[1]!r}")
                return 2
            payload = {"enabled": word in ("on", "1", "true", "yes")}
            path = "/night"
        else:
            payload = {}
            path = "/restore"
        r = _http("POST", path, payload)
        if not r:
            print("守夜人未在运行（或 IPC 不可达）")
            return 1
        if not r.get("ok"):
            print(f"操作失败：{r.get('error') or '未知错误'}")
            return 1
        if cmd in ("restore", "toggle", "on", "off"):
            _print_status(r.get("data") or {})
        else:
            print(json.dumps({k: v for k, v in r.items() if k != "data"}, ensure_ascii=False))
        return 0
    if cmd == "diag":
        print("is_admin:", helper.is_admin())
        print("ipc:", _ipc_base())
        return 0

    # default: tray app
    trace_path = LOG_FILE.parent / "startup_trace.log"

    def _trace(msg: str):
        try:
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            with trace_path.open("a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    try:
        trace_path.unlink()
    except Exception:
        pass
    _trace("main start")
    single = _acquire_single_instance()
    _trace(f"mutex: {single is None or single is not False}")
    if single is False:
        msg = "检测到守夜人已在运行，本次启动已取消（不会重复开启引擎）。请双击系统托盘里的守夜人图标打开面板。"
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(f"[第二实例拦截] {time.strftime('%m-%d %H:%M:%S')} {msg}\n")
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "守夜人 NightWatch", 0x40)
        except Exception:
            print(msg, file=sys.stderr)
        return 0

    from .controller import Engine
    from .ipc import IpcServer
    from .ui import NightWatchUI

    _trace("imports done")
    cfg = load_config()
    compat = doctor.probe_compat()
    _trace(f"compat: read_only={compat.get('read_only')} model={compat.get('model')} reasons={compat.get('read_only_reasons')}")
    engine = Engine(cfg, compat=compat)
    _trace("engine created")
    ipc = IpcServer(engine, int(cfg.get("ipc", {}).get("port", 47653)))
    ipc_ok = ipc.start()
    _trace(f"ipc start: {ipc_ok}")
    if not cfg.get("ipc", {}).get("enabled", True) or not ipc_ok:
        print("警告：IPC 端口被占用或已禁用，桌宠接口不可用", file=sys.stderr)
    engine.start()
    _trace("engine thread started")
    try:
        ui = NightWatchUI(engine, ipc_url=_ipc_base() or "")
        _trace("ui created")
    except Exception as e:
        _trace(f"ui create failed: {e!r}")
        raise

    def _notify(title, msg):
        def _do():
            try:
                if ui._icon is not None:
                    ui._icon.notify(msg, title)
            except Exception:
                pass
        ui.call_ui(_do)

    engine.notify = _notify
    try:
        ui.run()
    finally:
        engine.stop()
        ipc.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())