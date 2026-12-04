"""Tests for the 2026-12-04 live rules (access_control/config.py, "Live rules after the 12-04 review"):
  (6) LIVE_CAM2_SOLO_ENTER   (5) LIVE_ABSENCE_EXIT   (7) LIVE_TIMEOUT_NEEDS_DOOR + SHADOW_T_NEEDS_DOOR
  (4) LIVE_RESTORE_AFTER_RESTART   (2) LIVE_SILENT_REENTER   (3) LIVE_SHADOW_ENTER
No cameras, no DB, no Telegram, no log files, no real detection/room_state.json (temp file): the log handlers are
replaced, elog / notify / DB calls are captured and a fake clock drives time.time().
Run: python -X utf8 test_live_rules.py"""
import json
import logging
import os
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from detection import log_utils as lu  # noqa: E402

for _lg in (lu.detailed_logger, lu.event_logger):      # never write test lines into the real log files
    for _h in list(_lg.handlers):
        _lg.removeHandler(_h)
    _lg.addHandler(logging.NullHandler())

from detection import tuning_log as _tl  # noqa: E402

for _h in list(_tl._logger.handlers):
    _tl._logger.removeHandler(_h)
_tl._logger.addHandler(logging.NullHandler())

from access_control import config as acfg  # noqa: E402
from access_control import door_gate as dg  # noqa: E402
from access_control import door_logic as dl  # noqa: E402
from access_control import state as st  # noqa: E402
from access_control import state_machine as sm  # noqa: E402
from detection import events, runtime  # noqa: E402

for _h in list(dl._logger.handlers):                   # nor into detection/door_shadow_log.txt
    dl._logger.removeHandler(_h)
dl._logger.addHandler(logging.NullHandler())

TMP = tempfile.mkdtemp(prefix="live_rules_")
REAL_RUNTIME = st.RUNTIME_FILE
st.RUNTIME_FILE = os.path.join(TMP, "room_state.json")
REAL_EXISTS = os.path.exists(REAL_RUNTIME)
REAL_MTIME = os.path.getmtime(REAL_RUNTIME) if REAL_EXISTS else None

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


CLOCK = [datetime(2026, 12, 4, 14, 0).timestamp()]
_real_sleep = time.sleep
time.time = lambda: CLOCK[0]
LOG, ERRS, CALLS = [], [], []


class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(CLOCK[0])


