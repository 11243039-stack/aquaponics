"""進出測試 — entry/exit test runs with scripted scenarios and the accuracy (2026-12-02, user asked:
"幫我做測試網頁，測試進出測試情境劇本還有正確率多少", chose "in the system, checked automatically").

READ-ONLY towards access control: nothing here touches person_state, room_occupants, the DB or Telegram. One trial =
one run of one scenario: the tester presses 開始 / 結束 on /test; once the scenario's wait after 結束 has passed, the
system's own decisions in [開始 − PRE_SEC, 結束 + wait] are read back from the log files and compared with what the
scenario expects:
  * live system   — system_events.log  `🚪 ENTER | name | reason` / `🚪 EXIT  | …` (the decisions people see:
                    web, Telegram, DB). Names are display names (folders before 2026-11-06) → both are matched.
  * guests        — door_shadow_log    `GUEST | #n | … → 訪客 (guest) …` / `→ 陌生人 (stranger)` (one per visit
                    opened) and `GUESTOUT` (the live guest feature: web list + Telegram).
  * door shadow   — door_shadow_log    `ENTER` / `EXIT` (log-only, face folders), scored separately as a reference.
A trial passes when every expected member event is there (per person in order), no other ENTER/EXIT of the people in
the test turned up, and the guest counts are exactly the expected ones. The tester can overrule the automatic
verdict (manual), e.g. when someone outside the test walked through.

File: access_tests.json next to app.py (gitignored), written whole to .tmp + fsync + os.replace (see tank_ranges.py).
"""
import csv
import io
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(APP_DIR, "access_tests.json")
EVENT_LOG = os.path.join(APP_DIR, "system_events.log")
SHADOW_LOG = os.path.join(APP_DIR, "detection", "door_shadow_log.txt")
PRE_SEC = 5          # the window starts this long before 開始 (the press is often a moment late)
MAX_RUN_SEC = 3 * 3600
_lock = threading.Lock()

TYPE_ZH = {"ENTER": "進入", "EXIT": "離開"}
GROUPS = [("enter", "進入"), ("exit", "離開"), ("none", "不應觸發"), ("guest", "訪客 / 陌生人")]

