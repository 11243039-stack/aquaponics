"""Tests for the door-logic shadow (access_control/door_logic.py + detection/door_vision.py).
No cameras, no DB, no Telegram; the shadow log handler is removed so nothing is written to the project.
Run: python -X utf8 test_door_shadow.py [--reader]
  --reader also runs the real face model on detection/captures/cam2_20261030_*.jpg (攝影機 3 door frames);
  those files are deleted after CAPTURE_CAM2_KEEP_HOURS, so that part is skipped once they are gone."""
import glob
import os
import sys
import time
from datetime import datetime

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import logging  # noqa: E402

from detection import log_utils as _lu  # noqa: E402

for _lg in (_lu.detailed_logger, _lu.event_logger):   # --smoke used to leave "DOOR SHADOW: started" in detailed_log.txt
    for _h in list(_lg.handlers):
        _lg.removeHandler(_h)
    _lg.addHandler(logging.NullHandler())

from detection import tuning_log as _tl  # noqa: E402

for _h in list(_tl._logger.handlers):               # nor into detection/tuning_log.txt
    _tl._logger.removeHandler(_h)
_tl._logger.addHandler(logging.NullHandler())

from access_control import door_logic as dl  # noqa: E402
from access_control import config as acfg  # noqa: E402
acfg.SHADOW_T_NEEDS_DOOR = False   # the 60-min rule alone here; with a door opening: test_live_rules.py

for h in list(dl._logger.handlers):      # never write test lines into detection/door_shadow_log.txt
    dl._logger.removeHandler(h)
SINK = []
dl.test_sink = SINK

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


def at(hh, mm, ss=0):
    return datetime(2026, 10, 30, hh, mm, ss).timestamp()


def kinds(kind, who=None):
    return [s for s in SINK if s[0] == kind and (who is None or s[1] == who)]


def fresh():
    dl._reset_for_tests()
    SINK.clear()


def read(cam, ts, who="X", ok=True, conf=0.62, fw=60, yaw=5, pitch=0, near=False, track=1, area=0.05,
         first=None):
    dl.on_read(cam, ts, who, who, ok, conf=conf, face_w=fw, yaw=yaw, pitch=pitch, near=near, track=track,
               area=area, track_first_ts=ts if first is None else first)


def seen(cam, ts, tid, area, ident=None):
    dl.on_track_seen(cam, ts, tid, area, ident)


def enter_via_A(who, t):
    """door shut, 攝影機3 then 攝影機4 → immediate ENTER A (the closed door proves 攝影機4 sees inside)"""
    read(2, t, who)
    read(3, t + 4, who)


def notify_of(line):
    return line[2].rsplit("notify ", 1)[-1]


print("== door_logic ==")
t = at(14, 0)
# ── ENTER ──
fresh(); read(2, t); read(3, t + 6)
check("A, door shut: 攝影機3 → 攝影機4 within 15 s → ENTER A at once, notify yes",
      len(kinds("ENTER", "X")) == 1 and "rule A" in kinds("ENTER")[0][2] and notify_of(kinds("ENTER")[0]) == "yes")
fresh(); read(2, t); read(3, t + 20)
check("A: 攝影機4 20 s after 攝影機3 → no ENTER", not kinds("ENTER"))
fresh(); dl.on_door(True, t); read(2, t - 3); read(3, t + 2, track=7)
x_pend = bool(kinds("PENDING")) and not kinds("ENTER")
dl.on_door(False, t + 5); seen(3, t + 5.5, 7, 0.05)          # within settle (1 s) → not yet proof
x_settle = not kinds("ENTER")
seen(3, t + 7, 7, 0.05)
check("A, door open → PENDING; confirmed when the same 攝影機4 track is still in view after the door shut",
      x_pend and x_settle and len(kinds("ENTER")) == 1 and "after the door shut" in kinds("ENTER")[0][2])
# the peek: talks at the open door from outside, never comes in
fresh(); dl.on_door(True, t); read(2, t + 1); read(3, t + 2, track=7, area=0.05); seen(3, t + 3, 7, 0.051)
dl.on_door(False, t + 6); dl.tick(t + 20); x1 = not kinds("ENTER") and not kinds("NOENTER")
dl.tick(t + 27)
check("peek (seen by 攝影機3+4 through the open door, no growth, gone when it shut) → NOENTER, no ENTER",
      x1 and not kinds("ENTER") and len(kinds("NOENTER")) == 1)
# B
fresh(); dl.on_door(True, t); read(3, t + 2, yaw=10, fw=40, track=7, area=0.05, first=t + 1); seen(3, t + 3, 7, 0.07)
check("B, door open: frontal read by a track that started at the opening, box grew ×1.4 → ENTER B",
      len(kinds("ENTER")) == 1 and "rule B" in kinds("ENTER")[0][2] and "walked in" in kinds("ENTER")[0][2])
fresh(); dl.on_door(True, t); dl.on_door(False, t + 4); read(3, t + 8, yaw=10, fw=40, first=t + 1)
check("B, read 4 s after the door shut (grace 10 s) → ENTER B at once", len(kinds("ENTER")) == 1)
fresh(); dl.on_door(True, t); dl.on_door(False, t + 4); read(3, t + 20, yaw=10, fw=40, first=t + 1)
check("B: read 16 s after the door shut → no ENTER (HINT)", not kinds("ENTER") and kinds("HINT"))
fresh(); dl.on_door(True, t); read(3, t + 2, yaw=60, fw=40, first=t + 1)
check("B: yaw 60° → no ENTER, no PENDING", not kinds("ENTER") and not kinds("PENDING"))
fresh(); dl.on_door(True, t); read(3, t + 2, yaw=5, fw=20, first=t + 1)
check("B: face 20 px (< 28) → no ENTER", not kinds("ENTER") and not kinds("PENDING"))
fresh(); dl.on_door(True, t); read(3, t + 2, yaw=5, fw=40, first=t - 60)
check("B: track was already in 攝影機4 view a minute before the door opened → no ENTER",
      not kinds("ENTER") and not kinds("PENDING") and "already in" in kinds("HINT")[0][2])
fresh(); read(3, t)
check("攝影機4 read, no door opening, no 攝影機3 → no ENTER (HINT)", not kinds("ENTER") and kinds("HINT"))
fresh(); read(2, t); dl.tick(t + 30)
check("攝影機3 alone (corridor passer-by) → nothing", not kinds("ENTER") and not kinds("PENDING"))
# 攝影機 3 frontal-only (user rule 2026-10-31)
fresh(); read(2, t, yaw=60); read(3, t + 6)
check("攝影機3 side-on (yaw 60°) → logged 'side — ignored', then 攝影機4 → no ENTER A",
      not kinds("ENTER") and "side — ignored" in kinds("READ")[0][2])
fresh(); read(2, t, pitch=-50); read(3, t + 6)
check("攝影機3 looking down (pitch −50°) → ignored, no ENTER A", not kinds("ENTER"))
fresh(); read(2, t, yaw=None, pitch=None); read(3, t + 6)
check("攝影機3 read without head pose (can't tell) → ignored, no ENTER A", not kinds("ENTER"))
fresh(); read(2, t, yaw=-30, pitch=20); read(3, t + 6)
check("攝影機3 yaw −30° pitch 20° (within 35°) → ENTER A", len(kinds("ENTER")) == 1 and "rule A" in kinds("ENTER")[0][2])
fresh(); read(2, t, yaw=70); read(2, t + 2, yaw=8); read(3, t + 6)
check("side-on read then a frontal one → the frontal one makes ENTER A", len(kinds("ENTER")) == 1)
fresh(); dl.on_door(True, t); read(3, t + 1, track=7, first=t - 60); read(2, t + 2, yaw=60)
check("攝影機4 read then side-on 攝影機3 within 3 s → no PENDING A (order tolerance needs a frontal read)",
      not kinds("PENDING") and not kinds("ENTER"))
fresh(); read(1, t, near=True)
check("攝影機2 read with the door shut → silent CORRECT (notify no), never an ENTER",
      not kinds("ENTER") and len(kinds("CORRECT")) == 1 and notify_of(kinds("CORRECT")[0]).startswith("no")
      and "攝影機2 read" in kinds("CORRECT")[0][2])
# the real 2026-10-31 16:52 exit after a restart (shadow did not know X was inside)
T52 = at(16, 52, 26)
fresh(); read(1, T52, conf=0.60, fw=79, near=True, track=1); read(1, T52 + 1, conf=0.74, fw=172, near=True, track=1)
dl.on_door(True, T52 + 4); dl.on_door(False, T52 + 9); dl.tick(T52 + 9 + 14); x1 = not kinds("EXIT"); dl.tick(T52 + 9 + 16)
check("replay 10-31 16:52: 攝影機2 near reads (door shut) → CORRECT, door opens → EXIT D, notify yes",
      x1 and len(kinds("CORRECT")) == 1 and len(kinds("EXIT")) == 1 and "rule D" in kinds("EXIT")[0][2]
      and notify_of(kinds("EXIT")[0]) == "yes", str(kinds("EXIT")))
fresh(); read(1, T52, near=True, track=1); dl.on_door(True, T52 + 4)
check("…one near read is enough: the CORRECT read itself starts the EXIT check", len(kinds("CAND")) == 1)
# 攝影機 2 CORRECT needs a frontal face (2026-11-01: 12:43:28 corrected on yaw −56, 51 px)
fresh(); read(1, t, conf=0.63, fw=51, yaw=-56, pitch=-7, track=14); read(1, t + 2, yaw=-50, track=14)
check("攝影機2 side-on read (yaw −56°) with the door shut → no CORRECT, one HINT for the track",
      not kinds("CORRECT") and len(kinds("HINT")) == 1 and "side-on" in kinds("HINT")[0][2])
fresh(); read(1, t, yaw=None, pitch=None)
check("攝影機2 read without head pose → no CORRECT", not kinds("CORRECT"))
fresh(); read(1, t, yaw=-56, track=14); read(1, t + 3, yaw=29, fw=194, near=True, track=16)
check("side-on read, then a frontal one by another track → CORRECT from the frontal read",
      len(kinds("CORRECT")) == 1 and kinds("CORRECT")[0][2].startswith("rule CORRECT: 攝影機2 read (0.62)"))
fresh(); enter_via_A("X", t); read(1, t + 100, yaw=-56); dl.tick(t + 100 + 3590)
check("…a side-on 攝影機2 read of someone already inside still counts as inside evidence",
      not kinds("EXIT") and not kinds("HINT"))
fresh(); dl.on_door(True, t); read(1, t + 1)
x1 = not kinds("CORRECT")
dl.on_door(False, t + 3); read(1, t + 3.5)
check("攝影機2 read while the door is open, or < 1 s after it shut → no CORRECT (may see outside)",
      x1 and not kinds("CORRECT"))
# a wrong match at 攝影機2: its own track keeps naming X → no evidence → EXIT T silent
fresh(); read(1, t, track=5)
for k in range(1, 30):
    seen(1, t + k * 2, 5, 0.1, ident="X")
