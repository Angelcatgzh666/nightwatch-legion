# -*- coding: utf-8 -*-
"""Unit tests for the new tier 5 (五档 · 满血) and per-tier thermal mode target. No hardware touched."""
import copy
import json
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_tier5_"))
C.LOG_FILE = TMP / "test.log"

results = []

# T1: DEFAULT_TIERS 有 5 档，五档字段在固件范围内
t5 = next((t for t in CFG.DEFAULT_TIERS if int(t["id"]) == 5), None)
in_range = bool(t5) and all(lo <= int(t5[k]) <= hi for k, (lo, hi) in CFG.RANGE.items() if k in t5)
results.append(("T1 tier5 exists & in range",
                bool(t5) and t5["name"] == "五档 · 满血" and t5["cpu_pl1"] == 100 and t5["cpu_pl2"] == 120
                and t5["gpu_tgp"] == 100 and t5["cpu_guard"] == 95 and t5["gpu_guard"] == 85
                and t5["thermal_mode"] == 3 and t5["fan_cap_rpm"] == 4800 and in_range))

# T2: clamp_tier 对超界值仍会钳制，且不丢 thermal_mode
clamped = CFG.clamp_tier({"id": 5, "cpu_pl1": 999, "cpu_pl2": 999, "gpu_tgp": 999, "thermal_mode": 3, "fan_cap_rpm": 4800})
results.append(("T2 clamp still clamps & keeps thermal_mode",
                clamped["cpu_pl1"] == 105 and clamped["cpu_pl2"] == 125 and clamped["gpu_tgp"] == 115
                and clamped["thermal_mode"] == 3))

# T3: 老配置（只有 1-4 档）经 load_config 合并后自动多出五档，且旧自定义值保留
old_cfg = {
    "version": 1,
    "tiers": [{"id": 1, "name": "一档 · 极静", "cpu_pl1": 42, "fan_cap_rpm": 1750}],
    "switch_on": False,
    "night": {"enabled": False, "start": "23:00", "end": "07:00", "tier": 1},
}
tmp_cfg_path = TMP / "config.json"
tmp_cfg_path.write_text(json.dumps(old_cfg), encoding="utf-8")
saved_file = CFG.CONFIG_FILE
CFG.CONFIG_FILE = tmp_cfg_path
try:
    merged = CFG.load_config()
finally:
    CFG.CONFIG_FILE = saved_file
ids = [int(t["id"]) for t in merged["tiers"]]
results.append(("T3 old config merges tier5, keeps user tier1",
                ids == [1, 2, 3, 4, 5] and int(CFG.tier_by_id(merged, 1)["cpu_pl1"]) == 42
                and CFG.tier_by_id(merged, 5)["thermal_mode"] == 3))

# T4: _tier_thermal_target 规则
eng = C.Engine(copy.deepcopy(merged))
t1 = CFG.tier_by_id(merged, 1)
t5 = CFG.tier_by_id(merged, 5)
eng.cfg["quiet_thermal_mode"] = 1
r_a = eng._tier_thermal_target(t5) == 3   # 满血档显式 thermal_mode=3 覆盖 quiet_thermal_mode
r_b = eng._tier_thermal_target(t1) == 1   # 普通档沿用 quiet_thermal_mode
eng.cfg["quiet_thermal_mode"] = 0
r_c = eng._tier_thermal_target(t1) is None  # quiet=0 且普通档 → 不切
eng.cfg["quiet_thermal_mode"] = 2
r_d = eng._tier_thermal_target(t1) == 2
r_e = eng._tier_thermal_target({"id": 9, "thermal_mode": 2}) == 2
r_f = eng._tier_thermal_target({"id": 9, "thermal_mode": 9}) is None  # 非法值忽略
results.append(("T4 tier thermal target rules", r_a and r_b and r_c and r_d and r_e and r_f))

ok = True
for name, passed in results:
    print(("PASS " if passed else "FAIL ") + name)
    ok = ok and passed
print(f"{sum(1 for _, p in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)