# -*- coding: utf-8 -*-
"""T16/T17 unit tests: compatibility evaluation, doctor formatting, Engine read-only guard, UI read-only card. No hardware touched."""
import copy
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.doctor as D  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_doctor_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


def facts_ok():
    return {
        "time": "2026-12-23 18:00:00",
        "os": "Windows", "release": "11", "arch": "AMD64", "python": "3.15.0",
        "machine": {"manufacturer": "LENOVO", "model": "83VK", "family": "Legion Y7000X IAX11"},
        "admin": True,
        "helper_ok": True, "helper_detail": "nw_helper.exe 可调用",
        "wmi_ok": True, "wmi_detail": "能力表 95 项；读回 PL1 65W / TGP 60W",
        "battery_ok": True, "battery_detail": "Lenovo_EnergyDrv 可读（当前充电模式 conservation）",
        "cpufreq_ok": True, "cpufreq_detail": "活动电源方案 381b4222",
        "pdh_ok": True, "pdh_detail": "RAPL 可读（当前 12.3W）",
        "nvml_ok": True, "nvml_detail": "NVML 可读（当前 9.8W）",
        "ipc_port": 47653, "ipc_ping": False, "ipc_bind": True,
        "state_pending": [], "log_path": str(TMP / "nightwatch.log"),
    }


# T1: 83VK + admin + all caps => writable and ok
r = D.evaluate_compat(facts_ok())
check("T1 verified 83VK all caps -> writable", r["ok"] is True and r["read_only"] is False
      and "可写模式" in r["summary"] and not r["read_only_reasons"], str(r["read_only_reasons"]))

# T2: other Legion model => read-only unverified
f = facts_ok(); f["machine"] = {"manufacturer": "LENOVO", "model": "82XX", "family": "Legion Y9000P"}
r = D.evaluate_compat(f)
machine_chk = next(c for c in r["checks"] if c["id"] == "machine")
check("T2 other Legion -> read-only unverified", r["read_only"] is True and r["ok"] is False
      and machine_chk["status"] == "warn" and "未验证" in machine_chk["detail"], str(machine_chk))

# T3: non-Lenovo model => read-only fail
f = facts_ok(); f["machine"] = {"manufacturer": "Dell Inc.", "model": "XPS 15", "family": "XPS"}
r = D.evaluate_compat(f)
check("T3 non-Lenovo -> read-only", r["read_only"] is True and r["ok"] is False
      and any("非联想" in x for x in r["read_only_reasons"]), str(r["read_only_reasons"]))

# T4: non-admin => read-only reason includes 管理员权限
f = facts_ok(); f["admin"] = False; f["wmi_ok"] = False
r = D.evaluate_compat(f)
check("T4 non-admin -> read-only", r["read_only"] is True
      and any("管理员权限" in x for x in r["read_only_reasons"]), str(r["read_only_reasons"]))

# T5: missing battery IOCTL => read-only
f = facts_ok(); f["battery_ok"] = False; f["battery_detail"] = "电池 IOCTL 读取失败"
r = D.evaluate_compat(f)
check("T5 battery missing -> read-only", r["read_only"] is True
      and any("电池 IOCTL" in x for x in r["read_only_reasons"]), str(r["read_only_reasons"]))

# T6: PDH/NVML missing are warnings only, still writable
f = facts_ok(); f["pdh_ok"] = False; f["nvml_ok"] = False
r = D.evaluate_compat(f)
check("T6 PDH/NVML missing -> warn only, still writable", r["read_only"] is False and r["ok"] is True
      and any(c["id"] == "nvml" and c["status"] == "warn" for c in r["checks"]), str(r))

# T7: IPC occupied is warning only + state pending warning
f = facts_ok(); f["ipc_ping"] = False; f["ipc_bind"] = False; f["state_pending"] = ["热模式", "CPU 频率/睿频/核心"]
r = D.evaluate_compat(f)
check("T7 IPC occupied/state pending -> warn only", r["read_only"] is False and r["ok"] is True
      and sum(1 for c in r["checks"] if c["status"] == "warn") == 2, str([c["id"] for c in r["checks"] if c["status"] == "warn"]))

# T8: format_report contains conclusion, all check names and read-only reasons
text = D.format_report(r)
check("T8 format_report readable", "守夜人 NightWatch · 环境自检" in text and "结论：" in text
      and "机型兼容性" in text and "日志目录：" in text and "来源" not in text, text[:400])
