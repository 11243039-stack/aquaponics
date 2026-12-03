"""Tests for display names (SHOW_DISPLAY_NAMES / ENFORCE_ACCESS_WINDOWS) and the closed sign-up (2026-11-06).
No cameras, no Telegram, no log files, and no real DB: app.py's get_db_connection is replaced by a fake that
answers the few queries these routes make and records every statement.
Run: python -X utf8 test_names_web.py"""
import logging
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from detection import log_utils as lu  # noqa: E402

for _lg in (lu.detailed_logger, lu.event_logger):      # never write test lines into the real log files
    for _h in list(_lg.handlers):
        _lg.removeHandler(_h)
    _lg.addHandler(logging.NullHandler())

from detection import tuning_log as _tl  # noqa: E402

for _h in list(_tl._logger.handlers):               # nor into detection/tuning_log.txt
    _tl._logger.removeHandler(_h)
_tl._logger.addHandler(logging.NullHandler())

from access_control import door_logic as _dl  # noqa: E402

for _h in list(_dl._logger.handlers):               # nor into detection/door_shadow_log.txt (2026-12-03: the guest /
    _dl._logger.removeHandler(_h)                   #   room reset parts wrote GUESTOUT / ENTER / RESET lines there)
_dl._logger.addHandler(logging.NullHandler())

from access_control import config as acfg  # noqa: E402
from access_control import notifications as nt  # noqa: E402
from access_control import rules  # noqa: E402
from detection import face_utils as fu  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


HOUR = [20]


class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 11, 6, HOUR[0], 0, 0)


RULES = [
    {"name": "TT", "face_folder": "std2", "access_start": "08:00", "access_end": "17:00", "is_active": True},
    {"name": "jiabao", "face_folder": "std002", "access_start": "08:00", "access_end": "23:00", "is_active": True},
    {"name": "Old", "face_folder": "old1", "access_start": "00:00", "access_end": "23:59", "is_active": False},
]

# ═══ A. recognize_face's naming step (face_utils._named_result) ═══════════════════
print("== A. face_utils._named_result ==")
fu.datetime = FakeDT
acfg.ENFORCE_ACCESS_WINDOWS = False
r = fu._named_result("std2", 0.6, [], 2)
check("no rules → the folder, authorized, face_folder set",
      r == {"name": "std2", "face_folder": "std2", "status": "authorized", "confidence": 0.6}, r)
r = fu._named_result("std2", 0.6, RULES, 2)
check("rules → display name TT, face_folder std2", r["name"] == "TT" and r["face_folder"] == "std2", r)
check("20:00 is outside TT's 08:00–17:00 but ENFORCE_ACCESS_WINDOWS=False → authorized", r["status"] == "authorized", r)
r = fu._named_result("old1", 0.6, RULES, 2)
check("inactive person, not enforced → authorized", r["status"] == "authorized" and r["name"] == "Old", r)
r = fu._named_result("ghost", 0.6, RULES, 2)
check("folder not in the rules → the folder itself", r["name"] == "ghost" and r["face_folder"] == "ghost", r)
acfg.ENFORCE_ACCESS_WINDOWS = True
check("enforced: TT at 20:00 → unauthorized", fu._named_result("std2", 0.6, RULES, 2)["status"] == "unauthorized")
check("enforced: jiabao at 20:00 (08:00–23:00) → authorized",
      fu._named_result("std002", 0.6, RULES, 2)["status"] == "authorized")
check("enforced: inactive → unauthorized", fu._named_result("old1", 0.6, RULES, 2)["status"] == "unauthorized")
HOUR[0] = 10
check("enforced: TT at 10:00 → authorized", fu._named_result("std2", 0.6, RULES, 2)["status"] == "authorized")
HOUR[0] = 20
acfg.ENFORCE_ACCESS_WINDOWS = False