dl.tick(t + 58 + 3601)
check("攝影機2 CORRECT + only that same track afterwards → EXIT T after 60 min, notify no (maybe a wrong match)",
      len(kinds("EXIT")) == 1 and notify_of(kinds("EXIT")[0]).startswith("no"), str(kinds("EXIT")))
fresh(); read(1, t, track=5); read(1, t + 30, track=6); dl.tick(t + 30 + 3601)
check("…but a read by another 攝影機2 track = real evidence → EXIT T notify yes",
      len(kinds("EXIT")) == 1 and notify_of(kinds("EXIT")[0]) == "yes", str(kinds("EXIT")))
fresh(); read(1, t, track=5); seen(3, t + 30, 9, 0.1, ident="X"); dl.tick(t + 30 + 3601)
check("…and so does an identified 攝影機4 track", len(kinds("EXIT")) == 1 and notify_of(kinds("EXIT")[0]) == "yes")
fresh(); read('yolo', t)
check("攝影機1 read while outside → CORRECT, notify no",
      len(kinds("CORRECT")) == 1 and not kinds("ENTER") and notify_of(kinds("CORRECT")[0]).startswith("no"))
fresh(); dl.on_door(True, t); read(2, t + 1); read(3, t + 2, track=7); read('yolo', t + 4)
check("PENDING + 攝影機1 read → the pending ENTER A is confirmed (not a silent CORRECT)",
      len(kinds("ENTER")) == 1 and not kinds("CORRECT"))
# ── EXIT D ──
def exit_setup():
    fresh(); enter_via_A("X", t)
    read(1, t + 100, near=True); dl.on_door(True, t + 103); dl.on_door(False, t + 108)


exit_setup(); dl.tick(t + 122); x1 = not kinds("EXIT"); dl.tick(t + 124)
check("D: near read → door → 15 s unseen after it shut → EXIT D, notify yes",
      x1 and len(kinds("EXIT")) == 1 and "rule D" in kinds("EXIT")[0][2] and notify_of(kinds("EXIT")[0]) == "yes")
fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.on_door(True, t + 103)
read(3, t + 105)                                     # turns round in the doorway while the door is open
dl.on_door(False, t + 108); dl.tick(t + 124)
check("D: 攝影機4 read WHILE the door is open (turned round in the doorway) → does not cancel → EXIT",
      len(kinds("EXIT")) == 1 and not kinds("CANCEL"))
exit_setup(); read(3, t + 112); dl.tick(t + 130)
check("D: 攝影機4 read after the door shut → CANCEL, no EXIT", not kinds("EXIT") and kinds("CANCEL"))
exit_setup(); seen(1, t + 111, 4, 0.3, ident="X"); dl.tick(t + 130)
check("D: 攝影機2 track identified as X still in view after the door shut → CANCEL", not kinds("EXIT") and kinds("CANCEL"))
fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.on_door(True, t + 103)
dl.on_presence('yolo', t + 107, "X"); dl.on_door(False, t + 110); dl.tick(t + 130)
check("D: 攝影機1 still tracks X while the door is open → CANCEL", not kinds("EXIT") and kinds("CANCEL"))
exit_setup(); read(1, t + 112); dl.tick(t + 130)
check("D: 攝影機2 read after the door shut → CANCEL", not kinds("EXIT") and kinds("CANCEL"))
fresh(); enter_via_A("X", t); read(1, t + 100, near=False); dl.on_door(True, t + 103); dl.on_door(False, t + 108)
dl.tick(t + 140)
check("D: far (not near) 攝影機2 read + door → no candidate, no EXIT", not kinds("CAND") and not kinds("EXIT"))
fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.on_door(True, t + 120); dl.on_door(False, t + 125)
dl.tick(t + 160)
check("D: near read 20 s before the door (window 15 s) → no EXIT", not kinds("EXIT"))
fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.tick(t + 200)
check("D: near read but the door never opens → no EXIT", not kinds("EXIT"))
fresh(); enter_via_A("X", t); dl.on_door(True, t + 100); read(1, t + 101.5, near=True); dl.on_door(False, t + 106)
dl.tick(t + 122)
check("D: near read 1.5 s after the door opened (frame latency) → EXIT D", len(kinds("EXIT")) == 1)
fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.on_door(True, t + 102); dl.tick(t + 170)
x1 = not kinds("EXIT"); dl.tick(t + 178)
check("D: door propped open → EXIT after open + 60 + 15 s", x1 and len(kinds("EXIT")) == 1)
fresh(); enter_via_A("X", t); enter_via_A("Y", t + 1)
read(1, t + 100, "X", near=True); read(1, t + 101, "Y", near=True)
dl.on_door(True, t + 103); dl.on_door(False, t + 109); dl.tick(t + 125)
check("D: two people leave together → two EXITs", len(kinds("EXIT")) == 2)
# ── EXIT D 攝影機 3 check (2026-11-03): someone right outside when the door shuts (exit_setup shuts at t + 108) ──
def outside(ts, tids=()):
    dl.on_outside_frame(ts, [(x, None) for x in tids])


exit_setup(); outside(t + 107.5, [5]); outside(t + 109, [5]); dl.tick(t + 124)
check("D + 攝影機3 sees someone outside at the shut → EXIT D, 'check yes'",
      len(kinds("EXIT")) == 1 and "攝影機3 check yes" in kinds("EXIT")[0][2], str(kinds("EXIT")))
exit_setup(); outside(t + 109); outside(t + 110); dl.tick(t + 124)
check("D + empty corridor after the shut, flag off → EXIT D as before, logged 'would block'",
      len(kinds("EXIT")) == 1 and "would block" in kinds("EXIT")[0][2], str(kinds("EXIT")))
_needs = acfg.SHADOW_EXIT_NEEDS_CAM3
acfg.SHADOW_EXIT_NEEDS_CAM3 = True
try:
    exit_setup(); outside(t + 109); outside(t + 110); dl.tick(t + 124)
    check("D, flag on + empty corridor → CANCEL, no EXIT, X still inside",
          not kinds("EXIT") and kinds("CANCEL") and dl.snapshot()['inside'] == ["X"], str(SINK[-2:]))
    exit_setup(); outside(t + 105, [5]); outside(t + 109); dl.tick(t + 124)
    check("D, flag on: the only person on 攝影機3 was 3 s before the shut (like an entrant) → no EXIT",
          not kinds("EXIT"))
    exit_setup(); outside(t + 107.5, [5]); outside(t + 109, [5]); dl.tick(t + 124)
    check("D, flag on + someone outside → EXIT D", len(kinds("EXIT")) == 1)
    exit_setup(); dl.tick(t + 124)
    check("D, flag on + no 攝影機3 frame after the shut (camera off) → not checked, EXIT D",
          len(kinds("EXIT")) == 1 and "not checked" in kinds("EXIT")[0][2], str(kinds("EXIT")))
    fresh(); enter_via_A("X", t); read(1, t + 100, near=True); dl.on_door(True, t + 102); outside(t + 150)
    dl.tick(t + 178)
    check("D, flag on + door propped open → not checked, EXIT D",
          len(kinds("EXIT")) == 1 and "door still open" in kinds("EXIT")[0][2], str(kinds("EXIT")))
finally:
    acfg.SHADOW_EXIT_NEEDS_CAM3 = _needs
# ── EXIT T / N ──
fresh(); enter_via_A("X", t); dl.tick(t + 4 + 3590); x1 = not kinds("EXIT"); dl.tick(t + 4 + 3601)
check("T: 60 min without an inside sighting → EXIT T, notify yes",
      x1 and len(kinds("EXIT")) == 1 and "rule T" in kinds("EXIT")[0][2] and notify_of(kinds("EXIT")[0]) == "yes")
fresh(); read('yolo', t); dl.tick(t + 3601)
check("T after a lone 攝影機1 CORRECT (maybe a wrong match) → EXIT T, notify no",
      len(kinds("EXIT")) == 1 and notify_of(kinds("EXIT")[0]).startswith("no"))
fresh(); enter_via_A("X", t)
for k in range(1, 6):
    seen(3, t + k * 1200, 9, 0.1, ident="X")
    dl.tick(t + k * 1200 + 1)
check("T: identified 攝影機4 track every 20 min → no EXIT T in 100 min", not kinds("EXIT"))
fresh(); enter_via_A("X", t)
for k in range(1, 6):
    read(2, t + k * 1200)                              # seen OUTSIDE by 攝影機3 — no proof of being inside
    dl.tick(t + k * 1200 + 1)
check("T: only 攝影機3 (outside) sightings do NOT keep someone inside → EXIT T", len(kinds("EXIT")) == 1)
fresh(); t2 = at(2, 40); dl._night_done[0] = "2026-10-29"
read(2, t2, "Y"); read(3, t2 + 3, "Y")
dl.tick(at(2, 59)); x1 = not kinds("EXIT"); dl.tick(at(3, 0, 30)); dl.tick(at(3, 10))
check("N: 03:00 night close exactly once, notify no",
      x1 and len(kinds("EXIT", "Y")) == 1 and "rule N" in kinds("EXIT")[0][2] and notify_of(kinds("EXIT")[0]).startswith("no"))
# ── EXIT O (2026-12-03): frontal 攝影機3 read of someone inside, door shut, after an opening since last seen inside ──
def o_setup():
    fresh(); enter_via_A("X", t)                       # inside since t + 4
    read(1, t + 100, near=False)                       # last seen inside (far 攝影機2 read → no EXIT D candidate)
    dl.on_door(True, t + 103); dl.on_door(False, t + 108)


o_setup(); read(2, t + 109, track=21)
check("O: inside → door opening → 攝影機3 frontal read after the shut → EXIT O, notify yes, out of the room",
      len(kinds("EXIT")) == 1 and "rule O" in kinds("EXIT")[0][2] and notify_of(kinds("EXIT")[0]) == "yes"
      and "last seen inside" in kinds("EXIT")[0][2] and dl.snapshot()['inside'] == [], str(kinds("EXIT")))
read(2, t + 200, track=22); read(3, t + 204)
check("O: …comes back later (攝影機3 → 攝影機4) → ENTER A again (before: still 'inside', no ENTER)",
      len(kinds("ENTER")) == 2 and dl.snapshot()['inside'] == ["X"])
fresh(); enter_via_A("X", t); read(2, t + 300)
check("O: no door opening since they came in → HINT 'no EXIT O' (wrong match / classroom door), stays inside",
      not kinds("EXIT") and "no EXIT O: no door opening" in kinds("HINT")[-1][2] and dl.snapshot()['inside'] == ["X"])
o_setup(); read(3, t + 112); read(2, t + 120)
check("O: seen inside (攝影機4) after the opening, then a 攝影機3 read → no EXIT O (HINT)",
      not kinds("EXIT") and "no EXIT O" in kinds("HINT")[-1][2])
o_setup(); dl.on_presence('yolo', t + 115, "X"); read(2, t + 120)
check("O: 攝影機1 still tracks them after the opening → no EXIT O", not kinds("EXIT"))
o_setup(); read(2, t + 107.5)
check("O: frame from before the monitor said 'shut' (reader lag) → no EXIT O, HINT says why",
      not kinds("EXIT") and "frame from before the door counted as shut" in kinds("HINT")[-1][2])