r_ro = D.evaluate_compat({**facts_ok(), "machine": {"manufacturer": "LENOVO", "model": "82XX", "family": "Legion Y9000P"}})
text_ro = D.format_report(r_ro)
check("T8b format_report read-only lists reasons", "只读模式原因" in text_ro and "未验证的 Legion" in text_ro, text_ro[:500])

# T9: Engine read-only blocks all hardware writes and never engages on _tick
ro_report = {"ok": False, "read_only": True, "read_only_reasons": ["机型兼容性：未验证的 Legion 机型"],
             "checks": [], "model": "LENOVO 82XX", "summary": "只读模式（不写入硬件）"}
eng = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG), compat=ro_report)
eng.cfg["switch_on"] = True
eng.cfg["night"]["enabled"] = False
calls = []


def _rec(name):
    def f(*a, **k):
        calls.append(name)
        return 0
    return f


orig = {
    "set_feature": C.helper.set_feature, "smartfan": C.helper.smartfan, "smartfan_read": C.helper.smartfan_read,
    "batt_mode": C.helper.batt_mode, "batt_read": C.helper.batt_read, "thermals": C.helper.thermals,
    "snapshot": C.helper.snapshot, "read_battery": C.read_battery,
    "cf_read": C.cpufreq.read, "cf_apply": C.cpufreq.apply_cap, "cf_restore": C.cpufreq.restore,
}
C.helper.set_feature = _rec("set_feature")
C.helper.smartfan = _rec("smartfan")
C.helper.smartfan_read = _rec("smartfan_read")
C.helper.batt_mode = _rec("batt_mode")
C.helper.batt_read = _rec("batt_read")
C.helper.thermals = _rec("thermals")
C.helper.snapshot = _rec("snapshot")
C.read_battery = lambda: {"percent": 80, "ac": True, "charging": False}
C.cpufreq.read = _rec("cf_read")
C.cpufreq.apply_cap = _rec("cf_apply")
C.cpufreq.restore = _rec("cf_restore")
try:
    r9a = eng._set_feature("cpu_pl1", 65)
    eng._write_baseline("测试")
    eng._apply_tier(1, "测试")
    eng._engage(1, "测试")
    eng._battery_tick(0)
    eng._tick()
    r9b = eng.engaged is False and eng.active_tier_id is None
    st = eng.status()
finally:
    C.helper.set_feature = orig["set_feature"]
    C.helper.smartfan = orig["smartfan"]
    C.helper.smartfan_read = orig["smartfan_read"]
    C.helper.batt_mode = orig["batt_mode"]
    C.helper.batt_read = orig["batt_read"]
    C.helper.thermals = orig["thermals"]
    C.helper.snapshot = orig["snapshot"]
    C.read_battery = orig["read_battery"]
    C.cpufreq.read = orig["cf_read"]
    C.cpufreq.apply_cap = orig["cf_apply"]
    C.cpufreq.restore = orig["cf_restore"]
check("T9 Engine read-only blocks all hardware writes", r9a is False and calls == [] and r9b,
      f"r9a={r9a}, calls={calls}, engaged={eng.engaged}")
check("T9b status exposes read_only + reasons", st.get("read_only") is True
      and st.get("read_only_reasons") == ro_report["read_only_reasons"]
      and st.get("compat", {}).get("model") == "LENOVO 82XX", str(st.get("compat")))
check("T9c read-only first block logged once WARN", sum(1 for x in eng.logs if "只读模式：已跳过硬件写入" in x) == 1,
      str(list(eng.logs)[-5:]))

# T10: UI describe_mode read-only title/sub + source guard
d = UI.describe_mode(st)
check("T10 describe_mode read-only", d["title"] == "只读模式（未写入硬件）" and "未验证的 Legion" in d["sub"]
      and d["color"] == UI.WARN, str(d))
ui_src = (ROOT / "src" / "nightwatch" / "ui.py").read_text(encoding="utf-8")
check("T10b UI disables buttons in read-only", 'text="只读模式（未写入硬件）"' in ui_src
      and 'self.btn_restore.configure(state="disabled")' in ui_src
      and 'read_only=bool(st.get("read_only"))' in ui_src)

ok = True
for name, passed, _detail in results:
    ok = ok and passed
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)