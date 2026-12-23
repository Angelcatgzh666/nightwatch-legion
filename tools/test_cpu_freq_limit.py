# -*- coding: utf-8 -*-
"""Unit tests for tier-linked Windows CPU frequency/core caps (no hardware/powercfg touched)."""
import copy
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.cpufreq as CPUFREQ  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_cpufreq_"))
C.LOG_FILE = TMP / "test.log"
results = []

# T1 parsers: 中文/英文 powercfg 输出
zh = "当前交流电源设置索引: 0x00000000\n当前直流电源设置索引: 0x00000001\n"
en = "Current AC Power Setting Index: 0x00000640\nCurrent DC Power Setting Index: 0x00000640\n"
scheme = CPUFREQ.parse_active_scheme("电源方案 GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  (平衡)")
results.append(("T1 parse powercfg output zh/en + scheme", CPUFREQ.parse_indexes(zh) == {"ac": 0, "dc": 1}
                and CPUFREQ.parse_indexes(en) == {"ac": 1600, "dc": 1600}
                and scheme == "381b4222-f694-41f0-9685-ff5bb260df2e"))

# T2 clamp_tier cpu_max_freq_mhz / cpu_max_cores_pct
c0 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": 0})
c1 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": -5})
c2 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": 50})
c3 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": 9999})
c4 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": 1600})
c5 = CFG.clamp_tier({"id": 1, "cpu_max_freq_mhz": "abc"})
c6 = CFG.clamp_tier({"id": 1})
results.append(("T2 clamp_tier cpu_max_freq_mhz", c0["cpu_max_freq_mhz"] == 0 and c1["cpu_max_freq_mhz"] == 0
                and c2["cpu_max_freq_mhz"] == 400 and c3["cpu_max_freq_mhz"] == 5000
                and c4["cpu_max_freq_mhz"] == 1600 and c5["cpu_max_freq_mhz"] == 0
                and c6["cpu_max_freq_mhz"] == 0))
k0 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 0})["cpu_max_cores_pct"]
k1 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": -3})["cpu_max_cores_pct"]
k2 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 22})["cpu_max_cores_pct"]
k3 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 50})["cpu_max_cores_pct"]
k4 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 80})["cpu_max_cores_pct"]
k5 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 100})["cpu_max_cores_pct"]
k6 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": 120})["cpu_max_cores_pct"]
k7 = CFG.clamp_tier({"id": 1, "cpu_max_cores_pct": "abc"})["cpu_max_cores_pct"]
results.append(("T2b clamp_tier cpu_max_cores_pct 0/100=off, <50->50",
                k0 == 0 and k1 == 0 and k2 == 50 and k3 == 50 and k4 == 80
                and k5 == 0 and k6 == 0 and k7 == 0))

# T3 defaults: 一档默认 1600MHz、不默认限核（50% 停驻已按标定撤掉），其余档不限制
tiers = {int(t["id"]): t for t in CFG.DEFAULT_TIERS}
results.append(("T3 defaults tier1=1600MHz/cores off others off",
                int(tiers[1]["cpu_max_freq_mhz"]) == 1600
                and int(tiers[1]["cpu_max_cores_pct"]) == 0
                and all(int(tiers[i]["cpu_max_freq_mhz"]) == 0 and int(tiers[i]["cpu_max_cores_pct"]) == 0
                        for i in (2, 3, 4, 5))))

# 手动开启核心停驻的测试配置（默认已为 0，核心停驻能力仍保留）
CFG_CORE50 = copy.deepcopy(CFG.DEFAULT_CONFIG)
for _t in CFG_CORE50["tiers"]:
    if int(_t["id"]) == 1:
        _t["cpu_max_cores_pct"] = 50

# Fake cpufreq layer (stateful so restore readback matches expectation)
calls = {"apply": [], "apply_core": [], "restore": [], "restore_freq": [], "restore_core": []}
FAKE = {"scheme": "11111111-2222-3333-4444-555555555555", "freq_ac": 0, "freq_dc": 0, "boost_ac": 2, "boost_dc": 2,
        "cores_ac": 100, "cores_dc": 100, "cores1_ac": 100, "cores1_dc": 100}
STATE = dict(FAKE)


def fake_read(scheme=None):
    return dict(STATE)


def fake_apply(scheme, mhz):
    calls["apply"].append((scheme, mhz))
    STATE.update({"scheme": scheme, "freq_ac": mhz, "freq_dc": mhz, "boost_ac": 0, "boost_dc": 0})
    return dict(STATE)


