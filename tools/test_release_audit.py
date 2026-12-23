# -*- coding: utf-8 -*-
"""发布前审计回归：配置夹取 / 保存失败回滚 / 只读保护 / IPC / CLI / 锁外电池 tick / 退出兜底 / 卸载脚本静态检查。
不触碰真实硬件：所有 WMI / cpufreq / 配置保存均替换为 fake。
"""
from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.ipc as IPC  # noqa: E402
import nightwatch.main as MAIN  # noqa: E402
import nightwatch.ui as UI  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_release_audit_"))
CFG.CONFIG_DIR = TMP
CFG.CONFIG_FILE = TMP / "config.json"
CFG.STATE_FILE = TMP / "state.json"
CFG.IPC_FILE = TMP / "ipc.json"
C.LOG_FILE = TMP / "nightwatch.log"

saved = []
fail_save = {"on": False}


def fake_save(cfg):
    if fail_save["on"]:
        raise OSError("disk full (simulated)")
    saved.append(copy.deepcopy(cfg))


C.save_config = fake_save
C.save_state = lambda st: None
C.load_state = lambda: {}

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


def ro_compat():
    return {"ok": False, "read_only": True, "read_only_reasons": ["测试只读"], "checks": []}


# T01 clamp_tier 边界/非法值/风扇/护栏
t = CFG.clamp_tier({"id": 1, "name": "x", "fan_cap_rpm": -5, "cpu_pl1": "bad", "cpu_pl2": 9999,
                    "cpu_guard": -10, "gpu_guard": 999, "thermal_mode": 99})
check("T01 clamp_tier 风扇/护栏/非法功耗/热模式全部安全夹取",
      t["fan_cap_rpm"] == 500 and t["cpu_pl1"] == 40 and t["cpu_pl2"] == 125
      and t["cpu_guard"] == 60 and t["gpu_guard"] == 105 and "thermal_mode" not in t,
      str(t))
t2 = CFG.clamp_tier({"id": 2, "fan_cap_rpm": 99999, "cpu_temp_limit": "oops", "cpu_max_cores_pct": 1})
check("T02 clamp_tier 极大风扇/非法温度墙/核心数",
      t2["fan_cap_rpm"] == 6000 and t2["cpu_temp_limit"] == 85 and t2["cpu_max_cores_pct"] == 50, str(t2))

# T03 load_config 对损坏档位不崩溃
with tempfile.TemporaryDirectory(prefix="nw_badcfg_") as td:
    p = Path(td) / "config.json"
    p.write_text(json.dumps({"tiers": [{"id": 1, "name": "坏", "fan_cap_rpm": "x", "cpu_pl1": None,
                                         "cpu_guard": "bad", "gpu_guard": -1}]}), encoding="utf-8")
    orig_cf = CFG.CONFIG_FILE
    CFG.CONFIG_FILE = p
    try:
        cfg = CFG.load_config()
        ok = len(cfg["tiers"]) == 5 and cfg["tiers"][0]["fan_cap_rpm"] == 2500
        check("T03 load_config 对损坏档位不崩溃并回退默认", ok, str(cfg["tiers"][0]))
    finally:
        CFG.CONFIG_FILE = orig_cf


def mk_engine(cfg=None, compat=None):
    return C.Engine(copy.deepcopy(cfg or CFG.DEFAULT_CONFIG), compat=compat or C.doctor.allow_all_report())