class SyncThread:
    def __init__(self, target, args=(), daemon=None, kwargs=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


sm.elog = st.elog = LOG.append
sm.dprint = lambda *a, **k: None
sm.log_error = st.log_error = lambda key, msg, interval=60: ERRS.append(msg)
sm._do_notify_enter = lambda *a: CALLS.append(("notify ENTER",) + a)
sm._do_notify_exit = lambda *a: CALLS.append(("notify EXIT", a[0], a[1]))
sm._person_event = lambda *a: CALLS.append(("person_event",) + a)
sm.log_room_event = st.log_room_event = lambda *a: CALLS.append(("db",) + a)
sm.record_entry = lambda name: CALLS.append(("record_entry", name))
sm.record_exit = st.record_exit = lambda name: CALLS.append(("record_exit", name))
sm.threading = st.threading = types.SimpleNamespace(Thread=SyncThread, Lock=__import__("threading").Lock)
sm.datetime = FakeDT
sm.rules = types.SimpleNamespace(display_name=lambda f: {"std002": "jiabao"}.get(f, f))
events._save_event_capture = lambda *a, **k: None
DPRINTS = []
st.dprint_on_change = lambda key, state, msg, heartbeat=None, **k: DPRINTS.append(msg)
sm.dprint_on_change = lambda key, state, msg, heartbeat=None, **k: DPRINTS.append(msg)


def tick():
    runtime.running = True
    time.sleep = lambda s: setattr(runtime, "running", False)
    try:
        sm.unified_state_machine()
    finally:
        time.sleep = _real_sleep


def adv(dt):
    CLOCK[0] += dt
    if dg._health['ok_since'] is not None:
        dg._health['hb'] = CLOCK[0]


def person(name, inside, entered_ago=None, seen=None, conf=None, door_ago=None):
    now = CLOCK[0]
    seen = seen or {}
    return {
        'name': name, 'inside': inside,
        'entered_at': FakeDT.now() - timedelta(seconds=entered_ago) if inside and entered_ago is not None else None,
        'entered_at_timestamp': now - entered_ago if entered_ago is not None else None,
        'last_seen': {c: (now - seen[c] if c in seen else 0) for c in (1, 2, 3, 'yolo')},
        'last_confidence': {c: (conf or {}).get(c, 0.62 if c in seen else 0.0) for c in (1, 2, 3, 'yolo')},
        'exit_pending': False, 'exit_started_at': 0,
        'last_door_seen': now - door_ago if door_ago is not None else 0,
        'last_exit_zone_seen': 0,
    }


def fresh(healthy_ago=3600, **flags):
    """Empty state, the 12-04 flags at their shipped values unless given; monitor healthy for healthy_ago s."""
    base = dict(LIVE_EXIT_NEEDS_DOOR=True, LIVE_ENTER_NEEDS_DOOR=True, LIVE_CAM2_SOLO_ENTER=False,
                LIVE_ABSENCE_EXIT=False, LIVE_TIMEOUT_NEEDS_DOOR=True, LIVE_SILENT_REENTER=True,
                LIVE_SHADOW_ENTER=True, LIVE_RESTORE_AFTER_RESTART=True, LIVE_ENTER_LEAVING_LOG=False)
    base.update(flags)
    for k, v in base.items():
        setattr(acfg, k, v)
    st.person_state.clear()
    st.room_occupants.clear()
    st.cam1_last_unknown_time = 0.0
    sm._shadow_q.clear()
    LOG.clear(), ERRS.clear(), CALLS.clear(), DPRINTS.clear()
    dg._reset_for_tests()
    if healthy_ago is not None:
        dg._health.update(hb=CLOCK[0], ok_since=CLOCK[0] - healthy_ago, why="")


def door(open_ago, close_ago=None, n=1):
    dg.on_door(True, CLOCK[0] - open_ago, n)
    if close_ago is not None:
        dg.on_door(False, CLOCK[0] - close_ago)


def enter_lines():
    return [x for x in LOG if x.startswith("🚪 ENTER")]


def exit_lines():
    return [x for x in LOG if x.startswith("🚪 EXIT")]


def notified(kind):
    return [c for c in CALLS if c[0] == f"notify {kind}"]


# ═══ (6) cam2 solo off ═══
print("== (6) LIVE_CAM2_SOLO_ENTER ==")
fresh()
door(20, 15)
st.person_state['A'] = person('A', False, seen={2: 2}, conf={2: 0.80})
tick()
check("off: 攝影機3 alone (door opened, conf 0.80) → no ENTER", not enter_lines() and not notified("ENTER"), LOG)
fresh(LIVE_CAM2_SOLO_ENTER=True)
door(1)
st.person_state['A'] = person('A', False, seen={2: 2}, conf={2: 0.80})
tick()
check("on: the old cam2 solo ENTER (door open → G2 ok)", enter_lines() == ["🚪 ENTER | A | cam2 solo"], LOG)
fresh()
door(1)
st.person_state['A'] = person('A', False, seen={1: 2, 2: 3}, conf={1: 0.40, 2: 0.80})
tick()
check("off: cam1+cam2 cross still works (攝影機2 is an inside camera; G2 sees the door)",
      enter_lines() == ["🚪 ENTER | A | cam1+cam2 cross"], LOG)
fresh()
door(20, 15)
st.person_state['A'] = person('A', False, seen={1: 2}, conf={1: 0.70})
tick()
check("cam1 solo unchanged", enter_lines() == ["🚪 ENTER | A | cam1 solo"] and len(notified("ENTER")) == 1, LOG)

# ═══ (5) absence path off ═══
print("== (5) LIVE_ABSENCE_EXIT ==")
fresh()
door(30, 25)
st.person_state['B'] = person('B', True, entered_ago=600, seen={1: 60})     # never at the door zone
for _ in range(3):
    tick()
    adv(20)
check("off: unseen 60–100 s by every camera → no EXIT", not exit_lines() and not notified("EXIT"), LOG)
check("… exit_pending never set", st.person_state['B']['exit_pending'] is False)
check("… one 🧪 ABSENCE line says what the old path would do",
      any(m.startswith("🧪 ABSENCE B") for m in DPRINTS), DPRINTS[-3:])
fresh(LIVE_ABSENCE_EXIT=True)
door(30, 25)
st.person_state['B'] = person('B', True, entered_ago=600, seen={1: 60})
for _ in range(3):
    tick()
    adv(20)
check("on: the old absence EXIT (door opened after the sighting → G1 ok)",
      any("所有鏡頭都看不見" in x for x in exit_lines()), LOG)

# ═══ (7) timers need a door opening ═══
print("== (7) LIVE_TIMEOUT_NEEDS_DOOR ==")
fresh(healthy_ago=20000)
st.person_state['C'] = person('C', True, entered_ago=9000, seen={1: 7300})
st._cleanup_stale_occupants()
check("stale, 2 h unseen, no door opening → stays inside", st.person_state['C']['inside'] and not exit_lines(), LOG)
held = [x for x in LOG if x.startswith("🚧 GATE  | C | EXIT (stale)") and "stays inside" in x]
check("… one GATE line: the old rule would EXIT now", len(held) == 1, LOG)
st._cleanup_stale_occupants()
check("… not repeated on the next cleanup", len([x for x in LOG if "stays inside" in x]) == 1, LOG)
door(100, 90)
st._cleanup_stale_occupants()
check("a door opening after the last sighting → stale EXIT", not st.person_state['C']['inside']
      and any("stale:" in x for x in exit_lines()), LOG)
fresh(healthy_ago=20000)
st.person_state['D'] = person('D', True, entered_ago=9000, seen={'yolo': 4000})
st._cleanup_stale_occupants()
check("desk timeout (攝影機1 last, 67 min) without a door opening → stays inside",
      st.person_state['D']['inside'] and not exit_lines(), LOG)
check("… GATE line names the desk timeout", any("EXIT (desk timeout)" in x and "stays inside" in x for x in LOG), LOG)
door(100, 90)
st._cleanup_stale_occupants()
check("… with a door opening → desk timeout EXIT", any("desk timeout:" in x for x in exit_lines()), LOG)
fresh()
st.person_state['D'] = person('D', True, entered_ago=9000, seen={'yolo': 1000})
door(100, 90)
st._cleanup_stale_occupants()
check("desk, 17 min unseen, door opened → still the desk exception (no EXIT before 60 min)",
      st.person_state['D']['inside'] and not exit_lines(), LOG)
fresh(healthy_ago=None)
st.person_state['C'] = person('C', True, entered_ago=9000, seen={1: 7300})
st._cleanup_stale_occupants()
check("door monitor not ready → not checked → the old stale EXIT", any("stale:" in x for x in exit_lines()), LOG)
fresh(healthy_ago=20000, LIVE_TIMEOUT_NEEDS_DOOR=False)
st.person_state['C'] = person('C', True, entered_ago=9000, seen={1: 7300})
st._cleanup_stale_occupants()
check("flag off: 60 min without a door → the old silent stale EXIT",
      any("stale:" in x for x in exit_lines()) and any("timeout —" in x for x in LOG), LOG)
fresh()
st.person_state['C'] = person('C', True, entered_ago=9000, seen={1: 400})
st._cleanup_stale_occupants()
check("stale, 7 min unseen, no door → held quietly (no GATE line before 60 min)",
      st.person_state['C']['inside'] and not [x for x in LOG if x.startswith("🚧")], LOG)
fresh()
st.person_state['E'] = person('E', True, entered_ago=900, seen={1: 40}, door_ago=40)
tick()
held = [x for x in LOG if "HELD" in x]
check("G1 HELD line no longer promises an EXIT after 60 min", held and "min unseen" not in held[0], held)

# ═══ (2) silent re-ENTER ═══
print("== (2) LIVE_SILENT_REENTER ==")
fresh()
st.person_state['F'] = person('F', False, seen={'yolo': 2}, conf={'yolo': 0.70})
tick()
e = enter_lines()
check("no door opening in 120 s → silent ENTER line", len(e) == 1 and e[0].startswith("🚪 ENTER | F | silent: yolo solo")
      and "no Telegram" in e[0], LOG)
check("… inside, occupancy, DB row; no Telegram", st.person_state['F']['inside'] and ("record_entry", "F") in CALLS
      and ("db", "ENTER", "F", "F", 0) in CALLS and not notified("ENTER"), CALLS)
check("… the per-person notify state learns ENTER (msg None)", ("person_event", "F", "F", "ENTER", None) in CALLS, CALLS)
check("… G1 knows them inside from that sighting", st.person_state['F'].get('gate_in_from') == CLOCK[0] - 2)
fresh()
door(60, 50)
st.person_state['F'] = person('F', False, seen={'yolo': 2}, conf={'yolo': 0.70})
tick()
check("door opened 60 s ago → normal ENTER + Telegram", enter_lines() == ["🚪 ENTER | F | yolo solo"]
      and len(notified("ENTER")) == 1, LOG)
fresh()
door(5)
st.person_state['F'] = person('F', False, seen={1: 1}, conf={1: 0.70})
tick()
check("door open right now → normal ENTER", enter_lines() == ["🚪 ENTER | F | cam1 solo"], LOG)
fresh(healthy_ago=60)
st.person_state['F'] = person('F', False, seen={'yolo': 2}, conf={'yolo': 0.70})
tick()
check("monitor healthy only 60 s (< 120) → not checked → normal ENTER", enter_lines() == ["🚪 ENTER | F | yolo solo"], LOG)
fresh(LIVE_SILENT_REENTER=False)
st.person_state['F'] = person('F', False, seen={'yolo': 2}, conf={'yolo': 0.70})
tick()
check("flag off → normal ENTER", enter_lines() == ["🚪 ENTER | F | yolo solo"] and len(notified("ENTER")) == 1, LOG)
v, why = dg.recent_opening(CLOCK[0], 120)
check("recent_opening: monitor healthy, no opening → False", v is False and "no door opening" in why, why)

# ═══ (3) shadow ENTER A / B → live ═══
print("== (3) LIVE_SHADOW_ENTER ==")
fresh()
door(30, 10)
sm.note_shadow_enter("std002", "A", CLOCK[0] - 5, "攝影機3 → 攝影機4")
tick()
check("queued rule A → live ENTER 'door rule A' with Telegram",
      enter_lines() == ["🚪 ENTER | jiabao | door rule A"] and len(notified("ENTER")) == 1, LOG)
p = st.person_state.get("std002") or {}
check("… person_state created with the display name, inside", p.get('name') == "jiabao" and p.get('inside'))
check("… 攝影機4 sighting = the shadow read; G1 measures from it",
      p['last_seen'][3] == CLOCK[0] - 5 and p.get('gate_in_from') == CLOCK[0] - 5)
check("… DB cam id = 3 (攝影機4)", notified("ENTER")[0][3] == 3, CALLS)
sm.note_shadow_enter("std002", "B", CLOCK[0], "")
tick()
check("already inside → nothing more", len(enter_lines()) == 1, LOG)
fresh()
st.person_state['G'] = person('G', False, seen={2: 3}, conf={2: 0.8})
st.person_state['G']['gate_enter'] = {'since': CLOCK[0] - 3, 'reason': 'cam1+cam2 cross'}
sm.note_shadow_enter("G", "B", CLOCK[0] - 1, "")
tick()
check("a held (G2) ENTER ends with a 'then: entered via door rule B' line",
      any("then: entered via door rule B" in x for x in LOG) and 'gate_enter' not in st.person_state['G'], LOG)
check("shadow ENTER never silent (door-based)", enter_lines() == ["🚪 ENTER | G | door rule B"], LOG)
fresh()
sm.note_shadow_enter("H", "A", CLOCK[0] - 300, "")
tick()
check("a queued shadow ENTER older than 120 s is dropped", not enter_lines(), LOG)
fresh(LIVE_SHADOW_ENTER=False)
sm.note_shadow_enter("H", "A", CLOCK[0], "")
tick()
check("flag off → nothing", not enter_lines() and "H" not in st.person_state, LOG)
# door_logic hook
dl._reset_for_tests()
got = []
dl.enter_fn = lambda *a: got.append(a)
dl._enter("X", dl._person("X"), "A", CLOCK[0], "t")
dl._enter("Y", dl._person("Y"), "CORRECT", CLOCK[0], "t")
dl._enter("Z", dl._person("Z"), "B", CLOCK[0], "t")
check("door_logic calls enter_fn for A and B, never for CORRECT", [g[:2] for g in got] == [("X", "A"), ("Z", "B")], got)
dl.enter_fn = lambda *a: 1 / 0
dl._enter("W", dl._person("W"), "A", CLOCK[0], "t")
check("a failing enter_fn never breaks the shadow", dl._people["W"]['inside'])
dl.enter_fn = None

# ═══ (4) restart restore ═══
print("== (4) LIVE_RESTORE_AFTER_RESTART ==")
fresh()
SAVED_AT = CLOCK[0]


def save_snapshot():
    """jiabao inside (攝影機2 50 s before), TT outside, written at SAVED_AT."""
    keep = CLOCK[0]
    CLOCK[0] = SAVED_AT
    st.person_state.clear()
    st.person_state['std002'] = person('jiabao', True, entered_ago=3000, seen={1: 50, 'yolo': 400}, door_ago=50)
    st.person_state['std2'] = person('TT', False, seen={1: 900})
    st.save_runtime_state(force=True)
    CLOCK[0] = keep


save_snapshot()
check("room_state.json written to the temp path only", os.path.exists(st.RUNTIME_FILE))
d = st.load_runtime_state()
check("… holds only people inside, with their sightings", list(d['people']) == ['std002']
      and d['people']['std002']['last_seen']['1'] == CLOCK[0] - 50, d)
saved_at = CLOCK[0]
adv(90)                                   # app.py down 90 s
fresh(healthy_ago=None)
rows = [{'face_folder': 'std002', 'person_name': 'jiabao', 'entered_at': FakeDT.now() - timedelta(seconds=3100)},
        {'face_folder': 'Std001', 'person_name': 'Tongen', 'entered_at': FakeDT.now() - timedelta(seconds=500)}]
kept, why = st.restore_after_restart(rows)
check("inside at the last save → kept inside; someone not in the file → not kept",
      kept == [('std002', 'jiabao')] and "down 90s" in why, (kept, why))
p = st.person_state['std002']
check("… inside, enter time from the DB row, sightings restored", p['inside'] and p['entered_at_timestamp'] == CLOCK[0] - 3100
      and p['last_seen'][1] == saved_at - 50 and p['last_door_seen'] == saved_at - 50)
check("… occupancy restored", 'jiabao' in st.room_occupants)
check("… restored_folders for the shadow", st.restored_folders == ['std002'])
# G1 while the door monitor is not ready yet
tick()
st._cleanup_stale_occupants()
check("monitor not ready: no EXIT (door path, stale), no HELD line", p['inside'] and not exit_lines()
      and not [x for x in LOG if "HELD" in x], LOG)
adv(30)
dg._health.update(hb=CLOCK[0], ok_since=CLOCK[0], why="")      # references learned now
ready = CLOCK[0]
for _ in range(3):
    adv(5)
    tick()
check("monitor ready → G1 measures from then: no opening yet → held", p['inside'] and not exit_lines(), LOG)
check("… gate_in_from = monitor start + tol + 1", p.get('gate_in_from') == ready + acfg.LIVE_GATE_TOL_SEC + 1
      and 'restored_at' not in p, p.get('gate_in_from'))
adv(20)
door(10, 5)
adv(1)
tick()
st._cleanup_stale_occupants()
check("a door opening after that → EXIT", not p['inside'] and len(exit_lines()) == 1, LOG)
# monitor never comes back
CLOCK[0] = saved_at + 60
fresh(healthy_ago=None)
save_snapshot()
st.person_state.clear()
kept, why = st.restore_after_restart(rows)
p = st.person_state['std002']
tick()
check("monitor not ready, < 120 s after the restart → held", p['inside'] and not exit_lines(), LOG)
adv(130)
tick()
check("… after LIVE_RESTORE_GATE_WAIT_SEC without a monitor → old rule (not checked → EXIT)",
      not p['inside'] and exit_lines(), LOG)
# too long / off / no file
CLOCK[0] = saved_at + 601
fresh(healthy_ago=None)
save_snapshot()
st.person_state.clear()
kept, why = st.restore_after_restart(rows)
check("down > 10 min → nobody kept", kept == [] and "down 10 min" in why, why)
CLOCK[0] = saved_at + 60
fresh(healthy_ago=None, LIVE_RESTORE_AFTER_RESTART=False)
kept, why = st.restore_after_restart(rows)
check("flag off → nobody kept", kept == [] and "off" in why, why)
fresh(healthy_ago=None)
os.remove(st.RUNTIME_FILE)
kept, why = st.restore_after_restart(rows)
check("no file → nobody kept", kept == [] and "no detection/room_state.json" in why, why)
with open(st.RUNTIME_FILE, "w") as f:
    f.write("{broken")
kept, why = st.restore_after_restart(rows)
check("broken file → nobody kept, no exception", kept == [], why)

# repos.restore_person_state with a fake DB
from db import repos  # noqa: E402

CLOCK[0] = saved_at + 60
fresh(healthy_ago=None)
save_snapshot()
st.person_state.clear()


class FakeCur:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a):
        pass

    def fetchall(self):
        return [dict(r) for r in rows]