# pre: what the system must believe before the run (checked by the page against /api/room/status, /api/guests/today)
#   A_out / AB_out = not inside · A_in / AB_in = inside · nobody_in = no member inside · guest_in = a guest still inside
SCENARIOS = [
    {"id": "enter_one", "group": "enter", "title": "成員單獨進門", "roles": ["A"], "pre": "A_out",
     "steps": ["A 先在走廊遠處等，不要站在門口（門上的攝影機會看到）",
               "按「開始」",
               "A 走到門口，推門進入，關上門",
               "A 走到座位坐下，停留約 10 秒",
               "按「結束」，等系統判定"],
     "expect": [["ENTER", "A"]], "guests": {}, "guest_out": 0, "wait": 40},
    {"id": "enter_two", "group": "enter", "title": "兩位成員一起進門", "roles": ["A", "B"], "pre": "AB_out",
     "steps": ["A、B 先在走廊遠處等",
               "按「開始」",
               "A、B 一前一後推門進入，關上門",
               "兩人走到座位，停留約 10 秒",
               "按「結束」，等系統判定"],
     "expect": [["ENTER", "A"], ["ENTER", "B"]], "guests": {}, "guest_out": 0, "wait": 40},
    {"id": "enter_then_exit", "group": "enter", "title": "進門後 1 分鐘再出門", "roles": ["A"], "pre": "A_out",
     "steps": ["A 先在走廊遠處等",
               "按「開始」",
               "A 推門進入，關上門，在室內停留約 1 分鐘",
               "A 從正門出去，關上門，走遠",
               "按「結束」，等系統判定"],
     "expect": [["ENTER", "A"], ["EXIT", "A"]], "guests": {}, "guest_out": 0, "wait": 90},
    {"id": "exit_one", "group": "exit", "title": "成員單獨出門", "roles": ["A"], "pre": "A_in",
     "steps": ["A 在座位上（系統顯示 A 在室內）",
               "按「開始」",
               "A 走到門口，開門出去，關上門",
               "A 沿走廊走遠",
               "按「結束」，等系統判定"],
     "expect": [["EXIT", "A"]], "guests": {}, "guest_out": 0, "wait": 90},
    {"id": "exit_two", "group": "exit", "title": "兩位成員一起出門", "roles": ["A", "B"], "pre": "AB_in",
     "steps": ["A、B 在室內（系統顯示兩人都在室內）",
               "按「開始」",
               "A、B 一前一後開門出去，關上門",
               "兩人沿走廊走遠",
               "按「結束」，等系統判定"],
     "expect": [["EXIT", "A"], ["EXIT", "B"]], "guests": {}, "guest_out": 0, "wait": 90},
    {"id": "exit_side", "group": "exit", "title": "從教室側門離開", "roles": ["A"], "pre": "A_in",
     "note": "已知限制：側門沒有攝影機，系統通常要 60 分鐘都沒看到人才判離開，測試時間內多半判不到。",
     "steps": ["A 在室內（系統顯示 A 在室內）",
               "按「開始」",
               "A 從教室那一側的門離開（正門不開）",
               "等約 1 分鐘",
               "按「結束」，等系統判定"],
     "expect": [["EXIT", "A"]], "guests": {}, "guest_out": 0, "wait": 90},
    {"id": "pass_by", "group": "none", "title": "走廊經過不進門", "roles": ["A"], "pre": "A_out",
     "steps": ["A 先在走廊遠處等",
               "按「開始」",
               "A 在門外走廊來回經過門口 2 次（可以看向門），不開門",
               "A 走遠",
               "按「結束」，等系統判定"],
     "expect": [], "guests": {}, "guest_out": 0, "wait": 40},
    {"id": "peek", "group": "none", "title": "開門探頭不進來", "roles": ["A"], "pre": "A_out",
     "steps": ["A 先在走廊遠處等",
               "按「開始」",
               "A 開門，在門口探頭看約 3 秒",
               "A 退出去，關上門，走遠",
               "按「結束」，等系統判定"],
     "expect": [], "guests": {}, "guest_out": 0, "wait": 60},
    {"id": "sit", "group": "none", "title": "室內久坐不出門", "roles": ["A"], "pre": "A_in",
     "steps": ["A 在室內（系統顯示 A 在室內）",
               "按「開始」",
               "A 坐在座位工作，不出門，至少 5 分鐘（也可以走到攝影機看不到的角落）",
               "按「結束」，等系統判定"],
     "expect": [], "guests": {}, "guest_out": 0, "wait": 30},
    {"id": "other_leaves", "group": "none", "title": "別人出門，A 留在室內", "roles": ["A", "B"], "pre": "AB_in",
     "steps": ["A、B 都在室內（系統顯示兩人都在室內）",
               "按「開始」",
               "A 坐著不動；B 開門出去，關上門，走遠",
               "按「結束」，等系統判定"],
     "expect": [["EXIT", "B"]], "guests": {}, "guest_out": 0, "wait": 90},
    {"id": "guest_with", "group": "guest", "title": "成員帶訪客進門", "roles": ["A"], "pre": "A_out",
     "steps": ["A 和 1 位非成員先在走廊遠處等",
               "按「開始」",
               "兩人一起推門進入，關上門",
               "兩人在室內停留約 20 秒（訪客面向室內攝影機）",
               "按「結束」，等系統判定"],
     "expect": [["ENTER", "A"]], "guests": {"訪客": 1}, "guest_out": 0, "wait": 60, "strict_others": True},
    {"id": "stranger_alone", "group": "guest", "title": "陌生人單獨進門", "roles": [], "pre": "nobody_in",
     "steps": ["室內沒有成員（成員都已從正門出去）",
               "按「開始」",
               "1 位非成員獨自推門進入，關上門",
               "在室內走動約 20 秒（面向室內攝影機）",
               "按「結束」，等系統判定"],
     "expect": [], "guests": {"陌生人": 1}, "guest_out": 0, "wait": 60, "strict_others": True},
    {"id": "guest_leave", "group": "guest", "title": "訪客離開", "roles": [], "pre": "guest_in",
     "steps": ["首頁「今日訪客」有一位「仍在室內」的訪客",
               "按「開始」",
               "訪客走到門口，開門出去，關上門，走遠",
               "按「結束」，等系統判定"],
     "expect": [], "guests": {}, "guest_out": 1, "wait": 60},
]
with open(os.path.join(APP_DIR, "access_test_checklist.json"), encoding="utf-8") as f:
    CHECKLIST = json.load(f)