def fake_apply_core(scheme, pct):
    calls["apply_core"].append((scheme, pct))
    STATE.update({"scheme": scheme, "cores_ac": pct, "cores_dc": pct, "cores1_ac": pct, "cores1_dc": pct})
    return dict(STATE)


def fake_restore(orig):
    calls["restore"].append(dict(orig))
    STATE.update({"scheme": orig["scheme"], "freq_ac": orig["freq_ac"], "freq_dc": orig["freq_dc"],
                  "boost_ac": orig["boost_ac"], "boost_dc": orig["boost_dc"]})
    if all(orig.get(k) is not None for k in CPUFREQ.CORE_FIELDS):
        STATE.update({k: orig[k] for k in CPUFREQ.CORE_FIELDS})
    return dict(STATE)


def fake_restore_freq_only(orig):
    calls["restore_freq"].append(dict(orig))
    STATE.update({"scheme": orig["scheme"], "freq_ac": orig["freq_ac"], "freq_dc": orig["freq_dc"],
                  "boost_ac": orig["boost_ac"], "boost_dc": orig["boost_dc"]})
    return dict(STATE)


def fake_restore_cores_only(orig):
    calls["restore_core"].append(dict(orig))
    if all(orig.get(k) is not None for k in CPUFREQ.CORE_FIELDS):
        STATE.update({k: orig[k] for k in CPUFREQ.CORE_FIELDS})
    return dict(STATE)


CPUFREQ.read = fake_read
CPUFREQ.apply_cap = fake_apply
CPUFREQ.apply_core_cap = fake_apply_core
CPUFREQ.restore = fake_restore
CPUFREQ.restore_freq_only = fake_restore_freq_only
CPUFREQ.restore_cores_only = fake_restore_cores_only
saved_states = []
C.save_state = lambda s: saved_states.append(copy.deepcopy(s))

eng = C.Engine(copy.deepcopy(CFG_CORE50))

# T4 entering tier1 applies 1600MHz + 50% cores and snapshots all originals into state
eng._apply_cpu_freq(CFG.tier_by_id(eng.cfg, 1), why="测试一档")
results.append(("T4 tier1 applies 1600MHz + 50% cores & snapshots orig",
                calls["apply"] == [(FAKE["scheme"], 1600)]
                and calls["apply_core"] == [(FAKE["scheme"], 50)]
                and eng._cpu_freq_cap == 1600 and eng._cpu_cores_cap == 50
                and eng._orig_cpu_power and eng._orig_cpu_power["boost_ac"] == 2
                and eng._orig_cpu_power["cores_ac"] == 100
                and any(s.get("orig_cpu_power") for s in saved_states)))

# T5 switching to uncapped tier2 restores original freq/boost/cores and clears snapshot
eng._apply_cpu_freq(CFG.tier_by_id(eng.cfg, 2), why="测试二档")
results.append(("T5 tier2 restores original values incl cores",
                len(calls["restore"]) == 1 and calls["restore"][0]["freq_ac"] == 0
                and calls["restore"][0]["boost_ac"] == 2 and calls["restore"][0]["cores_ac"] == 100
                and eng._cpu_freq_cap is None and eng._cpu_cores_cap is None
                and eng._orig_cpu_power is None and STATE["cores_ac"] == 100))

# T6 re-entering tier1 then _restore_cpu_freq (disengage / crash-recovery helper)
eng._apply_cpu_freq(CFG.tier_by_id(eng.cfg, 1), why="再次一档")
ok6 = eng._restore_cpu_freq()
results.append(("T6 restore on exit clears freq+core caps", ok6 is True and len(calls["restore"]) == 2
                and eng._cpu_freq_cap is None and eng._cpu_cores_cap is None
                and eng._orig_cpu_power is None and STATE["freq_ac"] == 0 and STATE["cores_ac"] == 100))

# T7 failure of powercfg read does not crash engine
def boom(*a, **k):
    raise CPUFREQ.CpuFreqError("boom")


saved_f = (CPUFREQ.read, CPUFREQ.apply_cap, CPUFREQ.apply_core_cap, CPUFREQ.restore,
           CPUFREQ.restore_freq_only, CPUFREQ.restore_cores_only)
