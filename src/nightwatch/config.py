# -*- coding: utf-8 -*-
"""Configuration, defaults and capability clamping for NightWatch (守夜人)."""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path

APP_NAME = "NightWatch"
CONFIG_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
STATE_FILE = CONFIG_DIR / "state.json"
LOG_FILE = CONFIG_DIR / "nightwatch.log"
IPC_FILE = CONFIG_DIR / "ipc.json"

# Capability IDs (LENOVO_OTHER_METHOD Get/SetFeatureValue)
FID = {
    "cpu_pl2": "0x01010000",   # CPUShortTermPowerLimit  (睿频短时功耗 PL2)
    "cpu_pl1": "0x01020000",   # CPULongTermPowerLimit   (长时功耗 PL1)
    "cpu_peak": "0x01030000",  # CPUPeakPowerLimit       (瞬时峰值)
    "cpu_temp_limit": "0x01040000",  # CPUTemperatureLimit (°C)
    "cpu_cross": "0x01060000", # CPUCrossLoadingPowerLimit
    "cpu_tau": "0x01070000",   # CPUPL1Tau (秒)
    "gpu_boost": "0x02010000", # GPUPowerBoost (W)
    "gpu_tgp": "0x02020000",   # GPUConfigurableTGP (W)
    "gpu_temp_limit": "0x02030000",  # GPUTemperatureLimit (°C)
    "gpu_tpp_offset": "0x02040000",  # GPUTotalProcessingPowerTargetOnAcOffsetFromBaseline
    "gpu_cpu_boost": "0x020B0000",   # GPUToCPUDynamicBoost (W)
}

# Firmware-listed defaults (FF00 store) = "满血 / 出厂" baseline
BASELINE = {
    "cpu_pl1": 65, "cpu_pl2": 80, "cpu_peak": 266, "cpu_cross": 55, "cpu_tau": 56,
    "cpu_temp_limit": 103, "gpu_boost": 15, "gpu_tgp": 60, "gpu_temp_limit": 87,
    "gpu_tpp_offset": 45, "gpu_cpu_boost": 10,
}

# Allowed ranges read from LENOVO_CAPABILITY_DATA_01 on this machine (fallback values)
RANGE = {
    "cpu_pl1": (40, 105), "cpu_pl2": (60, 125), "cpu_peak": (60, 271), "cpu_cross": (30, 65),
    "cpu_tau": (20, 160), "cpu_temp_limit": (85, 103), "gpu_boost": (0, 15), "gpu_tgp": (45, 115),
    "gpu_temp_limit": (75, 87), "gpu_tpp_offset": (10, 70), "gpu_cpu_boost": (0, 15),
}

# 风扇档位 -> 转速（RPM，来自本机 LENOVO_FAN_TABLE_DATA，仅用于界面展示）
FAN_SPEEDS_CPU = [1300, 1700, 1900, 2100, 2500, 2800, 3100, 3400, 3800, 4600]
FAN_SPEEDS_GPU = [1600, 2000, 2200, 2400, 2800, 3100, 3300, 3700, 4300, 4800]

