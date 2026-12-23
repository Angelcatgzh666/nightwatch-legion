# -*- coding: utf-8 -*-
"""Unit tests for 一键回满血 / 回出厂设置 semantics and main-panel wiring. No hardware touched."""
import copy
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_full_power_"))
C.LOG_FILE = TMP / "test.log"
saved = []
C.save_config = lambda cfg: saved.append(copy.deepcopy(cfg))

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


# T1: 一键回满血 = 五档 + 开关开 + 夜间自动关，不调用出厂基线恢复
cfg = copy.deepcopy(CFG.DEFAULT_CONFIG)
cfg["switch_on"] = False
cfg["manual_tier"] = 2
cfg["night"]["enabled"] = True
cfg["night"]["tier"] = 1
eng = C.Engine(cfg)
eng.night_active = True
saved.clear()
tid = eng.full_power()
check("T1 full_power selects 5 / switch_on / night off",
      tid == 5 and eng.cfg["manual_tier"] == 5 and eng.cfg["switch_on"] is True
      and eng.cfg["night"]["enabled"] is False and eng.night_active is False and len(saved) == 1,
      f"tid={tid}, cfg={eng.cfg['manual_tier']}/{eng.cfg['switch_on']}/{eng.cfg['night']['enabled']}, night_active={eng.night_active}")
check("T1b full_power logs 一键回满血", any("一键回满血" in x and "五档" in x for x in eng.logs), str(eng.logs))

# T2: 夜间时段内点完满血后，下一次 tick 的夜间结束边沿判定不能把开关误关
now_active = bool(eng.cfg["night"]["enabled"]) and CFG.in_window(0, "23:00", "07:00")
released = eng._auto_release_switch(eng.night_active, now_active, eng.cfg)
check("T2 no false falling-edge auto-off after full_power",
      released is False and eng.cfg["switch_on"] is True, f"released={released}, switch={eng.cfg['switch_on']}")

# T3: 没有 id=5/满血名称时，退回功耗最高的档位
eng2 = C.Engine({
    "switch_on": False, "manual_tier": 1,
    "night": {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1},
    "tiers": [
        {"id": 1, "name": "静", "cpu_pl1": 40, "gpu_tgp": 45, "fan_cap_rpm": 1700},
        {"id": 2, "name": "强", "cpu_pl1": 70, "gpu_tgp": 80, "fan_cap_rpm": 3000},
    ],
})
check("T3 fallback picks highest-power tier", eng2.full_tier_id() == 2, str(eng2.cfg["tiers"]))

# T4: 保存失败时回滚，不留下半改状态
eng3 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng3.cfg["switch_on"] = False
eng3.cfg["manual_tier"] = 2
eng3.cfg["night"]["enabled"] = True
eng3.night_active = True
orig_save = C.save_config
C.save_config = lambda cfg: (_ for _ in ()).throw(OSError("disk full"))
raised = False
try:
    eng3.full_power()
except OSError:
    raised = True
finally:
    C.save_config = orig_save
check("T4 save failure rolls back",
      raised and eng3.cfg["manual_tier"] == 2 and eng3.cfg["switch_on"] is False
      and eng3.cfg["night"]["enabled"] is True and eng3.night_active is True,
      f"raised={raised}, cfg={eng3.cfg['manual_tier']}/{eng3.cfg['switch_on']}/{eng3.cfg['night']['enabled']}")

# T5: 回出厂设置仍然关闭开关/夜间自动，并把 reason 改成「回出厂设置」
eng4 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng4.cfg["switch_on"] = True
eng4.cfg["night"]["enabled"] = True
eng4.engaged = True
reasons = []
eng4._disengage = lambda reason: reasons.append(reason)
saved.clear()
eng4.restore_full()
check("T5 restore_full disables switch/night and uses new reason",
      eng4.cfg["switch_on"] is False and eng4.cfg["night"]["enabled"] is False
      and reasons == ["回出厂设置"] and len(saved) == 1,
      f"switch={eng4.cfg['switch_on']}, night={eng4.cfg['night']['enabled']}, reasons={reasons}")

# T6: 主面板文案与绑定：顶部金色一键回满血、底部红色回出厂设置
ui_src = (ROOT / "src" / "nightwatch" / "ui.py").read_text(encoding="utf-8")
check("T6 UI has new full-power button and renamed restore button",
      'self.btn_full = tk.Button(fr_switch, text="一键回满血", command=self._on_full_power' in ui_src
      and 'text="回出厂设置", command=self._on_restore' in ui_src
      and 'messagebox.askyesno("回出厂设置"' in ui_src
      and 'def _on_full_power(self):' in ui_src)
check("T7 tray menu wired to both actions",
      'MenuItem("一键回满血（切五档满血）", on_full_power, enabled=editable)' in ui_src
      and 'MenuItem("回出厂设置（恢复默认功耗）", on_restore, enabled=editable)' in ui_src)

ok = True
for name, passed, _detail in results:
    ok = ok and passed
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)