class FakeConn:
    def cursor(self):
        return FakeCur()

    def close(self):
        pass


repos.get_db_connection = lambda: FakeConn()
repos.elog = LOG.append
repos.log_room_event = lambda *a: CALLS.append(("db",) + a)
repos.log_error = lambda *a, **k: ERRS.append(a)
repos.restore_person_state()
check("startup: kept person → RESTORE line, no EXIT row", any(x.startswith("🔁 RESTORE | jiabao |") for x in LOG)
      and ("db", "EXIT", "jiabao", "std002", 0) not in CALLS, (LOG, CALLS))
check("startup: the other open session is closed the old way",
      ("db", "EXIT", "Tongen", "Std001", 0) in CALLS
      and any(x.startswith("🚪 EXIT  | Tongen | startup:") for x in LOG), (LOG, CALLS))
adv(700)
fresh(healthy_ago=None)
repos.restore_person_state()
check("startup after a long stop: everyone closed + one RESTORE line saying why",
      len([c for c in CALLS if c[:2] == ("db", "EXIT")]) == 2 and any("nobody kept inside" in x for x in LOG), LOG)

# shadow restore
dl._reset_for_tests()
sink = []
dl.test_sink = sink
done = dl.restore_inside(["std002"], CLOCK[0])
check("shadow: restore_inside → inside, a RESTORE line, not an ENTER",
      done == ["std002"] and dl._people["std002"]['inside'] and sink and sink[0][0] == "RESTORE", sink)
