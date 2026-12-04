"""Tests for the shared ⚙ 魚缸 standard ranges (tank_ranges.py + /api/tank-ranges in app.py), 2026-11-17.

Run: python -X utf8 test_tank_ranges.py   — uses a temporary file, no cameras, no DB, no Telegram, no real logs.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tank_ranges as tr  # noqa: E402

PASS = FAIL = 0


def check(name, ok, info=None):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}  [{info}]")


TMP = tempfile.mkdtemp(prefix="tank_ranges_test_")
tr.PATH = os.path.join(TMP, "tank_ranges.json")
GOOD = {"ph": [6.5, 7.5], "temp": [22, 27.5], "do": [6, 8]}

# ═══ A. validation ═══════════════════════════════════════════════════════════════
print("== A. clean() ==")
check("good ranges pass, numbers become floats rounded to 0.1",
      tr.clean({"ph": [6.54, 7.5], "temp": [22, 27.5], "do": [6, 8]}) == {"temp": [22.0, 27.5], "ph": [6.5, 7.5], "do": [6.0, 8.0]})
check("min > max is swapped (like the dialog)", tr.clean({**GOOD, "ph": [8, 6]})["ph"] == [6.0, 8.0])


def bad(name, r):
    try:
        tr.clean(r)
        check(name, False, "accepted")
    except ValueError:
        check(name, True)


bad("not an object → error", [1, 2])
bad("a metric missing → error", {"ph": [6, 7], "temp": [20, 25]})
bad("three numbers instead of two → error", {**GOOD, "do": [1, 2, 3]})
bad("text instead of a number → error", {**GOOD, "ph": ["6", 7]})
bad("true / false are not numbers → error", {**GOOD, "ph": [True, 7]})
bad("NaN → error", {**GOOD, "temp": [float("nan"), 27]})
bad("pH above 14 → error", {**GOOD, "ph": [6, 14.5]})
bad("negative oxygen → error", {**GOOD, "do": [-1, 8]})
bad("water above 50 °C → error", {**GOOD, "temp": [20, 60]})

# ═══ B. file ═════════════════════════════════════════════════════════════════════
print("== B. file ==")
check("no file yet → nothing saved", tr.load() == {})
saved, old, entry = tr.save(1, GOOD, "tester")
check("save → saved, no old entry, who/when recorded",
      saved and old is None and entry["updated_by"] == "tester" and len(entry["updated_at"]) == 19, (saved, old, entry))
check("load returns it", tr.load()[1]["temp"] == [22.0, 27.5] and tr.load()[1]["updated_by"] == "tester", tr.load())
check("written in one piece: no .tmp file left", not os.path.exists(tr.PATH + ".tmp"))
saved, old, entry = tr.save(1, {**GOOD, "do": [5, 8]}, "other", only_if_missing=True)
check("first-copy (only_if_missing) never overwrites a saved tank", not saved and tr.load()[1]["do"] == [6.0, 8.0])
saved, old, entry = tr.save(2, {**GOOD, "do": [5, 8]}, "browser", only_if_missing=True)
check("first-copy fills a tank that has nothing yet", saved and tr.load()[2]["do"] == [5.0, 8.0])
saved, old, entry = tr.save(1, {**GOOD, "temp": [21, 27]}, "tester2")
check("normal save replaces, returns the old entry", saved and old["temp"] == [22.0, 27.5] and tr.load()[1]["temp"] == [21.0, 27.0])
check("other tanks untouched by a save", tr.load()[2]["do"] == [5.0, 8.0])
check("describe() names what changed",
      tr.describe(old, entry) == "水溫 22–27.5 → 21–27 · pH 6.5–7.5 · 溶氧 6–8", tr.describe(old, entry))
check("describe() with no old entry lists the values", tr.describe(None, entry) == "水溫 21–27 · pH 6.5–7.5 · 溶氧 6–8")
try:
    tr.save(4, GOOD, "x")
    check("tank 4 refused", False, "accepted")
except ValueError:
    check("tank 4 refused", True)
with open(tr.PATH, "w", encoding="utf-8") as f:
    f.write("{ broken")
check("broken file reads as empty (pages fall back to defaults)", tr.load() == {})
with open(tr.PATH, "w", encoding="utf-8") as f:
    json.dump({"tanks": {"1": GOOD, "2": {"ph": [1]}, "x": GOOD, "7": GOOD}}, f)
check("bad entries in the file are skipped, good ones kept", list(tr.load()) == [1], tr.load())

# ═══ C. web routes ═══════════════════════════════════════════════════════════════
print("== C. routes ==")
import app as appmod  # noqa: E402

ELOG, ERRS = [], []
appmod.elog = ELOG.append
appmod.log_error = lambda key, msg, interval=60: ERRS.append((key, msg))
os.remove(tr.PATH)
c = appmod.app.test_client()
check("GET without login → 401", c.get('/api/tank-ranges').status_code == 401)
check("POST without login → 401, nothing written",
      c.post('/api/tank-ranges/1', json=GOOD).status_code == 401 and not os.path.exists(tr.PATH))
with c.session_transaction() as s:
    s['user_id'] = 3
    s['username'] = 'jiabao'
r = c.get('/api/tank-ranges')
check("GET with login → empty tanks + defaults", r.status_code == 200 and r.get_json()["tanks"] == {}
      and r.get_json()["defaults"]["ph"] == [6.5, 7.5], r.get_json())
r = c.post('/api/tank-ranges/1', json=GOOD)
d = r.get_json()
check("POST → saved, entry returned with who", r.status_code == 200 and d["saved"] and d["ranges"]["updated_by"] == "jiabao", d)
check("POST → one ⚙ RANGES log line", ELOG == ["⚙ RANGES | 魚缸 1 | 水溫 22–27.5 · pH 6.5–7.5 · 溶氧 6–8 | saved by jiabao"], ELOG)
r = c.get('/api/tank-ranges')
check("GET shows the saved tank (key '1')", r.get_json()["tanks"]["1"]["temp"] == [22.0, 27.5], r.get_json())
ELOG.clear()
r = c.post('/api/tank-ranges/1?only_if_missing=1', json={**GOOD, "ph": [1, 2]})
check("first copy over a saved tank → saved false, nothing changed, no log",
      r.get_json()["saved"] is False and tr.load()[1]["ph"] == [6.5, 7.5] and not ELOG, (r.get_json(), ELOG))
r = c.post('/api/tank-ranges/3?only_if_missing=1', json=GOOD)
check("first copy into an empty tank → saved + 'first copy' log",
      r.get_json()["saved"] and ELOG and "first copy from a browser" in ELOG[-1], ELOG)
before = open(tr.PATH, encoding="utf-8").read()
r = c.post('/api/tank-ranges/2', json={**GOOD, "ph": [6, 15]})
check("bad values → 400 with the reason, file unchanged",
      r.status_code == 400 and "ph" in r.get_json()["error"] and open(tr.PATH, encoding="utf-8").read() == before, r.get_json())
r = c.post('/api/tank-ranges/2', data="not json", content_type="text/plain")
check("not JSON → 400", r.status_code == 400)
check("tank 9 → 404", c.post('/api/tank-ranges/9', json=GOOD).status_code == 404)
real_write = tr._write
tr._write = lambda tanks: (_ for _ in ()).throw(OSError("disk full"))
r = c.post('/api/tank-ranges/2', json=GOOD)
check("write fails → 500 + an error line, no crash", r.status_code == 500 and ERRS and ERRS[-1][0] == "tank_ranges", (r.status_code, ERRS))
tr._write = real_write

print(f"\nRESULT: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
