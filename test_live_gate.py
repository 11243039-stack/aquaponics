"""Tests for the live door gate (access_control/door_gate.py, state_machine.py, state.py — 2026-11-06).
No cameras, no DB, no Telegram, no log files: the log handlers are replaced, elog / notify / DB calls are captured
and a fake clock drives time.time().
Run: python -X utf8 test_live_gate.py
  Part J compares the decisions (flags off) with the code before the gate (git commit 4606f06); it is skipped
  when git or that commit is not available."""
import copy
import logging
import os
import subprocess
import sys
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

for _h in list(_tl._logger.handlers):               # nor into detection/tuning_log.txt
    _tl._logger.removeHandler(_h)
_tl._logger.addHandler(logging.NullHandler())

from access_control import config as acfg  # noqa: E402
from access_control import door_gate as dg  # noqa: E402
from access_control import state as st  # noqa: E402
from access_control import state_machine as sm  # noqa: E402

# The 2026-12-04 live rules (LIVE_CAM2_SOLO_ENTER … LIVE_SHADOW_ENTER) are tested in test_live_rules.py; this file checks
# the rules as they were before them (the code the flags fall back to). Never write the real detection/room_state.json.
acfg.LIVE_CAM2_SOLO_ENTER = acfg.LIVE_ABSENCE_EXIT = True
acfg.LIVE_TIMEOUT_NEEDS_DOOR = acfg.LIVE_SILENT_REENTER = acfg.LIVE_SHADOW_ENTER = False
acfg.LIVE_RESTORE_AFTER_RESTART = False
st.save_runtime_state = lambda *a, **k: None
from detection import events, runtime  # noqa: E402

BASELINE = "4606f06"    # last commit before the gate
PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


# ── fake clock + captured side effects ──────────────────────────────────────────
CLOCK = [datetime(2026, 11, 6, 14, 0).timestamp()]
_real_time, _real_sleep = time.time, time.sleep
time.time = lambda: CLOCK[0]

LOG, ERRS, CALLS = [], [], []


class FakeDT(datetime):
    """datetime.now() on the fake clock (EXIT durations come from datetime, not time.time)."""
    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(CLOCK[0])


