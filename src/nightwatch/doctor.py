# -*- coding: utf-8 -*-
"""守夜人环境自检（T16 兼容性探测 + T17 doctor 诊断报告）。

设计原则：
- 真机探测只在 `collect_facts()` 里做；`evaluate_compat(facts)` 是纯函数，便于单测覆盖各种机型/缺能力场景。
- 只有「已验证机型（83VK）+ 管理员 + helper/WMI/电池能力齐全」才允许写入硬件；
  其它 Legion 机型或非 Legion、缺能力、非管理员一律只读降级：界面只显示读数，Engine 拒绝一切硬件写操作。
- PDH/NVML 仅用于实时功率显示，缺失只警告不阻断写入；IPC 端口被占用属于可选组件，也只警告。
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import socket
import sys
import time
import urllib.request
from pathlib import Path

from . import config, helper

VERIFIED_MODELS = {"83VK"}
LEGION_HINTS = ("legion", "拯救者", "y7000", "y9000", "r7000", "r9000")


def allow_all_report() -> dict:
    """测试/离线工具默认使用的「未自检、可写」报告；实际入口 main.py 会注入 probe_compat()。"""
    return {"ok": True, "read_only": False, "read_only_reasons": [], "checks": [], "model": "未自检",
            "summary": "未自检（测试/工具默认）", "time": "", "log_path": str(config.LOG_FILE)}


def read_machine() -> dict:
    """从 BIOS 注册表读取厂商/机型/系列（无需管理员，也不启动子进程）。"""
    info = {"manufacturer": "", "model": "", "family": "", "bios": ""}
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as k:
                def val(name):
                    try:
                        return str(winreg.QueryValueEx(k, name)[0]).strip()
                    except Exception:
                        return ""
                info["manufacturer"] = val("SystemManufacturer")
                info["model"] = val("SystemProductName")
                info["family"] = val("SystemFamily")
                info["bios"] = " ".join(x for x in (val("BIOSVendor"), val("BIOSVersion")) if x)
        except Exception:
            pass
    if not info["manufacturer"]:
        info["manufacturer"] = platform.system()
    return info


def is_user_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def classify_machine(machine: dict) -> tuple[str, str, bool]:
    """返回 (status, detail, blocks_write)。只有 83VK 是已验证可写机型。"""
    mfr = str((machine or {}).get("manufacturer") or "").strip()
    model = str((machine or {}).get("model") or "").strip()
    family = str((machine or {}).get("family") or "").strip()
    up_mfr, up_model, low_family = mfr.upper(), model.upper(), family.lower()
    label = " ".join(x for x in (mfr, model, f"({family})" if family else "") if x) or "未知机型"
    if up_mfr == "LENOVO" and up_model in VERIFIED_MODELS:
        return "pass", f"{label}：已验证机型，可写能力按白名单放开", False
    if up_mfr == "LENOVO" and any(h in low_family or h in model.lower() for h in LEGION_HINTS):
        return "warn", f"{label}：未验证的 Legion 机型，先只读探测（不写硬件）", True
    if up_mfr == "LENOVO":
        return "fail", f"{label}：非 Legion / 未验证机型，只读模式", True
    return "fail", f"{label}：非联想 Legion 机型，只读模式", True


def _check(cid: str, name: str, status: str, detail: str, blocks_write: bool = False, required: bool = True) -> dict:
    return {"id": cid, "name": name, "status": status, "detail": detail,
            "blocks_write": bool(blocks_write), "required": bool(required)}


def evaluate_compat(facts: dict) -> dict:
    """根据探测事实生成兼容性报告（纯函数，不碰真实硬件）。"""
    facts = dict(facts or {})
    checks: list[dict] = []

    system = str(facts.get("os") or "")
    release = str(facts.get("release") or "")
    arch = str(facts.get("arch") or "")
    pyver = str(facts.get("python") or "")
    os_ok = system == "Windows" and arch.upper() in ("AMD64", "X86_64", "ARM64", "AARCH64")
    checks.append(_check("os", "系统环境", "pass" if os_ok else "fail",
                         f"{system or '未知系统'} {release}（{arch or '未知架构'}）· Python {pyver or '未知'}",
                         blocks_write=not os_ok))

    admin = bool(facts.get("admin"))
    checks.append(_check("admin", "管理员权限", "pass" if admin else "fail",
                         "已以管理员运行（可写 WMI / 计划任务）" if admin else "不是管理员：无法写 WMI 功耗墙、热模式与电池模式",
                         blocks_write=not admin))

    helper_ok = bool(facts.get("helper_ok"))
    checks.append(_check("helper", "硬件助手 nw_helper.exe", "pass" if helper_ok else "fail",
                         str(facts.get("helper_detail") or ("nw_helper.exe 可调用" if helper_ok else "nw_helper.exe 缺失或调用失败")),
                         blocks_write=not helper_ok))

    m_status, m_detail, m_blocks = classify_machine(facts.get("machine") or {})
    checks.append(_check("machine", "机型兼容性", m_status, m_detail, blocks_write=m_blocks))

    wmi_ok = bool(facts.get("wmi_ok"))
    checks.append(_check("wmi", "联想 WMI 能力（功耗/温度墙）", "pass" if wmi_ok else "fail",
                         str(facts.get("wmi_detail") or ("LENOVO_OTHER_METHOD 读写正常" if wmi_ok else "WMI 能力表不可用或回读失败")),
                         blocks_write=not wmi_ok))

    batt_ok = bool(facts.get("battery_ok"))
    checks.append(_check("battery", "电池 IOCTL（Lenovo_EnergyDrv）", "pass" if batt_ok else "fail",
                         str(facts.get("battery_detail") or ("电池充电模式可读写" if batt_ok else "电池 IOCTL 不可用")),
                         blocks_write=not batt_ok))

    cpufreq_ok = bool(facts.get("cpufreq_ok"))
    checks.append(_check("cpufreq", "Windows 电源计划 CPU 限频", "pass" if cpufreq_ok else "warn",
                         str(facts.get("cpufreq_detail") or ("PROCFREQMAX/睿频/核心数可读写" if cpufreq_ok else "无法读写 CPU 频率上限（仅影响一档限频/限核）")),
                         blocks_write=False, required=False))

    pdh_ok = bool(facts.get("pdh_ok"))
    checks.append(_check("pdh", "CPU 实时功率（PDH RAPL）", "pass" if pdh_ok else "warn",
                         str(facts.get("pdh_detail") or ("RAPL 功率计数器可读" if pdh_ok else "读不到 RAPL 功率（界面显示 -- W，不影响写入）")),
                         blocks_write=False, required=False))

    nvml_ok = bool(facts.get("nvml_ok"))
    checks.append(_check("nvml", "GPU 实时功率（NVIDIA NVML）", "pass" if nvml_ok else "warn",
                         str(facts.get("nvml_detail") or ("NVML 功率可读" if nvml_ok else "读不到 NVML 功率（界面显示 -- W，不影响写入）")),
                         blocks_write=False, required=False))

    port = int(facts.get("ipc_port") or 47653)
    if facts.get("ipc_ping"):
        ipc_status, ipc_detail = "pass", f"127.0.0.1:{port} 已有守夜人实例在运行（桌宠接口可用）"
    elif facts.get("ipc_bind"):
        ipc_status, ipc_detail = "pass", f"127.0.0.1:{port} 端口可用"
    else:
        ipc_status, ipc_detail = "warn", f"127.0.0.1:{port} 被占用（可能已有实例或其它程序占用；桌宠接口可能不可用）"
    checks.append(_check("ipc", "IPC 端口（桌宠接口）", ipc_status, ipc_detail, blocks_write=False, required=False))

    pending = list(facts.get("state_pending") or [])
    if pending:
        checks.append(_check("state", "上次残留还原项", "warn",
                             "检测到待还原快照：" + "、".join(str(x) for x in pending) + "（正常启动时会尝试还原）",
                             blocks_write=False, required=False))

    blocking = [c for c in checks if c["blocks_write"] and c["status"] != "pass"]
    read_only = bool(blocking)
    reasons = [f"{c['name']}：{c['detail']}" for c in blocking]
    ok = not any(c["status"] == "fail" for c in checks) and not any(
        c["status"] == "warn" and c["required"] for c in checks)
    machine = facts.get("machine") or {}
    model = " ".join(str(x) for x in (machine.get("manufacturer"), machine.get("model"),
                                      f"({machine.get('family')})" if machine.get("family") else "") if x).strip()
    return {
        "ok": ok,
        "read_only": read_only,
        "read_only_reasons": reasons,
        "checks": checks,
        "model": model or "未知机型",
        "summary": "只读模式（不写入硬件）" if read_only else "可写模式（已验证机型/能力齐全）",
        "time": str(facts.get("time") or time.strftime("%Y-%m-%d %H:%M:%S")),
        "log_path": str(facts.get("log_path") or config.LOG_FILE),
    }


def _probe_ipc(port: int) -> tuple[bool, bool]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机回环不走系统代理
        with opener.open(f"http://127.0.0.1:{port}/ping", timeout=1.0) as r:
            body = json.loads(r.read().decode("utf-8", errors="replace"))
            if body.get("ok") and body.get("app") == "NightWatch":
                return True, True
    except Exception:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", int(port)))
        return False, True
    except OSError:
        return False, False
    finally:
        try:
            s.close()
        except Exception:
            pass


def collect_facts() -> dict:
    """真实探测（只读）：只调用只读 helper 命令与只读系统 API，不写 WMI/配置。"""
    facts: dict = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "os": platform.system(), "release": platform.release(), "arch": platform.machine(),
        "python": platform.python_version(),
        "machine": read_machine(),
        "admin": is_user_admin(),
        "log_path": str(config.LOG_FILE),
    }
    facts["helper_ok"] = False
    facts["helper_detail"] = ""
    try:
        facts["helper_ok"] = helper.HELPER_EXE.exists() and bool(helper._run("diag", timeout=8.0).get("ok"))
        facts["helper_detail"] = (f"{helper.HELPER_EXE.name} 可调用（{helper.HELPER_EXE}）" if facts["helper_ok"]
                                  else f"nw_helper.exe 没有返回 ok（{helper.HELPER_EXE}）")
    except Exception as e:  # noqa: BLE001
        facts["helper_detail"] = f"nw_helper.exe 调用失败：{e}"

    # WMI 能力表 + 实际读回 2 个关键功耗墙；非管理员只能读能力表，不能验证写入/读取
    facts["wmi_ok"] = False
    facts["wmi_detail"] = "未检查"
    if facts["helper_ok"]:
        try:
            caps = helper.caps()
            cap1 = caps.get("cap1") or []
            if not cap1:
                facts["wmi_detail"] = "LENOVO_CAPABILITY_DATA_01 能力表为空（可能不是联想机型或缺 WMI 类）"
            elif not facts["admin"]:
                facts["wmi_detail"] = "能力表可读，但当前不是管理员，无法验证 WMI 读写；以管理员运行 doctor"
            else:
                pl1 = helper.get_feature(config.FID["cpu_pl1"])
                tgp = helper.get_feature(config.FID["gpu_tgp"])
                ok = 20 <= int(pl1) <= 200 and 20 <= int(tgp) <= 200
                facts["wmi_ok"] = ok
                facts["wmi_detail"] = (f"能力表 {len(cap1)} 项；读回 PL1 {pl1}W / TGP {tgp}W" if ok
                                       else f"读回值异常：PL1 {pl1} / TGP {tgp}")
        except Exception as e:  # noqa: BLE001
            facts["wmi_detail"] = f"WMI 能力读取失败：{e}"

    facts["battery_ok"] = False
    facts["battery_detail"] = "未检查"
    if facts["helper_ok"]:
        if not facts["admin"]:
            facts["battery_detail"] = "当前不是管理员，无法验证电池 IOCTL"
        else:
            try:
                br = helper.batt_read()
                st = br.get("state")
                facts["battery_ok"] = bool(st and st != "unknown")
                facts["battery_detail"] = f"Lenovo_EnergyDrv 可读（当前充电模式 {st}，raw={br.get('raw')}）"
            except Exception as e:  # noqa: BLE001
                facts["battery_detail"] = f"电池 IOCTL 读取失败：{e}"

    facts["cpufreq_ok"] = False
    facts["cpufreq_detail"] = "未检查"
    try:
        from . import cpufreq
        cur = cpufreq.read()
        facts["cpufreq_ok"] = bool(cur.get("scheme"))
        facts["cpufreq_detail"] = f"活动电源方案 {cur.get('scheme')}（PROCFREQMAX {cur.get('freq_ac')}MHz，睿频模式 {cur.get('boost_ac')}）"
    except Exception as e:  # noqa: BLE001
        facts["cpufreq_detail"] = f"CPU 频率上限读取失败（不影响 4~5 档功耗控制）：{e}"

    facts["pdh_ok"] = False
    facts["pdh_detail"] = ""
    try:
        from .power import CpuPowerReader
        reader = CpuPowerReader()
        try:
            w = reader.read_w()
        finally:
            reader.close()
        facts["pdh_ok"] = w is not None
        facts["pdh_detail"] = f"RAPL 功率计数器可读（当前 {w:.1f}W）" if w is not None else "读不到 RAPL 功率（界面显示 -- W，不影响写入）"
    except Exception as e:  # noqa: BLE001
        facts["pdh_detail"] = f"PDH 读取异常：{e}"

    facts["nvml_ok"] = False
    facts["nvml_detail"] = ""
    try:
        from .power import GpuPowerReader
        gr = GpuPowerReader()
        try:
            w = gr.read_w()
        finally:
            gr.close()
        facts["nvml_ok"] = w is not None
        facts["nvml_detail"] = f"NVIDIA NVML 可读（当前 {w:.1f}W）" if w is not None else "读不到 NVML 功率（界面显示 -- W，不影响写入）"
    except Exception as e:  # noqa: BLE001
        facts["nvml_detail"] = f"NVML 读取异常：{e}"

    try:
        cfg = config.load_config()
        port = int((cfg.get("ipc") or {}).get("port", 47653))
    except Exception:
        port = 47653
    ping, bind = _probe_ipc(port)
    facts["ipc_port"], facts["ipc_ping"], facts["ipc_bind"] = port, ping, bind

    pending = []
    try:
        st = config.load_state() or {}
        if st.get("orig_fan_mode") is not None:
            pending.append("热模式")
        if st.get("orig_cpu_power"):
            pending.append("CPU 频率/睿频/核心")
    except Exception:
        pass
    facts["state_pending"] = pending
    return facts


def probe_compat(facts: dict | None = None) -> dict:
    """生成兼容性报告；传入 facts 时走纯函数（测试用）。"""
    return evaluate_compat(collect_facts() if facts is None else facts)


def format_report(report: dict) -> str:
    labels = {"pass": "通过", "warn": "警告", "fail": "失败"}
    lines = [
        "守夜人 NightWatch · 环境自检（doctor）",
        f"生成时间：{report.get('time') or '-'}",
        f"机型：{report.get('model') or '未知'}",
        f"结论：{report.get('summary') or ('只读模式' if report.get('read_only') else '可写模式')}",
        "",
    ]
    for c in report.get("checks") or []:
        lines.append(f"[{labels.get(c.get('status'), c.get('status'))}] {c.get('name')}：{c.get('detail')}")
    if report.get("read_only"):
        lines += ["", "只读模式原因（硬件写入已全部禁用）："]
        for r in report.get("read_only_reasons") or []:
            lines.append(f"  - {r}")
        lines.append("处理：按 docs\\排错手册-v1.0-20261228.md 对应条目排查后，重新运行 `python -m nightwatch doctor`。")
    else:
        lines += ["", "写入能力：已启用（仅已验证机型 83VK 与白名单能力）。"]
    lines += ["", f"日志目录：{Path(report.get('log_path') or config.LOG_FILE).parent}"]
    return "\n".join(lines)