CHECKLIST_IDS = {s["id"] for s in CHECKLIST}
BY_ID = {s["id"]: s for s in SCENARIOS + CHECKLIST}


def expect_text(sc):
    """['進入 A', '訪客 1 人', …] — what the scenario expects, for the page and the CSV."""
    out = [f"{TYPE_ZH[t]} {r}" for t, r in sc["expect"]]
    out += [f"{k} {n} 人" for k, n in sc["guests"].items()]
    if sc["guest_out"]:
        out.append(f"訪客離開 {sc['guest_out']} 人")
    if not out:
        out.append("不應有進出判定")
    return out


def public_scenarios():
    return [{**s, "expect_text": expect_text(s)} for s in SCENARIOS]


# ─── log reading ────────────────────────────────────────────────────────────────────────────────────────────────────
_RE_LIVE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| 🚪 (ENTER|EXIT)\s*\| (.+?) \| (.*)$")
_RE_SHADOW = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| (ENTER|EXIT|CORRECT|GUEST|GUESTOUT|DOOR) \| (\S+) \| (.*)$")


def _ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def _hms(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def _lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()
    except OSError:
        return []


# EXIT lines that are not a decision of the system (2026-12-03): 重置 on the web, and the sessions an app.py restart closes.
# On 12-03 a 重置 pressed during trial 26 counted as that trial's EXIT.
_NOT_DECISION = ("manual room reset", "startup:", "silent:")   # silent: an ENTER with no Telegram (2026-12-04,
                                                                # LIVE_SILENT_REENTER — someone already inside)


def live_events(t0, t1, path=None):
    """🚪 ENTER/EXIT lines of the live system with t0 ≤ time ≤ t1 (also the newest rotated file when it may hold them).
    EXITs written by 重置 or a restart (_NOT_DECISION) are left out."""
    path = path or EVENT_LOG
    files = [path]
    old = path + ".1"
    try:
        if os.path.getmtime(old) >= t0:
            files.insert(0, old)
    except OSError:
        pass
    out = []
    for p in files:
        for line in _lines(p):
            m = _RE_LIVE.match(line)
            if not m:
                continue
            ts = _ts(m.group(1))
            detail = m.group(4).strip()
            if t0 <= ts <= t1 and not detail.startswith(_NOT_DECISION):
                out.append({"ts": ts, "time": _hms(ts), "type": m.group(2), "who": m.group(3).strip(),
                            "detail": detail})
    out.sort(key=lambda e: e["ts"])
    return out


def shadow_events(t0, t1, path=None, include_door=False):
    """door_shadow_log ENTER / EXIT / CORRECT / GUEST / GUESTOUT lines with t0 ≤ time ≤ t1 (current file + the
    rotated door_shadow_log.txt.YYYY-MM-DD of every day the window touches)."""
    path = path or SHADOW_LOG
    files, d = [], datetime.fromtimestamp(t0).date()
    while d <= datetime.fromtimestamp(t1).date():
        files.append(f"{path}.{d.isoformat()}")
        d += timedelta(days=1)
    files.append(path)
    out = []
    for p in files:
        for line in _lines(p):
            m = _RE_SHADOW.match(line)
            if not m:
                continue
            if m.group(2) == "DOOR" and not include_door:
                continue
            ts = _ts(m.group(1))
            if t0 <= ts <= t1:
                out.append({"ts": ts, "time": _hms(ts), "type": m.group(2), "who": m.group(3),
                            "detail": m.group(4).strip()})
    out.sort(key=lambda e: e["ts"])
    return out


def guest_counts(events):
    """{'訪客': n, '陌生人': m} visits opened (new or back; 'again, still inside' is not a new visit) + GUESTOUT count."""
    new = {"訪客": 0, "陌生人": 0}
    out = 0
    for e in events:
        if e["type"] == "GUEST":
            new["訪客"] += e["detail"].count("→ 訪客")
            new["陌生人"] += e["detail"].count("→ 陌生人")
        elif e["type"] == "GUESTOUT":
            out += 1
    return new, out


# ─── scoring ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _is(who, member):
    return bool(member) and who in (member.get("name"), member.get("face_folder"))


def _match(expect, events, people, start):
    """Expected (type, role) pairs → (found, missing, used indexes). Each person's events must come in the expected
    order; different people may come in any order (two people leaving)."""
    used, found, missing, last = set(), [], [], {}
    for typ, role in expect:
        m = people.get(role)
        after = last.get(role, -1e18)
        for i, e in enumerate(events):
            if i in used or e["type"] != typ or e["ts"] < after or not _is(e["who"], m):
                continue
            used.add(i)
            last[role] = e["ts"]
            found.append({**e, "role": role, "latency": round(e["ts"] - start, 1)})
            break
        else:
            missing.append({"type": typ, "role": role, "who": (m or {}).get("name", "?")})
    return found, missing, used


def _score_members(sc, events, people, start):
    found, missing, used = _match(sc["expect"], events, people, start)
    members = [m for m in people.values() if m]
    extra, others = [], []
    for i, e in enumerate(events):
        if i in used or e["type"] not in ("ENTER", "EXIT"):
            continue
        (extra if any(_is(e["who"], m) for m in members) else others).append(e)
    if sc.get("optional_enter"):
        accepted = next((e for e in extra if e["type"] == "ENTER"), None)
        if accepted:
            extra.remove(accepted)
            found.append({**accepted, "role": "A", "latency": round(accepted["ts"] - start, 1)})
    reasons = [f"沒有判到{TYPE_ZH[x['type']]}：{x['who']}" for x in missing]
    reasons += [f"多判了{TYPE_ZH[e['type']]}：{e['who']}（{e['time']}）" for e in extra]
    if sc.get("strict_others"):
        wrong = [e for e in others if e["type"] == "ENTER" or sc.get("strict_events")]
        reasons += [f"非測試成員被判{TYPE_ZH[e['type']]}：{e['who']}（{e['time']}）" for e in wrong]
    return {"found": found, "missing": missing, "extra": extra, "others": others, "reasons": reasons,
            "ok": not reasons}


def evaluate(trial, live, shadow):
    """Score one finished trial against the events of its window (live = live_events, shadow = shadow_events)."""
    sc = BY_ID[trial["scenario"]]
    people = trial.get("people") or {}
    start = trial["start_ts"]
    lv = _score_members(sc, live, people, start)
    sh_member = [e for e in shadow if e["type"] in ("ENTER", "EXIT", "CORRECT")]
    sh = _score_members(sc, sh_member, people, start)
    new, out = guest_counts(shadow)
    g_reasons = []
    for kind in ("訪客", "陌生人"):
        want, got = sc["guests"].get(kind, 0), new[kind]
        if want != got:
            g_reasons.append(f"{kind}：預期 {want} 人，系統 {got} 人")
    if out != sc["guest_out"]:
        g_reasons.append(f"訪客離開：預期 {sc['guest_out']} 人，系統 {out} 人")
    guests = {"new": new, "out": out, "expected": sc["guests"], "expected_out": sc["guest_out"],
              "lines": [e for e in shadow if e["type"] in ("GUEST", "GUESTOUT")], "reasons": g_reasons,
              "ok": not g_reasons}
    checks = []
    if sc["id"] == "S-12" and lv["found"]:
        elapsed = lv["found"][0]["ts"] - trial["end_ts"]
        if elapsed < 3540:
            checks.append(f"側門離開判定過早（結束後 {elapsed:.0f} 秒，預期約 60 分鐘）")
    if sc.get("door_cycles"):
        opens = set()
        closed = set()
        for event in shadow:
            if event["type"] != "DOOR" or event["ts"] < trial["start_ts"] - 1:
                continue
            if event["detail"].startswith("open |"):
                opens.add(event["who"])
            elif event["detail"].startswith("close ") and event["who"] in opens:
                closed.add(event["who"])
        if len(closed) != sc["door_cycles"]:
            checks.append(f"預期 {sc['door_cycles']} 次完整開關門，紀錄有 {len(closed)} 次")
    return {"evaluated_at": time.time(), "window": [trial["start_ts"] - PRE_SEC, trial["end_ts"] + sc["wait"]],
            "live": lv, "guests": guests, "shadow": {k: sh[k] for k in ("found", "missing", "extra", "reasons", "ok")},
            "shadow_lines": [e for e in sh_member if e["type"] == "CORRECT"],
            "ok": lv["ok"] and guests["ok"] and not checks,
            "reasons": lv["reasons"] + g_reasons + checks}


def final_ok(t):
    """The verdict that counts: the tester's when they overruled, else the automatic one (None = not judged yet)."""
    r = t.get("result")
    if t["scenario"] in CHECKLIST_IDS:
        if r is None or r.get("unavailable"):
            return None
        if not r["ok"] or t.get("manual") is False:
            return False
        return True if not BY_ID[t["scenario"]].get("review") or t.get("manual") is True else None
    if t.get("manual") is not None:
        return bool(t["manual"])
    return None if r is None else bool(r["ok"])


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def checklist_summary(trials):
    by_scenario = {}
    pending_id = None
    for trial in trials:
        if trial["scenario"] in CHECKLIST_IDS:
            verdict = final_ok(trial)
            by_scenario.setdefault(trial["scenario"], []).append((trial["id"], verdict))
            if verdict is None:
                pending_id = trial["scenario"]
    items = []
    for question in CHECKLIST:
        runs = by_scenario.get(question["id"], [])
        trial_id, latest = runs[-1] if runs else (None, None)
        judged = sum(verdict is not None for _, verdict in runs)
        passed = sum(verdict is True for _, verdict in runs)
        items.append({"id": question["id"], "trial_id": trial_id, "final": latest,
                      "runs": judged, "passed_runs": passed, "pct": _pct(passed, judged)})
    scored = [i for i in items if i["runs"]]
    completed = len(scored)
    return {"items": items, "next_id": next((i["id"] for i in items if not i["runs"]), None),
            "pending_id": pending_id, "total": len(items), "completed": completed,
            "passed": sum(i["passed_runs"] == i["runs"] for i in scored),
            "runs": sum(i["runs"] for i in scored),
            "pct": _pct(sum(i["passed_runs"] / i["runs"] for i in scored), completed),
            "complete": completed == len(items)}


def summary(trials):
    done = [t for t in trials if final_ok(t) is not None]
    ok = sum(1 for t in done if final_ok(t))
    per = []
    for sc in SCENARIOS:
        ts = [t for t in done if t["scenario"] == sc["id"]]
        k = sum(1 for t in ts if final_ok(t))
        per.append({"id": sc["id"], "title": sc["title"], "group": sc["group"], "n": len(ts), "ok": k,
                    "pct": _pct(k, len(ts))})
    ev = {}
    lat = {"ENTER": [], "EXIT": []}
    false_events = 0
    sh_n = sh_ok = 0
    for t in done:
        r = t.get("result")
        if not r:
            continue
        sc = BY_ID[t["scenario"]]
        for typ, _ in sc["expect"]:
            ev.setdefault(typ, [0, 0])[0] += 1
        for f in r["live"]["found"]:
            ev.setdefault(f["type"], [0, 0])[1] += 1
            lat.setdefault(f["type"], []).append(f["latency"])
        false_events += len(r["live"]["extra"])
        if sc.get("strict_others"):
            false_events += sum(1 for e in r["live"]["others"] if e["type"] == "ENTER")
        g = r["guests"]
        for kind in ("訪客", "陌生人"):
            false_events += max(0, g["new"][kind] - g["expected"].get(kind, 0))
        false_events += max(0, g["out"] - g["expected_out"])
        sh_n += 1
        sh_ok += 1 if r["shadow"]["ok"] and g["ok"] else 0
    events = {typ: {"expected": a, "found": b, "pct": _pct(b, a)} for typ, (a, b) in ev.items()}
    latency = {typ: {"n": len(v), "avg": round(sum(v) / len(v), 1) if v else None,
                     "max": max(v) if v else None} for typ, v in lat.items()}
    return {"n": len(done), "ok": ok, "wrong": len(done) - ok, "pct": _pct(ok, len(done)),
            "per_scenario": per, "events": events, "latency": latency, "false_events": false_events,
            "shadow": {"n": sh_n, "ok": sh_ok, "pct": _pct(sh_ok, sh_n)},
            "manual": sum(1 for t in done if t.get("manual") is not None)}


# ─── storage ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _read():
    try:
        with open(PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict) and isinstance(raw.get("trials"), list):
            return raw
    except (OSError, ValueError):
        pass
    return {"next_id": 1, "trials": []}


def _write(data):
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PATH)