class SyncThread:
    def __init__(self, target, args=(), daemon=None, kwargs=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def wire(mod):
    """Point a state_machine module at the capturing stubs."""
    mod.elog = LOG.append
    mod.log_error = lambda key, msg, interval=60: ERRS.append(msg)
    mod._do_notify_enter = lambda *a: CALLS.append(("notify ENTER",) + a)
    mod._do_notify_exit = lambda *a: CALLS.append(("notify EXIT", a[0], a[1], round(a[2]), a[3]))
    mod.record_entry = lambda name: CALLS.append(("record_entry", name))
    mod.record_exit = lambda name: CALLS.append(("record_exit", name))
    mod.threading = types.SimpleNamespace(Thread=SyncThread, Lock=__import__("threading").Lock)
    mod.datetime = FakeDT


def wire_state(mod):
    mod.elog = LOG.append
    mod.log_error = lambda key, msg, interval=60: ERRS.append(msg)
    mod.log_room_event = lambda *a: CALLS.append(("db",) + a)
    mod.record_exit = lambda name: CALLS.append(("record_exit", name))
    mod.threading = types.SimpleNamespace(Thread=SyncThread, Lock=__import__("threading").Lock)


wire(sm)
wire_state(st)
events._save_event_capture = lambda *a, **k: None


def tick(mod=sm):
    """One state-machine tick (the loop stops at its time.sleep)."""
    runtime.running = True
    time.sleep = lambda s: setattr(runtime, "running", False)
    try:
        mod.unified_state_machine()
    finally:
        time.sleep = _real_sleep


def adv(dt):
    CLOCK[0] += dt
    if dg._health['ok_since'] is not None:
        dg._health['hb'] = CLOCK[0]        # the monitor keeps sampling


def person(name, inside, entered_ago=None, seen=None, conf=None, door_ago=None, zone_ago=None, pending_ago=None):
    now = CLOCK[0]
    seen = seen or {}
    return {
        'name': name, 'inside': inside,
        'entered_at': FakeDT.now() - timedelta(seconds=entered_ago) if inside and entered_ago is not None else None,
        'entered_at_timestamp': now - entered_ago if entered_ago is not None else None,
        'last_seen': {c: (now - seen[c] if c in seen else 0) for c in (1, 2, 3, 'yolo')},
        'last_confidence': {c: (conf or {}).get(c, 0.62 if c in seen else 0.0) for c in (1, 2, 3, 'yolo')},
        'exit_pending': pending_ago is not None,
        'exit_started_at': now - pending_ago if pending_ago is not None else 0,
        'last_door_seen': now - door_ago if door_ago is not None else 0,
        'last_exit_zone_seen': now - zone_ago if zone_ago is not None else 0,
    }


def fresh(exit_flag=False, enter_flag=False, healthy_ago=3600):
    """Empty state; monitor healthy for healthy_ago s (None = never started)."""
    acfg.LIVE_EXIT_NEEDS_DOOR, acfg.LIVE_ENTER_NEEDS_DOOR = exit_flag, enter_flag
    st.person_state.clear()
    st.cam1_last_unknown_time = 0.0
    LOG.clear(), ERRS.clear(), CALLS.clear()
    dg._reset_for_tests()
    if healthy_ago is not None:
        dg._health.update(hb=CLOCK[0], ok_since=CLOCK[0] - healthy_ago, why="")


def door(open_ago, close_ago=None, n=1):
    dg.on_door(True, CLOCK[0] - open_ago, n)
    if close_ago is not None:
        dg.on_door(False, CLOCK[0] - close_ago)


def gate_lines(sub=""):
    return [x for x in LOG if x.startswith("🚧 GATE") and sub in x]


def exits(who=None):
    return [c for c in CALLS if c[0] == "notify EXIT" and (who is None or c[1] == who)]


def enters(who=None):
    return [c for c in CALLS if c[0] == "notify ENTER" and (who is None or c[1] == who)]


# ═══ A. door_gate on its own ═══════════════════════════════════════════════════════
print("== A. door_gate ==")
T = CLOCK[0]
dg._reset_for_tests()
v, why = dg.exit_check(T, T - 40, T - 200)
check("monitor never started → not checked", v is None and "not started" in why, why)
dg.heartbeat(T - 100, True)
v, why = dg.exit_check(T - 99, T - 140, T - 300)
check("healthy only since after the last sighting → not checked", v is None and "watching only since" in why, why)
dg._reset_for_tests()
dg.heartbeat(T - 1000, True)
for k in range(1, 400):                       # an unbroken run of samples
    dg.heartbeat(T - 1000 + k * 2.5, True)
check("unbroken heartbeats keep the start of the run", dg._health['ok_since'] == T - 1000)
dg.heartbeat(T, True)                         # T - 2.5 → T: fine
check("status ok", dg.status(T)['ok'] and dg.status(T)['since'] == T - 1000)
v, why = dg.exit_check(T, T - 40, T - 300)
check("no opening since the last inside sighting → False", v is False and "no door opening since" in why, why)
dg.on_door(True, T - 30, 12)
dg.on_door(False, T - 25)
v, why = dg.exit_check(T, T - 40, T - 300)
check("opening after the last inside sighting → True (episode number kept)", v is True and "door #12" in why, why)
check("… text says how long after the sighting", "+10s from the last inside sighting" in why, why)
v, why = dg.exit_check(T, T - 10, T - 300)
check("opening closed before the last sighting (−tol) → False", v is False, why)
v, why = dg.exit_check(T, T - 28, T - 300)
check("sighting while the door was open (closed after it) → True", v is True, why)
v, why = dg.exit_check(T, T - 22, T - 300)
check("door closed 3 s before the sighting (within LIVE_GATE_TOL_SEC) → True", v is True, why)
v, why = dg.exit_check(T, 0, T - 28)
check("an opening that started before they were known inside does not count", v is False, why)
dg.on_door(True, T - 2, 13)
v, why = dg.exit_check(T, T - 10, T - 300)
check("door open right now → True", v is True and "still open" in why, why)
dg.on_door(True, T - 1, 99)
check("a second 'open' while open is ignored", dg.status(T)['openings'] == 2)
dg.on_door(False, T)
v, why = dg.enter_check(T + 1, T - 4)
check("ENTER: 攝影機3 read, door opened 2 s later → True", v is True and "door #13" in why, why)
for k in range(1, 11):
    dg.heartbeat(T + k, True)
v, why = dg.enter_check(T + 10, T + 8)
check("ENTER: read after the door shut → False", v is False, why)
v, why = dg.enter_check(T, 0)
check("ENTER: no read → not checked", v is None)
dg.heartbeat(T + 2, False, "no frames from 攝影機3")
v, why = dg.exit_check(T + 2, T - 40, T - 300)
check("one door camera out → not checked, says which", v is None and "攝影機3" in why, why)
dg.heartbeat(T + 3, True)
check("back → a new run starts now", dg._health['ok_since'] == T + 3)
v, why = dg.exit_check(T + 4, T - 40, T - 300)
check("… so an older sighting is not checked", v is None, why)
dg._reset_for_tests()
dg.heartbeat(T - 500, True)
dg.heartbeat(T - 496.5, True)
v, why = dg.exit_check(T - 400, T - 498, T - 498)
check("monitor silent > 3 s → not checked", v is None and "no door-monitor sample" in why, why)
dg.heartbeat(T - 399, True)
check("samples again after a gap → a new run", dg._health['ok_since'] == T - 399)

# ═══ B. EXIT, log-only (LIVE_EXIT_NEEDS_DOOR = False) ═════════════════════════════
print("== B. EXIT, log-only ==")
fresh()
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
check("fake door-path EXIT still happens", len(exits('A')) == 1 and not st.person_state['A']['inside'])
check("… EXIT line, then the GATE verdict line",
      LOG[0].startswith("🚪 EXIT  | A | seen in door") and LOG[1].startswith("🚧 GATE  | A | EXIT (door path): would hold"),
      LOG[:2])
check("… followed (watch)", st.person_state['A'].get('gate_exit', {}).get('watch') is True)
adv(30)
st.update_sighting('A', 'A', 'yolo', 0.40)
tick()
then = gate_lines("then:")
check("seen again by 攝影機1 → 'if enforced: no EXIT'",
      len(then) == 1 and "seen again by 攝影機1 +30s → if enforced: no EXIT, still inside" in then[0], then)
check("… watch closed", 'gate_exit' not in st.person_state['A'])

fresh()
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
adv(100)
door(1, 0, n=31)
tick()
then = gate_lines("then:")
check("door opened 100 s later → 'if enforced: EXIT 100s after the old rule's'",
      len(then) == 1 and "door #31" in then[0] and "EXIT 100s after the old rule's" in then[0], then)

fresh()
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
adv(3600)
tick()
then = gate_lines("then:")
check("60 min, no door → 'silent stale EXIT'", len(then) == 1 and "silent stale EXIT" in then[0], then)

fresh()
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
adv(5)
dg.heartbeat(CLOCK[0], False, "no frames from 攝影機2")
tick()
then = gate_lines("then:")
check("monitor down while followed → 'not checked any more … old rule'",
      len(then) == 1 and "not checked any more" in then[0] and "old rule" in then[0], then)

fresh()
st.person_state['B'] = person('B', True, entered_ago=300, seen={1: 40}, door_ago=40)
door(30, 25, n=5)
tick()
check("real exit (door opened after the last sighting) → EXIT + 'ok'",
      len(exits('B')) == 1 and gate_lines("EXIT (door path): ok — door #5"), LOG)
check("… nothing followed", 'gate_exit' not in st.person_state['B'])

fresh(healthy_ago=None)
st.person_state['C'] = person('C', True, entered_ago=300, seen={1: 40}, door_ago=40)
tick()
check("monitor not started → EXIT + 'not checked'",
      len(exits('C')) == 1 and gate_lines("EXIT (door path): not checked — door monitor not ready"), LOG)

fresh()
st.person_state['D'] = person('D', True, entered_ago=300, seen={3: 60}, pending_ago=20)
tick()
check("absence path (所有鏡頭都看不見) gets a verdict too",
      len(exits('D')) == 1 and gate_lines("EXIT (absence): would hold"), LOG)
fresh()
st.person_state['D'] = person('D', True, entered_ago=300, seen={3: 70}, pending_ago=40)
tick()
check("absence timeout path gets a verdict too",
      len(exits('D')) == 1 and gate_lines("EXIT (absence timeout): would hold"), LOG)
fresh()
st.person_state['Z'] = person('Z', True, entered_ago=300, seen={3: 40}, zone_ago=40)
tick()
check("exit-zone path gets a verdict too", len(exits('Z')) == 1 and gate_lines("EXIT (exit-zone path)"), LOG)
check("no errors in part B", not ERRS, ERRS)

# ═══ C. EXIT, enforced ═══════════════════════════════════════════════════════════
print("== C. EXIT, enforced ==")
fresh(exit_flag=True)
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
check("fake door-path EXIT is held: still inside, no notify",
      st.person_state['A']['inside'] and not exits() and not [c for c in CALLS if c[0] == "record_exit"])
held = gate_lines("HELD")
check("… one HELD line", len(held) == 1 and "EXIT (door path): HELD — no door opening since" in held[0], held)
for _ in range(25):
    adv(1)
    tick()
check("25 more ticks (absence path too): still held, still one HELD line",
      st.person_state['A']['inside'] and not exits() and len(gate_lines("HELD")) == 1, gate_lines())
door(1, 0, n=40)
adv(1)
tick()
ok = gate_lines("ok")
check("door opens → EXIT now, 'ok … (held 26s)'",
      len(exits('A')) == 1 and len(ok) == 1 and "door #40" in ok[0] and "(held 26s)" in ok[0], ok)
check("… hold record gone", 'gate_exit' not in st.person_state['A'])

fresh(exit_flag=True)
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40, pending_ago=5)
tick()
adv(10)
st.update_sighting('A', 'A', 1, 0.70, in_door=True)
tick()
then = gate_lines("then:")
check("held, then 攝影機2 sees them → 'seen again … no EXIT, still inside'",
      len(then) == 1 and "seen again by 攝影機2 +10s → no EXIT, still inside" in then[0], then)
