# -*- coding: utf-8 -*-
"""Tk widget-level tests for night schedule validation / checkbox rollback / panel sync / settings input checks. No hardware touched."""
import copy
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_uiw_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None

UI.NightWatchUI._build_tray = lambda self: None
errors = []
infos = []


class _Msg:
    @staticmethod
    def showerror(title, msg, **kw):
        errors.append((title, msg))

    @staticmethod
    def showinfo(title, msg, **kw):
        infos.append((title, msg))

    @staticmethod
    def askyesno(title, msg, **kw):
        return False


UI.messagebox = _Msg

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


eng = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng.cfg["night"] = {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
app = UI.NightWatchUI(eng)
app.show_panel()
app.root.update_idletasks()

# T1 invalid time -> error + checkbox rollback
app.v_night_en.set(False)
app.e_start.delete(0, "end"); app.e_start.insert(0, "25:99")
errors.clear()
app._on_night_change()
check("T1 invalid time rejected and checkbox rolled back",
      len(errors) == 1 and "时间" in errors[0][0] and app.v_night_en.get() is True
      and eng.cfg["night"]["start"] == "23:00", f"errors={errors} en={app.v_night_en.get()}")

# T2 equal start/end rejected
app.e_start.delete(0, "end"); app.e_start.insert(0, "07:00")
errors.clear()
app._on_night_change()
check("T2 equal start/end rejected", len(errors) == 1 and "不能相同" in errors[0][1] and eng.cfg["night"]["end"] == "07:00",
      f"errors={errors}")

# T3 valid input normalized and saved
app.e_start.delete(0, "end"); app.e_start.insert(0, "7:5")
app.e_end.delete(0, "end"); app.e_end.insert(0, "6:30")
errors.clear()
app._on_night_change()
check("T3 valid time normalized & saved",
      not errors and eng.cfg["night"]["start"] == "07:05" and eng.cfg["night"]["end"] == "06:30"
      and app.e_start.get() == "07:05", f"errors={errors} night={eng.cfg['night']}")

# T4 panel refresh syncs checkbox when engine config changed elsewhere (e.g. tray / IPC)
eng.cfg["night"]["enabled"] = False
app._refresh_panel(eng.status())
check("T4 panel refresh syncs night checkbox", app.v_night_en.get() is False)
eng.cfg["night"]["enabled"] = True
app._refresh_panel(eng.status())
check("T5 panel refresh syncs checkbox back", app.v_night_en.get() is True)

# T6 battery threshold validation rollback
eng.cfg["battery"]["low_percent"] = 20
app.e_low.delete(0, "end"); app.e_low.insert(0, "999")
errors.clear()
app._on_batt_change()
check("T6 invalid battery threshold rejected & restored",
      len(errors) == 1 and eng.cfg["battery"]["low_percent"] == 20 and app.e_low.get() == "20",
      f"errors={errors} val={eng.cfg['battery']['low_percent']}")

# T7 advanced settings invalid numeric rejects whole save
app.show_settings()
app.root.update_idletasks()
tid = int(eng.cfg["tiers"][0]["id"])
old_pl1 = eng.cfg["tiers"][0]["cpu_pl1"]
app._set_entries[tid]["cpu_pl1"].delete(0, "end")
app._set_entries[tid]["cpu_pl1"].insert(0, "abc")
errors.clear(); infos.clear()
app._save_settings()
check("T7 settings non-numeric rejected without saving",
      len(errors) == 1 and not infos and int(eng.cfg["tiers"][0]["cpu_pl1"]) == int(old_pl1),
      f"errors={errors} infos={infos} pl1={eng.cfg['tiers'][0]['cpu_pl1']}")

try:
    app.root.destroy()
except Exception:
    pass

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)