# ═══ B. rules.display_name + the live cache ══════════════════════════════════════
print("== B. rules ==")
rules.access_rules_cache = list(RULES)
check("display_name std2 → TT", rules.display_name("std2") == "TT")
check("display_name unknown folder → the folder", rules.display_name("nobody") == "nobody")
rules.access_rules_cache = []
check("empty cache → the folder", rules.display_name("std2") == "std2")

# ═══ C. detector reads the live cache (the fc52ca9 by-value bug) ═════════════════
print("== C. detector ==")
try:
    from detection import detector as det
    rules.access_rules_cache = list(RULES)              # re-bound, as _ensure_access_rules does
    check("_rules() sees the re-bound cache (SHOW_DISPLAY_NAMES)", det._rules() is rules.access_rules_cache)
    acfg.SHOW_DISPLAY_NAMES = False
    check("SHOW_DISPLAY_NAMES=False and windows off → [] (old behaviour: folder names)", det._rules() == [])
    acfg.ENFORCE_ACCESS_WINDOWS = True
    check("… but ENFORCE_ACCESS_WINDOWS needs the rules", det._rules() is rules.access_rules_cache)
    acfg.SHOW_DISPLAY_NAMES, acfg.ENFORCE_ACCESS_WINDOWS = True, False
    check("_folder_of uses the result's face_folder", det._folder_of({"face_folder": "std2"}, "TT") == "std2")
    check("_folder_of falls back to the name → folder lookup", det._folder_of({}, "TT") == "std2")
    rules.access_rules_cache = []
    check("_folder_of with no rules → the name (= folder, old behaviour)", det._folder_of({}, "std2") == "std2")
    import inspect
    src = inspect.getsource(det)
    check("detector.py no longer copies access_rules_cache at import",
          "from access_control.rules import _ensure_access_rules, access_rules_cache" not in src)
except Exception as e:
    print(f"  (skipped: {type(e).__name__}: {e})")

# ═══ D. ENTER Telegram text (notifications._do_notify_enter) ═════════════════════
print("== D. notifications ==")
SENT, DB = [], []
nt.datetime = FakeDT
nt._person_event = lambda ff, name, kind, msg: SENT.append((ff, name, kind, msg))
nt.log_room_event = lambda *a: DB.append(a)
rules.access_rules_cache = list(RULES)
nt._do_notify_enter("TT", "std2", 2)
check("20:00, windows not enforced → '⚠️ TT 進入實驗室 (非上班時間)', not 🚨",
      SENT and SENT[-1][3].startswith("⚠️ TT 進入實驗室 (非上班時間)"), SENT)
check("… DB row uses the display name and the folder", DB and DB[-1] == ("ENTER", "TT", "std2", 2), DB)
acfg.ENFORCE_ACCESS_WINDOWS = True
nt._last_enter_notify.clear()
nt._do_notify_enter("TT", "std2", 2)
check("enforced → '🚨 TT 進入實驗室 (未授權進入)'", SENT[-1][3].startswith("🚨 TT 進入實驗室 (未授權進入)"), SENT[-1])
acfg.ENFORCE_ACCESS_WINDOWS = False
HOUR[0] = 10
_ne = getattr(acfg, "NOTIFY_ENTER_IN_WORK_HOURS", False)
acfg.NOTIFY_ENTER_IN_WORK_HOURS = False
nt._last_enter_notify.clear()
nt._do_notify_enter("TT", "std2", 2)
check("10:00 in work hours, NOTIFY_ENTER_IN_WORK_HOURS=False → no Telegram text (dashboard only)",
      SENT[-1][3] is None, SENT[-1])
acfg.NOTIFY_ENTER_IN_WORK_HOURS = True
nt._last_enter_notify.clear()
n_db = len(DB)
nt._do_notify_enter("TT", "std2", 2)
check("10:00 in work hours, NOTIFY_ENTER_IN_WORK_HOURS=True → '✅ TT 進入實驗室' + time",
      SENT[-1][2] == "ENTER" and SENT[-1][3].startswith("✅ TT 進入實驗室\n🕐 "), SENT[-1])