check("… the absence path starts over (exit_pending cleared)", st.person_state['A']['exit_pending'] is False)
adv(5)
tick()
check("… just seen: no new hold", len(gate_lines("HELD")) == 1)
adv(20)
tick()
check("… unseen again for 25 s → a new hold (one more HELD line)", len(gate_lines("HELD")) == 2 and not exits())

fresh(exit_flag=True)
st.person_state['B'] = person('B', True, entered_ago=300, seen={1: 40}, door_ago=40)
door(30, 25, n=5)
tick()
check("real exit is not held", len(exits('B')) == 1 and not gate_lines("HELD"))
fresh(exit_flag=True, healthy_ago=None)
st.person_state['C'] = person('C', True, entered_ago=300, seen={1: 40}, door_ago=40)
tick()
check("monitor not started → old rule (EXIT)", len(exits('C')) == 1)
fresh(exit_flag=True, healthy_ago=10)
st.person_state['C'] = person('C', True, entered_ago=300, seen={1: 40}, door_ago=40)
tick()
check("monitor healthy only for 10 s (sighting 40 s ago) → old rule (EXIT)", len(exits('C')) == 1, LOG)
fresh(exit_flag=True)
st.person_state['W'] = person('W', True, entered_ago=20, seen={1: 18}, door_ago=18)
tick()
check("MIN_STAY guard still first: nothing at all", not exits() and not gate_lines())
fresh(exit_flag=True)
st.person_state['Y'] = person('Y', True, entered_ago=300, seen={1: 60, 'yolo': 40}, door_ago=60)
tick()
check("desk veto still first: nothing at all", not exits() and not gate_lines())
check("no errors in part C", not ERRS, ERRS)

