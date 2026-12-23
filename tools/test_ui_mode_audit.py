# -*- coding: utf-8 -*-
"""Unit tests for 2026-12-22 UI mode card + audit fixes. No hardware touched."""
import copy
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.controller as C  # noqa: E402
import nightwatch.config as CFG  # noqa: E402
import nightwatch.ipc as IPC  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_ui_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None

results = []

# ---------- T1–T4: describe_mode pure function ----------
base = {"engaged": True, "tier_name": "五档 · 满血", "fan_cap_rpm": 4800, "cpuPl1": 100, "cpuPl2": 120, "gpuTgp": 100,
        "smartFanMode": 3, "night_active": False, "switch_on": True, "stale": False}
d = UI.describe_mode(base)
results.append(("T1 describe_mode tier5 manual", d["title"] == "五档 · 满血" and "手动开关" in d["sub"]
                and "4800" in d["sub"] and d["color"] == UI.ACCENT))

d = UI.describe_mode({**base, "tier_name": "一档 · 极静", "fan_cap_rpm": 1750, "cpuPl1": 40, "cpuPl2": 60, "gpuTgp": 45,
                      "night_active": True, "switch_on": False})
results.append(("T2 describe_mode tier1 night", d["title"] == "一档 · 极静" and "夜间时段自动" in d["sub"]
                and d["color"] == UI.GREEN))

d = UI.describe_mode({"engaged": False, "tier_name": None, "cpuPl1": 65, "cpuPl2": 80, "gpuTgp": 60, "smartFanMode": 3,
                      "night_active": False, "switch_on": False, "stale": False})
results.append(("T3 describe_mode factory baseline", "出厂默认" in d["title"] and "PL1 65W" in d["sub"] and d["color"] == UI.DIM))

d = UI.describe_mode({**base, "stale": True})
results.append(("T4 describe_mode stale marker", "刷新中" in d["sub"]))

# ---------- T5: Engine.status() non-blocking when lock is busy ----------
eng = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
_ = eng.status(wait=0.05)  # warm cache
held = threading.Event()
release = threading.Event()


def hold_lock():
    with eng.lock:
        held.set()
        release.wait(2.0)


th = threading.Thread(target=hold_lock, daemon=True)
th.start()
held.wait(1.0)
t0 = time.time()
st = eng.status(wait=0.05)
el = time.time() - t0
release.set()
th.join(1.0)
st2 = eng.status(wait=0.2)
results.append(("T5 status non-blocking & stale flag", el < 0.3 and st.get("stale") is True and st2.get("stale") is False
                and "engaged" in st and "tier_name" in st))

# ---------- T6: _warn_throttled writes once within window ----------
eng2 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng2.logs.clear()
eng2._warn_throttled("thermals", "读取传感器失败：x")
eng2._warn_throttled("thermals", "读取传感器失败：x")
eng2._warn_throttled("thermals", "读取传感器失败：x")
results.append(("T6 warn throttled to 1 log", len(eng2.logs) == 1 and "读取传感器失败" in eng2.logs[0]))

# ---------- T7: _govern uses light thermals sample, never calls full snapshot ----------
eng3 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng3.engaged = True
eng3.active_tier_id = 1
eng3.applied = {k: CFG.tier_by_id(eng3.cfg, 1)[k] for k in C.POWER_KEYS}
eng3.nominal = dict(eng3.applied)
eng3.flags["helper_error"] = True


def _boom(*a, **k):
    raise AssertionError("snapshot() must not be called from _govern")


orig_snap = C.helper.snapshot
C.helper.snapshot = _boom
try:
    eng3._govern({"cpuTemp": 55, "gpuTemp": 42, "cpuFan": 2000, "gpuFan": 2100})
    r7a = eng3.snap.get("cpuTemp") == 55 and eng3.snap.get("cpuFan") == 2000 and eng3.flags["helper_error"] is False
    eng3.flags["helper_error"] = False
    eng3._govern(None)
    r7b = eng3.flags["helper_error"] is True
