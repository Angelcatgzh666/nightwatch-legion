# -*- coding: utf-8 -*-
"""NightWatch engine: night schedule, manual switch, tiered quiet governor, battery guard."""
from __future__ import annotations

import ctypes
import threading
import time
import traceback
from collections import deque
from ctypes import wintypes
from datetime import datetime

from . import cpufreq, doctor, helper
from .config import (BASELINE, FID, LOG_FILE, RANGE, clamp_tier, in_window, load_config, load_state, save_config,
                     save_state, tier_by_id, validate_night_window)

POWER_KEYS = ("cpu_pl1", "cpu_pl2", "cpu_peak", "cpu_cross", "cpu_tau", "gpu_tgp", "gpu_boost", "gpu_cpu_boost")
DOWN_STEP = {"cpu_pl1": 5, "cpu_pl2": 5, "cpu_peak": 20, "cpu_cross": 5, "cpu_tau": 8, "gpu_tgp": 5, "gpu_boost": 5, "gpu_cpu_boost": 5}
UP_STEP = {"cpu_pl1": 2, "cpu_pl2": 2, "cpu_peak": 10, "cpu_cross": 2, "cpu_tau": 4, "gpu_tgp": 2, "gpu_boost": 2, "gpu_cpu_boost": 2}


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", wintypes.BYTE), ("BatteryFlag", wintypes.BYTE), ("BatteryLifePercent", wintypes.BYTE),
                ("SystemStatusFlag", wintypes.BYTE), ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]


def read_battery() -> dict:
    st = _SYSTEM_POWER_STATUS()
    ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))
    if not ok:
        return {"percent": None, "ac": None, "charging": None}
    return {
        "percent": int(st.BatteryLifePercent) if st.BatteryLifePercent != 255 else None,
        "ac": st.ACLineStatus == 1,
        "charging": bool(st.BatteryFlag & 8),
    }