# ═══ D. ENTER (G2) ═══════════════════════════════════════════════════════════════
print("== D. ENTER ==")
fresh()
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
check("log-only: cam2 solo ENTER happens", len(enters('E')) == 1 and st.person_state['E']['inside'])
check("… ENTER line, then 'would hold'",
      LOG[0] == "🚪 ENTER | E | cam2 solo" and LOG[1].startswith("🚧 GATE  | E | ENTER (cam2 solo): would hold"), LOG[:2])
adv(2)
door(0, n=8)
tick()
then = gate_lines("then:")
check("door opens 2 s later → 'if enforced: ENTER 2s after the old rule's'",
      len(then) == 1 and "door #8" in then[0] and "ENTER 2s after the old rule's" in then[0], then)

fresh()
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
for _ in range(20):
    adv(3)
    tick()
then = gate_lines("then:")
check("log-only: corridor, no door → the old rule's EXIT ends it: 'never entered'",
      any("ENTER (cam2 solo) then: EXIT by the old rule" in x and "never entered" in x for x in then), then)
check("… that EXIT has its own verdict: not checked (no inside-camera sighting since a 攝影機3-only ENTER)",
      gate_lines("EXIT (absence): not checked — no inside-camera sighting"), gate_lines())
check("… so nothing is followed for it (no 'would hold', no '60 min unseen')",
      not gate_lines("EXIT (absence): would hold") and not gate_lines("min unseen")
      and 'gate_exit' not in st.person_state['E'], gate_lines())

fresh()
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
adv(5)
st.update_sighting('E', 'E', 1, 0.70, in_door=True)
tick()
then = gate_lines("then:")
check("log-only: 攝影機2 then sees them → 'if enforced: ENTER via cam1 solo'",
      len(then) == 1 and "ENTER via cam1 solo (inside camera) 5s after the old rule's" in then[0], then)

fresh(enter_flag=True)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
check("enforced: cam2 solo with no door → no ENTER, one HELD line",
      not enters() and not st.person_state['E']['inside'] and len(gate_lines("ENTER (cam2 solo): HELD")) == 1)
adv(2)
tick()
check("… still held, no second HELD line", not enters() and len(gate_lines("HELD")) == 1)
door(0, n=9)
adv(1)
tick()
ok = gate_lines("ok")
check("… door opens → ENTER, 'ok … (held 3s)'",
      len(enters('E')) == 1 and len(ok) == 1 and "door #9" in ok[0] and "(held 3s)" in ok[0], ok)

fresh(enter_flag=True)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
adv(61)
tick()
then = gate_lines("then:")
check("enforced: 攝影機3 gone for 60 s, no door → 'no ENTER'",
      len(then) == 1 and "no ENTER" in then[0] and not enters(), then)

fresh(enter_flag=True)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
adv(4)
st.update_sighting('E', 'E', 1, 0.70, in_door=True)
tick()
then = gate_lines("then:")
check("enforced: held, then cam1 solo → ENTER (not gated) + 'entered via cam1 solo'",
      len(enters('E')) == 1 and len(then) == 1 and "entered via cam1 solo" in then[0], then)

fresh(enter_flag=True)
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
check("cam1 solo is not gated: ENTER, no GATE line", len(enters('F')) == 1 and not gate_lines())
fresh(enter_flag=True)
st.person_state['G'] = person('G', False, seen={'yolo': 2})
tick()
check("yolo solo is not gated", len(enters('G')) == 1 and not gate_lines())
fresh(enter_flag=True)
st.person_state['H'] = person('H', False, seen={1: 2, 2: 3}, conf={1: 0.40, 2: 0.40})
tick()
check("cam1+cam2 cross is gated", not enters() and gate_lines("ENTER (cam1+cam2 cross): HELD"), LOG)
fresh(enter_flag=True, healthy_ago=None)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
check("monitor not started → old rule (ENTER) + 'not checked'",
      len(enters('E')) == 1 and gate_lines("ENTER (cam2 solo): not checked"), LOG)
check("no errors in part D", not ERRS, ERRS)

# ═══ L. 🧪 LEAVE: 'cam1 solo' ENTER of someone walking out (2026-12-03, log-only) ═══
print("== L. LEAVE (log-only) ==")


