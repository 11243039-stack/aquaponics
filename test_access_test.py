"""Tests for 進出測試 (access_test.py + /api/test/* + /test in app.py), 2026-12-02.
Temp files only: no camera, no DB, no Telegram, nothing written to the real logs or access_tests.json.
Run: python -X utf8 test_access_test.py"""
import json
import os
import sys
import tempfile
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import access_test as at  # noqa: E402

TMP = tempfile.mkdtemp(prefix="access_test_")
at.PATH = os.path.join(TMP, "access_tests.json")
at.EVENT_LOG = os.path.join(TMP, "system_events.log")
at.SHADOW_LOG = os.path.join(TMP, "door_shadow_log.txt")

PASS = FAIL = 0


def check(name, ok, info=None):
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  → {info}" if info is not None else ""))


def ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def write(path, lines):
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


JIA = {"face_folder": "std002", "name": "jiabao"}
TT = {"face_folder": "std2", "name": "TT"}
T0 = ts("2026-12-02 10:00:00")


def trial(sc, people=None, start=T0, end=None):
    return {"id": 1, "scenario": sc, "people": people or {}, "start_ts": start,
            "end_ts": end if end is not None else start + 30}


def live(*evs):
    return [{"ts": T0 + d, "time": at._hms(T0 + d), "type": t, "who": w, "detail": "x"} for d, t, w in evs]


def shadow(*evs):
    return [{"ts": T0 + d, "time": at._hms(T0 + d), "type": t, "who": w, "detail": det} for d, t, w, det in evs]


GUEST_V = "came in with std002: 1 person (1 stranger track, at most 1 at once) — person-2 new → 訪客 (guest) (1 track) | notify yes"
GUEST_S = "no member came in with them or was inside: 1 person (…) — person-1 new → 陌生人 (stranger) (…) | notify yes"

# ═══ A. scenarios ════════════════════════════════════════════════════════════════
print("== A. scenarios ==")
ids = [s["id"] for s in at.SCENARIOS]
check("13 scenarios, ids unique", len(ids) == 13 and len(set(ids)) == 13, ids)
groups = {g for g, _ in at.GROUPS}
check("every scenario in a known group, with steps and a wait",
      all(s["group"] in groups and s["steps"] and s["wait"] > 0 for s in at.SCENARIOS))
check("expected roles are the scenario's roles",
      all(r in s["roles"] for s in at.SCENARIOS for _, r in s["expect"]))
check("guest kinds are 訪客 / 陌生人 only", all(set(s["guests"]) <= {"訪客", "陌生人"} for s in at.SCENARIOS))
check("expect_text: enter_one → ['進入 A'], pass_by → none, guest_with has 訪客",
      at.expect_text(at.BY_ID["enter_one"]) == ["進入 A"]
      and at.expect_text(at.BY_ID["pass_by"]) == ["不應有進出判定"]
      and "訪客 1 人" in at.expect_text(at.BY_ID["guest_with"]))

# ═══ B. log reading ══════════════════════════════════════════════════════════════
print("== B. log reading ==")
write(at.EVENT_LOG, [
    "2026-12-02 09:59:50 | 🚪 ENTER | TT | cam1 solo",
    "2026-12-02 10:00:12 | 🚪 ENTER | jiabao | cam2 solo",
    "2026-12-02 10:00:12 | 🔕 NOTIFY | jiabao | ENTER Telegram held",
    "2026-12-02 10:00:40 | 🚧 GATE  | jiabao | EXIT (door path): ok",
    "2026-12-02 10:00:41 | 🚪 EXIT  | jiabao | seen in door, then disappeared (indoor/exit cams clear)",
    "2026-12-02 10:05:00 | 🚪 ENTER | TT | yolo solo",
    "garbage line",
])
ev = at.live_events(T0 - 5, T0 + 60)
check("live: only 🚪 lines in the window, EXIT with two spaces parsed",
      [(e["type"], e["who"]) for e in ev] == [("ENTER", "jiabao"), ("EXIT", "jiabao")], ev)