def status(t, now=None):
    now = now or time.time()
    if t.get("result") is not None:
        return "done"
    if not t.get("end_ts"):
        return "running"
    return "waiting"


def _view(t, now):
    sc = BY_ID.get(t["scenario"], {})
    v = {**t, "title": sc.get("title", t["scenario"]), "status": status(t, now), "final": final_ok(t),
         "expect_text": expect_text(sc) if sc else []}
    if v["status"] == "waiting":
        v["wait_left"] = max(0, int(round(t["end_ts"] + sc.get("wait", 0) - now)))
    if v["status"] == "running":
        v["running_for"] = int(now - t["start_ts"])
    return v


def _due(t, now):
    sc = BY_ID.get(t["scenario"])
    return sc is not None and t.get("result") is None and t.get("end_ts") and now >= t["end_ts"] + sc["wait"]


def _eval_one(t, live_path=None, shadow_path=None):
    sc = BY_ID[t["scenario"]]
    t0, t1 = t["start_ts"] - PRE_SEC, t["end_ts"] + sc["wait"]
    result = evaluate(t, live_events(t0, t1, live_path),
                      shadow_events(t0, t1, shadow_path, include_door=bool(sc.get("door_cycles"))))
    if sc["id"] in CHECKLIST_IDS:
        unavailable = []
        for path in (live_path or EVENT_LOG, shadow_path or SHADOW_LOG):
            try:
                with open(path, encoding="utf-8") as f:
                    f.read(1)
            except OSError:
                unavailable.append(os.path.basename(path))
        if unavailable:
            result.update(unavailable=True, ok=False)
            result["reasons"] = ["無法讀取紀錄：" + "、".join(unavailable)]
    return result


