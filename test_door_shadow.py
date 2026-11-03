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

from access_control import door_logic as dl  # noqa: E402
from access_control import config as acfg  # noqa: E402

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
    check("攝影機4 is not a counting camera (SHADOW_COUNT_CAMS) → no COUNT line", not kinds("COUNT"))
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

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.exit(1 if FAIL else 0)
