# -*- coding: utf-8 -*-
"""Unit tests for Engine._auto_release_switch (夜间时段结束边沿自动关一键开关). No hardware touched."""
import copy
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.controller as C  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_"))
saved = []
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: saved.append(copy.deepcopy(cfg))

base_cfg = {
    "switch_on": True,
    "night": {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1},
    "manual_tier": 1,
    "tiers": [],
}


def run(prev, now, switch_on=True):
    eng = C.Engine(copy.deepcopy(base_cfg))
    eng.cfg["switch_on"] = switch_on
    eng.logs.clear()
    saved.clear()
    r = eng._auto_release_switch(prev, now, eng.cfg)
    return r, eng.cfg["switch_on"], len(saved), list(eng.logs)


results = []

# T1: 夜间时段结束（内→外）且开关开着 → 自动关、保存配置、写日志
r, sw, ns, logs = run(True, False, True)
results.append(("T1 falling edge auto-off", r is True and sw is False and ns == 1 and any("自动关闭" in x for x in logs)))

# T2: 结束边沿但开关本就关着 → 不动作、不保存
r, sw, ns, logs = run(True, False, False)
results.append(("T2 edge but switch already off", r is False and sw is False and ns == 0 and not logs))

# T3: 不在夜间时序内（外→外）的手动开关 → 绝不被误关
r, sw, ns, logs = run(False, False, True)
results.append(("T3 manual switch untouched outside window", r is False and sw is True and ns == 0))

# T4: 进入夜间时段（外→内）→ 不触发
r, sw, ns, logs = run(False, True, True)
results.append(("T4 entering window", r is False and sw is True and ns == 0))

# T5: 仍在时段内（内→内）→ 不触发
r, sw, ns, logs = run(True, True, True)
results.append(("T5 still inside window", r is False and sw is True and ns == 0))

ok = True
for name, passed in results:
    print(("PASS " if passed else "FAIL ") + name)
    ok = ok and passed
print(f"{sum(1 for _, p in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)