o_setup(); read(2, t + 109, yaw=60)
check("O: side-on 攝影機3 read → ignored, no EXIT O", not kinds("EXIT") and not kinds("HINT"))
o_setup(); dl.on_door(True, t + 150); read(2, t + 151)
check("O: 攝影機3 read while the door is open → nothing (the leaf is turned)", not kinds("EXIT") and not kinds("HINT"))
o_setup(); read(1, t + 104.5, near=True)                # a 攝影機2 read during the opening is not inside proof
read(2, t + 110)
check("O: a 攝影機2 read DURING the opening does not count as 'seen inside' → EXIT O",
      len(kinds("EXIT")) == 1 and "rule O" in kinds("EXIT")[0][2], str(kinds("EXIT")))
_o = acfg.SHADOW_EXIT_CAM3_READ
acfg.SHADOW_EXIT_CAM3_READ = False
try:
    o_setup(); read(2, t + 109)
    check("O, flag off → HINT 'would EXIT O', X stays inside",
          not kinds("EXIT") and "would EXIT O (SHADOW_EXIT_CAM3_READ off)" in kinds("HINT")[-1][2]
          and dl.snapshot()['inside'] == ["X"])
finally:
    acfg.SHADOW_EXIT_CAM3_READ = _o
# ── the Std001 flapping case ──
fresh(); t3 = at(18, 0)
for k in range(120):                       # 10 min: 攝影機2 far reads every 5 s, others open the door now and then
    read(1, t3 + k * 5, "Std001", near=False, fw=30)
    if k % 30 == 10:
        dl.on_door(True, t3 + k * 5 + 1); dl.on_door(False, t3 + k * 5 + 6)
    dl.tick(t3 + k * 5 + 2)
check("flap case (攝影機2 far reads + doors) → one silent CORRECT (door shut), no ENTER, no EXIT",
      not kinds("ENTER") and not kinds("EXIT") and len(kinds("CORRECT")) == 1
      and notify_of(kinds("CORRECT")[0]).startswith("no"))
read('yolo', t3 + 700, "Std001")
for k in range(120):
    read(1, t3 + 705 + k * 5, "Std001", near=False, fw=30)
    if k % 30 == 10:
        dl.on_door(True, t3 + 705 + k * 5 + 1); dl.on_door(False, t3 + 705 + k * 5 + 6)
    dl.tick(t3 + 705 + k * 5 + 2)
check("…plus 攝影機1 reads → still inside, no second CORRECT, 0 EXIT", len(kinds("CORRECT")) == 1 and not kinds("EXIT"))
# ── EPISODE ──
fresh(); t4 = at(15, 0)
dl.on_door(True, t4); read(2, t4 - 3, "Z"); read(3, t4 + 3, "Z", track=11)
for tid, ident, faces, direction in [(11, "Z", 2, 'in'), (12, None, 1, 'in'), (13, None, 0, 'in'), (14, None, 0, 'still')]:
    dl.on_track_end(3, {'tid': tid, 'first_ts': t4 + 1, 'last_ts': t4 + 6, 'obs': 5, 'first_area': .05,
                        'last_area': .2, 'max_area': .2, 'reads': [], 'faces': faces, 'ident': ident,
                        'near': False, 'direction': direction})
dl.on_track_end(2, {'tid': 9, 'first_ts': t4 - 8, 'last_ts': t4 - 1, 'obs': 6, 'first_area': .05, 'last_area': .3,
                    'max_area': .3, 'reads': [], 'faces': 2, 'ident': "Z", 'near': False, 'direction': 'in'})
dl.on_door(False, t4 + 6); outside(t4 + 7); seen(3, t4 + 8, 11, 0.2, ident="Z"); dl.tick(t4 + 20)
x1 = not kinds("EPISODE"); dl.tick(t4 + 27)
ep = kinds("EPISODE")
check("EPISODE line 20 s after the door shut", x1 and len(ep) == 1, str(ep))
if ep:
    d = ep[0][2]
    check("EPISODE counts 攝影機4 in: 3 [Z, unknown face ×1, no face ×1]",
          "攝影機4 in: 3 [Z, unknown face ×1, no face ×1]" in d, d)
    check("EPISODE lists Z outside at the door and the confirmed ENTER", "(攝影機3): Z" in d and "ENTER Z (A)" in d, d)
    check("EPISODE: after an entry the corridor is empty → '攝影機3 after shut: no', decisions still last",
          "攝影機3 after shut: no (nobody outside" in d and d.rsplit(" | ", 1)[-1].startswith("decisions:"), d)
check("no GUEST line when no 攝影機4 track has stranger-face data (old-style summaries)", not kinds("GUEST"))

# ── GUEST (2026-11-05): strangers among the 攝影機 4 "in" tracks of a door opening ──
rng_g = np.random.default_rng(7)


def unit(v):
    return v / np.linalg.norm(v)


FACE_A, FACE_B, FACE_C = (unit(rng_g.normal(size=512)) for _ in range(3))


def other_read(f, k=0.3):
    """the same person's face in another track (random 512-d noise is ~orthogonal → similarity ≈ 0.96)"""
    return unit(f + k * unit(rng_g.normal(size=512)))


PHOTOS, NOTES, STORE = [], [], []
dl.photo_saver = lambda name, jpg: PHOTOS.append((name, jpg)) or f"guest/{name}"
dl.notify_fn = lambda text, photo: NOTES.append((text, photo))
dl.guest_store = STORE.append


def g_track(tid, t0, ident=None, face=None, max_sim=0.2, n=3, fw=90, direction='in', span=(1, 6), live=False, cam=3):
    guest = None if face is None else {'n': n, 'emb': face, 'max_sim': max_sim, 'closest': 'std2', 'fw': fw,
                                       'photo': b'jpg%d' % tid}
    s = {'tid': tid, 'first_ts': t0 + span[0], 'last_ts': t0 + span[1], 'obs': 5, 'first_area': .05,
         'last_area': .2, 'max_area': .2, 'reads': [], 'faces': 0 if face is None and not ident else 3,
         'ident': ident, 'near': False, 'direction': direction, 'guest': guest}
    if live:
        return s
    dl.on_track_end(cam, s)


def opening(t0, tracks, out_frames=None):
    """door open at t0, the 攝影機 4 tracks end, shut at t0 + 6, EPISODE (+ GUEST) 21 s later → GUEST lines.
    out_frames: 攝影機 3 frames after the shut, [(seconds after t0, [track ids]), …] (guest exit check)"""
    SINK.clear()
    dl.on_door(True, t0)
    for tr in tracks:
        g_track(t0=t0, **tr)
    dl.on_door(False, t0 + 6)
    for dt, tids in (out_frames or []):
        outside(t0 + dt, tids)
    dl.tick(t0 + 27)
    return [s[2] for s in kinds("GUEST")]


def stamp(ts):
    return datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")


def guests_fresh():
    fresh(); PHOTOS.clear(); NOTES.clear(); STORE.clear()
    dl._night_done[0] = "2026-10-30"   # that day's 03:00 close already ran (else the first tick closes everyone)


LEFT = [(6.5, [7]), (8, [7])]          # someone right outside after the shut
EMPTY = [(7, []), (9, [])]             # corridor empty after the shut

# 訪客: came in with a member (work hours → recorded, no Telegram)
guests_fresh()
g = opening(at(14, 0), [dict(tid=21, ident="std002"), dict(tid=22, face=FACE_A, fw=90, span=(1, 3)),
                        dict(tid=23, face=other_read(FACE_A), fw=120, span=(4, 6)), dict(tid=24)])
check("GUEST: member + a stranger seen as 2 tracks + a no-face track → 1 line, 1 person, 訪客 with the member",
      len(g) == 1 and g[0].startswith("came in with std002: 1 person (2 stranger tracks, at most 1 at once) — "
                                      "person-1 new → 訪客 (guest) (2 tracks, 6 clear faces, best 120px"), str(g))
check("GUEST: one photo for the new person — the clearest face (120 px track), path in the line",
      PHOTOS == [(stamp(at(14, 0)) + "_person-1.jpg", b'jpg23')] and g and "photo guest/" in g[0], str(PHOTOS))
check("GUEST: 訪客 in work hours → recorded, no Telegram (notify no)",
      g and "no clear face ×1" in g[0] and g[0].endswith("notify no (訪客, 08:00–17:00)") and not NOTES, str(g))
gt = dl.guests_today()
check("web list: 1 row — 訪客, in 14:00:00, still inside, with std002, photo file name",
      len(gt) == 1 and gt[0]['label'] == "guest" and gt[0]['in'] == "14:00:00" and gt[0]['out'] is None
      and gt[0]['inside'] and gt[0]['with'] == ["std002"] and gt[0]['photo'] == stamp(at(14, 0)) + "_person-1.jpg",
      str(gt))
check("guests stored after the change (restart-proof)", STORE and len(STORE[-1]['visits']) == 1, str(STORE[-1:]))
g = opening(at(14, 30), [dict(tid=31, face=other_read(FACE_A))])
check("GUEST: the same face at a later opening while still inside → 'again', no new row, no photo, notify no",
      len(g) == 1 and "person-1 again, still inside since 14:00:00" in g[0] and g[0].endswith("notify no (nobody new)")
      and len(dl.guests_today()) == 1 and len(PHOTOS) == 1, str(g))

# 陌生人: nobody came in with them and no member inside → Telegram at once; exit time; back again
guests_fresh()
g = opening(at(15, 0), [dict(tid=41, face=FACE_B)])
check("GUEST: stranger alone, no member inside → 陌生人, notify yes",
      len(g) == 1 and g[0].startswith("no member came in with them or was inside: 1 person (1 stranger track, at "
                                      "most 1 at once) — person-1 new → 陌生人 (stranger)")
      and g[0].endswith("notify yes (陌生人)"), str(g))
check("Telegram: '發現陌生人' with time and photo",
      NOTES == [("⚠️ 發現陌生人進入實驗室！\n🕐 15:00:00\n沒有成員同行，室內也沒有成員",
                 f"guest/{stamp(at(15, 0))}_person-1.jpg")], str(NOTES))
g = opening(at(15, 5), [dict(tid=42, direction='out')], out_frames=LEFT)
out = [s[2] for s in kinds("GUESTOUT")]
gt = dl.guests_today()
check("guest exit: unidentified 攝影機4 track walks out + someone outside after the shut → out at the opening",
      len(out) == 1 and out[0].startswith("stranger out 15:05:00 — rule door") and gt[0]['out'] == "15:05:00"
      and not gt[0]['out_est'] and not gt[0]['inside'], str(out) + str(gt))
g = opening(at(15, 8), [dict(tid=43, face=other_read(FACE_B))])
check("the same stranger back 3 min later → new row 'back', no second Telegram within 10 min",
      len(g) == 1 and "person-1 back → 陌生人" in g[0] and g[0].endswith("notify no (told within 10 min)")
      and len(NOTES) == 1 and len(dl.guests_today()) == 2 and dl.guests_today()[0]['in'] == "15:08:00", str(g))