check("… one DB row, same as before", len(DB) == n_db + 1 and DB[-1] == ("ENTER", "TT", "std2", 2), DB[-1:])
acfg.NOTIFY_ENTER_IN_WORK_HOURS = _ne
HOUR[0] = 20

# ═══ D2. old live unknown alert (LIVE_UNKNOWN_ALERT, 2026-11-10) ═════════════════
print("== D2. unknown alert ==")
from access_control import state as st  # noqa: E402

TG, CAPS, UL = [], [], []
st.send_telegram_notification = lambda msg, img=None: TG.append((msg, img))
st._save_capture = lambda img, prefix: CAPS.append(prefix) or f"{prefix}.jpg"
st.elog = UL.append
check("default is off", acfg.LIVE_UNKNOWN_ALERT is False)
st.unknown_last_alert.clear(); st.unknown_alert_active.clear()
st.update_unknown_sighting(1, object())
check("off → no Telegram, no photo, no 'left' state", not TG and not CAPS and not st.unknown_alert_active,
      (TG, CAPS, st.unknown_alert_active))
check("off → one 'alert off — would send' line", UL == ["⚠️ UNKNOWN | cam1 | alert off (LIVE_UNKNOWN_ALERT=False) "
                                                        "— would send 發現不明人士"], UL)
st.update_unknown_sighting(1, object())
check("off → same 5-min cooldown for the log line", len(UL) == 1, UL)
acfg.LIVE_UNKNOWN_ALERT = True
st.unknown_last_alert.clear()
st.update_unknown_sighting(1, object())
check("on → old behaviour: 發現不明人士 Telegram with the photo",
      len(TG) == 1 and TG[0][0].startswith("⚠️ 發現不明人士！") and TG[0][1] == "unknown_cam1.jpg", TG)
check("on → 'left' state set, 'alert sent' line", 1 in st.unknown_alert_active and UL[-1] == "⚠️ UNKNOWN | cam1 | alert sent",
      (st.unknown_alert_active, UL))
acfg.LIVE_UNKNOWN_ALERT = False

# ═══ E. web routes with a fake DB ════════════════════════════════════════════════
print("== E. web ==")
import app as appmod  # noqa: E402

EXECUTED, ELOG = [], []
USERS = [7]


class FakeCursor:
    def __init__(self):
        self._one, self._all = None, []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        EXECUTED.append((" ".join(sql.split()), params))
        s = sql.strip().upper()
        if s.startswith("SELECT COUNT(*) AS N FROM USERS"):
            self._one = {"n": USERS[0]}
        elif s.startswith("SELECT ID FROM USERS"):
            self._one = {"id": 1} if params and params[0] == "taken" else None
        elif "COUNT(*) AS TOTAL" in s:
            self._one = {"total": 2}
        elif "FROM ROOM_EVENTS E" in s:
            self._all = [
                {"person_name": "std2", "face_folder": "std2", "entered_at": "2026/11/04 11:08:22",
                 "exited_at": None, "duration_min": None, "image_filename": None},
                {"person_name": "jiabao", "face_folder": "gone_person", "entered_at": "2026/06/01 10:00:00",
                 "exited_at": "2026/06/01 11:00:00", "duration_min": 60, "image_filename": None},
            ]

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class FakeConn:
    def cursor(self):
        return FakeCursor()

    def commit(self):
        EXECUTED.append(("COMMIT", None))

    def close(self):
        pass


appmod.get_db_connection = lambda: FakeConn()
appmod.elog = ELOG.append
appmod._ensure_access_rules = lambda: None
rules.access_rules_cache = list(RULES)
c = appmod.app.test_client()

r = c.get('/register')
check("GET /register without login (accounts exist) → redirect to /login",
      r.status_code == 302 and r.headers["Location"].endswith("/login"), r.status_code)