check("live: detail kept", ev[1]["detail"].startswith("seen in door"), ev[1])
write(at.EVENT_LOG + ".1", ["2026-12-02 09:59:58 | 🚪 EXIT  | TT | stale"])
os.utime(at.EVENT_LOG + ".1", (T0 - 3600, T0 - 3600))
check("rotated .1 older than the window is not read", len(at.live_events(T0 - 5, T0 + 60)) == 2)
os.utime(at.EVENT_LOG + ".1", (T0, T0))
ev = at.live_events(T0 - 5, T0 + 60)
check("rotated .1 touched in the window is read, events sorted",
      [(e["type"], e["who"]) for e in ev] == [("EXIT", "TT"), ("ENTER", "jiabao"), ("EXIT", "jiabao")], ev)
os.remove(at.EVENT_LOG + ".1")
check("missing log file → no events", at.live_events(T0, T0 + 1, os.path.join(TMP, "nope.log")) == [])
write(at.EVENT_LOG, [
    "2026-12-02 10:00:05 | 🚪 ENTER | TT | cam1 solo",
    "2026-12-02 10:00:20 | 🚪 EXIT  | TT | manual room reset",
    "2026-12-02 10:00:21 | 🚪 EXIT  | jiabao | startup: closing session left open by previous run",
    "2026-12-02 10:00:30 | 🚪 EXIT  | TT | seen in door, then disappeared",
])
ev = at.live_events(T0 - 5, T0 + 60)
check("重置 / restart EXIT lines are not decisions → left out",
      [(e["type"], e["who"], e["detail"][:4]) for e in ev] == [("ENTER", "TT", "cam1"), ("EXIT", "TT", "seen")], ev)

write(at.SHADOW_LOG + ".2026-12-01", ["2026-12-01 23:59:58 | ENTER | std002 | rule A … | notify yes",
                                      "2026-12-01 23:59:59 | DOOR | #3 | open"])
write(at.SHADOW_LOG, ["2026-12-02 00:00:20 | GUEST | #4 | " + GUEST_V,
                      "2026-12-02 00:00:25 | STATE | - | inside (shadow): std002",
                      "2026-12-02 00:00:30 | CORRECT | std2 | rule CORRECT: 攝影機1 read | notify no"])
mid = ts("2026-12-02 00:00:00")
sh = at.shadow_events(mid - 10, mid + 40)
check("shadow: rotated day + current file, only ENTER/EXIT/CORRECT/GUEST/GUESTOUT",
      [e["type"] for e in sh] == ["ENTER", "GUEST", "CORRECT"], sh)

new, out = at.guest_counts(shadow(
    (1, "GUEST", "#1", GUEST_V), (2, "GUEST", "late", GUEST_S),
    (3, "GUEST", "#2", "std002 inside: person-1 again, still inside since 10:00:00 (same face 0.6) | notify no"),
    (4, "GUEST", "#3", "std002 inside: unsure ×1 (a face came close to a member: std002 0.39) | notify no"),
    (5, "GUEST", "#4", "came in with TT: 1 person — person-3 back → 訪客 (guest) (first seen …) | notify no"),
    (6, "GUESTOUT", "person-2", "guest out 10:00:06 — rule door: …")))
check("guest counts: new/back visits by kind; 'again' and 'unsure' are not visits; GUESTOUT counted",
      new == {"訪客": 2, "陌生人": 1} and out == 1, (new, out))