# 訪客 because a member is already inside (shadow, or the live system)
guests_fresh(); enter_via_A("Z", at(9, 0))
g = opening(at(9, 10), [dict(tid=51, face=FACE_C)])
check("GUEST: stranger alone but Z inside (shadow) → 訪客, 'Z inside', no Telegram in work hours",
      len(g) == 1 and g[0].startswith("Z inside: ") and "→ 訪客 (guest)" in g[0] and not NOTES, str(g))
guests_fresh(); dl.live_inside_fn = lambda: ["std2"]
g = opening(at(20, 0), [dict(tid=52, face=FACE_C)])
dl.live_inside_fn = None
check("GUEST: stranger alone, live system has std2 inside, 20:00 → 訪客 + Telegram (outside 08:00–17:00)",
      len(g) == 1 and "→ 訪客 (guest)" in g[0] and g[0].endswith("notify yes (訪客 outside 08:00–17:00)")
      and NOTES and NOTES[0][0] == "👤 訪客進入實驗室\n🕐 20:00:00\n👥 std2 在室內", str(g) + str(NOTES))
guests_fresh()
g = opening(at(18, 0), [dict(tid=53, ident="std002"), dict(tid=54, face=FACE_C)])
check("GUEST: 18:00 with a member → 訪客 + Telegram '與 std002'",
      len(g) == 1 and g[0].endswith("notify yes (訪客 outside 08:00–17:00)")
      and NOTES and NOTES[0][0] == "👤 訪客進入實驗室\n🕐 18:00:00\n👥 與 std002", str(NOTES))
dl.display_name_fn = lambda f: {"std002": "jiabao", "std2": "TT"}.get(f, f)    # SHOW_DISPLAY_NAMES (2026-11-06)
guests_fresh(); dl.live_inside_fn = lambda: ["std2"]
g = opening(at(20, 0), [dict(tid=56, ident="std002"), dict(tid=57, face=FACE_C)])
dl.live_inside_fn = None
check("display names: Telegram '與 jiabao', web 'with' = ['jiabao'], the GUEST log line keeps the folder",
      NOTES and NOTES[0][0] == "👤 訪客進入實驗室\n🕐 20:00:00\n👥 與 jiabao"
      and dl.guests_today()[0]['with'] == ["jiabao"] and g and g[0].startswith("came in with std002"),
      str(NOTES) + str(g))
guests_fresh(); dl.live_inside_fn = lambda: ["std2", "std002"]
opening(at(21, 0), [dict(tid=58, face=FACE_C)])
dl.live_inside_fn = None
check("display names: 'jiabao、TT 在室內' when they were already inside",
      NOTES and NOTES[0][0].endswith("👥 jiabao、TT 在室內"), str(NOTES))
dl.display_name_fn = None
_notify = acfg.SHADOW_GUEST_NOTIFY
acfg.SHADOW_GUEST_NOTIFY = False
guests_fresh(); g = opening(at(15, 0), [dict(tid=55, face=FACE_B)])
acfg.SHADOW_GUEST_NOTIFY = _notify
check("SHADOW_GUEST_NOTIFY = False → 'would (off: 陌生人)', nothing sent",
      g and g[0].endswith("notify would (off: 陌生人)") and not NOTES, str(g))

# exits
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
opening(at(14, 20), [dict(tid=63, direction='out')], out_frames=EMPTY)
check("guest exit blocked: someone walked toward the door but nobody was outside after the shut → still inside",
      not kinds("GUESTOUT") and len(kinds("GUESTHINT")) == 1 and dl.guests_today()[0]['inside'], str(SINK[-3:]))
dl.tick(at(15, 0, 26)); x_early = not kinds("GUESTOUT")
dl.tick(at(15, 0, 28))
out = [s[2] for s in kinds("GUESTOUT")]
check("guest exit T: no stranger face inside for 60 min → out ≈ last seen (an estimate)",
      x_early and len(out) == 1 and out[0].startswith("guest out ≈14:00:27 — rule T")
      and dl.guests_today()[0]['out'] == "14:00:27" and dl.guests_today()[0]['out_est'], str(out))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
dl.on_stranger_seen(3, at(14, 30), other_read(FACE_A))
dl.tick(at(15, 0, 30)); x_kept = not kinds("GUESTOUT")
dl.tick(at(15, 30, 1))
out = [s[2] for s in kinds("GUESTOUT")]
check("a clear stranger face inside (攝影機4, door shut) keeps the guest in; T counts from that sighting",
      x_kept and len(out) == 1 and out[0].startswith("guest out ≈14:30:00 — rule T"), str(out))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
opening(at(14, 10), [dict(tid=64, direction='out')], out_frames=LEFT)
x_out = not dl.guests_today()[0]['inside']
dl.on_stranger_seen(3, at(14, 12), other_read(FACE_A))
check("GUESTBACK: 'out' by the door rule, then the same face inside 2 min later → still inside",
      x_out and len(kinds("GUESTBACK")) == 1 and dl.guests_today()[0]['inside'], str(kinds("GUESTBACK")))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
opening(at(14, 10), [dict(tid=64, direction='out')], out_frames=LEFT)
dl.on_stranger_seen(3, at(14, 12), FACE_B)
check("GUESTBACK: a stranger face that matches nobody right after the only guest 'left' → that guest is inside",
      len(kinds("GUESTBACK")) == 1 and "matches no face group" in kinds("GUESTBACK")[0][2]
      and dl.guests_today()[0]['inside'], str(kinds("GUESTBACK")))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
dl.tick(at(15, 0, 30)); x_out = kinds("GUESTOUT")
dl.on_stranger_seen(3, at(15, 5), other_read(FACE_A))
check("GUESTBACK after rule T: same face inside 5 min after the 60-min exit was decided → still inside "
      "(window counts from the decision, not from the estimated out time an hour earlier)",
      x_out and len(kinds("GUESTBACK")) == 1 and dl.guests_today()[0]['inside'], str(SINK[-3:]))


def opening_seen_early(t0, tracks, face, out_frames=None):
    """like opening(), but a clear stranger face is seen inside 4 s after the shut, before the summary"""
    SINK.clear()
    dl.on_door(True, t0)
    for tr in tracks:
        g_track(t0=t0, **tr)
    dl.on_door(False, t0 + 6)
    for dt, tids in (out_frames or []):
        outside(t0 + dt, tids)
    dl.on_stranger_seen(3, t0 + 10, face)
    dl.tick(t0 + 27)
    return [s[2] for s in kinds("GUEST")]


guests_fresh(); g = opening_seen_early(at(15, 0), [dict(tid=101, face=FACE_A)], other_read(FACE_A))
check("a new stranger's face seen inside before the summary → no GUESTHINT, still 1 new row",
      len(g) == 1 and "person-1 new" in g[0] and not kinds("GUESTHINT") and len(dl.guests_today()) == 1, str(SINK))
guests_fresh(); opening(at(14, 0), [dict(tid=102, ident="std002"), dict(tid=103, face=FACE_A)])
opening(at(14, 10), [dict(tid=104, direction='out')], out_frames=LEFT)
g = opening_seen_early(at(14, 30), [dict(tid=105, face=FACE_B)], other_read(FACE_B))
gt = {r['person']: r for r in dl.guests_today()}
check("a NEW stranger seen inside before the summary does not re-open the guest who left earlier",
      not kinds("GUESTBACK") and not gt[1]['inside'] and gt[1]['out'] == "14:10:00" and gt[2]['inside'], str(gt))
guests_fresh(); opening(at(22, 0), [dict(tid=106, face=FACE_A)])
opening(at(22, 10), [dict(tid=107, direction='out')], out_frames=LEFT)
NOTES.clear()
g = opening_seen_early(at(22, 30), [dict(tid=108, face=other_read(FACE_A))], other_read(FACE_A))
check("a 陌生人 back through the door 20 min after leaving, face seen before the summary → new row 'back' + Telegram",
      len(g) == 1 and "person-1 back → 陌生人" in g[0] and g[0].endswith("notify yes (陌生人)") and len(NOTES) == 1
      and len(dl.guests_today()) == 2 and not kinds("GUESTBACK"), str(g) + str(NOTES))
guests_fresh(); opening(at(14, 0), [dict(tid=109, ident="std002"), dict(tid=110, face=FACE_A)])
opening(at(14, 10), [dict(tid=111, direction='out')], out_frames=LEFT)
x_today = len(dl.guests_today()) == 1
STORE.clear(); dl.tick(datetime(2026, 10, 31, 8, 0).timestamp())
check("next morning, before any door opening → the web list is empty (yesterday's rows dropped, stored)",
      x_today and dl.guests_today() == [] and STORE and STORE[-1]['visits'] == [], str(dl.guests_today()))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)])
opening(at(14, 20), [dict(tid=63, direction='out')])
check("guest exit needs 攝影機3 to see someone outside: no 攝影機3 frame (camera off) → still inside, GUESTHINT",
      not kinds("GUESTOUT") and "攝影機3 after the shut: unknown" in kinds("GUESTHINT")[0][2]
      and dl.guests_today()[0]['inside'], str(SINK[-3:]))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A)]); t0 = at(14, 20)
dl.live_tracks_fn = lambda cam: [g_track(66, t0, direction='out', span=(2, 26), live=True)] if cam == 3 else []
opening(t0, [], out_frames=LEFT)
dl.live_tracks_fn = None
check("a 攝影機4 track walking toward the door but still in view at the summary is not a guest leaving",
      not kinds("GUESTOUT") and dl.guests_today()[0]['inside'], str(SINK[-3:]))
guests_fresh(); enter_via_A("Z", at(9, 0)); exit_ts = at(9, 5)
dl._exit("Z", dl._people["Z"], "D", exit_ts, "test", "yes")
g = opening(at(9, 10), [dict(tid=56, face=FACE_C)])
check("a member who was seen inside 10 min ago but left since (shadow EXIT) does not make a stranger a 訪客",
      len(g) == 1 and "→ 陌生人 (stranger)" in g[0], str(g))
guests_fresh(); opening(at(14, 0), [dict(tid=61, ident="std002"), dict(tid=62, face=FACE_A, fw=60)])
opening(at(14, 30), [dict(tid=67, face=other_read(FACE_A), fw=150)])
check("'again while inside' with a clearer face → no second photo file", len(PHOTOS) == 1, str(PHOTOS))
acfg.SHADOW_GUEST_LATE_STRANGER = False
guests_fresh(); dl.on_stranger_seen(1, at(11, 0), FACE_B)
acfg.SHADOW_GUEST_LATE_STRANGER = True
check("LATE_STRANGER off: a stranger face inside with no guest recorded → one GUESTHINT only",
      len(kinds("GUESTHINT")) == 1 and "no guest recorded" in kinds("GUESTHINT")[0][2] and not NOTES)
guests_fresh(); dl.on_stranger_seen(1, at(11, 0), FACE_B, b'jpgL', 120)
late = [s[2] for s in kinds("GUEST")]
check("late stranger (11-13): clear stranger face inside, no guest, no member inside → 陌生人 row + Telegram + photo",
      len(late) == 1 and late[0].startswith("seen inside, no member inside (entry not seen): person-1 → 陌生人")
      and late[0].endswith("notify yes (陌生人)") and NOTES == [("⚠️ 發現陌生人在實驗室內！\n🕐 11:00:00\n"
                                                              "室內沒有成員（未看到進門）", f"guest/{stamp(at(11, 0))}_person-1.jpg")]
      and len(dl.guests_today()) == 1 and dl.guests_today()[0]['inside'] and not kinds("GUESTHINT"),
      str(late) + str(NOTES))