r = c.get('/api/register/open')
check("/api/register/open → false", r.get_json() == {"open": False}, r.get_json())
EXECUTED.clear()
r = c.post('/api/register', json={"username": "intruder", "password": "secret123"})
check("POST /api/register without login → 403, nothing inserted",
      r.status_code == 403 and not any("INSERT" in e[0] for e in EXECUTED), (r.status_code, EXECUTED))
USERS[0] = 0
check("fresh install (0 accounts): /register opens", c.get('/register').status_code == 200)
check("… /api/register/open → true", c.get('/api/register/open').get_json() == {"open": True})
EXECUTED.clear()
r = c.post('/api/register', json={"username": "firstadmin", "password": "secret123"})
check("… first account can sign up → next /login, inserted, logged",
      r.status_code == 200 and r.get_json()["next"] == "/login" and any("INSERT" in e[0] for e in EXECUTED)
      and ELOG and "firstadmin created by sign-up (no login)" in ELOG[-1], (r.get_json(), ELOG))
USERS[0] = 7
with c.session_transaction() as s:
    s["user_id"], s["username"] = 1, "jiabao"
check("logged in: GET /register → 200 (add an account for someone)", c.get('/register').status_code == 200)
EXECUTED.clear()
r = c.post('/api/register', json={"username": "newmember", "password": "secret123"})
with c.session_transaction() as s:
    still = s.get("user_id") == 1 and s.get("username") == "jiabao"
check("logged in: POST → 200, next '/', still logged in as jiabao, 'created by jiabao' in the log",
      r.status_code == 200 and r.get_json()["next"] == "/" and still
      and "account newmember created by jiabao" in ELOG[-1], (r.get_json(), ELOG[-1:]))
for bad in ("ab|c", "line\nbreak", "<script>", "ab"):
    r = c.post('/api/register', json={"username": bad, "password": "secret123"})
    check(f"bad username {bad!r} → 400", r.status_code == 400, r.status_code)
r = c.post('/api/register', json={"username": "taken", "password": "secret123"})
check("taken username → 409", r.status_code == 409)
r = c.post('/api/register', data="not json", content_type="text/plain")
check("no JSON body → 400, not a crash", r.status_code == 400, r.status_code)

EXECUTED.clear()
r = c.get('/api/room/history?search=TT')
recs = r.get_json()["records"]
check("history: an old row written as 'std2' shows 'TT'", recs[0]["person_name"] == "TT", recs)
check("history: a folder no longer in personnel keeps its stored name", recs[1]["person_name"] == "jiabao", recs)
sql = next((e for e in EXECUTED if "FROM room_events e LEFT JOIN" in e[0]), ("", []))
check("history search 'TT' also matches the folders of people named TT (parameterised)",
      "e.face_folder IN (SELECT face_folder FROM authorized_personnel WHERE name LIKE %s)" in sql[0]
      and list(sql[1][:2]) == ["%TT%", "%TT%"], sql)
acfg.SHOW_DISPLAY_NAMES = False
r = c.get('/api/room/history')
check("SHOW_DISPLAY_NAMES=False → stored names unchanged", r.get_json()["records"][0]["person_name"] == "std2")
acfg.SHOW_DISPLAY_NAMES = True

# 今日訪客 / 在室人員 web (2026-11-13): enabled flag + face folders next to the display names
from access_control import door_logic as dlg  # noqa: E402
_dl_guests = dlg.guests_today
dlg.guests_today = lambda: [{"person": 1, "label": "guest", "why": "came in with std002", "with": ["jiabao"],
                             "with_folders": ["std002"], "in": "14:00:00", "out": None, "out_est": False,
                             "inside": True, "photo": None}]
r = c.get('/api/guests/today')
d = r.get_json()
check("/api/guests/today → enabled true + the guest with with_folders ['std002']",
      r.status_code == 200 and d["enabled"] is True and d["guests"][0]["with_folders"] == ["std002"], d)