CPUFREQ.read = boom
eng._apply_cpu_freq(CFG.tier_by_id(eng.cfg, 1), why="失败注入")
results.append(("T7 powercfg failure is logged not raised", eng._cpu_freq_cap is None and eng._orig_cpu_power is None))
(CPUFREQ.read, CPUFREQ.apply_cap, CPUFREQ.apply_core_cap, CPUFREQ.restore,
 CPUFREQ.restore_freq_only, CPUFREQ.restore_cores_only) = saved_f

# T8 status + describe_mode surface CPU frequency cap and core cap
eng2 = C.Engine(copy.deepcopy(CFG_CORE50))
eng2.active_tier_id = 1
eng2.engaged = True
st = eng2._build_status()
d = UI.describe_mode({**st, "night_active": True})
d_no = UI.describe_mode({**st, "cpuMaxFreqMhz": 0, "cpuMaxCoresPct": 0})
results.append(("T8 status & describe_mode show CPU freq+core caps",
                st.get("cpuMaxFreqMhz") == 1600 and st.get("cpuMaxCoresPct") == 50
                and "CPU 频率上限 1600MHz" in d["sub"] and "CPU 最大核心 50%" in d["sub"]
                and "CPU 频率上限" not in d_no["sub"] and "CPU 最大核心" not in d_no["sub"]
                and st["tiers"][0].get("cpu_max_freq_mhz") == 1600
                and st["tiers"][0].get("cpu_max_cores_pct") == 50))

# T9 restore failure keeps snapshot and caps pending, then retry succeeds (daytime no-residual guarantee)
eng3 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
STATE.update({"freq_ac": 1600, "freq_dc": 1600, "boost_ac": 0, "boost_dc": 0,
              "cores_ac": 50, "cores_dc": 50, "cores1_ac": 50, "cores1_dc": 50})
eng3._orig_cpu_power = dict(FAKE)
eng3._cpu_freq_cap = 1600
eng3._cpu_cores_cap = 50
CPUFREQ.restore = boom
first = eng3._restore_cpu_freq()
kept = (first is False and eng3._orig_cpu_power is not None
        and eng3._cpu_freq_cap == 1600 and eng3._cpu_cores_cap == 50)
CPUFREQ.restore = fake_restore
second = eng3._restore_cpu_freq()
results.append(("T9 restore failure keeps snapshot, retry succeeds",
                kept and second is True and eng3._orig_cpu_power is None
                and eng3._cpu_freq_cap is None and eng3._cpu_cores_cap is None
                and STATE["cores_ac"] == 100))

# T10 legacy snapshot without core keys restores freq/boost and clears without core writes
eng4 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
legacy = {k: FAKE[k] for k in ("scheme", "freq_ac", "freq_dc", "boost_ac", "boost_dc")}
STATE.update({"freq_ac": 1600, "freq_dc": 1600, "boost_ac": 0, "boost_dc": 0,
              "cores_ac": 50, "cores_dc": 50, "cores1_ac": 50, "cores1_dc": 50})
before_core_calls = len(calls["restore_core"])
eng4._orig_cpu_power = dict(legacy)
eng4._cpu_freq_cap = 1600
ok10 = eng4._restore_cpu_freq()
results.append(("T10 legacy state (no core fields) restores and clears",
                ok10 is True and eng4._orig_cpu_power is None and STATE["freq_ac"] == 0
                and STATE["boost_ac"] == 2 and len(calls["restore_core"]) == before_core_calls))

# T11 if core-original read is unavailable, freq cap still applies and core cap is skipped (never stuck)
eng5 = C.Engine(copy.deepcopy(CFG_CORE50))
STATE.update({"freq_ac": 0, "freq_dc": 0, "boost_ac": 2, "boost_dc": 2,
              "cores_ac": None, "cores_dc": None, "cores1_ac": None, "cores1_dc": None})
before_core = len(calls["apply_core"])
eng5._apply_cpu_freq(CFG.tier_by_id(eng5.cfg, 1), why="无核心读数")
results.append(("T11 missing core orig skips core cap but applies freq cap",
                eng5._cpu_freq_cap == 1600 and eng5._cpu_cores_cap is None
                and len(calls["apply_core"]) == before_core and eng5._orig_cpu_power is not None))
eng5._restore_cpu_freq()
STATE.update(dict(FAKE))

ok = True
for name, passed in results:
    print(("PASS " if passed else "FAIL ") + name)
    ok = ok and passed
print(f"{sum(1 for _, p in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)