check("… EXIT T would notify (evidence 1)", dl._people["std002"]['evidence'] == 1)

# ═══ (7b) shadow EXIT T needs a door opening ═══
print("== (7b) SHADOW_T_NEEDS_DOOR ==")
acfg.SHADOW_T_NEEDS_DOOR = True
dl._reset_for_tests()
sink.clear()
T0 = CLOCK[0]
dl._enter("K", dl._person("K"), "A", T0, "t")
dl._people["K"]['last_any'] = T0
dl.tick(T0 + 3700)
check("60 min unseen, no door opening → stays inside + one HINT", dl._people["K"]['inside']
      and [s for s in sink if s[0] == "HINT" and "EXIT T held" in s[2]], sink[-2:])
dl.tick(T0 + 3800)
check("… HINT not repeated", len([s for s in sink if s[0] == "HINT" and "EXIT T held" in s[2]]) == 1)
dl.on_door(True, T0 + 3900)
dl.on_door(False, T0 + 3905)
dl.tick(T0 + 3910)
check("a door opening after the last sighting → EXIT T", not dl._people["K"]['inside']
      and [s for s in sink if s[0] == "EXIT" and "rule T" in s[2]], sink[-3:])
acfg.SHADOW_T_NEEDS_DOOR = False
dl._reset_for_tests()
sink.clear()
dl._enter("K", dl._person("K"), "A", T0, "t")
dl.tick(T0 + 3700)
check("flag off → EXIT T after 60 min as before", not dl._people["K"]['inside'])
acfg.SHADOW_T_NEEDS_DOOR = True
dl.test_sink = None