def state(now=None, live_path=None, shadow_path=None, on_result=None):
    """All trials (newest first) + summary; trials whose wait is over are scored now and saved.
    on_result(trial) is called once for each trial scored here (the app writes a log line)."""
    now = now or time.time()
    with _lock:
        data = _read()
        changed = []
        dirty = False
        for t in data["trials"]:
            if not t.get("end_ts") and now - t["start_ts"] > MAX_RUN_SEC:   # forgotten 結束 → close it
                t["end_ts"] = t["start_ts"] + MAX_RUN_SEC
                t["auto_closed"] = True
                dirty = True
            if _due(t, now):
                t["result"] = _eval_one(t, live_path, shadow_path)
                changed.append(t)
        if changed or dirty:
            _write(data)
    for t in changed:
        if on_result:
            on_result(t)
    trials = data["trials"]
    return {"trials": [_view(t, now) for t in reversed(trials)],
            "summary": summary([t for t in trials if t["scenario"] not in CHECKLIST_IDS]),
            "checklist": checklist_summary(trials), "now": now}


def _find(data, tid):
    for t in data["trials"]:
        if t["id"] == tid:
            return t
    return None


def start(scenario, people, note, who, now=None):
    """New trial → the trial. ValueError (message for the page) when the input is wrong or another run is active."""
    now = now or time.time()
    sc = BY_ID.get(scenario) if isinstance(scenario, str) else None
    if sc is None:
        raise ValueError("沒有這個劇本")
    people = people if isinstance(people, dict) else {}
    chosen = {}
    for role in sc["roles"]:
        m = people.get(role)
        if not isinstance(m, dict) or not m.get("face_folder"):
            raise ValueError(f"請選擇成員 {role}")
        chosen[role] = {"face_folder": str(m["face_folder"]), "name": str(m.get("name") or m["face_folder"])}
    folders = [m["face_folder"] for m in chosen.values()]
    if len(set(folders)) != len(folders):
        raise ValueError("每個角色都要選不同的成員")
    with _lock:
        data = _read()
        if scenario in CHECKLIST_IDS:
            checklist = checklist_summary(data["trials"])
            if checklist["pending_id"]:
                raise ValueError(f"請先完成 {checklist['pending_id']} 目前的測試")
        for t in data["trials"]:
            if t.get("result") is None:
                if not t.get("end_ts"):
                    raise ValueError(f"測試 #{t['id']} 還在進行中，請先按「結束」或「取消」")
                if not _due(t, now):
                    left = int(t["end_ts"] + BY_ID[t["scenario"]]["wait"] - now) + 1
                    raise ValueError(f"測試 #{t['id']} 還在等系統判定（約 {left} 秒）")
        t = {"id": data["next_id"], "scenario": scenario, "people": chosen, "note": str(note or "")[:200],
             "by": str(who or ""), "start_ts": now, "end_ts": None, "result": None, "manual": None,
             "manual_note": ""}
        data["next_id"] += 1
        data["trials"].append(t)
        _write(data)
    return t


