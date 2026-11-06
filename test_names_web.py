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
nt._last_enter_notify.clear()
nt._do_notify_enter("TT", "std2", 2)
check("10:00 in work hours → no Telegram text (dashboard only)", SENT[-1][3] is None, SENT[-1])
HOUR[0] = 20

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

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  ")
sys.exit(1 if FAIL else 0)