class Engine:
    def __init__(self, cfg: dict | None = None, notify=None, compat: dict | None = None):
        self.lock = threading.RLock()
        self.cfg = cfg if cfg is not None else load_config()
        self.notify = notify  # callable(title, message) for tray balloons
        # 兼容性自检结果由入口（main.py）注入；未注入时按「未自检、可写」兼容既有单测/工具。
        self.compat = compat if compat is not None else doctor.allow_all_report()
        self.read_only = bool(self.compat.get("read_only", False))
        self.read_only_reasons = list(self.compat.get("read_only_reasons") or [])
        self._read_only_warned = False
        self.logs: deque = deque(maxlen=300)
        self.engaged = False
        self.active_tier_id: int | None = None
        self.night_active = False
        self.delta_note = ""
        self.heat_count = 0
        self._down_cooldown = 0
        self._up_cooldown = 0
        self._tick_count = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.applied: dict[str, int] = {}   # values currently written by us (tier nominal - delta)
        self.nominal: dict[str, int] = {}
        self._pending: dict[str, int] = {}  # 写入失败、等待每 tick 重试的目标值（防止「以为写了、硬件其实没变」）
        self.snap: dict = {}
        self.battery: dict = {"percent": None, "ac": None, "charging": None}
        self.batt_charge_mode: str | None = None
        self.last_error: str | None = None
        self._last_alert = 0.0
        self._batt_cons_prev: bool | None = None
        self._idle_reads = 0
        self._orig_fan_mode: int | None = None  # 进入静音档前的系统热模式（退出/崩溃恢复时还原）
        self._engaged_fan_mode: int | None = None  # 启用档位期间已确认生效的系统热模式（status 用，避免显示待机快照里的旧值）
        self._orig_cpu_power: dict | None = None   # 进入限频/限核档前 Windows 电源计划里的原值（退出/崩溃恢复时还原；非空=有还原待办）
        self._cpu_freq_cap: int | None = None      # 当前已生效的 CPU 频率上限 MHz（0/None=未限）
        self._cpu_cores_cap: int | None = None     # 当前已生效的 CPU 最大核心数 %（None=未限核）
        self.flags = {"at_floor": False, "overheat": False, "helper_error": False}
        self._warn_at: dict[str, float] = {}  # 告警日志节流时间戳（同类 WARN 60 秒内只写一条）
        self._status_cache: dict = {}         # 最近一次成功构建的 status 快照，锁忙时供 UI/IPC 立即返回

    # ------------------------------------------------------------------ logging
    def log(self, msg: str, level: str = "INFO"):
        line = f"{datetime.now().strftime('%m-%d %H:%M:%S')} [{level}] {msg}"
        self.logs.append(line)
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def _blocked_read_only(self, action: str) -> bool:
        """只读降级时拦截所有硬件写入；首次拦截写一条 WARN，之后静默。"""
        if not self.read_only:
            return False
        if not self._read_only_warned:
            self._read_only_warned = True
            why = "；".join(self.read_only_reasons[:3]) or "兼容性自检未通过"
            self.log(f"只读模式：已跳过硬件写入（{action}；原因：{why}）", "WARN")
        return True

    def _warn_throttled(self, key: str, msg: str, every: float = 60.0):
        """同一类告警在 every 秒内只落一次日志，避免满载时每 20 秒刷一条超时 WARN。"""
        now = time.time()
        if now - self._warn_at.get(key, 0.0) >= every:
            self._warn_at[key] = now
            self.log(msg, "WARN")

    # ------------------------------------------------------------------ public controls
    def start(self):
        self._thread = threading.Thread(target=self._run, name="nw-engine", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def switch(self, on: bool | None = None) -> bool:
        with self.lock:
            if self._blocked_read_only("一键开关"):
                return bool(self.cfg.get("switch_on", False))
            cur = bool(self.cfg.get("switch_on", False))
            self.cfg["switch_on"] = (not cur) if on is None else bool(on)
            try:
                save_config(self.cfg)
            except Exception:
                self.cfg["switch_on"] = cur
                raise
            return self.cfg["switch_on"]

    def toggle(self) -> bool:
        """一键开关：未启用时打开手动档位；已启用时关闭当前档位。
        夜间自动正在生效时，仅关 switch_on 仍会被夜间时段维持，因此同时关闭夜间自动，
        保证按钮文案「点击关闭」与实际行为一致。"""
        with self.lock:
            if self._blocked_read_only("一键开关"):
                return bool(self.cfg.get("switch_on", False))
            if self.engaged:
                old = (self.cfg.get("switch_on"), self.cfg["night"].get("enabled"), self.night_active)
                self.cfg["switch_on"] = False
                if self.night_active and self.cfg["night"].get("enabled"):
                    self.cfg["night"]["enabled"] = False
                try:
                    save_config(self.cfg)
                except Exception:
                    self.cfg["switch_on"] = old[0]
                    self.cfg["night"]["enabled"] = old[1]
                    self.night_active = old[2]
                    raise
                if old[1] != self.cfg["night"].get("enabled"):
                    self.log("一键关闭：关闭当前档位并关闭夜间自动")
                else:
                    self.log("一键关闭：关闭当前档位")
                return False
            return self.switch(not bool(self.cfg.get("switch_on", False)))

    def set_manual_tier(self, tier_id: int):
        with self.lock:
            if self._blocked_read_only("选择档位"):
                return
            tid = int(tier_id)
            if all(int(t["id"]) != tid for t in self.cfg["tiers"]):
                raise ValueError(f"未知档位 id: {tier_id}")
            old = self.cfg.get("manual_tier")
            self.cfg["manual_tier"] = tid
            try:
                save_config(self.cfg)
            except Exception:
                self.cfg["manual_tier"] = old
                raise

    def reapply_active_tier(self, reason: str = "设置已更新"):
        """当前若已启用档位，则按最新配置重新下发一次（供进阶设置保存后调用，持锁执行）。"""
        with self.lock:
            if self.engaged and self.active_tier_id is not None:
                self._apply_tier(self.active_tier_id, reason=reason)

    def set_night(self, enabled: bool | None = None, start: str | None = None, end: str | None = None, tier: int | None = None):
        with self.lock:
            n = self.cfg["night"]
            old_n = dict(n)
            try:
                if start is not None or end is not None:
                    new_start = start if start is not None else n.get("start", "23:00")
                    new_end = end if end is not None else n.get("end", "07:00")
                    s, e = validate_night_window(new_start, new_end)
                    n["start"] = s
                    n["end"] = e
                if tier is not None:
                    tid = int(tier)
                    if all(int(t["id"]) != tid for t in self.cfg["tiers"]):
                        raise ValueError(f"未知档位 id: {tier}")
                    n["tier"] = tid
                if enabled is not None:
                    n["enabled"] = bool(enabled)
                save_config(self.cfg)
            except Exception:
                self.cfg["night"] = old_n
                raise

    def update_tier(self, tier: dict):
        with self.lock:
            tier = clamp_tier(tier)
            old_tiers = self.cfg.get("tiers")
            self.cfg["tiers"] = [tier if int(t["id"]) == int(tier["id"]) else t for t in self.cfg["tiers"]]
            try:
                save_config(self.cfg)
            except Exception:
                self.cfg["tiers"] = old_tiers
                raise

    def update_tiers(self, tiers: list[dict]):
        """一次性保存全部档位（进阶设置用）：任一保存失败整体回滚，不留下半保存状态。"""
        with self.lock:
            old_tiers = self.cfg.get("tiers")
            new_tiers = [clamp_tier(t) for t in tiers]
            self.cfg["tiers"] = new_tiers
            try:
                save_config(self.cfg)
            except Exception:
                self.cfg["tiers"] = old_tiers
                raise

    def full_tier_id(self) -> int:
        """取「五档 · 满血」档位 id；找不到时退回功耗最高的档位。"""
        tiers = self.cfg.get("tiers") or []
        if not tiers:
            raise ValueError("没有可用档位")
        for t in tiers:
            if int(t.get("id", 0)) == 5 or "满血" in str(t.get("name", "")):
                return int(t["id"])
        best = max(tiers, key=lambda t: (int(t.get("cpu_pl1", 0)), int(t.get("gpu_tgp", 0)),
                                         int(t.get("fan_cap_rpm", 0))))
        return int(best["id"])

    def full_power(self) -> int:
        """一键回满血：关闭夜间自动，立即把开关切到「五档 · 满血」（不恢复出厂基线）。"""
        with self.lock:
            if self._blocked_read_only("一键回满血"):
                return int(self.cfg.get("manual_tier", 1))
            tid = self.full_tier_id()
            tier = tier_by_id(self.cfg, tid)
            old = (self.cfg.get("manual_tier"), self.cfg.get("switch_on"),
                   self.cfg["night"].get("enabled"), self.night_active)
            self.cfg["manual_tier"] = tid
            self.cfg["switch_on"] = True
            self.cfg["night"]["enabled"] = False
            try:
                save_config(self.cfg)
            except Exception:
                # 保存失败不留下半改状态，由调用方提示错误
                self.cfg["manual_tier"], self.cfg["switch_on"], self.cfg["night"]["enabled"], self.night_active = old
                raise
            # 清零夜间生效标记：否则夜间时段内点按钮后，下一个 _tick 会把这次「关夜间自动」误判成
            # 夜间结束边沿，触发 _auto_release_switch 把刚打开的一键开关关掉。
            self.night_active = False
            self.log(f"一键回满血：已关闭夜间自动并切到「{tier.get('name', tid)}」")
            return tid

    def restore_full(self):
        """回出厂设置：关闭开关与夜间自动，并立即恢复出厂功耗基线。"""
        with self.lock:
            if self._blocked_read_only("回出厂设置"):
                return
            old_switch = self.cfg.get("switch_on")
            old_night = self.cfg["night"].get("enabled")
            self.cfg["switch_on"] = False
            self.cfg["night"]["enabled"] = False
            try:
                save_config(self.cfg)
            except Exception:
                self.cfg["switch_on"] = old_switch
                self.cfg["night"]["enabled"] = old_night
                raise
            if self.engaged:
                self._disengage("回出厂设置")

    # ------------------------------------------------------------------ thread main loop
    def _run(self):
        if self.read_only:
            why = "；".join(self.read_only_reasons) or "兼容性自检未通过"
            self.log(f"只读模式：启动清理/补还原已跳过，不写任何硬件（{why}）", "WARN")
        else:
            # On startup, make sure no leftover restrictions from an earlier crash
            try:
                self._write_baseline("启动清理")
                # 上次异常退出时若热模式没来得及还原，这里补还
                st = load_state()
                om = st.get("orig_fan_mode")
                if isinstance(om, int) and om in (1, 2, 3):
                    got = helper.smartfan(om)
                    self.log(f"启动清理：恢复上次未还原的热模式 {om}（回读 {got}）")
                ocp = st.get("orig_cpu_power")
                cpu_restore_ok = True
                if isinstance(ocp, dict) and ocp.get("scheme"):
                    try:
                        got = cpufreq.restore(ocp)
                        self.log(f"启动清理：恢复上次未还原的 CPU 频率/睿频/核心设置（频率 {got.get('freq_ac')}MHz，睿频模式 {got.get('boost_ac')}，"
                                 f"最大核心 {got.get('cores_ac')}/{got.get('cores1_ac')}%）")
                    except Exception as e:
                        cpu_restore_ok = False
                        self._orig_cpu_power = dict(ocp)  # 保留原值，主循环里继续重试，绝不丢弃还原快照
                        self.log(f"启动清理：恢复 CPU 频率/睿频/核心设置失败：{e}", "WARN")
                save_state({"engaged": False, "tier": None, "orig_fan_mode": None,
                            "orig_cpu_power": None if cpu_restore_ok else self._orig_cpu_power,
                            "updated": datetime.now().isoformat(timespec="seconds")})
            except Exception as e:
                self.log(f"启动清理失败：{e}", "WARN")
        # 启动时补读一次完整快照：启用档位后不再每 tick 读全量快照，这里拿到风扇上限/热模式等静态字段
        try:
            self.snap.update(helper.snapshot())
        except Exception as e:
            self._warn_throttled("snapshot", f"启动读取完整状态失败：{e}")
        self.log("守夜人引擎已启动")
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                self.last_error = traceback.format_exc(limit=3)
                self.flags["helper_error"] = True
                self.log(f"主循环异常：{self.last_error.splitlines()[-1]}", "ERROR")
            self._stop.wait(max(0.5, float(self.cfg.get("poll_seconds", 2.0))))

    def _tick(self):
        now = time.time()
        # 轻量温控读数在锁外取：helper 子进程 WMI 调用慢（满载可达数秒），避免持锁把 UI / IPC 一起卡住
        therm = None
        if self.engaged:
            try:
                therm = helper.thermals()
            except Exception as e:
                self.flags["helper_error"] = True
                self._warn_throttled("thermals", f"读取传感器失败：{e}")
        with self.lock:
            if self.read_only:
                # 只读降级：不进入任何档位，不写 WMI/热模式/CPU 电源计划/电池；只刷新读数
                self.night_active = False
                if self.engaged:
                    self.engaged = False
                    self.active_tier_id = None
                    self.applied = {}
                    self.nominal = {}
                    self._pending = {}
                    self.flags["at_floor"] = False
                    self.flags["overheat"] = False
                self._refresh_battery()
            else:
                cfg = self.cfg
                night_cfg = cfg["night"]
                prev_night_active = self.night_active
                night_active = bool(night_cfg.get("enabled")) and in_window(now, night_cfg["start"], night_cfg["end"])
                # 夜间时段从「内」切到「外」的那一刻，顺手把一键开关关掉，避免白天继续停在一档
                self._auto_release_switch(prev_night_active, night_active, cfg)
                self.night_active = night_active
                want_engaged = self.night_active or bool(cfg.get("switch_on"))
                want_tier = int(night_cfg["tier"]) if self.night_active else int(cfg["manual_tier"])
                # clamp tier id
                want_tier = int(tier_by_id(cfg, want_tier)["id"])
                # 退出档位后若上次还原 Windows 电源计划失败：先重试还原；未成功前不进入新档位，
                # 避免把已被改过的值当作原值重新快照，导致白天限制残留、功率上不来。
                if not self.engaged and self._orig_cpu_power is not None:
                    self._restore_cpu_freq()
                if not self.engaged and self._orig_cpu_power is not None:
                    self._warn_throttled("cpu_restore_pending", "CPU 电源设置还没完成还原，本轮暂不进入档位")
                elif want_engaged and not self.engaged:
                    self._engage(want_tier, reason="夜间时段" if self.night_active else "手动开关")
                elif want_engaged and self.engaged and want_tier != self.active_tier_id:
                    self._apply_tier(want_tier, reason="切换档位")
                elif not want_engaged and self.engaged:
                    self._disengage("关闭")
                self._refresh_battery()
                if self.engaged:
                    if therm is not None:
                        self._govern(therm)
                else:
                    # 待机时每 tick 只读 4 项轻量温控（2 秒一次）；全量快照（功耗墙/热模式/风扇上限）每 ~16 秒读一次
                    self._idle_reads += 1
                    try:
                        t = helper.thermals()
                        self.snap.update({k: t.get(k) for k in ("cpuTemp", "gpuTemp", "cpuFan", "gpuFan")})
                        self.flags["helper_error"] = False
                    except Exception as e:
                        self.flags["helper_error"] = True
                        self._warn_throttled("thermals", f"读取传感器失败：{e}")
                    if self._idle_reads % 8 == 1 or "cpuPl1" not in self.snap:
                        try:
                            self.snap.update(helper.snapshot())
                        except Exception as e:
                            self._warn_throttled("snapshot", f"读取完整状态失败：{e}")
        self._battery_tick(now)

    def _auto_release_switch(self, prev_active: bool, now_active: bool, cfg: dict) -> bool:
        """夜间自动时段结束（内→外）时自动关闭一键开关；返回是否发生了自动关闭。
        只在真正的「结束边沿」触发：原本就不在时段内的纯手动开关不受影响。"""
        if prev_active and not now_active and cfg.get("switch_on"):
            cfg["switch_on"] = False
            try:
                save_config(cfg)
            except Exception as e:
                self.log(f"自动关闭一键开关后保存配置失败：{e}", "WARN")
            self.log("夜间时段已结束，一键开关已自动关闭")
            return True
        return False

    # ------------------------------------------------------------------ tier application
    def _set_feature(self, key: str, value: int) -> bool:
        if self._blocked_read_only(f"功耗墙 {key}"):
            return False
        fid = FID[key]
        lo, hi = RANGE[key]
        value = max(lo, min(hi, int(value)))
        try:
            got = helper.set_feature(fid, value)
            if got != value:
                self.log(f"写入 {key}({fid})={value} 后回读为 {got}，不一致", "WARN")
                return False
            return True
        except Exception as e:
            self.log(f"写入 {key}({fid})={value} 失败：{e}", "WARN")
            return False

    def _apply_tier(self, tier_id: int, reason: str = ""):
        if self._blocked_read_only("进入档位"):
            return
        tier = clamp_tier(tier_by_id(self.cfg, tier_id))
        # 切入档位时同步切换系统热模式：静音档走 quiet_thermal_mode（默认 1），满血档按档位的 thermal_mode=3
        self._enter_quiet_mode(tier, why=reason or "进入档位")
        self._apply_cpu_freq(tier, why=reason or "进入档位")
        self.nominal = {k: int(tier[k]) for k in POWER_KEYS if k in tier}
        # 只有回读一致的项才算真正写入；写失败的进 _pending，由 _govern 每个 tick 重试
        self.applied = {}
        self._pending = {}
        # 额外上限（CPU/GPU 温度墙）：与功耗项一样，写失败进 _pending 由 _govern 每 tick 重试
        for k in ("cpu_temp_limit", "gpu_temp_limit"):
            if k in tier and tier[k] is not None:
                if not self._set_feature(k, tier[k]):
                    self._pending[k] = int(tier[k])
        for k, v in self.nominal.items():
            if self._set_feature(k, v):
                self.applied[k] = v
            else:
                self._pending[k] = v
        # 2026-12-21 决策：放弃「改写风扇曲线」（路径 2），降噪只走「降功耗 → 风扇自然降速」闭环
        # 写完硬件后再切换对外状态，保证 status()/IPC 看到的 active_tier 与硬件一致
        self.active_tier_id = tier_id
        self.heat_count = 0
        self._down_cooldown = 0
        self._up_cooldown = 0
        self.flags["at_floor"] = False
        self.flags["overheat"] = False
        freq_mhz = int(tier.get("cpu_max_freq_mhz") or 0)
        freq_note = f"，CPU 频率上限 {freq_mhz}MHz" if freq_mhz > 0 else ""
        self.log(f"进入「{tier['name']}」({reason})：目标风扇≤{tier['fan_cap_rpm']}RPM，CPU {tier['cpu_pl1']}/{tier['cpu_pl2']}W，GPU {tier['gpu_tgp']}W{freq_note}，温度护栏 CPU{tier['cpu_guard']}℃/GPU{tier['gpu_guard']}℃")

    def _tier_thermal_target(self, tier: dict | None) -> int | None:
        """该档位进入时要切到的热模式：档位自带 thermal_mode 优先（如满血档=3 性能），否则沿用 quiet_thermal_mode。"""
        if tier is not None and tier.get("thermal_mode") is not None:
            try:
                t = int(tier["thermal_mode"])
            except (TypeError, ValueError):
                return None
            return t if t in (1, 2, 3) else None
        t = self.cfg.get("quiet_thermal_mode", 1)
        if not t:
            return None
        try:
            t = int(t)
        except (TypeError, ValueError):
            return None
        return t if t in (1, 2, 3) else None

    def _enter_quiet_mode(self, tier: dict | None = None, why: str = "进入静音档"):
        """进入档位前切换到该档对应的系统热模式（默认 quiet_thermal_mode：1=安静/最佳效能，2=平衡，0=不切；
        档位显式 thermal_mode 时以档位为准，如满血档=3）。只切热模式策略，不写风扇曲线/转速；功耗仍由 _apply_tier 与调速闭环写入。"""
        if self._blocked_read_only("系统热模式"):
            return
        target = self._tier_thermal_target(tier)
        if target is None:
            return
        self._engaged_fan_mode = None
        try:
            cur = int(helper.smartfan_read())
        except Exception as e:
            self.log(f"读取热模式失败：{e}", "WARN")
            return
        if cur == target:
            self._engaged_fan_mode = target
            return
        if self._orig_fan_mode is None and cur in (1, 2, 3):
            # 只记录「守夜人介入前」的原始模式；换档来回切时不被覆盖，退出时恢复到最初配置
            self._orig_fan_mode = cur
        try:
            got = helper.smartfan(target)
            if got == target:
                self._engaged_fan_mode = target
                self.log(f"热模式 {cur}→{target}（{why}；退出时恢复为 {self._orig_fan_mode}）")
            else:
                self.log(f"切换热模式到 {target} 后回读为 {got}", "WARN")
        except Exception as e:
            self.log(f"切换热模式失败：{e}", "WARN")

    def _restore_thermal_mode(self):
        if self.read_only:
            return
        mode = self._orig_fan_mode
        if mode is None:
            return
        try:
            got = helper.smartfan(int(mode))
            self.log(f"热模式恢复为 {mode}（回读 {got}）")
        except Exception as e:
            self.log(f"恢复热模式失败：{e}", "WARN")
        self._orig_fan_mode = None
        self._engaged_fan_mode = None

    def _apply_cpu_freq(self, tier: dict, why: str = "进入档位"):
        """按档位 cpu_max_freq_mhz / cpu_max_cores_pct 设置 Windows 处理器最大频率/睿频/最大核心数；
        0=不限制（恢复原值）。原值在第一次修改前快照进 state.json，退出/崩溃恢复时还原。"""
        if self._blocked_read_only("CPU 频率/睿频/核心设置"):
            return
        try:
            want = int(tier.get("cpu_max_freq_mhz") or 0)
        except (TypeError, ValueError):
            want = 0
        try:
            want_cores = int(tier.get("cpu_max_cores_pct") or 0)
        except (TypeError, ValueError):
            want_cores = 0
        if want_cores >= 100:
            want_cores = 0
        try:
            if want > 0 or want_cores > 0:
                if self._orig_cpu_power is None:
                    cur = cpufreq.read()
                    self._orig_cpu_power = {"scheme": cur["scheme"],
                                            "freq_ac": cur["freq_ac"], "freq_dc": cur["freq_dc"],
                                            "boost_ac": cur["boost_ac"], "boost_dc": cur["boost_dc"],
                                            "cores_ac": cur.get("cores_ac"), "cores_dc": cur.get("cores_dc"),
                                            "cores1_ac": cur.get("cores1_ac"), "cores1_dc": cur.get("cores1_dc")}
                    self._save_state()
                scheme = self._orig_cpu_power["scheme"]
                if want > 0:
                    got = cpufreq.apply_cap(scheme, want)
                    ok = (got.get("freq_ac") == want and got.get("freq_dc") == want
                          and got.get("boost_ac") == 0 and got.get("boost_dc") == 0)
                    if ok:
                        if self._cpu_freq_cap != want:
                            self.log(f"CPU 最大频率上限 → {want} MHz，睿频关闭（{why}；退出时恢复为 "
                                     f"{self._orig_cpu_power['freq_ac']}MHz/睿频模式 {self._orig_cpu_power['boost_ac']}）")
                        self._cpu_freq_cap = want
                    else:
                        self.log(f"写入 CPU 最大频率上限 {want}MHz 后回读不一致：{got}", "WARN")
                        self._cpu_freq_cap = got.get("freq_ac")
                elif self._cpu_freq_cap is not None:
                    got = cpufreq.restore_freq_only(self._orig_cpu_power)
                    self._cpu_freq_cap = None
                    self.log(f"CPU 频率/睿频已恢复为原值（频率 {got.get('freq_ac')}MHz，睿频模式 {got.get('boost_ac')}）")
                if want_cores > 0:
                    orig_cores = [self._orig_cpu_power.get(k) for k in cpufreq.CORE_FIELDS]
                    if all(v is not None for v in orig_cores):
                        got = cpufreq.apply_core_cap(scheme, want_cores)
                        ok = all(got.get(k) == want_cores for k in cpufreq.CORE_FIELDS)
                        if ok:
                            if self._cpu_cores_cap != want_cores:
                                self.log(f"CPU 最大核心数 → {want_cores}%（{why}；退出时恢复为原值 {orig_cores[0]}%）")
                            self._cpu_cores_cap = want_cores
                        else:
                            self.log(f"写入 CPU 最大核心数 {want_cores}% 后回读不一致："
                                     f"{ {k: got.get(k) for k in cpufreq.CORE_FIELDS} }", "WARN")
                            self._cpu_cores_cap = got.get("cores_ac")
                    else:
                        self.log("无法读取 CPU 最大核心数原值，跳过限核设置（不影响限频）", "WARN")
                elif self._cpu_cores_cap is not None:
                    got = cpufreq.restore_cores_only(self._orig_cpu_power)
                    self._cpu_cores_cap = None
                    self.log(f"CPU 最大核心数已恢复为原值（{got.get('cores_ac')}%）")
            else:
                if self._orig_cpu_power is not None:
                    got = cpufreq.restore(self._orig_cpu_power)
                    self.log(f"CPU 频率/睿频/核心设置已恢复为原值（频率 {got.get('freq_ac')}MHz，睿频模式 {got.get('boost_ac')}，"
                             f"最大核心 {got.get('cores_ac')}/{got.get('cores1_ac')}%）")
                self._orig_cpu_power = None
                self._cpu_freq_cap = None
                self._cpu_cores_cap = None
                self._save_state()
        except Exception as e:
            self.log(f"设置 CPU 频率/核心上限失败：{e}", "WARN")

    def _restore_cpu_freq(self) -> bool:
        """恢复 CPU 频率/睿频/核心原值；失败或回读不一致时保留 _orig_cpu_power，下一 tick 继续重试。
        返回 True 表示已确认还原并清空待还原快照。"""
        if self.read_only:
            return False
        if self._orig_cpu_power is None:
            self._cpu_freq_cap = None
            self._cpu_cores_cap = None
            return True
        orig = self._orig_cpu_power
        try:
            got = cpufreq.restore(orig)
        except Exception as e:
            self.log(f"恢复 CPU 频率/睿频/核心设置失败：{e}", "WARN")
            return False
        match = (got.get("freq_ac") == orig.get("freq_ac") and got.get("freq_dc") == orig.get("freq_dc")
                 and got.get("boost_ac") == orig.get("boost_ac") and got.get("boost_dc") == orig.get("boost_dc"))
        if all(orig.get(k) is not None for k in cpufreq.CORE_FIELDS):
            match = match and all(got.get(k) == orig.get(k) for k in cpufreq.CORE_FIELDS)
        if not match:
            self.log(f"恢复 CPU 频率/睿频/核心设置后回读不一致：{got}（期望 {orig}），保留快照继续重试", "WARN")
            return False
        self.log(f"CPU 频率/睿频/核心设置已恢复为原值（频率 {got.get('freq_ac')}MHz，睿频模式 {got.get('boost_ac')}，"
                 f"最大核心 {got.get('cores_ac')}/{got.get('cores1_ac')}%）")
        self._orig_cpu_power = None
        self._cpu_freq_cap = None
        self._cpu_cores_cap = None
        self._save_state()
        return True

    def _engage(self, tier_id: int, reason: str):
        if self._blocked_read_only("进入档位"):
            return
        self.delta_note = ""
        self._apply_tier(tier_id, reason=reason)
        self.engaged = True
        self._save_state()

    def _disengage(self, reason: str):
        # 先写完 11 项基线并还原热模式，再把 engaged 置 False：外部看到「已退出」时硬件一定已恢复
        self._write_baseline(reason)
        self._restore_thermal_mode()
        self._restore_cpu_freq()
        self.engaged = False
        self.active_tier_id = None
        self.applied = {}
        self._pending = {}
        self.flags["at_floor"] = False
        self.flags["overheat"] = False
        # 退出后立刻重读一次传感器：否则 status()/IPC 在最长一个待机读周期内仍会返回静音时的旧功耗/旧风扇
        try:
            t = helper.thermals(timeout=8.0)
            self.snap.update({k: t.get(k) for k in ("cpuTemp", "gpuTemp", "cpuFan", "gpuFan")})
            self.flags["helper_error"] = False
        except Exception as e:
            self.flags["helper_error"] = True
            self._warn_throttled("thermals", f"退出后读取传感器失败：{e}")
        try:
            self.snap.update(helper.snapshot(timeout=8.0))
        except Exception as e:
            self._warn_throttled("snapshot", f"退出后读取完整状态失败：{e}")
        self.log(f"退出静音模式（{reason}），已恢复出厂功耗基线")
        self._save_state()

    def _write_baseline(self, reason: str = ""):
        if self._blocked_read_only("出厂功耗基线"):
            return
        for k, v in BASELINE.items():
            self._set_feature(k, v)

    def _save_state(self):
        try:
            save_state({"engaged": self.engaged, "tier": self.active_tier_id, "orig_fan_mode": self._orig_fan_mode,
                        "orig_cpu_power": self._orig_cpu_power,
                        "updated": datetime.now().isoformat(timespec="seconds")})
        except Exception:
            pass

    # ------------------------------------------------------------------ governor
    def _write_applied(self, changes: dict):
        for k, v in changes.items():
            if self._set_feature(k, v):
                self.applied[k] = v
                self._pending.pop(k, None)
            else:
                self._pending[k] = v

    def _retry_pending(self):
        """重试之前写入/回读不一致的功耗项；成功后恢复正常调速记账。"""
        for k, v in list(self._pending.items()):
            if self._set_feature(k, v):
                self.applied[k] = v
                self._pending.pop(k, None)
                self.log(f"重试写入成功：{k}={v}")

    def _step_down(self, why: str) -> bool:
        changes = {}
        for k, step in DOWN_STEP.items():
            if k not in self.applied:
                continue
            lo, _hi = RANGE[k]
            new = max(lo, self.applied[k] - step)
            if new != self.applied[k]:
                changes[k] = new
        if not changes:
            if not self.flags["at_floor"]:
                self.flags["at_floor"] = True
                self.log(f"已到最低功耗档位（{why}），风扇仍高于目标或温度偏高，请降低负载或调高档位", "WARN")
            return False
        self._write_applied(changes)
        self.flags["at_floor"] = False
        self.log(f"降功耗（{why}）：" + "，".join(f"{k}→{v}" for k, v in changes.items()))
        return True

    def _step_up(self):
        changes = {}
        for k, step in UP_STEP.items():
            if k not in self.applied:
                continue
            target = self.nominal.get(k, self.applied[k])
            new = min(target, self.applied[k] + step)
            if new != self.applied[k]:
                changes[k] = new
        if changes:
            self._write_applied(changes)
            self.log("回加功耗：" + "，".join(f"{k}→{v}" for k, v in changes.items()))

    def _govern(self, s: dict):
        """调速闭环。s 为调用方在锁外取到的轻量温控快照（cpuTemp/gpuTemp/cpuFan/gpuFan）。"""
        if s is None:
            self.flags["helper_error"] = True
            return
        self.flags["helper_error"] = False
        self.snap.update({k: s.get(k) for k in ("cpuTemp", "gpuTemp", "cpuFan", "gpuFan")})
        if self._pending:
            self._retry_pending()
        tier = tier_by_id(self.cfg, self.active_tier_id)
        cpu_t = s.get("cpuTemp")
        gpu_t = s.get("gpuTemp")
        fans = [v for v in (s.get("cpuFan"), s.get("gpuFan")) if isinstance(v, (int, float))]
        rpm = max(fans) if fans else None
        if cpu_t is None and gpu_t is None:
            return
        hot = (cpu_t is not None and cpu_t >= tier["cpu_guard"]) or (gpu_t is not None and gpu_t >= tier["gpu_guard"])
        if self._down_cooldown > 0:
            self._down_cooldown -= 1
        if self._up_cooldown > 0:
            self._up_cooldown -= 1

        if hot:
            self.heat_count += 1
            if self.heat_count >= 2 and self._down_cooldown == 0:
                did = self._step_down(f"温度达到护栏 CPU {cpu_t}℃ / GPU {gpu_t}℃")
                self._down_cooldown = 2
                if not did:
                    self.flags["overheat"] = True
            return
        self.heat_count = 0
        self.flags["overheat"] = False

        if rpm is None:
            return
        cap = int(tier["fan_cap_rpm"])
        if rpm > cap + 120 and self._down_cooldown == 0:
            self._step_down(f"风扇 {rpm}RPM 超过目标 {cap}RPM")
            self._down_cooldown = 3
        elif rpm < cap - 180 and self._up_cooldown == 0 and self.applied != self.nominal:
            self._step_up()
            self._up_cooldown = 3

    # ------------------------------------------------------------------ battery guard
    def _refresh_battery(self):
        try:
            self.battery = read_battery()
        except Exception:
            pass

    def _battery_tick(self, now: float):
        with self.lock:
            if self.read_only:
                return
            self._tick_count += 1
            if self._tick_count % 10 != 1:
                return
            bat = dict(self.cfg.get("battery", {}))
            cons = bool(bat.get("conservation"))
            prev_cons = self._batt_cons_prev
            battery = dict(self.battery)
        # 硬件 IO / 弹窗放在锁外，避免 batt_mode 卡住时阻塞 UI 与 IPC
        notify_msg = None
        if cons:
            try:
                st = helper.batt_read().get("state")
                with self.lock:
                    self.batt_charge_mode = st
                if st != "conservation":
                    r = helper.batt_mode("conservation")
                    with self.lock:
                        self.batt_charge_mode = r.get("state")
                    self.log(f"电池充电模式 → {r.get('state')}（verified={r.get('verified')}, raw={r.get('raw')}）")
                    if not r.get("verified"):
                        self.log("养护模式写入未被固件确认，稍后重试", "WARN")
            except Exception as e:
                self.log(f"电池养护控制失败：{e}", "WARN")
        elif prev_cons:
            # 本次由「开启养护」切到「关闭」：把固件的充电模式恢复为普通充电（启动时若已是关闭状态则不动固件）
            try:
                r = helper.batt_mode("normal")
                with self.lock:
                    self.batt_charge_mode = r.get("state")
                self.log(f"已关闭养护模式，电池充电模式 → {r.get('state')}（verified={r.get('verified')}）")
            except Exception as e:
                self.log(f"恢复普通充电模式失败：{e}", "WARN")
        with self.lock:
            self._batt_cons_prev = cons
        # 2) 20% 下限提醒
        pct = battery.get("percent")
        ac = battery.get("ac")
        try:
            low = int(bat.get("low_percent", 20))
        except (TypeError, ValueError):
            low = 20
        if pct is not None and ac is False and pct <= low and now - self._last_alert > 300:
            with self.lock:
                self._last_alert = now
            msg = f"电量仅剩 {pct}%，低于设定的 {low}%。请插电，或让电脑休眠以保护电池。"
            self.log("电池低电量提醒：" + msg, "WARN")
            if self.notify:
                try:
                    self.notify("守夜人 · 电量偏低", msg)
                except Exception:
                    pass
            if bat.get("low_action") == "hibernate" and pct <= max(5, low - 3):
                self.log("触发自动休眠（low_action=hibernate）", "WARN")
                import subprocess
                subprocess.Popen(["shutdown", "/h"], creationflags=0x08000000)

    # ------------------------------------------------------------------ status for UI / IPC
    def _build_status(self, stale: bool = False) -> dict:
        tier = tier_by_id(self.cfg, self.active_tier_id) if self.active_tier_id else None
        s = self.snap or {}
        # 启用档位期间 self.snap 不再每 tick 全量刷新（全量 WMI 快照太慢），
        # 功耗墙/热模式改报「本次档位已确认写入硬件」的值；未启用时照旧报硬件快照
        pl1, pl2, tgp = s.get("cpuPl1"), s.get("cpuPl2"), s.get("gpuTgp")
        mode = s.get("smartFanMode")
        if self.engaged:
            ap = self.applied or {}
            pl1 = ap.get("cpu_pl1", pl1)
            pl2 = ap.get("cpu_pl2", pl2)
            tgp = ap.get("gpu_tgp", tgp)
            if self._engaged_fan_mode is not None:
                mode = self._engaged_fan_mode
        return {
            "time": datetime.now().isoformat(timespec="seconds"),
            "engaged": self.engaged,
            "night_enabled": bool(self.cfg["night"].get("enabled")),
            "night_active": self.night_active,
            "night": dict(self.cfg["night"]),
            "switch_on": bool(self.cfg.get("switch_on")),
            "manual_tier": int(self.cfg["manual_tier"]),
            "active_tier": self.active_tier_id,
            "tier_name": tier["name"] if tier else None,
            "fan_cap_rpm": tier["fan_cap_rpm"] if tier else None,
            "cpuMaxFreqMhz": int(tier.get("cpu_max_freq_mhz") or 0) if tier else None,
            "cpuMaxCoresPct": int(tier.get("cpu_max_cores_pct") or 0) if tier else None,
            "cpuFreqCap": self._cpu_freq_cap,
            "cpuCoresCap": self._cpu_cores_cap,
            "cpuPowerRestorePending": self._orig_cpu_power is not None,
            "tiers": [{"id": t["id"], "name": t["name"], "fan_cap_rpm": t["fan_cap_rpm"],
                       "cpu_max_freq_mhz": int(t.get("cpu_max_freq_mhz") or 0),
                       "cpu_max_cores_pct": int(t.get("cpu_max_cores_pct") or 0)} for t in self.cfg["tiers"]],
            "cpuTemp": s.get("cpuTemp"), "gpuTemp": s.get("gpuTemp"),
            "cpuFan": s.get("cpuFan"), "gpuFan": s.get("gpuFan"),
            "cpuFanMax": s.get("cpuFanMax"), "gpuFanMax": s.get("gpuFanMax"),
            "cpuPl1": pl1, "cpuPl2": pl2, "gpuTgp": tgp,
            "smartFanMode": mode,
            "quiet_thermal_mode": self.cfg.get("quiet_thermal_mode", 1),
            "orig_fan_mode": self._orig_fan_mode,
            "applied": dict(self.applied), "nominal": dict(self.nominal),
            "battery": dict(self.battery), "batt_charge_mode": self.batt_charge_mode,
            "battery_cfg": dict(self.cfg.get("battery", {})),
            "flags": dict(self.flags),
            "read_only": self.read_only,
            "read_only_reasons": list(self.read_only_reasons),
            "compat": {"ok": bool(self.compat.get("ok", True)), "model": self.compat.get("model"),
                       "summary": self.compat.get("summary")},
            "last_error": self.last_error,
            "stale": stale,
        }

    def status(self, wait: float = 0.05) -> dict:
        """UI / IPC 用的非阻塞状态：最多等锁 wait 秒；引擎正忙时立刻返回上次缓存并标 stale=True，
        不再像之前那样在满载/写入档位时把面板和 /state 请求卡住 10–25 秒。"""
        got = self.lock.acquire(timeout=wait) if wait and wait > 0 else self.lock.acquire(False)
        if got:
            try:
                st = self._build_status(stale=False)
                self._status_cache = st
                return st
            finally:
                self.lock.release()
        if self._status_cache:
            st = dict(self._status_cache)
            st["stale"] = True
            st["time"] = datetime.now().isoformat(timespec="seconds")
            return st
        st = self._build_status(stale=True)
        return st