acfg.SHADOW_GUEST_WEB = False
d = c.get('/api/guests/today').get_json()
acfg.SHADOW_GUEST_WEB = True
check("SHADOW_GUEST_WEB=False → no guests, enabled false (the page hides 今日訪客)",
      d == {"guests": [], "enabled": False}, d)
dlg.guests_today = _dl_guests
dlg._reset_for_tests()
dlg._guests['visits'].append({'n': 1, 'person': 1, 'label': 'guest', 'why': 'came in with std002',
                              'with': ['std002'], 'in_ts': datetime(2026, 11, 13, 14, 0).timestamp(), 'out_ts': 0.0,
                              'out_how': None, 'out_est': False, 'out_at': 0.0, 'last_seen': 0.0, 'photo': '-',
                              'episode': 1})
g = dlg.guests_today()
dlg._reset_for_tests()
check("door_logic.guests_today: 'with' keeps display names, 'with_folders' the face folders, in the same order",
      g and g[0]["with_folders"] == ["std002"] and len(g[0]["with"]) == 1 and g[0]["inside"] and g[0]["photo"] is None, g)
check("door_logic.guests_today: in_ts / out_ts as epoch seconds for the stay time (out_ts None while inside)",
      g and g[0]["in_ts"] == datetime(2026, 11, 13, 14, 0).timestamp() and g[0]["out_ts"] is None
      and g[0]["in"] == "14:00:00", g)
# 今日訪客 重置 (2026-12-03): inside → out now (rule manual), nothing deleted
dlg._reset_for_tests()
_t_in = datetime(2026, 12, 3, 15, 0).timestamp()
for pid, out in ((1, 0.0), (2, _t_in + 300)):
    dlg._guests['visits'].append({'n': pid, 'person': pid, 'label': 'guest', 'why': 'came in with std002',
                                  'with': ['std002'], 'in_ts': _t_in, 'out_ts': out, 'out_how': 'door' if out else None,
                                  'out_est': False, 'out_at': out, 'last_seen': _t_in, 'photo': '-', 'episode': pid})
dlg._guests['day'] = "2026-12-03"
_n = dlg.guests_manual_out("lemon", now=_t_in + 600)
_v = dlg._guests['visits']
check("guests_manual_out: only the guest still inside is closed, at the press time, rule manual; nothing deleted",
      _n == 1 and len(_v) == 2 and _v[0]['out_ts'] == _t_in + 600 and _v[0]['out_how'] == 'manual'
      and not _v[0]['out_est'] and _v[1]['out_ts'] == _t_in + 300 and _v[1]['out_how'] == 'door', _v)
check("guests_manual_out: nobody inside → 0, nothing changes", dlg.guests_manual_out("lemon", now=_t_in + 700) == 0
      and _v[0]['out_ts'] == _t_in + 600)
check("guests_today shows out_how so the page can mark (手動)", dlg.guests_today()[1]['out_how'] == 'manual')
dlg._reset_for_tests()
_calls = []
_gmo = dlg.guests_manual_out
dlg.guests_manual_out = lambda by=None, now=None: (_calls.append(by), 2)[1]
r = c.post('/api/guests/reset')
dlg.guests_manual_out = _gmo
check("POST /api/guests/reset → closes via door_logic with the logged-in user, returns the count",
      r.status_code == 200 and r.get_json() == {'ok': True, 'closed': 2} and len(_calls) == 1 and _calls[0], (r.status_code, _calls))