# ═══ /test scoring ignores silent ENTERs ═══
print("== access_test ==")
import access_test as at  # noqa: E402

lp = os.path.join(TMP, "events.log")
with open(lp, "w", encoding="utf-8") as f:
    f.write("2026-12-04 15:00:00 | 🚪 ENTER | jiabao | silent: yolo solo — no door opening in the last 120s\n"
            "2026-12-04 15:00:05 | 🚪 ENTER | TT | cam1 solo\n"
            "2026-12-04 15:00:09 | 🚪 EXIT  | TT | startup: closing session left open by previous run\n")
t0 = datetime(2026, 12, 4, 14, 59).timestamp()
ev = at.live_events(t0, t0 + 600, path=lp)
check("live_events: a silent ENTER and a startup EXIT are not decisions", [e['who'] for e in ev] == ["TT"], ev)

# ═══ end ═══
check("no error lines", not ERRS, ERRS)
def _real_file_ok():
    """Unchanged, or rewritten by a running app.py (its ts = real time now; the test only writes fake-clock times)."""
    if not os.path.exists(REAL_RUNTIME):
        return not REAL_EXISTS
    if REAL_EXISTS and os.path.getmtime(REAL_RUNTIME) == REAL_MTIME:
        return True
    try:
        with open(REAL_RUNTIME, encoding="utf-8") as fh:
            ts = json.load(fh).get("ts", 0)
    except Exception:
        return False
    return abs(ts - time.time()) < 120


check("the real detection/room_state.json untouched (a running app.py may rewrite it)", _real_file_ok())
print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.exit(1 if FAIL else 0)