# 档位只定义「风扇转速目标上限 + 功耗墙 + 温度护栏 (+ 可选 Windows CPU 频率上限 / 最大核心数)」；不写固件风扇曲线（路径 2 已放弃）
# cpu_max_freq_mhz：交给 Windows 电源计划（PROCFREQMAX + 关闭睿频）的 CPU 最高频率，0=不限制；
# 2026-12-23 新增，作为一档在 40W 下限之外的第二道刹车（不新增功耗墙，只让同功耗下频率更低、发热更小）。
# cpu_max_cores_pct：处理器最大核心数（%），0=不限制；保留该能力作为手动可选项，
# 一档默认 0（2026-12-23 满载标定确认 50% 停驻无显著收益，已撤掉默认限核；可在进阶设置手动开启）。
DEFAULT_TIERS = [
    {
        "id": 1, "name": "一档 · 极静", "fan_cap_rpm": 1750, "cpu_max_freq_mhz": 1600, "cpu_max_cores_pct": 0,
        "cpu_pl1": 40, "cpu_pl2": 60, "cpu_peak": 60, "cpu_cross": 30, "cpu_tau": 20,
        "cpu_temp_limit": 85, "gpu_tgp": 45, "gpu_boost": 0, "gpu_temp_limit": 75,
        "gpu_cpu_boost": 0, "cpu_guard": 86, "gpu_guard": 79,
    },
    {
        "id": 2, "name": "二档 · 安静", "fan_cap_rpm": 2150, "cpu_max_freq_mhz": 0, "cpu_max_cores_pct": 0,
        "cpu_pl1": 45, "cpu_pl2": 65, "cpu_peak": 90, "cpu_cross": 35, "cpu_tau": 28,
        "cpu_temp_limit": 90, "gpu_tgp": 50, "gpu_boost": 5, "gpu_temp_limit": 81,
        "gpu_cpu_boost": 5, "cpu_guard": 90, "gpu_guard": 81,
    },
    {
        "id": 3, "name": "三档 · 轻静", "fan_cap_rpm": 2550, "cpu_max_freq_mhz": 0, "cpu_max_cores_pct": 0,
        "cpu_pl1": 55, "cpu_pl2": 70, "cpu_peak": 120, "cpu_cross": 45, "cpu_tau": 40,
        "cpu_temp_limit": 93, "gpu_tgp": 60, "gpu_boost": 10, "gpu_temp_limit": 83,
        "gpu_cpu_boost": 8, "cpu_guard": 92, "gpu_guard": 83,
    },
    {
        "id": 4, "name": "四档 · 微静", "fan_cap_rpm": 2950, "cpu_max_freq_mhz": 0, "cpu_max_cores_pct": 0,
        "cpu_pl1": 65, "cpu_pl2": 80, "cpu_peak": 200, "cpu_cross": 55, "cpu_tau": 56,
        "cpu_temp_limit": 97, "gpu_tgp": 75, "gpu_boost": 15, "gpu_temp_limit": 85,
        "gpu_cpu_boost": 10, "cpu_guard": 95, "gpu_guard": 85,
    },
    {
        # 2026-12-22 新增：满血/极速档（不是夜间静音档）。显式 thermal_mode=3 走性能热模式，不跟随 quiet_thermal_mode 的静音联动；
        # 功耗仍在固件允许范围内（PL1 最高 105 / PL2 最高 125 / TGP 最高 115），温度护栏 95℃ 兜底降功耗
        "id": 5, "name": "五档 · 满血", "fan_cap_rpm": 4800, "cpu_max_freq_mhz": 0, "cpu_max_cores_pct": 0,
        "cpu_pl1": 100, "cpu_pl2": 120, "cpu_peak": 266, "cpu_cross": 55, "cpu_tau": 56,
        "cpu_temp_limit": 100, "gpu_tgp": 100, "gpu_boost": 15, "gpu_temp_limit": 87,
        "gpu_cpu_boost": 10, "cpu_guard": 95, "gpu_guard": 85,
        "thermal_mode": 3,
    },
]

DEFAULT_CONFIG = {
    "version": 1,
    "tiers": DEFAULT_TIERS,
    "switch_on": False,
    "manual_tier": 2,
    # 进入静音档时把系统热模式切到该值（1=安静/最佳效能，2=平衡，0=不切换）；退出时恢复原模式
    "quiet_thermal_mode": 1,
    "night": {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1},
    "battery": {"conservation": True, "low_percent": 20, "high_percent": 80, "low_action": "notify"},
    "ipc": {"enabled": True, "port": 47653},
    "ui": {"floating_switch": True, "switch_x": None, "switch_y": None},
    "poll_seconds": 2.0,
}


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    if isinstance(base, dict) and isinstance(override, dict):
        for k, v in override.items():
            if k in out and isinstance(out[k], dict) and isinstance(v, dict):
                out[k] = _deep_merge(out[k], v)
            else:
                out[k] = v
    return out


def clamp_tier(tier: dict) -> dict:
    """Clamp all power values into the hardware-supported ranges; drop legacy fan_levels."""
    t = dict(tier)
    t.pop("fan_levels", None)
    for k, (lo, hi) in RANGE.items():
        if k in t and t[k] is not None:
            try:
                v = int(float(t[k]))
            except (TypeError, ValueError):
                v = lo
            t[k] = max(lo, min(hi, v))
    try:
        fan_cap = int(float(t.get("fan_cap_rpm", 2500)))
    except (TypeError, ValueError):
        fan_cap = 2500
    # 避免误填 0/负值/极大值破坏调速闭环；本机实测风扇约 1300–4800 RPM
    t["fan_cap_rpm"] = max(500, min(6000, fan_cap))
    for k, default in (("cpu_guard", 95), ("gpu_guard", 85)):
        try:
            g = int(float(t.get(k, default)))
        except (TypeError, ValueError):
            g = default
        t[k] = max(60, min(105, g))
    if "thermal_mode" in t and t["thermal_mode"] is not None:
        try:
            tm = int(t["thermal_mode"])
        except (TypeError, ValueError):
            tm = 0
        if tm in (1, 2, 3):
            t["thermal_mode"] = tm
        else:
            t.pop("thermal_mode", None)
    try:
        freq = int(t.get("cpu_max_freq_mhz") or 0)
    except (TypeError, ValueError):
        freq = 0
    # 0 = 不限制；非 0 时夹到 400–5000 MHz，避免误填把 CPU 锁死或写非法值给 powercfg
    t["cpu_max_freq_mhz"] = 0 if freq <= 0 else max(400, min(5000, freq))
    try:
        cores = int(t.get("cpu_max_cores_pct") or 0)
    except (TypeError, ValueError):
        cores = 0
    # 0 / 100 = 不限制；1–49 夹到实测下限 50（本机 18 核停 9 核）；50–99 原样
    if cores <= 0 or cores >= 100:
        t["cpu_max_cores_pct"] = 0
    else:
        t["cpu_max_cores_pct"] = max(50, cores)
    return t