# ═══ C. scoring ═════════════════════════════════════════════════════════════════
print("== C. scoring ==")
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao")), [])
check("enter_one: ENTER A → ok, latency 12 s", r["ok"] and r["live"]["found"][0]["latency"] == 12.0, r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "std002")), [])
check("old log lines with the face folder match too", r["ok"], r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), [], [])
check("enter_one: nothing → wrong, reason names the person", not r["ok"] and r["reasons"] == ["沒有判到進入：jiabao"], r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao"), (45, "EXIT", "jiabao")), [])
check("enter_one: ENTER then a 30-s EXIT (flapping) → wrong (extra EXIT)",
      not r["ok"] and len(r["live"]["extra"]) == 1 and "多判了離開" in r["reasons"][0], r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao"), (14, "ENTER", "TT")), [])
check("enter_one: another member's ENTER is only 'others', still ok",
      r["ok"] and [e["who"] for e in r["live"]["others"]] == ["TT"], r)
r = at.evaluate(trial("enter_then_exit", {"A": JIA}, end=T0 + 80), live((10, "ENTER", "jiabao"), (75, "EXIT", "jiabao")), [])
check("enter_then_exit: ENTER then EXIT → ok", r["ok"], r["reasons"])
r = at.evaluate(trial("enter_then_exit", {"A": JIA}, end=T0 + 80), live((10, "EXIT", "jiabao"), (75, "ENTER", "jiabao")), [])
check("enter_then_exit: wrong order → wrong", not r["ok"] and r["live"]["missing"] and r["live"]["extra"], r["reasons"])
r = at.evaluate(trial("exit_two", {"A": JIA, "B": TT}), live((30, "EXIT", "TT"), (34, "EXIT", "jiabao")), [])
check("exit_two: B before A is fine (order only per person)", r["ok"], r["reasons"])
r = at.evaluate(trial("sit", {"A": JIA}), live((200, "EXIT", "jiabao")), [])
check("sit: an EXIT of A → wrong", not r["ok"] and "多判了離開：jiabao" in r["reasons"][0], r["reasons"])
r = at.evaluate(trial("other_leaves", {"A": JIA, "B": TT}), live((30, "EXIT", "TT"), (31, "EXIT", "jiabao")), [])
check("other_leaves: A EXITed with B → wrong", not r["ok"] and len(r["live"]["extra"]) == 1, r["reasons"])
r = at.evaluate(trial("guest_with", {"A": JIA}), live((10, "ENTER", "jiabao")), shadow((40, "GUEST", "#1", GUEST_V)))
check("guest_with: ENTER A + 1 訪客 → ok", r["ok"] and r["guests"]["new"]["訪客"] == 1, r["reasons"])
r = at.evaluate(trial("guest_with", {"A": JIA}), live((10, "ENTER", "jiabao"), (12, "ENTER", "TT")),
                shadow((40, "GUEST", "#1", GUEST_V)))
check("guest_with: guest taken for another member (ENTER TT) → wrong",
      not r["ok"] and any("非測試成員被判進入：TT" in x for x in r["reasons"]), r["reasons"])
r = at.evaluate(trial("guest_with", {"A": JIA}), live((10, "ENTER", "jiabao")), [])
check("guest_with: no GUEST line → wrong (訪客 0)", not r["ok"] and r["reasons"] == ["訪客：預期 1 人，系統 0 人"], r["reasons"])
r = at.evaluate(trial("stranger_alone"), [], shadow((40, "GUEST", "#1", GUEST_S)))
check("stranger_alone: 1 陌生人 → ok", r["ok"], r["reasons"])
r = at.evaluate(trial("stranger_alone"), [], shadow((40, "GUEST", "#1", GUEST_V)))
check("stranger_alone: called 訪客 → wrong, both kinds explained", not r["ok"] and len(r["reasons"]) == 2, r["reasons"])
r = at.evaluate(trial("stranger_alone"), live((20, "ENTER", "TT")), shadow((40, "GUEST", "#1", GUEST_S)))
check("stranger_alone: stranger taken for a member → wrong", not r["ok"], r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao")), shadow((40, "GUEST", "#1", GUEST_S)))
check("enter_one: the member reported as a 陌生人 → wrong", not r["ok"] and "陌生人：預期 0 人，系統 1 人" in r["reasons"], r["reasons"])
r = at.evaluate(trial("guest_leave"), [], shadow((30, "GUESTOUT", "person-1", "guest out …")))
check("guest_leave: 1 GUESTOUT → ok", r["ok"], r["reasons"])
r = at.evaluate(trial("exit_one", {"A": JIA}), live((40, "EXIT", "jiabao")), shadow((50, "GUESTOUT", "person-1", "guest out …")))
check("exit_one: a guest marked out with the member → wrong", not r["ok"], r["reasons"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao")),
                shadow((11, "ENTER", "std002", "rule A"), (5, "DOOR", "#1", "open")))
check("shadow: its own ENTER (face folder) → shadow ok", r["shadow"]["ok"], r["shadow"])
r = at.evaluate(trial("enter_one", {"A": JIA}), live((12, "ENTER", "jiabao")), shadow((20, "CORRECT", "std002", "rule CORRECT")))
check("shadow: a silent CORRECT is not an ENTER (shadow wrong, live ok), listed apart",
      r["ok"] and not r["shadow"]["ok"] and len(r["shadow_lines"]) == 1 and not r["shadow"]["extra"], r["shadow"])
check("window = start − 5 s … end + wait", r["window"] == [T0 - 5, T0 + 30 + 40], r["window"])

# ═══ D. runs (file, fake clock) ═════════════════════════════════════════════════
print("== D. runs ==")
write(at.EVENT_LOG, ["2026-12-02 10:00:12 | 🚪 ENTER | jiabao | cam1 solo"])
write(at.SHADOW_LOG, ["2026-12-02 10:00:11 | ENTER | std002 | rule A | notify yes"])
for bad_args, why in [(("nope", {}), "unknown scenario"), (("enter_one", {}), "member missing"),
                      (("exit_two", {"A": JIA, "B": JIA}), "same person twice")]:
    try:
        at.start(*bad_args, "", "u", now=T0)
        check(f"start refused: {why}", False, "no error")
    except ValueError as e:
        check(f"start refused: {why} ({e})", True)
check("nothing written by refused starts", not os.path.exists(at.PATH))
t = at.start("enter_one", {"A": JIA}, "暗", "jiabao", now=T0)
check("start → id 1, people kept, end empty", t["id"] == 1 and t["people"]["A"] == JIA and t["end_ts"] is None, t)
try:
    at.start("pass_by", {"A": TT}, "", "u", now=T0 + 5)
    check("second start while one runs → refused", False)
except ValueError as e:
    check("second start while one runs → refused", "進行中" in str(e), str(e))
s = at.state(now=T0 + 10)
check("state: running, running_for 10", s["trials"][0]["status"] == "running" and s["trials"][0]["running_for"] == 10, s["trials"][0])
at.end(1, now=T0 + 20)
seen = []
s = at.state(now=T0 + 30, on_result=seen.append)
check("ended, inside the wait → waiting, wait_left 30, not scored",
      s["trials"][0]["status"] == "waiting" and s["trials"][0]["wait_left"] == 30 and not seen, s["trials"][0])
try:
    at.start("pass_by", {"A": TT}, "", "u", now=T0 + 31)
    check("start while the last one waits → refused", False)
except ValueError as e:
    check("start while the last one waits → refused", "等系統判定" in str(e), str(e))
try:
    at.judge(1, True, "", "u")
    check("judge before scoring → refused", False)
except ValueError:
    check("judge before scoring → refused", True)
s = at.state(now=T0 + 61, on_result=seen.append)
check("after the wait → scored once, ok, on_result called", s["trials"][0]["status"] == "done"
      and s["trials"][0]["final"] is True and len(seen) == 1, s["trials"][0].get("result", {}).get("reasons"))
at.state(now=T0 + 70, on_result=seen.append)
check("scored only once", len(seen) == 1)
check("describe / describe_result", at.describe(seen[0]) == "#1 成員單獨進門 | A=jiabao"
      and at.describe_result(seen[0]).startswith("正確 (進入 jiabao +12s"), at.describe_result(seen[0]))
at.judge(1, False, "旁人經過", "TT")
s = at.state(now=T0 + 80)
check("manual False wins over the automatic ok", s["trials"][0]["final"] is False and s["summary"]["manual"] == 1, s["summary"])
at.judge(1, None, "", "TT")
check("manual None → back to automatic", at.state(now=T0 + 81)["trials"][0]["final"] is True)
try:
    at.judge(1, "yes", "", "u")
    check("judge with a bad value → refused", False)
except ValueError:
    check("judge with a bad value → refused", True)
t2 = at.start("exit_one", {"A": JIA}, "", "u", now=T0 + 100)
check("next start after scoring → id 2", t2["id"] == 2)
at.end(2, now=T0 + 110)
try:
    at.reevaluate(2, now=T0 + 120)
    check("re-evaluate inside the wait → refused", False)
except ValueError:
    check("re-evaluate inside the wait → refused", True)
s = at.state(now=T0 + 201)
check("exit_one with no EXIT in the log → wrong", s["trials"][0]["final"] is False
      and s["trials"][0]["result"]["reasons"] == ["沒有判到離開：jiabao"], s["trials"][0]["result"]["reasons"])
with open(at.EVENT_LOG, "a", encoding="utf-8") as f:
    f.write("2026-12-02 10:02:30 | 🚪 EXIT  | jiabao | seen in door, then disappeared\n")
at.reevaluate(2, now=T0 + 300)
check("re-evaluate reads the log again → ok now", at.state(now=T0 + 300)["trials"][0]["final"] is True)
at.start("sit", {"A": JIA}, "", "u", now=T0 + 400)
s = at.state(now=T0 + 400 + at.MAX_RUN_SEC + 60)
check("forgotten 結束 → closed after 3 h and scored", s["trials"][0]["status"] == "done" and s["trials"][0].get("auto_closed"), s["trials"][0])
at.delete(3)
check("delete → gone", [t["id"] for t in at.state(now=T0 + 99999)["trials"]] == [2, 1])
try:
    at.delete(42)
    check("delete unknown → KeyError", False)
except KeyError:
    check("delete unknown → KeyError", True)
with open(at.PATH, "w", encoding="utf-8") as f:
    f.write("{broken")
check("broken file reads as empty", at.state(now=T0)["trials"] == [])

# ═══ E. summary + CSV ═══════════════════════════════════════════════════════════
print("== E. summary + CSV ==")
mk = lambda i, sc, people, res, manual=None: {"id": i, "scenario": sc, "people": people, "start_ts": T0, "end_ts": T0 + 30,
                                              "result": res, "manual": manual, "note": "", "by": "u"}
trials = [
    mk(1, "enter_one", {"A": JIA}, at.evaluate(trial("enter_one", {"A": JIA}), live((10, "ENTER", "jiabao")), shadow((9, "ENTER", "std002", "")))),
    mk(2, "enter_one", {"A": JIA}, at.evaluate(trial("enter_one", {"A": JIA}), live((20, "ENTER", "jiabao"), (50, "EXIT", "jiabao")), [])),
    mk(3, "exit_one", {"A": JIA}, at.evaluate(trial("exit_one", {"A": JIA}), [], [])),
    mk(4, "exit_one", {"A": JIA}, at.evaluate(trial("exit_one", {"A": JIA}), live((40, "EXIT", "jiabao")), [])),
    mk(5, "pass_by", {"A": JIA}, at.evaluate(trial("pass_by", {"A": JIA}), live((5, "ENTER", "jiabao")), []), True),
    {"id": 6, "scenario": "sit", "people": {"A": JIA}, "start_ts": T0, "end_ts": None, "result": None, "manual": None},
]
s = at.summary(trials)
check("overall: 5 judged, 3 correct (one by hand) = 60 %", (s["n"], s["ok"], s["pct"], s["manual"]) == (5, 3, 60.0, 1), s)
check("per scenario: enter_one 1/2, exit_one 1/2, pass_by 1/1, sit not tested",
      {p["id"]: (p["ok"], p["n"]) for p in s["per_scenario"] if p["n"]} == {"enter_one": (1, 2), "exit_one": (1, 2), "pass_by": (1, 1)}, s["per_scenario"])
check("event recall: ENTER 2/2, EXIT 1/2", s["events"]["ENTER"] == {"expected": 2, "found": 2, "pct": 100.0}
      and s["events"]["EXIT"] == {"expected": 2, "found": 1, "pct": 50.0}, s["events"])
check("false events: the flapping EXIT + the pass-by ENTER = 2", s["false_events"] == 2, s["false_events"])
check("latency: ENTER avg 15 s, EXIT 40 s", s["latency"]["ENTER"]["avg"] == 15.0 and s["latency"]["EXIT"]["avg"] == 40.0, s["latency"])
check("shadow: 2 of 5 right (#1 had its own ENTER, #5 pass-by had nothing to find)",
      s["shadow"]["n"] == 5 and s["shadow"]["ok"] == 2, s["shadow"])
check("empty summary → pct None", at.summary([])["pct"] is None)
csv_text = at.export_csv(trials)
rows = csv_text.lstrip("﻿").strip().splitlines()
check("CSV: BOM, header + 6 rows, Chinese titles", csv_text.startswith("﻿") and len(rows) == 7
      and "成員單獨進門" in rows[1] and rows[0].startswith("編號,劇本"), rows[:2])
check("CSV: final verdict column", rows[5].split(",")[9] == "正確" and rows[3].split(",")[9] == "錯誤", (rows[3], rows[5]))

# ═══ F. web routes ══════════════════════════════════════════════════════════════
print("== F. routes ==")
os.remove(at.PATH)
import app as appmod  # noqa: E402

ELOG, ERRS = [], []
appmod.elog = ELOG.append
appmod.log_error = lambda key, msg, interval=60: ERRS.append((key, msg))
appmod._test_members = lambda: [{"name": "jiabao", "face_folder": "std002", "active": True},
                                {"name": "TT", "face_folder": "std2", "active": True}]
c = appmod.app.test_client()
check("GET /api/test/state without login → 401", c.get('/api/test/state').status_code == 401)
check("GET /test without login → redirect to /login", c.get('/test').status_code in (301, 302))
check("POST start without login → 401, nothing written",
      c.post('/api/test/trials', json={"scenario": "enter_one"}).status_code == 401 and not os.path.exists(at.PATH))
with c.session_transaction() as sess:
    sess['user_id'] = 3
    sess['username'] = 'jiabao'
r = c.get('/test')
check("GET /test → the page", r.status_code == 200 and "進出測試" in r.get_data(as_text=True))
r.close()
d = c.get('/api/test/setup').get_json()
check("setup: 13 scenarios with expect_text, groups, members, pre_sec",
      len(d["scenarios"]) == 13 and d["scenarios"][0]["expect_text"] and len(d["groups"]) == 4
      and d["members"][1]["name"] == "TT" and d["pre_sec"] == 5, list(d))
r = c.post('/api/test/trials', json={"scenario": "enter_one", "people": {"A": JIA}, "note": "test"})
check("start → 200 + one '🧪 TEST … started by jiabao' line",
      r.status_code == 200 and ELOG == ["🧪 TEST  | #1 成員單獨進門 | A=jiabao | started by jiabao"], (r.get_json(), ELOG))
r = c.post('/api/test/trials', json={"scenario": "pass_by", "people": {"A": TT}})
check("second start → 400 with the reason, no log line", r.status_code == 400 and "進行中" in r.get_json()["error"]
      and len(ELOG) == 1, r.get_json())
r = c.post('/api/test/trials', json={"scenario": "exit_two", "people": {"A": JIA}})
check("bad start (B missing) → 400", r.status_code == 400, r.get_json())
d = c.get('/api/test/state').get_json()
check("state: one running trial + summary", d["trials"][0]["status"] == "running" and d["summary"]["n"] == 0, d["trials"][0])
check("judge before scoring → 400", c.post('/api/test/trials/1/judge', json={"manual": True}).status_code == 400)
check("end unknown → 404", c.post('/api/test/trials/9/end').status_code == 404)
r = c.post('/api/test/trials/1/end')
check("end → 200, end_ts set", r.status_code == 200 and r.get_json()["trial"]["end_ts"], r.get_json())
check("state after end → waiting", c.get('/api/test/state').get_json()["trials"][0]["status"] == "waiting")
r = c.get('/api/test/export.csv')
check("export.csv → CSV attachment with BOM", r.status_code == 200 and r.mimetype == "text/csv"
      and "attachment" in r.headers["Content-Disposition"] and r.get_data(as_text=True).startswith("﻿"), r.headers)
r = c.delete('/api/test/trials/1')
check("delete → 200 + 'deleted by' line", r.status_code == 200 and ELOG[-1].endswith("| deleted by jiabao"), ELOG[-1])
r = c.post('/api/test/trials', json={"scenario": "stranger_alone", "people": {}})
c.delete(f'/api/test/trials/{r.get_json()["trial"]["id"]}')
check("cancel a running trial → 'cancelled by' line", ELOG[-1].endswith("| cancelled by jiabao"), ELOG[-1])
check("no errors logged", not ERRS, ERRS)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