def end(tid, now=None):
    now = now or time.time()
    with _lock:
        data = _read()
        t = _find(data, tid)
        if t is None:
            raise KeyError(tid)
        if t.get("end_ts"):
            return t
        minimum = BY_ID[t["scenario"]].get("min_run", 0)
        if minimum and now < t["start_ts"] + minimum:
            raise ValueError(f"請完成至少 {minimum // 60} 分鐘的觀察")
        t["end_ts"] = max(now, t["start_ts"])
        _write(data)
    return t


def judge(tid, manual, note, who):
    """Overrule the automatic verdict: manual True / False, or None = back to automatic."""
    if manual is not None and not isinstance(manual, bool):
        raise ValueError("manual must be true, false or null")
    with _lock:
        data = _read()
        t = _find(data, tid)
        if t is None:
            raise KeyError(tid)
        if t.get("result") is None:
            raise ValueError("系統還沒判定完，稍後再改")
        if t["scenario"] in CHECKLIST_IDS:
            if not BY_ID[t["scenario"]].get("review") or t["result"].get("unavailable") or not t["result"]["ok"]:
                raise ValueError("此題尚未通過自動核對，或不需要人工核對")
            if not isinstance(manual, bool) or not str(note or "").strip():
                raise ValueError("請選擇結果並填寫證據或觀察紀錄")
            if t.get("manual") is not None:
                if t["manual"] is manual and t["manual_note"] == str(note or "")[:200]:
                    return t
                raise ValueError("此題的人工核對已提交")
        t["manual"] = manual
        t["manual_note"] = str(note or "")[:200]
        t["manual_by"] = str(who or "")
        _write(data)
    return t