def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            user = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(user, dict):
                if isinstance(user.get("tiers"), list):
                    # merge tiers by id with defaults as base
                    merged = []
                    by_id = {t.get("id"): t for t in user["tiers"] if isinstance(t, dict)}
                    for d in DEFAULT_TIERS:
                        merged.append(_deep_merge(d, by_id.get(d["id"], {})))
                    cfg["tiers"] = merged
                    user = {k: v for k, v in user.items() if k != "tiers"}
                cfg = _deep_merge(cfg, user)
        except Exception:
            pass
    cfg["tiers"] = [clamp_tier(t) for t in cfg["tiers"]]
    # 夜间时段容错：旧配置或被手工改坏的时间/档位在这里回退默认值，避免引擎线程因解析异常反复报错
    default_night = DEFAULT_CONFIG["night"]
    night = cfg.get("night") if isinstance(cfg.get("night"), dict) else {}
    try:
        start = normalize_time_text(night.get("start", default_night["start"]))
    except ValueError:
        start = default_night["start"]
    try:
        end = normalize_time_text(night.get("end", default_night["end"]))
    except ValueError:
        end = default_night["end"]
    tier_ids = [int(t["id"]) for t in cfg["tiers"]]
    try:
        tier = int(night.get("tier", default_night["tier"]))
    except (TypeError, ValueError):
        tier = default_night["tier"]
    if tier not in tier_ids:
        tier = default_night["tier"] if default_night["tier"] in tier_ids else tier_ids[0]
    enabled = night.get("enabled", default_night["enabled"])
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in ("1", "true", "yes", "on")
    else:
        enabled = bool(enabled)
    cfg["night"] = {"enabled": enabled, "start": start, "end": end, "tier": tier}
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def tier_by_id(cfg: dict, tier_id: int) -> dict:
    for t in cfg["tiers"]:
        if int(t["id"]) == int(tier_id):
            return t
    return cfg["tiers"][0]


def normalize_time_text(text: str) -> str:
    """严格校验 HH:MM（0–23 时、0–59 分），返回补零后的规范文本。"""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("时间格式应为 HH:MM，例如 23:00")
    parts = text.strip().split(":")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError("时间格式应为 HH:MM，例如 23:00")
    hh, mm = int(parts[0]), int(parts[1])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("时间需在 00:00–23:59 之间")
    return f"{hh:02d}:{mm:02d}"


def validate_night_window(start: str, end: str) -> tuple[str, str]:
    """校验夜间时段：格式合法且开始不等于结束（相同会变成永不生效的窗口）。"""
    s = normalize_time_text(start)
    e = normalize_time_text(end)
    if s == e:
        raise ValueError("开始和结束不能相同（要关闭请取消勾选「启用夜间自动」）")
    return s, e


def parse_hm(text: str) -> tuple[int, int]:
    s = normalize_time_text(text)
    hh, mm = s.split(":")
    return int(hh), int(mm)


def in_window(now: float, start: str, end: str) -> bool:
    """whether local time `now` (epoch seconds) falls in [start, end); supports overnight windows."""
    sh, sm = parse_hm(start)
    eh, em = parse_hm(end)
    lt = time.localtime(now)
    cur = lt.tm_hour * 60 + lt.tm_min
    a = sh * 60 + sm
    b = eh * 60 + em
    if a == b:
        return False
    if a < b:
        return a <= cur < b
    return cur >= a or cur < b


def seconds_to_boundary(now: float, start: str, end: str) -> int:
    """seconds until the night window flips state (for logging/UI countdown)."""
    sh, sm = parse_hm(start)
    eh, em = parse_hm(end)
    lt = time.localtime(now)
    base = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
    targets = [sh * 3600 + sm * 60, eh * 3600 + em * 60]
    diffs = [(t - base) % 86400 for t in targets]
    diffs = [d for d in diffs if d > 0]
    return min(diffs) if diffs else 0


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE_FILE)