def leave_lines(sub=""):
    return [x for x in LOG if x.startswith("🧪 LEAVE") and sub in x]


def follow(secs, step=3):
    for _ in range(int(secs // step)):
        adv(step)
        tick()


fresh()
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
check("cam1 solo, no door opening → ENTER + 'ok — no door opening around the ENTER'",
      len(enters('F')) == 1 and LOG[0] == "🚪 ENTER | F | cam1 solo"
      and leave_lines("ENTER (cam1 solo): ok — no door opening around the ENTER"), LOG)
st.update_sighting('F', 'F', 'yolo', 0.7)
follow(63)
check("… nothing new within 60 s → no 'then' line", not leave_lines("then:"), leave_lines())
# trial 35 (12-03 17:37): 攝影機2 read them walking to the door, door #36 opened, ENTER 4 s after it shut
fresh(exit_flag=True)
door(8, 4, n=36)
st.person_state['W'] = person('W', False, seen={1: 6})
tick()
check("trial 35: door opened 8 s before, last 攝影機2 sighting during it → ENTER still happens (log-only)",
      len(enters('W')) == 1 and st.person_state['W']['inside'])
check("… 'would hold — door #36 … walking out?'",
      leave_lines("ENTER (cam1 solo): would hold — door #36") and leave_lines("walking out?"), leave_lines())
follow(63)
check("… G1 holds the EXIT (as on 12-03); after 60 s: 'if enforced: no ENTER (walked out)'",
      not exits('W') and leave_lines("then: no inside sighting for 60s after the door shut")
      and leave_lines("if enforced: no ENTER (walked out)"), leave_lines())
fresh()
door(8, 4, n=36)
st.person_state['W'] = person('W', False, seen={1: 6})
tick()
follow(63)
check("same with G1 log-only: the old rule EXITs → 'then: EXIT by the old rule … door #36 … would have stopped'",
      len(exits('W')) == 1 and leave_lines("then: EXIT by the old rule") and leave_lines("would have stopped"),
      leave_lines())
fresh()
door(8, 4, n=36)
st.person_state['W'] = person('W', False, seen={1: 6})
tick()
adv(3)
st.update_sighting('W', 'W', 'yolo', 0.7)
tick()
check("would hold, then 攝影機1 sees them after the shut → 'the ENTER was right (if enforced: ENTER 3s late)'",
      leave_lines("then: seen inside") and leave_lines("the ENTER was right (if enforced: ENTER 3s late)"), leave_lines())
fresh()
door(3, n=37)                                          # still open
st.person_state['W'] = person('W', False, seen={1: 1})
tick()
check("door still open at the ENTER → 'would hold — door #37 … still open'",
      leave_lines("would hold — door #37") and leave_lines("still open"), leave_lines())
fresh()
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
adv(10)
door(0, n=38)
adv(4)
dg.on_door(False, CLOCK[0])
follow(63)
check("no door at the ENTER, door #38 10 s later, never seen inside again → the old rule's EXIT line names it",
      leave_lines("then: EXIT by the old rule") and leave_lines("door #38 in between → an ENTER/EXIT pair"), leave_lines())
fresh(healthy_ago=None)
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
check("monitor not started → 'not checked'", leave_lines("ENTER (cam1 solo): not checked"), LOG)
fresh()
st.person_state['G'] = person('G', False, seen={'yolo': 2})
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
check("yolo solo / cam2 solo ENTERs get no LEAVE line", len(enters()) == 2 and not leave_lines(), LOG)
acfg.LIVE_ENTER_LEAVING_LOG = False
fresh()
door(8, 4, n=36)
st.person_state['W'] = person('W', False, seen={1: 6})
tick()
follow(63)
off_calls = list(CALLS)
acfg.LIVE_ENTER_LEAVING_LOG = True
check("flag off → no LEAVE lines", not leave_lines(), LOG)
fresh()
door(8, 4, n=36)
st.person_state['W'] = person('W', False, seen={1: 6})
tick()
follow(63)
check("flag on = the same decisions, DB calls and notifications as flag off (log-only)", CALLS == off_calls,
      (CALLS, off_calls))
_lc = dg.leaving_check
dg.leaving_check = lambda *a: 1 / 0
fresh()
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
dg.leaving_check = _lc
check("a failing check never stops the ENTER (one error logged)",
      len(enters('F')) == 1 and len(ERRS) == 1 and "LEAVE" in ERRS[0], ERRS)
ERRS.clear()
check("no errors in part L", not ERRS, ERRS)

# ═══ E. stale cleanup (state._cleanup_stale_occupants) ═══════════════════════════
print("== E. stale cleanup ==")


def stale_db():
    return [c for c in CALLS if c[0] == "db"]


fresh()
st.person_state['S'] = person('S', True, entered_ago=900, seen={1: 400})
st._cleanup_stale_occupants()
check("log-only: stale EXIT as before + 'would hold … waits until 60 min'",
      stale_db() and gate_lines("EXIT (stale): would hold") and "waits until 60 min" in gate_lines()[0], LOG)
fresh(exit_flag=True)
st.person_state['S'] = person('S', True, entered_ago=900, seen={1: 400})
st._cleanup_stale_occupants()
check("enforced: 400 s unseen, no door → stays inside, no DB row, no line",
      st.person_state['S']['inside'] and not stale_db() and not LOG)
fresh(exit_flag=True, healthy_ago=9000)
st.person_state['S'] = person('S', True, entered_ago=9000, seen={1: 3700})
st._cleanup_stale_occupants()
check("enforced: 61 min unseen → EXIT + 'timeout'",
      not st.person_state['S']['inside'] and stale_db() and gate_lines("EXIT (stale): timeout"), LOG)
fresh(exit_flag=True)
st.person_state['S'] = person('S', True, entered_ago=900, seen={1: 400})
door(300, 295, n=3)
st._cleanup_stale_occupants()
check("enforced: door opened after the last sighting → EXIT + 'ok'",
      stale_db() and gate_lines("EXIT (stale): ok — door #3"), LOG)
fresh(exit_flag=True)
st.person_state['S'] = person('S', True, entered_ago=900, seen={'yolo': 400})
st._cleanup_stale_occupants()
check("desk (last cam 攝影機1) untouched: no EXIT, no gate", st.person_state['S']['inside'] and not LOG)
fresh(exit_flag=True)
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
tick()
adv(3600)
st._cleanup_stale_occupants()
check("enforced: a state-machine hold ends with the 60-min stale EXIT ('then: stale EXIT after the hold')",
      not st.person_state['A']['inside'] and gate_lines("then: stale EXIT after the hold of 3600s"), LOG)
fresh()
st.person_state['E'] = person('E', False, seen={2: 3})
tick()                     # log-only ENTER, followed
st.person_state['E']['last_seen'][2] = CLOCK[0] - 400
st._cleanup_stale_occupants()
check("log-only: stale EXIT ends a followed ENTER ('never entered')",
      gate_lines("ENTER (cam2 solo) then: stale EXIT") and "never entered" in gate_lines("then: stale")[0], LOG)
check("no errors in part E", not ERRS, ERRS)

# ═══ H. G1 measures from "known inside" (2026-11-07) ═════════════════════════════
# Measured from the ENTER time, 97 of 104 ENTERs from 攝影機 3 alone (10-31..11-05, corridor passers-by, no door
# opening at all) got "would hold" → with G1 enforced they would have sat "inside" until the next opening (median
# 49 min); and the opening a real entrant came in through counted as the one they left by.
print("== H. G1 known inside ==")
T = CLOCK[0]
dg._reset_for_tests()
dg._health.update(hb=T, ok_since=T - 3600, why="")
v, why = dg.exit_check(T, T - 40, 0)
check("no inside sighting since an ENTER from 攝影機3 alone → not checked (G2's question)",
      v is None and "no inside-camera sighting" in why, why)
dg.on_door(True, T - 60, 21)
dg.on_door(False, T - 52)
v, why = dg.exit_check(T, T - 50, T - 50)
check("first inside sighting 2 s after the entry opening shut → that opening does not count", v is False, why)
v, why = dg.exit_check(T, T - 50, T - 70)
check("… known inside before it opened → it counts", v is True and "door #21" in why, why)
s = {'gate_in_from': 0.0}
check("note_inside_from: a sighting from before the ENTER is not 'inside'",
      dg.note_inside_from(s, T - 100, T - 90) == 0.0 and s['gate_in_from'] == 0.0)
check("… the first sighting after the ENTER is", dg.note_inside_from(s, T - 80, T - 90) == T - 80)
check("… and it stays the first one", dg.note_inside_from(s, T - 10, T - 90) == T - 80)
check("… one set at the ENTER is kept", dg.note_inside_from({'gate_in_from': T - 95}, T - 10, T - 90) == T - 95)

fresh()
st.person_state['F'] = person('F', False, seen={1: 2})
tick()
check("cam1 solo ENTER: known inside since that 攝影機2 sighting",
      st.person_state['F']['inside'] and st.person_state['F']['gate_in_from'] == CLOCK[0] - 2)
fresh()
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
check("cam2 solo ENTER (攝影機3 alone): not known inside yet", st.person_state['E']['gate_in_from'] == 0.0)

fresh(exit_flag=True)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
for _ in range(20):
    adv(3)
    tick()
check("G1 enforced, corridor passer-by (no inside sighting, no door): EXIT as before, not held",
      len(exits('E')) == 1 and not st.person_state['E']['inside'] and not gate_lines("HELD"), gate_lines())
check("… verdict 'not checked — no inside-camera sighting'",
      gate_lines("EXIT (absence): not checked — no inside-camera sighting"), gate_lines())

fresh(exit_flag=True)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
st.person_state['E']['last_seen'][2] = CLOCK[0] - 400
st._cleanup_stale_occupants()
check("G1 enforced, stale cleanup of a corridor ENTER: EXIT as before ('not checked')",
      not st.person_state['E']['inside'] and stale_db() and gate_lines("EXIT (stale): not checked"), LOG)

fresh()
st.person_state['R'] = person('R', False, seen={2: 1})
tick()                                         # cam2 solo ENTER at t0
t0 = CLOCK[0]
adv(2)
door(0, n=22)                                  # the door opens…
tick()
adv(4)
dg.on_door(False, CLOCK[0])                    # …and shuts
tick()
adv(1)
st.update_sighting('R', 'R', 3, 0.40)          # 攝影機4 sees them inside
tick()
check("real entrant: the first inside sighting after the ENTER (攝影機4) = known inside",
      st.person_state['R']['gate_in_from'] == t0 + 7, st.person_state['R'].get('gate_in_from'))
for _ in range(20):
    adv(3)
    tick()
ex = gate_lines("EXIT (absence)")
check("… sits unseen, the old rule EXITs them; G1 'would hold' — the opening they came in by (#22) does not count",
      len(exits('R')) == 1 and len(ex) == 1 and "would hold" in ex[0] and "#22" not in ex[0], gate_lines())
check("no errors in part H", not ERRS, ERRS)

# ═══ F. a broken gate never stops a decision ═════════════════════════════════════
print("== F. errors ==")
_orig_exit, _orig_enter = dg.exit_check, dg.enter_check


def _boom(*a):
    raise RuntimeError("boom")


dg.exit_check = dg.enter_check = _boom
for flag in (False, True):
    fresh(exit_flag=flag, enter_flag=flag)
    st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
    st.person_state['E'] = person('E', False, seen={2: 3})
    tick()
    st.person_state['S'] = person('S', True, entered_ago=900, seen={1: 400})
    st._cleanup_stale_occupants()
    check(f"gate raising (flags {flag}) → EXIT, ENTER and stale EXIT go ahead, errors logged",
          len(exits('A')) == 1 and len(enters('E')) == 1 and stale_db() and len(ERRS) >= 3, (CALLS, ERRS))
dg.exit_check, dg.enter_check = _orig_exit, _orig_enter

# ═══ G. door_vision → door_gate ══════════════════════════════════════════════════
print("== G. door_vision hooks ==")
try:
    from access_control import door_logic as dl
    for h in list(dl._logger.handlers):
        dl._logger.removeHandler(h)
    from detection import door_vision as dv
    dl._reset_for_tests()
    dg._reset_for_tests()
    dv._monitor.state = 'unknown'
    dv._gate_heartbeat(CLOCK[0])
    check("monitor without references → not healthy", not dg.status(CLOCK[0])['ok']
          and "not learned" in dg.status(CLOCK[0])['why'])
    dv._monitor.state = 'closed'
    dv._monitor.status = {1: 'match', 2: 'match'}
    dv._gate_heartbeat(CLOCK[0])
    check("references + both door cams → healthy", dg.status(CLOCK[0])['ok'])
    dv._monitor.status = {1: 'match', 2: 'nodata'}
    dv._gate_heartbeat(CLOCK[0] + 0.25)
    s = dg.status(CLOCK[0] + 0.25)
    check("攝影機3 no frames → not healthy, says so", not s['ok'] and "攝影機3" in s['why'], s)
    dv._forward('open', (1, 2), "x", CLOCK[0], "-")
    dv._forward('close', (1, 2), "x", CLOCK[0] + 4, "-")
    s = dg.status(CLOCK[0] + 5)
    check("open / close reach the gate with door_logic's episode number",
          s['last'] == [dl.snapshot()['episode'], CLOCK[0], CLOCK[0] + 4], s)
    dv._forward('open', (1, 2), "x", CLOCK[0] + 10, "-")
    dv._forward('stuck', (1, 2), "x", CLOCK[0] + 610, "-")
    check("'stuck' closes the opening in the gate too", dg.status(CLOCK[0] + 611)['last'][2] == CLOCK[0] + 610)
except Exception as e:      # cv2 / camera modules missing on this machine
    print(f"  (skipped: {type(e).__name__}: {e})")

# ═══ K. door_shadow_report reads the GATE lines ══════════════════════════════════
print("== K. report parsing ==")
import contextlib  # noqa: E402
import io  # noqa: E402

import door_shadow_report as rep  # noqa: E402

produced = []
fresh()
st.person_state['A'] = person('A', True, entered_ago=200, seen={1: 40}, door_ago=40)
st.person_state['E'] = person('E', False, seen={2: 3})
tick()
adv(10)
st.update_sighting('A', 'A', 'yolo', 0.40)
st.person_state['E']['last_seen'][2] = CLOCK[0] - 1     # still at the door when it opens
door(0, n=4)
tick()
produced = list(gate_lines())
stamp = datetime.fromtimestamp(CLOCK[0]).strftime("%Y-%m-%d %H:%M:%S")
parsed = [m for m in (rep.GATE.match(f"{stamp} | {x}") for x in produced) if m]
check("every produced GATE line matches the report's pattern", len(parsed) == len(produced) == 4, produced)
rows = [(rep._ts(m.group(1)), m.group(2).strip(), m.group(3), m.group(4), bool(m.group(5)), m.group(6))
        for m in parsed]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rep.gate_report(rows)
out = buf.getvalue()
check("report: EXIT 'would hold 1' and 'seen again → no EXIT 1'",
      "EXIT : 1 verdicts — would hold 1" in out and "seen again → no EXIT 1" in out, out)
check("report: ENTER 'would hold 1', 'door opened later 1', 10 s late",
      "ENTER: 1 verdicts — would hold 1" in out and "door opened later 1" in out and "median 10s" in out, out)

# ═══ J. flags off = the decisions of the code before the gate ════════════════════
print(f"== J. same decisions as {BASELINE} (flags off) ==")


def load_baseline(path, modname):
    src = subprocess.run(["git", "show", f"{BASELINE}:{path}"], capture_output=True, encoding="utf-8").stdout
    if not src:
        return None
    mod = types.ModuleType(modname)
    mod.__package__ = "access_control"
    mod.__file__ = os.path.join(ROOT, path)
    exec(compile(src, f"{BASELINE}:{path}", "exec"), mod.__dict__)
    return mod


def scenarios():
    """Many person states across the ENTER/EXIT branches; ages kept away from the thresholds."""
    ages = (None, 5, 20, 40, 100, 400, 4000)
    out, k = [], 0
    for inside in (False, True):
        for cam in (1, 2, 3, 'yolo'):
            for age in ages[1:]:
                for door_age in (None, 20, 40):
                    for pend in (None, 20, 40):
                        k += 1
                        seen = {cam: age}
                        if k % 3 == 0:
                            seen[3 if cam != 3 else 'yolo'] = age + 15
                        out.append(person(f"p{k}", inside, entered_ago=(100 if k % 2 else 20) if inside else None,
                                          seen=seen, door_ago=door_age if inside else None,
                                          pending_ago=pend if inside else None,
                                          conf={cam: 0.62 if k % 4 else 0.40}))
    return out


def run_ticks(mod, states, n=4):
    LOG.clear(), CALLS.clear(), ERRS.clear()
    st.person_state.clear()
    st.person_state.update(copy.deepcopy(states))
    start = CLOCK[0]
    for _ in range(n):
        tick(mod)
        adv(7)
    CLOCK[0] = start
    final = {ff: {k: (round(v) if isinstance(v, float) else (v is None) if k == 'entered_at' else v)
                  for k, v in s.items() if not k.startswith('gate_') and k not in ('last_seen', 'last_confidence')}
             for ff, s in st.person_state.items()}
    return [c for c in CALLS], [x for x in LOG if not x.startswith(("🚧", "🧪 LEAVE"))], final, list(ERRS)


old_sm = None
try:
    old_sm = load_baseline("access_control/state_machine.py", "access_control._sm_baseline")
except Exception as e:
    print(f"  (skipped: {type(e).__name__}: {e})")
if old_sm is None:
    print("  (skipped: baseline not available)")
else:
    wire(old_sm)
    states = {s['name']: s for s in scenarios()}
    for label, setup in (("monitor not started", lambda: fresh(healthy_ago=None)),
                         ("monitor healthy, no openings", lambda: fresh()),
                         ("monitor healthy, a door opening 30 s ago", lambda: (fresh(), door(30, 25, n=2))),
                         ("flags ON but the monitor not started",
                          lambda: fresh(exit_flag=True, enter_flag=True, healthy_ago=None))):
        setup()
        a = run_ticks(old_sm, states)
        setup()
        b = run_ticks(sm, states)
        diff = next((f"{part}: {x} ≠ {y}" for part, xa, ya in (("calls", a[0], b[0]), ("lines", a[1], b[1]))
                     for x, y in zip(xa + [None] * (len(ya) - len(xa)), ya + [None] * (len(xa) - len(ya)))
                     if x != y), None) or next((f"state {ff}: {a[2][ff]} ≠ {b[2].get(ff)}" for ff in a[2]
                                                if a[2][ff] != b[2].get(ff)), "")
        check(f"{len(states)} people × 4 ticks, {label}: same calls, 🚪 lines and states",
              a == b and not a[3], diff or a[3][:2])
    print(f"    ({len(a[0])} notify / record calls compared in the last run)")
    old_st = load_baseline("access_control/state.py", "access_control._state_baseline")
    if old_st is not None:
        wire_state(old_st)
        old_st.person_state, old_st.person_state_lock = st.person_state, st.person_state_lock
        for label, setup in (("monitor healthy, no openings", lambda: fresh()),
                             ("monitor not started", lambda: fresh(healthy_ago=None))):
            res = []
            for fn in (old_st._cleanup_stale_occupants, st._cleanup_stale_occupants):
                setup()
                st.person_state.update(copy.deepcopy(states))
                fn()
                res.append(([c for c in CALLS], [x for x in LOG if not x.startswith("🚧")],
                            {ff: s['inside'] for ff, s in st.person_state.items()}))
            check(f"stale cleanup, {label}: same EXITs and lines", res[0] == res[1] and res[0][0],
                  (len(res[0][0]), len(res[1][0])))

acfg.LIVE_EXIT_NEEDS_DOOR = acfg.LIVE_ENTER_NEEDS_DOOR = False
time.time = _real_time
print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  ")
sys.exit(1 if FAIL else 0)