finally:
    C.helper.snapshot = orig_snap
results.append(("T7 govern uses thermals sample, no snapshot", r7a and r7b))

# ---------- T8: set_manual_tier validation ----------
eng4 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
try:
    eng4.set_manual_tier(99)
    bad_rejected = False
except ValueError:
    bad_rejected = True
eng4.set_manual_tier(5)
results.append(("T8 set_manual_tier validates id", bad_rejected and int(eng4.cfg["manual_tier"]) == 5))

# ---------- T9: idle _tick uses thermals every tick, snapshot every 8th ----------
eng5 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng5.cfg["night"]["enabled"] = False
eng5.cfg["switch_on"] = False
eng5.cfg["battery"]["conservation"] = False
calls = {"thermals": 0, "snapshot": 0}
orig_th, orig_sn, orig_batt = C.helper.thermals, C.helper.snapshot, C.helper.batt_read


def fake_thermals(timeout=10.0):
    calls["thermals"] += 1
    return {"cpuTemp": 60, "gpuTemp": 45, "cpuFan": 2500, "gpuFan": 2700}


def fake_snapshot(timeout=20.0):
    calls["snapshot"] += 1
    return {"cpuTemp": 60, "gpuTemp": 45, "cpuFan": 2500, "gpuFan": 2700, "cpuPl1": 65, "cpuPl2": 80, "gpuTgp": 60,
            "smartFanMode": 3}


C.helper.thermals, C.helper.snapshot, C.helper.batt_read = fake_thermals, fake_snapshot, lambda: {"state": "normal"}
try:
    eng5._tick()
    eng5._tick()
    eng5._tick()
finally:
    C.helper.thermals, C.helper.snapshot, C.helper.batt_read = orig_th, orig_sn, orig_batt
results.append(("T9 idle tick: thermals every tick, snapshot once", calls["thermals"] == 3 and calls["snapshot"] == 1
                and eng5.snap.get("cpuPl1") == 65 and eng5.snap.get("cpuTemp") == 60))

# ---------- T10–T11: IPC hardening ----------
results.append(("T10 ipc _as_bool strict", IPC._as_bool("false") is False and IPC._as_bool("true") is True
                and IPC._as_bool(0) is False and IPC._as_bool(None) is True and IPC._as_bool([]) is False))
results.append(("T11 ipc body cap present", IPC.MAX_BODY_BYTES == 64 * 1024))

# ---------- T12: engaged status shows applied power limits & confirmed fan mode ----------
eng6 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng6.snap = {"cpuPl1": 65, "cpuPl2": 80, "gpuTgp": 60, "smartFanMode": 1, "cpuTemp": 70, "gpuTemp": 60, "cpuFan": 3000, "gpuFan": 3200}
eng6.engaged = True
eng6.active_tier_id = 5
eng6.applied = {"cpu_pl1": 100, "cpu_pl2": 120, "gpu_tgp": 100}
eng6._engaged_fan_mode = 3
st6 = eng6._build_status()
eng6.applied["cpu_pl1"] = 90  # 调速闭环降功耗后应立即反映
st6b = eng6._build_status()
eng6.engaged = False
eng6._engaged_fan_mode = None
st6c = eng6._build_status()
results.append(("T12 status engaged overlays applied & fan mode", st6["cpuPl1"] == 100 and st6["cpuPl2"] == 120
                and st6["gpuTgp"] == 100 and st6["smartFanMode"] == 3 and st6["cpuTemp"] == 70
                and st6b["cpuPl1"] == 90 and st6c["cpuPl1"] == 65 and st6c["smartFanMode"] == 1))

ok = True
for name, passed in results:
    print(("PASS " if passed else "FAIL ") + name)
    ok = ok and passed
print(f"{sum(1 for _, p in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)