# 重置 also resets the door shadow (SHADOW_FOLLOW_ROOM_RESET, 2026-12-03): RESET lines, never an EXIT line
dlg._reset_for_tests()
_sink = dlg.test_sink = []
_t0 = datetime(2026, 12, 3, 16, 0).timestamp()
dlg._enter("std002", dlg._person("std002"), "A", _t0, "test")
dlg._person("std2")['pending'] = {'rule': "B", 'read_ts': _t0, 'tid': 3, 'area': 1.0, 'why': "test"}
dlg._person("Std001")                                              # known, outside
_sink.clear()
_out = dlg.room_reset("lemon", now=_t0 + 60)
_p = dlg._people["std002"]
check("room_reset: inside + pending → outside, one RESET line each, no EXIT line, exited_at = press time",
      _out == ["std002", "std2"] and not _p['inside'] and _p['exited_at'] == _t0 + 60 and not dlg._people["std2"]['pending']
      and [k for k, _, _ in _sink] == ["RESET", "RESET"] and "by lemon" in _sink[0][2]
      and "std002" not in dlg._members_inside(_t0 + 61), _sink)
_sink.clear()
check("room_reset: nobody inside → [] and one RESET '-' line", dlg.room_reset("lemon", now=_t0 + 70) == []
      and [(k, w) for k, w, _ in _sink] == [("RESET", "-")], _sink)
dlg._on_read('yolo', _t0 + 80, "std002", "jiabao", 0.7, 90, 0, 0, False, None, "", None, None)
check("after room_reset: a 攝影機1 read → silent CORRECT (they were still inside)",
      dlg._people["std002"]['inside'] and any(k == "CORRECT" for k, _, _ in _sink), _sink)
dlg.test_sink = None
dlg._reset_for_tests()
_rr, _calls = dlg.room_reset, []
dlg.room_reset = lambda by=None, now=None: (_calls.append(by), ["std002"])[1]
_lre = appmod.repos.log_room_event
appmod.repos.log_room_event = lambda *a: None                      # never the real DB
ELOG.clear()
r = c.post('/api/room/reset')
check("POST /api/room/reset → door_logic.room_reset with the logged-in user; ROOM RESET line names the shadow",
      r.status_code == 200 and len(_calls) == 1 and _calls[0]
      and any(l.startswith("🔄 ROOM RESET | manual reset by ") and "shadow: std002 → outside" in l for l in ELOG), ELOG)
acfg.SHADOW_FOLLOW_ROOM_RESET = False
_calls.clear()
c.post('/api/room/reset')
acfg.SHADOW_FOLLOW_ROOM_RESET = True
check("SHADOW_FOLLOW_ROOM_RESET=False → the shadow is not touched", _calls == [], _calls)
dlg.room_reset = lambda by=None, now=None: 1 / 0
r = c.post('/api/room/reset')
check("a failing shadow reset never breaks 重置 (200, ROOM RESET still logged)",
      r.status_code == 200 and ELOG[-1].startswith("🔄 ROOM RESET"), ELOG[-1:])
dlg.room_reset = _rr
appmod.repos.log_room_event = _lre
with c.session_transaction() as s:
    s.clear()
check("/api/guests/today needs a login (401 without)", c.get('/api/guests/today').status_code == 401)
check("/api/guests/reset needs a login (401 without)", c.post('/api/guests/reset').status_code == 401)
page = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
check("index.html has the 陌生人 box, the per-member '→ 訪客 ×' line and the '今日尚無訪客' placeholder",
      'id="stranger-alert"' in page and "→ 訪客 ×${nGuests}" in page and "今日尚無訪客" in page
      and "guestsEnabled = d.enabled !== false" in page)
check("index.html: 今日訪客 heading styled like 在室人員 (same class), stay time span on every guest row",
      '<span class="sub-head">今日訪客</span>' in page and '<span class="sub-head">在室人員</span>' in page
      and "${durSpan(g)}" in page and "setInterval(tickGuestDurations, 15000)" in page)
check("index.html: 今日訪客 重置 button (shown only while a guest is inside) calls /api/guests/reset",
      'id="guest-reset-btn"' in page and "fetch('/api/guests/reset', { method: 'POST' })" in page
      and "getElementById('guest-reset-btn').classList.toggle('hidden', !inside)" in page and "（手動）" in page)

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  ")
sys.exit(1 if FAIL else 0)