def reevaluate(tid, now=None, live_path=None, shadow_path=None):
    now = now or time.time()
    with _lock:
        data = _read()
        t = _find(data, tid)
        if t is None:
            raise KeyError(tid)
        if not t.get("end_ts") or now < t["end_ts"] + BY_ID[t["scenario"]]["wait"]:
            raise ValueError("還在等系統判定")
        if t["scenario"] in CHECKLIST_IDS and final_ok(t) is not None:
            raise ValueError("此題已完成判定")
        t["result"] = _eval_one(t, live_path, shadow_path)
        _write(data)
    return t


def delete(tid):
    with _lock:
        data = _read()
        t = _find(data, tid)
        if t is None:
            raise KeyError(tid)
        if t["scenario"] in CHECKLIST_IDS and final_ok(t) is not None:
            raise ValueError("已完成的逐題測試不可刪除")
        data["trials"].remove(t)
        _write(data)
    return t


def describe(t):
    """'#3 成員單獨進門 | A=jiabao' for the log lines."""
    who = " ".join(f"{r}={m['name']}" for r, m in (t.get("people") or {}).items()) or "-"
    return f"#{t['id']} {BY_ID[t['scenario']]['title']} | {who}"


def describe_result(t):
    r = t["result"]
    if r["ok"]:
        got = ", ".join(f"{TYPE_ZH[f['type']]} {f['who']} +{f['latency']:.0f}s" for f in r["live"]["found"])
        g = r["guests"]
        extra = [f"{k} {n}" for k, n in g["new"].items() if n] + ([f"訪客離開 {g['out']}"] if g["out"] else [])
        return "正確" + (f" ({', '.join(x for x in [got] + extra if x)})" if got or extra else "")
    return "錯誤 — " + "；".join(r["reasons"])