# T04 各写入入口保存失败回滚
eng = mk_engine()
eng.cfg["switch_on"] = False; eng.cfg["manual_tier"] = 2
eng.cfg["night"] = {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
old_tier = copy.deepcopy(eng.cfg["tiers"][0])
fail_save["on"] = True
raised = []
for name, fn in [
    ("switch", lambda: eng.switch(True)),
    ("toggle", lambda: eng.toggle()),
    ("set_manual_tier", lambda: eng.set_manual_tier(3)),
    ("set_night", lambda: eng.set_night(enabled=False, start="00:00", end="01:00", tier=2)),
    ("update_tier", lambda: eng.update_tier({**old_tier, "cpu_pl1": 88})),
    ("update_tiers", lambda: eng.update_tiers([{**x, "cpu_pl1": 88} for x in eng.cfg["tiers"]])),
]:
    try:
        fn()
    except OSError:
        raised.append(name)
    else:
        raised.append("NO_RAISE:" + name)
fail_save["on"] = False
rollback_ok = (
    raised == ["switch", "toggle", "set_manual_tier", "set_night", "update_tier", "update_tiers"]
    and eng.cfg["switch_on"] is False and eng.cfg["manual_tier"] == 2
    and eng.cfg["night"] == {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
    and int(eng.cfg["tiers"][0]["cpu_pl1"]) == int(old_tier["cpu_pl1"])
)
check("T04 switch/toggle/tier/night/update_tiers 保存失败全部回滚", rollback_ok,
      f"raised={raised} cfg={eng.cfg['switch_on']}/{eng.cfg['manual_tier']}/{eng.cfg['night']}")

# T05 restore_full 保存失败回滚
eng = mk_engine()
eng.cfg["switch_on"] = True; eng.cfg["night"]["enabled"] = True; eng.engaged = True
fail_save["on"] = True
try:
    eng.restore_full()
    rr = False
except OSError:
    rr = True
fail_save["on"] = False
check("T05 restore_full 保存失败回滚开关/夜间且不进入退出流程",
      rr and eng.cfg["switch_on"] is True and eng.cfg["night"]["enabled"] is True and eng.engaged is True,
      f"rr={rr} cfg={eng.cfg['switch_on']}/{eng.cfg['night']['enabled']}/{eng.engaged}")

# T06 toggle 语义：未启用=翻转；已启用+夜间自动=同时关夜间；已启用手动=只关开关
eng = mk_engine()
eng.cfg["switch_on"] = False; eng.engaged = False
r1 = eng.toggle(); s1 = eng.cfg["switch_on"]
r2 = eng.toggle(); s2 = eng.cfg["switch_on"]
check("T06 toggle 未启用时两次点击开→关", r1 is True and s1 is True and r2 is False and s2 is False,
      f"r1={r1} s1={s1} r2={r2} s2={s2}")
eng.cfg["switch_on"] = False; eng.cfg["night"]["enabled"] = True
eng.night_active = True; eng.engaged = True
eng.toggle()
check("T07 toggle 夜间自动中点击关闭：同时关夜间自动与开关",
      eng.cfg["switch_on"] is False and eng.cfg["night"]["enabled"] is False, str(eng.cfg["night"]))
eng.cfg["switch_on"] = True; eng.cfg["night"]["enabled"] = True; eng.night_active = False; eng.engaged = True
eng.toggle()
check("T08 toggle 手动档位中点击关闭：只关开关不改夜间配置",
      eng.cfg["switch_on"] is False and eng.cfg["night"]["enabled"] is True, str(eng.cfg["night"]))

# T09 只读模式公开控制不写配置
eng_ro = mk_engine(compat=ro_compat())
eng_ro.cfg["switch_on"] = False; eng_ro.cfg["manual_tier"] = 2
eng_ro.cfg["night"]["enabled"] = True
saved.clear()
eng_ro.switch(True); eng_ro.toggle(); eng_ro.set_manual_tier(4); eng_ro.full_power(); eng_ro.restore_full()
no_write = (eng_ro.cfg["switch_on"] is False and eng_ro.cfg["manual_tier"] == 2 and len(saved) == 0)
eng_ro.set_night(enabled=False)
night_cfg_ok = eng_ro.cfg["night"]["enabled"] is False and len(saved) == 1
check("T09 只读模式：开关/档位/满血/回出厂全部拦截，仅夜间配置可改",
      no_write and night_cfg_ok, f"no_write={no_write} saved={len(saved)}")

# T10 _apply_tier 温度墙写失败进 _pending，重试成功清除
eng = mk_engine()
eng.cfg["tiers"][1]["gpu_temp_limit"] = 81
calls = []
fail_key = {"on": True}


def fake_set(fid, val):
    if fail_key["on"] and fid == CFG.FID["gpu_temp_limit"]:
        raise RuntimeError("wmi timeout")
    calls.append((fid, val))
    return int(val)


orig_set = C.helper.set_feature
orig_sf = C.helper.smartfan
orig_sfr = C.helper.smartfan_read
C.helper.set_feature = fake_set
C.helper.smartfan_read = lambda: 3
C.helper.smartfan = lambda m: m
try:
    eng._apply_tier(2, reason="测试")
    pending1 = dict(eng._pending)
    fail_key["on"] = False
    eng._retry_pending()
    pending2 = dict(eng._pending)
finally:
    C.helper.set_feature = orig_set
    C.helper.smartfan = orig_sf
    C.helper.smartfan_read = orig_sfr
check("T10 温度墙写失败进 _pending，下轮重试写回并清除",
      "gpu_temp_limit" in pending1 and pending1["gpu_temp_limit"] == 81 and pending2 == {}
      and any(fid == CFG.FID["gpu_temp_limit"] and v == 81 for fid, v in calls),
      f"pending1={pending1} pending2={pending2} calls={len(calls)}")

# T11 _battery_tick 硬件 IO 在锁外，不阻塞 status/IPC
eng = mk_engine()
entered = threading.Event()
release = threading.Event()


def blocking_batt_read():
    entered.set()
    release.wait(2.0)
    return {"state": "conservation", "raw": "0x0", "code": 2}


orig_br = C.helper.batt_read
orig_bm = C.helper.batt_mode
C.helper.batt_read = blocking_batt_read
C.helper.batt_mode = lambda mode: {"state": mode, "verified": True, "raw": "0x0"}
eng._tick_count = 10  # 下一次 11 % 10 == 1 进入电池分支
th = threading.Thread(target=eng._battery_tick, args=(time.time(),), daemon=True)
try:
    th.start()
    entered.wait(1.0)
    t0 = time.time()
    st = eng.status(wait=0.05)
    elapsed = time.time() - t0
    release.set()
    th.join(2.0)
finally:
    release.set()
    C.helper.batt_read = orig_br
    C.helper.batt_mode = orig_bm
check("T11 电池硬件读取在锁外：status() 不被阻塞", entered.is_set() and st.get("stale") is False and elapsed < 0.2,
      f"entered={entered.is_set()} stale={st.get('stale')} elapsed={elapsed:.3f}")

# T12 IPC：只读模式 POST 返回 409；/night 允许；tier 缺参/非法 400；正常 toggle/switch/restore 200
def start_ipc(engine):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), IPC.make_handler(engine))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def post(port, path, payload):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with opener.open(req, timeout=3) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