dl.on_stranger_seen(1, at(11, 1), other_read(FACE_B))
check("… the same face a minute later only keeps that row in (no second row, no second Telegram)",
      len(kinds("GUEST")) == 1 and len(NOTES) == 1 and len(dl.guests_today()) == 1, str(SINK[-2:]))
guests_fresh(); dl.live_inside_fn = lambda: ["std002"]
dl.on_stranger_seen(1, at(11, 0), FACE_B)
dl.live_inside_fn = None
check("late stranger: a member is inside → GUESTHINT only, no row, no Telegram (the 4 hints of 10-30..11-13)",
      len(kinds("GUESTHINT")) == 1 and not kinds("GUEST") and not NOTES and not dl.guests_today(), str(SINK))
guests_fresh(); dl.on_door(True, at(11, 0))
dl.on_stranger_seen(1, at(11, 0, 3), FACE_B)
check("late stranger: never while a door opening is still to be summarized (it decides about who came in)",
      not kinds("GUEST") and not NOTES, str(SINK))

# 攝影機 2 after the shut (11-13: 攝影機 4 had only small / side-on faces, 攝影機 2 a clear 205 px one)
guests_fresh()
g = opening(at(15, 29), [dict(tid=201), dict(tid=202, face=FACE_B, cam=1, direction='out', span=(3, 12))])
check("攝影機4 no clear face + 攝影機2 clear stranger face after the shut, nobody else → 陌生人 + Telegram",
      len(g) == 1 and g[0].startswith("no member came in with them or was inside: 1 person (1 stranger track at "
                                      "攝影機2 after the shut, at most 1 at once) — person-1 new → 陌生人")
      and g[0].endswith("notify yes (陌生人)") and len(NOTES) == 1, str(g) + str(NOTES))
guests_fresh()
g = opening(at(15, 29), [dict(tid=203, face=FACE_A), dict(tid=204, face=FACE_B, cam=1, span=(3, 12))])
check("攝影機4 has a clear stranger face → 攝影機2 is not added (one person, not split in two)",
      len(g) == 1 and "1 person (1 stranger track, at most 1 at once)" in g[0] and len(dl.guests_today()) == 1, str(g))
guests_fresh()
g = opening(at(15, 29), [dict(tid=205, face=FACE_B, cam=1, span=(-30, 12))])
check("攝影機2 track that started before the opening (already inside) → not counted", not g, str(g))
guests_fresh()
g = opening(at(15, 29), [dict(tid=206, face=FACE_B, cam=1, span=(1, 4))])
check("攝影機2 track gone before the shut (door open: may be outside) → not counted", not g, str(g))
guests_fresh()
g = opening(at(18, 0), [dict(tid=207, ident="std002"), dict(tid=208, face=FACE_B, cam=1, span=(3, 12))])
check("a member came in + 攝影機2 stranger face → 訪客 '與 std002', Telegram after 17:00",
      len(g) == 1 and g[0].startswith("came in with std002") and "→ 訪客 (guest)" in g[0]
      and NOTES and NOTES[0][0].endswith("👥 與 std002"), str(g) + str(NOTES))
acfg.SHADOW_GUEST_CAM2_AFTER_SHUT = False
guests_fresh(); g = opening(at(15, 29), [dict(tid=209, face=FACE_B, cam=1, span=(3, 12))])
acfg.SHADOW_GUEST_CAM2_AFTER_SHUT = True
check("SHADOW_GUEST_CAM2_AFTER_SHUT = False → old behaviour, no GUEST line", not g, str(g))
guests_fresh(); opening(at(22, 0), [dict(tid=65, ident="std002"), dict(tid=66, face=FACE_A)])
dl.tick(datetime(2026, 10, 31, 3, 0, 5).timestamp())
out = [s[2] for s in kinds("GUESTOUT")]
check("night close 03:00 → guest out ≈ last seen (rule N)", len(out) == 1 and " — rule N" in out[0], str(out))
g = opening(datetime(2026, 10, 31, 10, 0).timestamp(), [dict(tid=67, face=other_read(FACE_A))])
check("next day the numbering starts again → person-1 new, yesterday's row gone",
      len(g) == 1 and "person-1 new" in g[0] and len(dl.guests_today()) == 1, str(g))

# counting, unsure, nothing to say
guests_fresh()
g = opening(at(16, 0), [dict(tid=71, face=unit(rng_g.normal(size=512)), span=(1, 3)),
                        dict(tid=72, face=unit(rng_g.normal(size=512)), span=(4, 6))])
check("GUEST: 2 tracks one after another with different faces → '1–2 people' (could be one broken track)",
      len(g) == 1 and "1–2 people (2 stranger tracks, at most 1 at once)" in g[0], str(g))
guests_fresh()
g = opening(at(16, 30), [dict(tid=73, face=unit(rng_g.normal(size=512))),
                         dict(tid=74, face=unit(rng_g.normal(size=512)))])
check("GUEST: 2 stranger tracks at the same time → '2 people', one Telegram for both",
      len(g) == 1 and "2 people (2 stranger tracks, at most 2 at once)" in g[0] and len(NOTES) == 1
      and "（2 人）" in NOTES[0][0], str(g) + str(NOTES))
guests_fresh()
g = opening(at(18, 30), [dict(tid=75, face=unit(rng_g.normal(size=512)), max_sim=0.40)])
check("GUEST: a face that came close to a member (0.40 ≥ 0.35) → 'unsure', nobody counted, no Telegram",
      len(g) == 1 and "unsure ×1 (a face came close to a member: std2 0.40)" in g[0] and "person-" not in g[0]
      and not NOTES and not dl.guests_today(), str(g))
guests_fresh()
g = opening(at(19, 0), [dict(tid=76, ident="std002"), dict(tid=77)])
check("GUEST: member + no-face track only → no GUEST line", not g, str(g))
g = opening(at(19, 30), [dict(tid=78, face=FACE_B, direction='still')])
check("GUEST: a stranger who did not come in (track 'still') → no GUEST line", not g, str(g))
guests_fresh(); t0 = at(16, 0)
dl.live_tracks_fn = lambda cam: [g_track(81, t0, face=FACE_C, span=(2, 26), live=True),
                                 g_track(82, t0, face=FACE_B, span=(-60, 26), live=True)] if cam == 3 else []
g = opening(t0, [])
dl.live_tracks_fn = None
check("a stranger still in 攝影機4 view at the summary counts; one already there before the opening does not",
      len(g) == 1 and "1 person (1 stranger track" in g[0], str(g))

# restart
guests_fresh(); opening(at(14, 0), [dict(tid=91, ident="std002"), dict(tid=92, face=FACE_A)])
before, saved = dl.guests_today(), STORE[-1]
fresh(); n_loaded = dl.load_guests(saved, now=at(14, 5))
dl.on_stranger_seen(3, at(14, 6), other_read(FACE_A))
check("restart: today's guests come back from the stored file, the face still matches (no GUESTHINT)",
      n_loaded == 1 and dl.guests_today() == before and not kinds("GUESTHINT"), str(dl.guests_today()))
check("restart next day: yesterday's closed rows are not loaded",
      dl.load_guests(dict(saved, visits=[dict(saved['visits'][0], out_ts=at(15, 0))]),
                     now=datetime(2026, 10, 31, 9, 0).timestamp()) == 0)
open_v = dict(saved['visits'][0], out_ts=0.0, last_seen=at(23, 50))
check("restart next day after a long stop: yesterday's still-open row is not loaded (11-11 bug)",
      dl.load_guests(dict(saved, visits=[open_v]), now=datetime(2026, 10, 31, 19, 54).timestamp()) == 0)
fresh()
check("restart just after midnight: yesterday's open row seen 20 min ago comes back",
      dl.load_guests(dict(saved, visits=[open_v]), now=datetime(2026, 10, 31, 0, 10).timestamp()) == 1)
fresh()

acfg.SHADOW_GUEST_LOG = False
guests_fresh(); g = opening(at(11, 0), [dict(tid=93, face=FACE_C)])
acfg.SHADOW_GUEST_LOG = True
check("GUEST: SHADOW_GUEST_LOG = False → no GUEST line, no row (EPISODE still written)",
      not g and kinds("EPISODE") and not dl.guests_today() and not NOTES, str(g))
dl.photo_saver = dl.notify_fn = dl.guest_store = None
fresh(); dl.tick(at(16, 0))
check("STATE heartbeat line", len(kinds("STATE")) == 1)
fresh()
try:
    dl.on_read(3, "bad-ts", "X", "X", True, conf="x")
    dl.on_door(True, None)
    dl.on_track_seen(3, None, 1, "a", None)
    dl.tick("nope")
    ok = True
except Exception:
    ok = False
check("bad input → no exception escapes (logged as ERROR)", ok)

print("\n== DoorMonitor (synthetic frames) ==")
from detection import config as dcfg  # noqa: E402
from detection.door_vision import DoorMonitor, box_mask, Tracker, summary  # noqa: E402

rng = np.random.default_rng(1)


def scene(seed):
    r = np.random.default_rng(seed)
    img = np.zeros((480, 640, 3), np.uint8)
    for _ in range(60):
        x, y = r.integers(0, 600), r.integers(0, 440)
        w, h = r.integers(20, 160), r.integers(20, 160)
        img[y:y + h, x:x + w] = r.integers(30, 230, 3)
    return img


S1, S2 = scene(10), scene(20)


def noisy(img):
    return np.clip(img.astype(np.int16) + rng.integers(-6, 7, img.shape), 0, 255).astype(np.uint8)


def run(mon, now, frames_fn, secs, masks=None):
    evs = []
    n = int(secs * 4)
    for i in range(n):
        f = frames_fn(i)
        evs += [(now + i * 0.25, e) for e in mon.step(now + i * 0.25, f, masks or {})]
    return now + n * 0.25, evs


mon = DoorMonitor((1, 2)); now = 1000.0
now, ev = run(mon, now, lambda i: {1: noisy(S1), 2: noisy(S2)}, 4)
check("learn both references + ready → closed", mon.state == 'closed'
      and sum(1 for _, e in ev if e[0] == 'learn') == 2 and any(e[0] == 'ready' for _, e in ev), str(ev))