def export_csv(trials):
    """CSV (UTF-8 with BOM, so Excel shows the Chinese) — one row per trial, oldest first."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["編號", "劇本", "成員", "開始", "結束", "預期", "系統判定（現行）", "自動判定", "人工判定", "最終",
                "判定時間(秒)", "影子系統", "原因", "備註", "測試者"])
    for t in sorted(trials, key=lambda t: t["id"]):
        sc = BY_ID.get(t["scenario"], {"title": t["scenario"]})
        r = t.get("result")
        people = " ".join(f"{k}={m['name']}" for k, m in (t.get("people") or {}).items())
        got, lat = "", ""
        if r:
            got = "；".join([f"{TYPE_ZH[e['type']]} {e['who']} {e['time']}" for e in
                            r["live"]["found"] + r["live"]["extra"]] +
                           [f"{k} {n} 人" for k, n in r["guests"]["new"].items() if n] +
                           ([f"訪客離開 {r['guests']['out']}"] if r["guests"]["out"] else []))
            lat = " ".join(f"{TYPE_ZH[f['type']]}{f['latency']:.0f}" for f in r["live"]["found"])
        fo = final_ok(t)
        guided = t["scenario"] in CHECKLIST_IDS
        title = f"{sc['id']} {sc['title']}" if guided else sc["title"]
        expected = sc["expected_behavior"] if guided else "、".join(expect_text(sc)) if "expect" in sc else ""
        w.writerow([t["id"], title, people,
                    datetime.fromtimestamp(t["start_ts"]).strftime("%Y-%m-%d %H:%M:%S"),
                    datetime.fromtimestamp(t["end_ts"]).strftime("%H:%M:%S") if t.get("end_ts") else "",
                    expected, got or ("（無）" if r else ""),
                    "" if not r or r.get("unavailable") else ("正確" if r["ok"] else "錯誤"),
                    "" if t.get("manual") is None else ("正確" if t["manual"] else "錯誤"),
                    "" if fo is None else ("正確" if fo else "錯誤"), lat,
                    "" if not r else ("正確" if r["shadow"]["ok"] and r["guests"]["ok"] else "錯誤"),
                    "；".join(r["reasons"]) if r else "", t.get("note", "") + (
                        f" / 人工：{t['manual_note']}" if t.get("manual_note") else ""), t.get("by", "")])
    return "\ufeff" + buf.getvalue()
