# -*- coding: utf-8 -*-
"""Unit tests for 2026-12-23 night schedule validation, IPC /night bool handling and config sanitization. No hardware touched."""
import copy
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import nightwatch.config as CFG  # noqa: E402
import nightwatch.controller as C  # noqa: E402
import nightwatch.ipc as IPC  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="nw_test_night_"))
C.LOG_FILE = TMP / "test.log"
C.save_config = lambda cfg: None

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + ((" :: " + detail) if detail and not ok else ""))


# T1 normalize_time_text
check("T1 normalize 7:5 -> 07:05", CFG.normalize_time_text(" 7:5 ") == "07:05")
check("T2 normalize 23:59", CFG.normalize_time_text("23:59") == "23:59")
bad_cases = ["25:99", "24:00", "12:60", "12:", ":30", "abc", "", "12:3:4", "-1:00"]
bad_ok = True
for t in bad_cases:
    try:
        CFG.normalize_time_text(t)
        bad_ok = False
        break
    except ValueError:
        pass
check("T3 reject out-of-range / malformed", bad_ok, f"bad_cases={bad_cases}")

# T4 validate_night_window rejects equal
try:
    CFG.validate_night_window("23:00", "23:00")
    eq_rejected = False
except ValueError:
    eq_rejected = True
check("T4 start == end rejected", eq_rejected)
check("T5 overnight window normalized", CFG.validate_night_window("23:0", "7:00") == ("23:00", "07:00"))

# T6 in_window semantics preserved
now_dt = __import__("datetime").datetime(2026, 12, 23, 23, 30).timestamp()
check("T6 in_window overnight inside", CFG.in_window(now_dt, "23:00", "07:00") is True)
check("T7 in_window equal false", CFG.in_window(now_dt, "23:00", "23:00") is False)

# T8 load_config sanitizes invalid night config
with tempfile.TemporaryDirectory(prefix="nw_cfg_") as td:
    p = Path(td) / "config.json"
    p.write_text(json.dumps({"night": {"enabled": "false", "start": "25:99", "end": "bad", "tier": 99}}), encoding="utf-8")
    orig_cfg_file = CFG.CONFIG_FILE
    try:
        CFG.CONFIG_FILE = p
        cfg = CFG.load_config()
        check("T8 load_config sanitizes night",
              cfg["night"] == {"enabled": False, "start": "23:00", "end": "07:00", "tier": 1},
              str(cfg["night"]))
    finally:
        CFG.CONFIG_FILE = orig_cfg_file

# T9 Engine.set_night validation + normalization
eng = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng.set_night(enabled=True, start="0:5", end="6:30", tier=2)
check("T9 set_night normalizes", eng.cfg["night"] == {"enabled": True, "start": "00:05", "end": "06:30", "tier": 2},
      str(eng.cfg["night"]))
bad_ok = True
for kwargs in ({"start": "25:99"}, {"end": "12:60"}, {"start": "23:00", "end": "23:00"}, {"tier": 99}):
    try:
        eng.set_night(**kwargs)
        bad_ok = False
        break
    except ValueError:
        pass
check("T10 set_night rejects invalid time/equal/tier", bad_ok)
check("T11 failed set_night keeps old config",
      eng.cfg["night"] == {"enabled": True, "start": "00:05", "end": "06:30", "tier": 2}, str(eng.cfg["night"]))

# T12 IPC /night string boolean + 400 on invalid time
eng2 = C.Engine(copy.deepcopy(CFG.DEFAULT_CONFIG))
eng2.cfg["night"] = {"enabled": True, "start": "23:00", "end": "07:00", "tier": 1}
srv = ThreadingHTTPServer(("127.0.0.1", 0), IPC.make_handler(eng2))
port = srv.server_address[1]
th = threading.Thread(target=srv.serve_forever, daemon=True)
th.start()


def post(path, payload):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


try:
    code, body = post("/night", {"enabled": "false"})
    check("T12 IPC /night string 'false' -> False", code == 200 and body.get("night", {}).get("enabled") is False,
          f"code={code} body={body}")
    code, body = post("/night", {"start": "25:99", "end": "07:00"})
    check("T13 IPC /night invalid time -> 400", code == 400 and body.get("ok") is False, f"code={code} body={body}")
    code, body = post("/night", [])
    check("T14 IPC non-dict JSON body handled without 500", code == 200 and body.get("ok") is True,
          f"code={code} body={body}")
finally:
    srv.shutdown()
    srv.server_close()

ok = all(p for _, p, _ in results)
print(f"{sum(1 for _, p, _ in results if p)}/{len(results)} passed")
sys.exit(0 if ok else 1)