rot1, rot2 = np.roll(S1, 220, axis=1), np.roll(S2, -220, axis=1)
now, ev = run(mon, now, lambda i: {1: noisy(rot1), 2: noisy(rot2)}, 2)
opens = [t for t, e in ev if e[0] == 'open']
check("both views swing → OPEN within 0.5 s", len(opens) == 1 and opens[0] - (now - 2) <= 0.5, str(ev))
now, ev = run(mon, now, lambda i: {1: noisy(S1), 2: noisy(S2)}, 2)
check("views back → CLOSE", [e[0] for _, e in ev] == ['close'], str(ev))
# person close in front of cam 1 (masked) while door closed
pers = S1.copy(); pers[50:480, 150:520] = (90, 60, 40)
m1 = box_mask([(150, 50, 520, 480)], 640, 480)
now, ev = run(mon, now, lambda i: {1: noisy(pers), 2: noisy(S2)}, 3, masks={1: m1})
check("person close to 攝影機2 (masked) → stays closed", not ev and mon.state == 'closed', str(ev))
now, ev = run(mon, now, lambda i: {1: noisy(pers), 2: noisy(S2)}, 3)
check("person close to 攝影機2 (NO mask) → still closed (攝影機3 matches)", not ev and mon.state == 'closed', str(ev))
# light change on cam 1 (gain + offset)
dim = np.clip(S1.astype(np.float32) * 0.55 + 10, 0, 255).astype(np.uint8)
now, ev = run(mon, now, lambda i: {1: noisy(dim), 2: noisy(S2)}, 3)
check("lights dimmed on 攝影機2 → match, no event", not ev and mon.status[1] == 'match', f"{mon.status} {mon.score}")
# camera 1 view changes by itself (other scene) for > 30 s while cam 2 matches → relearn, never open
S1b = scene(11)
now, ev = run(mon, now, lambda i: {1: noisy(S1b), 2: noisy(S2)}, 40)
kinds_ = [e[0] for _, e in ev]
check("one view changes alone 40 s → relearn, never OPEN", 'relearn' in kinds_ and 'open' not in kinds_, str(kinds_))
now, ev = run(mon, now, lambda i: {1: noisy(S1b), 2: noisy(S2)}, 1)
check("after relearn → 攝影機2 matches its new view", mon.status[1] == 'match', f"{mon.status}")
# door held open > DOOR_STUCK_OPEN_SEC
now, ev = run(mon, now, lambda i: {1: noisy(np.roll(S1b, 200, 1)), 2: noisy(rot2)}, 2)
check("open again", mon.state == 'open')
now, ev = run(mon, now, lambda i: {1: noisy(np.roll(S1b, 200, 1)), 2: noisy(rot2)}, dcfg.DOOR_STUCK_OPEN_SEC + 15)
check("stuck open 10+ min with still views → 'stuck' re-learn → closed",
      any(e[0] == 'stuck' for _, e in ev) and mon.state == 'closed', str([e[0] for _, e in ev]))
# single camera mode (cam 2 offline)
mon2 = DoorMonitor((1, 2)); now = 5000.0
now, ev = run(mon2, now, lambda i: {1: noisy(S1), 2: None}, 4)
check("one camera offline → still learns & becomes ready", mon2.state == 'closed', str(ev))
now, ev = run(mon2, now, lambda i: {1: noisy(rot1), 2: None}, 0.75)
x1 = mon2.state == 'closed'
now, ev = run(mon2, now, lambda i: {1: noisy(rot1), 2: None}, 1.0)
check("single camera: OPEN needs 4 samples (not 2)", x1 and mon2.state == 'open', f"{mon2.state}")
# dark corridor at night: low contrast but textured → still matches
dark = np.clip(S2.astype(np.float32) * 0.22, 0, 255).astype(np.uint8)
mon3 = DoorMonitor((1, 2)); now = 9000.0
now, ev = run(mon3, now, lambda i: {1: noisy(S1), 2: noisy(dark)}, 4)
now, ev = run(mon3, now, lambda i: {1: noisy(S1), 2: noisy(dark)}, 3)
check("dark noisy corridor (brightness ~25) → closed, match", mon3.state == 'closed' and mon3.status[2] == 'match',
      f"{mon3.status} {mon3.score}")
# covered lens (flat) → can't judge, no OPEN on its own
mon3_flat = {1: noisy(S1), 2: np.full((480, 640, 3), 3, np.uint8)}
now, ev = run(mon3, now, lambda i: mon3_flat, 3)
check("covered lens on 攝影機3 → not OPEN", mon3.state == 'closed', f"{mon3.status}")

# lab lights switched off (2026-10-30 22:08): 攝影機2's view changes a lot (dark room, new shapes),
# 攝影機3's only a little (glass reflections gone) → must NOT be an opening
mon4 = DoorMonitor((1, 2)); now = 20000.0
now, ev = run(mon4, now, lambda i: {1: noisy(S1), 2: noisy(S2)}, 4)
dark1 = (scene(31).astype(np.float32) * 0.25).astype(np.uint8)
glass2 = (0.8 * S2.astype(np.float32) + 0.2 * scene(32).astype(np.float32)).astype(np.uint8)
now, ev = run(mon4, now, lambda i: {1: noisy(dark1), 2: noisy(glass2)}, 3)
check("lights off: 攝影機2 very different + 攝影機3 a bit different → NOT open",
      mon4.state == 'closed' and mon4.status[1] == 'mismatch' and mon4.status[2] != 'mismatch',
      f"{mon4.status} {mon4.score}")
now, ev = run(mon4, now, lambda i: {1: noisy(dark1), 2: noisy(glass2)}, 40)
check("lights stay off → 攝影機2 reference re-learned, still never OPEN",
      any(e[0] == 'relearn' for _, e in ev) and not any(e[0] == 'open' for _, e in ev), str([e[0] for _, e in ev]))
now, ev = run(mon4, now, lambda i: {1: noisy(np.roll(dark1, 220, 1)), 2: noisy(np.roll(glass2, -220, 1))}, 2)
x_open = [e[0] for _, e in ev] == ['open']
now, ev = run(mon4, now, lambda i: {1: noisy(dark1), 2: noisy(glass2)}, 2)
check("door opened and shut in the dark → OPEN then CLOSE", x_open and [e[0] for _, e in ev] == ['close'])
# both views changed and stay so while shut, neither matches but only one is a clear mismatch
# (攝影機2 dark, 攝影機3 "between" ≈ 0.55) → not an opening → re-learn both after DOOR_RELEARN_BOTH_SEC
mon5 = DoorMonitor((1, 2)); now = 30000.0
now, ev = run(mon5, now, lambda i: {1: noisy(S1), 2: noisy(S2)}, 4)
half1 = dark1
half2 = (0.27 * S2.astype(np.float32) + 0.73 * scene(42).astype(np.float32)).astype(np.uint8)   # NCC ≈ 0.55
now, ev = run(mon5, now, lambda i: {1: noisy(half1), 2: noisy(half2)}, 2)
check("precondition: 攝影機2 mismatch, 攝影機3 between", mon5.status[1] == 'mismatch' and mon5.status[2] == 'between',
      f"{mon5.status} {mon5.score}")
now, ev = run(mon5, now, lambda i: {1: noisy(half1), 2: noisy(half2)}, 75)
kinds5 = [e[0] for _, e in ev]
check("both views changed (no door) for 60+ s → re-learn both, no OPEN, both match after",
      'relearn' in kinds5 and 'open' not in kinds5 and mon5.status[1] == 'match' and mon5.status[2] == 'match',
      f"{kinds5} {mon5.status} {mon5.score}")
# a person right in front of 攝影機2 (not masked) while 攝影機3 swings = a real opening seen by one camera only
mon6 = DoorMonitor((1, 2)); now = 40000.0
now, ev = run(mon6, now, lambda i: {1: noisy(S1), 2: noisy(S2)}, 4)
cover = S1.copy(); cover[:, :] = (70, 60, 50)
mc = box_mask([(0, 0, 640, 480)], 640, 480)
now, ev = run(mon6, now, lambda i: {1: noisy(cover), 2: noisy(rot2)}, 1, masks={1: mc})
check("攝影機2 covered by the person (can't tell) + 攝影機3 swung → OPEN", mon6.state == 'open', f"{mon6.status}")

print("\n== Tracker ==")
tr = Tracker()
ids = []
for k in range(5):     # person walking toward camera: box grows
    cur, ended = tr.update(100 + k * 0.5, [(300 - k * 10, 100 - k * 5, 360 + k * 10, 300 + k * 30)], 640, 480)
    ids.append(cur[0]['tid'])
check("same person over 5 frames keeps one id", len(set(ids)) == 1)
ends = []
for k in range(3):
    _, ended = tr.update(103 + k * 0.5, [], 640, 480)
    ends += ended
check("track ends after TRACK_MAX_MISSES+1 empty runs", len(ends) == 1 and summary(ends[0])['direction'] == 'in',
      str([summary(e)['direction'] for e in ends]))
cur, _ = tr.update(110, [(300, 100, 360, 300)], 640, 480)
check("next person gets a NEW id (never reused)", cur[0]['tid'] not in ids)
cur2, _ = tr.update(110.5, [(300, 100, 360, 300), (500, 100, 560, 300)], 640, 480)
check("two people → two ids", len({t['tid'] for t in cur2}) == 2)
gone = tr.expire(200)
check("expire after 10 s without updates", len(gone) == 2 and not tr.tracks)
from detection.door_vision import _read_interval  # noqa: E402
tk = {'ident': None, 'idents': {}, 'last_area': .1, 'read_area': .1, 'noface_run': 0}
check("unknown track → fast reads", _read_interval(3, tk) == dcfg.SHADOW_READ_INTERVAL)
tk.update(ident='X', idents={'X': 2})
check("known (2 reads) steady track → slow reads", _read_interval(3, tk) == dcfg.SHADOW_READ_INTERVAL_KNOWN)
tk.update(last_area=.13)
check("known track at 攝影機2 walking closer (+30 % area) → fast again", _read_interval(1, tk) == dcfg.SHADOW_READ_INTERVAL)
check("…but at 攝影機4 stays slow", _read_interval(3, tk) == dcfg.SHADOW_READ_INTERVAL_KNOWN)
tk2 = {'ident': None, 'idents': {}, 'last_area': .1, 'read_area': .1, 'noface_run': 6}
check("6 no-face reads in a row → back off", _read_interval(3, tk2) == dcfg.SHADOW_READ_INTERVAL_NOFACE)
# reader → tracker identity at 攝影機 3 (stub face model: only the frontal-only branch is under test)
from detection import door_vision as dv  # noqa: E402
rd = dv._Reader()
rd.app = object()
_ready = dv.fu._db_ready
dv.fu._db_ready = True
img0 = np.zeros((480, 640, 3), np.uint8)


def stub_read(yaw, fw=80, pitch=0.0):
    return lambda cam, im, box: {'face': True, 'fw': fw, 'accepted': True, 'best': 'X', 'best_d': 0.35,
                                 'yaw': yaw, 'pitch': pitch, 'det': 0.8, 'second_d': None, 'reason': ''}