eng_ipc = mk_engine()
srv, port = start_ipc(eng_ipc)
try:
    code, body = post(port, "/tier", {})
    c1 = code == 400 and body.get("ok") is False
    code, body = post(port, "/tier", {"id": "abc"})
    c2 = code == 400 and body.get("ok") is False
    code, body = post(port, "/toggle", {})
    c3 = code == 200 and body.get("switch_on") is True
    code, body = post(port, "/restore", {})
    c4 = code == 200 and eng_ipc.cfg["switch_on"] is False
    code, body = post(port, "/unknown", {})
    c5 = code == 404
finally:
    srv.shutdown(); srv.server_close()
check("T12 IPC：缺参/非法 tier 400、toggle/restore 200、未知路径 404", c1 and c2 and c3 and c4 and c5,
      f"{c1}/{c2}/{c3}/{c4}/{c5}")

eng_ipc_ro = mk_engine(compat=ro_compat())
eng_ipc_ro.cfg["switch_on"] = False
saved.clear()
srv, port = start_ipc(eng_ipc_ro)
try:
    codes = {}
    for path, payload in [("/toggle", {}), ("/switch", {"on": True}), ("/tier", {"id": 3}), ("/restore", {})]:
        codes[path] = post(port, path, payload)[0]
    code_n, body_n = post(port, "/night", {"enabled": False})
finally:
    srv.shutdown(); srv.server_close()
check("T13 IPC 只读模式：/toggle /switch /tier /restore 全部 409，/night 200",
      all(v == 409 for v in codes.values()) and code_n == 200 and eng_ipc_ro.cfg["switch_on"] is False
      and eng_ipc_ro.cfg["manual_tier"] == 2 and eng_ipc_ro.cfg["night"]["enabled"] is False,
      f"codes={codes} night={code_n}")

# T14 main._http 绕开系统代理
srv, port = start_ipc(mk_engine())
orig_ipc_file = MAIN.IPC_FILE
old_env = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
try:
    MAIN.IPC_FILE = TMP / "ipc_main.json"
    MAIN.IPC_FILE.write_text(json.dumps({"url": f"http://127.0.0.1:{port}"}), encoding="utf-8")
    os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"
    os.environ["http_proxy"] = "http://127.0.0.1:1"
    os.environ.pop("NO_PROXY", None); os.environ.pop("no_proxy", None)
    got = MAIN._http("GET", "/ping")
finally:
    MAIN.IPC_FILE = orig_ipc_file
    for k, v in old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    srv.shutdown(); srv.server_close()
check("T14 main._http 忽略系统/环境代理访问本地 IPC", isinstance(got, dict) and got.get("ok") is True and got.get("app") == "NightWatch",
      str(got))

# T15 CLI 参数校验和错误响应
calls = []
orig_http = MAIN._http
MAIN._http = lambda method, path, payload=None, timeout=3.0: (calls.append((method, path, payload)) or {"ok": True, "switch_on": True, "manual_tier": 2, "night": {}, "data": {}})
try:
    rc = []
    for argv in (["tier"], ["tier", "abc"], ["night"], ["night", "maybe"]):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc.append(MAIN.main(argv))
    calls.clear()
    buf = io.StringIO()
    with redirect_stdout(buf):
        MAIN.main(["tier", "2"])
    tier_call = calls[-1] if calls else None
    calls.clear()
    with redirect_stdout(buf):
        MAIN.main(["night", "off"])
    night_call = calls[-1] if calls else None
    calls.clear()
    with redirect_stdout(buf):
        MAIN.main(["toggle"])
    toggle_call = calls[-1] if calls else None
    # 错误响应（只读 409）应返回 1 而不是当作成功
    MAIN._http = lambda *a, **k: {"ok": False, "error": "只读模式：未写入硬件"}
    buf = io.StringIO()
    with redirect_stdout(buf):
        ro_rc = MAIN.main(["toggle"])
finally:
    MAIN._http = orig_http
check("T15 CLI 缺参/非法参数返回 2，合法参数 POST 正确，只读错误返回 1",
      rc == [2, 2, 2, 2] and tier_call == ("POST", "/tier", {"id": 2})
      and night_call == ("POST", "/night", {"enabled": False})
      and toggle_call == ("POST", "/toggle", {}) and ro_rc == 1,
      f"rc={rc} tier={tier_call} night={night_call} toggle={toggle_call} ro_rc={ro_rc}")

# T16 UI.quit_app：_disengage 抛异常也必须 stop 引擎、关图标、销毁窗口
class DummyEngine:
    engaged = True
    stop_called = False
    logs = []

    def _disengage(self, reason):
        raise RuntimeError("disengage failed")

    def stop(self):
        self.stop_called = True

    def log(self, msg, level="INFO"):
        self.logs.append((level, msg))


class DummyRoot:
    quit_called = False
    destroy_called = False

    def quit(self):
        self.quit_called = True

    def destroy(self):
        self.destroy_called = True


dummy = UI.NightWatchUI.__new__(UI.NightWatchUI)
dummy.engine = DummyEngine()
dummy.root = DummyRoot()
closed = {"cpu": False, "gpu": False, "icon": False}
dummy._power_reader = SimpleNamespace(close=lambda: closed.__setitem__("cpu", True))
dummy._gpu_power_reader = SimpleNamespace(close=lambda: closed.__setitem__("gpu", True))
dummy._icon = SimpleNamespace(stop=lambda: closed.__setitem__("icon", True))
UI.NightWatchUI.quit_app(dummy)
check("T16 quit_app 在退出还原失败时仍 stop 引擎/关图标/销毁窗口",
      dummy.engine.stop_called and all(closed.values()) and dummy.root.quit_called and dummy.root.destroy_called,
      f"stop={dummy.engine.stop_called} closed={closed} root={dummy.root.quit_called}/{dummy.root.destroy_called}")

# T17 卸载脚本包含完整还原路径
un = (ROOT / "scripts" / "uninstall.ps1").read_text(encoding="utf-8")
check("T17 uninstall.ps1 含 IPC /restore + state 兜底（热模式/CPU电源计划）+ 电池普通充电",
      "/restore" in un and "orig_fan_mode" in un and "orig_cpu_power" in un
      and "powercfg" in un and "battmode normal" in un and "state.before-uninstall.bak.json" in un)

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)