B1 = (300, 100, 360, 300)          # one person box (h 0.42 of the frame)
B2 = (40, 120, 120, 330)           # a second person on the left
_online = dict(dv.capture.surv_online)
_count_cams = dcfg.SHADOW_COUNT_CAMS
try:
    fresh(); rd.read = stub_read(60.0); rd.process(2, 500.0, img0, [B1])
    t3 = next(iter(rd.trackers[2].tracks.values()))
    check("reader: 攝影機3 side-on read → track gets no identity, READ logged as ignored",
          t3['ident'] is None and t3['reads'][-1].startswith("side(") and "side — ignored" in kinds("READ")[0][2],
          f"{t3['ident']} {t3['reads']}")
    rd.read = stub_read(10.0); rd.process(2, 501.0, img0, [B1])
    check("reader: …then a frontal read of the same track → identity X", t3['ident'] == 'X', f"{t3['reads']}")
    check("reader: every 攝影機3 frame feeds the EXIT D 攝影機3 check (frame time + who is in view)",
          list(dl._cam3_frames) == [500.0, 501.0]
          and list(dl._cam3_seen) == [(500.0, t3['tid'], None), (501.0, t3['tid'], 'X')], str(list(dl._cam3_seen)))

    # 攝影機 2: only a close AND frontal face is "near the door" (user rule 2026-10-31)
    def cam2_read(ts, yaw, fw, pitch=0.0):
        rd.trackers[1] = dv.Tracker()
        rd.read = stub_read(yaw, fw, pitch)
        rd.process(1, ts, img0, [B1])
        return next(iter(rd.trackers[1].tracks.values())), kinds("READ")[-1][2]
    fresh(); t2, line = cam2_read(600.0, 10.0, 80)
    check("攝影機2 close (80 px) + frontal (10°) → near door", t2['near'] and " near" in line, line)
    fresh(); t2, line = cam2_read(600.0, 50.0, 80)
    check("攝影機2 close (80 px) but side-on (50°) → NOT near, logged close-but-side",
          not t2['near'] and " near" not in line and "close-but-side" in line and t2['reads'][-1].endswith("close-side"),
          f"{line} | {t2['reads']}")
    fresh(); t2, line = cam2_read(600.0, 5.0, 80, pitch=-45.0)
    check("攝影機2 close but looking down (pitch −45°) → NOT near", not t2['near'] and "close-but-side" in line, line)
    fresh(); t2, line = cam2_read(600.0, 0.0, 40)
    check("攝影機2 far (40 px), frontal → NOT near, no close-but-side note", not t2['near'] and "close-but-side" not in line,
          line)
    # the full EXIT D start through the reader: X inside, close read at 攝影機2, door opens 3 s later
    fresh(); enter_via_A("X", 1000.0); cam2_read(1100.0, 50.0, 80); dl.on_door(True, 1103.0)
    x_side = not kinds("CAND")
    fresh(); enter_via_A("X", 1000.0); cam2_read(1100.0, 10.0, 80); dl.on_door(True, 1103.0)
    check("EXIT check: close side-on 攝影機2 read + door opens → no candidate; close frontal → candidate",
          x_side and len(kinds("CAND")) == 1)
    # a side-on close read still proves "inside" after the door shut (only tracked, never an exit start)
    fresh(); enter_via_A("X", 1000.0); read(1, 1100.0, near=True); dl.on_door(True, 1103.0); dl.on_door(False, 1106.0)
    cam2_read(1110.0, 50.0, 80)
    check("…and a close side-on 攝影機2 read after the door shut cancels the EXIT candidate",
          len(kinds("CAND")) == 1 and len(kinds("CANCEL")) == 1)

    # GUEST data kept by the reader (攝影機 2/4): closest member, clear stranger faces, photo
    def emb_read(sim, fw, accepted=False, yaw=0.0):
        e = unit(rng_g.normal(size=512)).astype(np.float32)
        return lambda cam, im, box: {'face': True, 'fw': fw, 'accepted': accepted, 'best': 'std2', 'best_d': 1 - sim,
                                     'yaw': yaw, 'pitch': 0.0, 'det': 0.8, 'second_d': None, 'second': None,
                                     'reason': None if accepted else 'far', 'emb': e}
    SEEN = []
    _on_stranger = dl.on_stranger_seen
    PHOTO_FW = []
    dl.on_stranger_seen = lambda cam, ts, emb, photo=None, fw=0.0: SEEN.append((cam, ts)) or PHOTO_FW.append((photo, fw))
    rd.trackers[3] = dv.Tracker()
    fresh(); rd.read = emb_read(0.20, 90); rd.process(3, 3000.0, img0, [B1])
    t4 = next(iter(rd.trackers[3].tracks.values()))
    s4 = dv.summary(t4)['guest']
    check("reader: 攝影機4 clear stranger face → track keeps 1 face, closest std2 0.20, a JPEG photo",
          t4['g_n'] == 1 and abs(t4['g_max_sim'] - 0.20) < 1e-6 and t4['g_photo'][:2] == b'\xff\xd8'
          and s4 and s4['n'] == 1 and abs(np.linalg.norm(s4['emb']) - 1) < 1e-5, f"{t4['g_n']} {t4['g_max_sim']}")
    rd.read = emb_read(0.30, 30); rd.process(3, 3001.0, img0, [B1])
    check("reader: a 30-px read (< 40) raises 'closest member' but is not a clear stranger face",
          t4['g_n'] == 1 and abs(t4['g_max_sim'] - 0.30) < 1e-6)
    rd.read = emb_read(0.32, 120, yaw=60.0); rd.process(3, 3002.0, img0, [B1])
    check("reader: a side-on read (yaw 60°) raises 'closest member' but is not a clear stranger face",
          t4['g_n'] == 1 and abs(t4['g_max_sim'] - 0.32) < 1e-6 and t4['g_fw'] == 90)
    rd.read = emb_read(0.62, 90, accepted=True); rd.process(3, 3003.0, img0, [B1])
    check("reader: an accepted read → member identity, closest 0.62, still 1 stranger face",
          t4['ident'] == 'std2' and t4['g_n'] == 1 and abs(t4['g_max_sim'] - 0.62) < 1e-6)
    check("reader: only the clear stranger face (3000 s) is reported as 'stranger seen inside'",
          SEEN == [(3, 3000.0)], str(SEEN))
    check("reader: the report carries the track's photo and face width (late 陌生人 Telegram, 11-13)",
          PHOTO_FW and PHOTO_FW[0][0][:2] == b'\xff\xd8' and PHOTO_FW[0][1] == 90, str(PHOTO_FW[:1])[:80])
    rd.trackers[1] = dv.Tracker()
    fresh(); rd.read = emb_read(0.20, 90); rd.process(1, 3000.0, img0, [B1])
    t2g = next(iter(rd.trackers[1].tracks.values()))
    check("reader: 攝影機2 keeps GUEST data too (faces of people walking out) and reports the stranger face",
          t2g['g_n'] == 1 and dv.summary(t2g)['guest'] is not None and SEEN[-1] == (1, 3000.0))
    rd.trackers[2] = dv.Tracker()
    fresh(); rd.read = emb_read(0.20, 90); rd.process(2, 3000.0, img0, [B1])
    check("reader: 攝影機3 (outside) keeps no GUEST data", next(iter(rd.trackers[2].tracks.values()))['g_n'] == 0)
    dl.on_stranger_seen = _on_stranger

    # COUNT (people in 攝影機 2 view)
    print("\n== COUNT (people in view) ==")
    dv.capture.surv_online[1] = True
    rd.trackers = {c: dv.Tracker() for c in dcfg.SURV_IDS}   # no tracks left over from the tests above
    rd.count_state.clear(); rd.app = None                   # tracking only, no face reads
    fresh(); rd.process(1, 2000.0, img0, [B1, B2])
    x_wait = not kinds("COUNT")
    rd.still(1, 2002.5)
    c = kinds("COUNT")
    check("2 people → no line at once, COUNT after it held 2 s (first count)",
          x_wait and len(c) == 1 and c[0][2].startswith("2 people in view (first count)"), str(c))
    check("COUNT says where: left / centre, box height", "left" in c[0][2] and "centre" in c[0][2] and "h0.4" in c[0][2],
          c[0][2])
    for k in range(3):                     # B2 walks out: YOLO misses it 3 runs in a row
        rd.process(1, 2003.0 + 0.5 * k, img0, [B1])
    x_smooth = len(kinds("COUNT")) == 1    # still 2 while B2 was missed ≤ TRACK_MAX_MISSES runs
    rd.still(1, 2004.5); rd.still(1, 2007.0)
    c = kinds("COUNT")
    check("one person leaves → 1 person (was 2), not before the miss limit", x_smooth and len(c) == 2
          and c[1][2].startswith("1 person in view (was 2)"), str(c))
    for s in (2012.0, 2017.0, 2022.0):     # nobody moves for 15 s → motion gate skips YOLO
        rd.still(1, s)
    rd.expire(2023.0)
    check("person standing still (no YOLO runs, only still cycles) is NOT expired after 10 s",
          len(rd.trackers[1].tracks) == 1 and len(kinds("COUNT")) == 2 and not kinds("TRACK"), str(kinds("COUNT")))
    rd.process(1, 2024.0, img0, [])        # they walk out: one YOLO run without them, then a still frame
    rd.still(1, 2024.5); rd.expire(2030.0)
    x_kept = len(rd.trackers[1].tracks) == 1
    rd.still(1, 2031.0); rd.expire(2035.0)
    x_gone = not rd.trackers[1].tracks
    rd.expire(2037.5)                      # the reader loop calls expire every 2 s → the new number holds 2 s
    c = kinds("COUNT")
    check("…once YOLO missed them, still cycles no longer keep them → expired ~10 s later → 0 people",
          x_kept and x_gone and c[-1][2].startswith("0 people in view (was 1)"), str(c))
    idx0 = len(kinds("COUNT"))
    rd.process(1, 2040.0, img0, [B1, B2]); rd.process(1, 2040.5, img0, [B1]); rd.still(1, 2041.0)
    rd.process(1, 2041.5, img0, [B1]); rd.process(1, 2042.0, img0, [B1]); rd.still(1, 2042.5)
    rd.still(1, 2045.0)
    c = kinds("COUNT")[idx0:]
    check("a 1-run double detection (2 boxes, then 1) never writes '2 people', only '1 person'",
          len(c) == 1 and c[0][2].startswith("1 person in view (was 0)"), str(c))
    n_before = len(kinds("COUNT"))
    rd.still(1, 2045.0 + dcfg.SHADOW_COUNT_HEARTBEAT_SEC - 5)
    x_quiet = len(kinds("COUNT")) == n_before
    rd.still(1, 2045.0 + dcfg.SHADOW_COUNT_HEARTBEAT_SEC + 1)
    c = kinds("COUNT")
    check("heartbeat: same number rewritten after SHADOW_COUNT_HEARTBEAT_SEC while someone is in view",
          x_quiet and len(c) == n_before + 1 and "(same)" in c[-1][2], str(c[-2:]))
    dv.capture.surv_online[1] = False
    rd.trackers[1] = dv.Tracker(); rd.count_state.clear()
    fresh(); rd.process(1, 3000.0, img0, []); rd.expire(3003.0)
    check("camera offline is said in the COUNT line", kinds("COUNT") and "camera offline" in kinds("COUNT")[-1][2],
          str(kinds("COUNT")))
    dv.capture.surv_online[1] = True
    fresh(); rd.process(3, 3100.0, img0, [B1, B2]); rd.still(3, 3103.0); rd.expire(3104.0)
    check("攝影機4 is not a counting camera (SHADOW_COUNT_CAMS) → no COUNT line for it",
          not [c for c in kinds("COUNT") if c[1] == "攝影機4"], str(kinds("COUNT")))
    fresh(); dl.on_count(1, 3200.0, 2, 1, "t1 ? left"); dl.tick(3200.0)
    st = [x for x in SINK if x[0] == "STATE"]
    check("STATE heartbeat shows people in view", st and "in view: 攝影機2 2" in st[-1][2], str(st))

    # door monitor 'stuck' re-learn must also close the door in door_logic (bug 10-30 22:57 → 10-31 06:37)
    print("\n== door monitor → door_logic forwarding ==")
    fresh(); dv._forward('open', (1, 2), "x", 4000.0, "-")
    x_open = dl.snapshot()['door_open']
    dv._forward('stuck', (1, 2), "re-learned", 4600.0, "-")
    doors = kinds("DOOR")
    check("'stuck' (monitor now counts the door as shut) → door_logic closes the door too, DOORREF logged",
          x_open and not dl.snapshot()['door_open'] and kinds("DOORREF") and len(doors) == 2
          and doors[1][2].startswith("close after 600") and "assumed closed" in doors[1][2], str(doors))
    fresh(); enter_via_A("X", 3900.0)
    dv._forward('open', (1, 2), "x", 4000.0, "-"); dv._forward('stuck', (1, 2), "x", 4600.0, "-")
    read(1, 4700.0, near=True); dv._forward('open', (1, 2), "x", 4703.0, "-")
    check("…so the next real opening is a new door episode and starts an EXIT check (near-door read → candidate)",
          len(kinds("CAND")) == 1 and dl.snapshot()['episode'] == 2, f"{kinds('CAND')} {dl.snapshot()}")
    fresh(); dv._forward('relearn', (1,), "x", 4000.0, "-")
    check("'relearn' / 'learn' are only DOORREF lines, no door change", kinds("DOORREF") and not kinds("DOOR"))

    # web view boxes on the 攝影機 2/3/4 streams (SURV_DRAW_BOXES, 2026-11-02) — display only
    print("\n== web view boxes ==")
    cap = dv.capture
    _saved = {k: dict(getattr(cap, k)) for k in ('surv_boxes', 'surv_box_names', 'surv_frames', 'surv_view_frames')}
    _log_error = cap.log_error
    gray = np.full((480, 640, 3), 128, np.uint8)

    class _Box:                            # stand-in for an ultralytics box
        def __init__(self, xyxy, conf):
            self.xyxy, self.conf = [xyxy], [conf]
    try:
        rd.app = object(); rd.read = stub_read(10.0); rd.trackers[1] = dv.Tracker()
        fresh(); rd.process(1, 5000.0, img0, [B1])
        check("reader hands each box's shadow name to the web view", cap.surv_box_names.get(1) == [(B1, 'X')],
              str(cap.surv_box_names.get(1)))
        cap.note_surv_boxes(1, time.time(), [_Box(B1, 0.9), _Box(B2, 0.8)])
        im = gray.copy()
        out = cap._draw_surv_boxes(1, im)
        check("named box dark green, unnamed box bright green ('Person'), drawn in place",
              out is im and tuple(im[200, B1[0]]) == (0, 200, 0) and tuple(im[200, B2[0]]) == (0, 255, 0),
              f"{tuple(im[200, B1[0]])} {tuple(im[200, B2[0]])}")
        check("'People: N' box in the bottom-right corner", tuple(im[479, 639]) == (0, 0, 0))
        cap.note_surv_boxes(1, time.time(), [])
        check("YOLO run with nobody → nothing drawn (the raw frame is sent)", cap._draw_surv_boxes(1, gray.copy()) is None)
        cap.note_surv_boxes(1, time.time() - dcfg.SURV_BOX_MAX_AGE - 1, [_Box(B1, 0.9)])
        check("boxes older than SURV_BOX_MAX_AGE → nothing drawn", cap._draw_surv_boxes(1, gray.copy()) is None)
        cap.log_error = lambda *a, **k: None          # the next check must not write to system_events.log
        cap.surv_boxes[1] = "broken"
        check("a broken entry never raises (returns None → raw frame)", cap._draw_surv_boxes(1, gray.copy()) is None)
        cap.surv_online[2] = True
        with cap.surv_locks[2]:
            cap.surv_frames[2], cap.surv_view_frames[2] = b'RAW', b'VIEW'
            cap.surv_frame_counts[2] += 1
        g = cap.generate_surv_stream(2)
        first = next(g)
        with cap.surv_locks[2]:
            cap.surv_view_frames[2] = None
            cap.surv_frame_counts[2] += 1
        second = next(g)
        g.close()
        check("stream sends the boxed view when there is one, else the raw frame", b'VIEW' in first and b'RAW' in second)
    finally:
        cap.log_error = _log_error
        for k, v in _saved.items():
            getattr(cap, k).clear()
            getattr(cap, k).update(v)
finally:
    dv.fu._db_ready = _ready
    dv.capture.surv_online.update(_online)

if "--reader" in sys.argv:
    print("\n== Shadow reader on real captures (face model, takes a minute) ==")
    import cv2
    from ultralytics import YOLO
    from detection import face_utils as fu
    from detection import door_vision as dv
    fu._build_db()
    rd = dv._Reader()
    t0 = time.time(); rd.load(); print(f"  model loaded in {time.time() - t0:.1f}s")
    yolo = YOLO(os.path.join(ROOT, "yolov8n.pt"))
    files = (sorted(glob.glob("detection/captures/cam2_20261030_1940*.jpg"))
             + sorted(glob.glob("detection/captures/cam2_20261030_200*.jpg")))
    if len(files) < 20:
        print(f"  (skipped: only {len(files)} of the 2026-10-30 door frames are still on disk)")
        files = []
    found = acc = 0
    times = [0.0] if not files else []
    wrong = []
    for f in files:
        img = cv2.imread(f)
        boxes = [tuple(b.xyxy[0].tolist()) for b in yolo(img, classes=[0], verbose=False)[0].boxes
                 if float(b.conf[0]) >= 0.70]
        for b in boxes:
            t1 = time.time(); r = rd.read(2, img, b); times.append(time.time() - t1)
            found += r['face']
            acc += r['accepted']
            if r['accepted'] and r['best'] not in ("Std001", "std002"):
                wrong.append((f, r['best']))
    print(f"  {len(files)} frames: face found {found}, accepted {acc}, median read {np.median(times) * 1000:.0f} ms, "
          f"max {max(times) * 1000:.0f} ms")
    if files:
        check("reader finds faces on most close-up door frames", found >= 30, f"found {found}")
        check("reader accepts ≥ 15 (offline test: 18) and no unexpected identity", acc >= 15 and not wrong,
              f"{acc} {wrong}")
        check("median read time < 300 ms with a 2-thread cap (app.py running alongside)", np.median(times) < 0.30)

if "--smoke" in sys.argv:
    print("\n== Smoke: door_vision.start() threads with fed frames (loads the face model, ~20 s) ==")
    import cv2
    from ultralytics import YOLO
    from detection import capture, events
    from detection import door_vision as dv
    from detection import face_utils as fu
    import tempfile
    fu._build_db()
    fresh()
    dv.DEBUG_DIR = tempfile.mkdtemp(prefix="door_debug_test_")   # never write test snapshots into detection/
    dv.GUEST_DIR = tempfile.mkdtemp(prefix="guest_test_")        # … nor GUEST photos (start() sets photo_saver)
    dv.GUEST_FILE = os.path.join(dv.GUEST_DIR, "guests_today.json")   # … nor the guests file
    SMOKE_NOTES = []
    dv._notify_guest = lambda text, photo: SMOKE_NOTES.append(text)  # start() must never reach Telegram here
    capture.surv_online[1] = capture.surv_online[2] = capture.surv_online[3] = True

    def feed(f1, f2, secs):
        end = time.time() + secs
        while time.time() < end:
            with events.event_capture_lock:
                events.latest_raw_frames[1] = noisy(f1)
                events.latest_raw_frames[2] = noisy(f2)
            time.sleep(0.2)

    class _Box:                                   # what surv_detect_loop passes (YOLO boxes)
        def __init__(self, b):
            self.xyxy = [np.array(b, dtype=np.float32)]

    check("start() returns True (and a second call is a no-op)", dv.start() and not dv.start())
    feed(S1, S2, 5)
    check("references learned → door ready", any(k == "DOORREF" and "ready" in d for k, _, d in SINK))
    feed(np.roll(S1, 220, 1), np.roll(S2, -220, 1), 2.5)
    feed(S1, S2, 2.5)
    doors = [d for k, _, d in SINK if k == "DOOR"]
    check("one opening and one closing seen by the running door thread",
          sum(d.startswith("open") for d in doors) == 1 and sum(d.startswith("close") for d in doors) == 1, str(doors))
    frames = sorted(glob.glob("detection/captures/cam2_20261030_20093*.jpg"))
    if frames:
        yolo = YOLO(os.path.join(ROOT, "yolov8n.pt"))
        time.sleep(3)                             # face model loads in the reader thread
        for f in frames:
            img = cv2.imread(f)
            boxes = [_Box(b.xyxy[0].tolist()) for b in yolo(img, classes=[0], verbose=False)[0].boxes
                     if float(b.conf[0]) >= 0.70]
            dv.submit_surv(2, time.time(), img, boxes)       # 攝影機 3
            dv.submit_surv(3, time.time(), img, boxes)       # pretend 攝影機 4 sees it too
            time.sleep(0.6)
        time.sleep(2)
        reads = [w for k, w, d in SINK if k == "READ"]
        check("reader thread produced accepted reads from real frames", len(reads) >= 3, str(reads))
    # motion-skipped cycles through the running reader thread keep a still person's track (no 10-s expiry)
    dv.submit_surv(1, time.time(), np.zeros((480, 640, 3), np.uint8), [_Box(B1)])
    time.sleep(1.5)
    tid0 = set(dv._reader.trackers[1].tracks)
    end = time.time() + 12
    while time.time() < end:
        dv.note_still(1, time.time())
        time.sleep(0.5)
    tid1 = set(dv._reader.trackers[1].tracks)
    check("smoke: note_still via the reader thread keeps a still person's track alive past 10 s",
          len(tid0) == 1 and tid1 == tid0, f"{tid0} → {tid1}")
    c = [d for k, w, d in SINK if k == "COUNT"]
    check("smoke: COUNT line written by the running thread", any(d.startswith("1 person in view") for d in c),
          str(c[-3:]))
    check("no ERROR line from any shadow thread", not kinds("ERROR"), str(kinds("ERROR")))
    check("smoke: start() wired the guest hooks (photo, Telegram stub, store, live tracks, live inside)",
          dl.photo_saver is dv._save_guest_photo and dl.notify_fn is dv._notify_guest and dl.guest_store is dv._save_guests
          and dl.live_tracks_fn is dv._live_tracks and dl.live_inside_fn is dv._live_inside)
    check("smoke: live_tracks_fn / live_inside_fn work on the running reader", isinstance(dv._live_tracks(3), list)
          and dv._live_inside() == [])

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.exit(1 if FAIL else 0)
