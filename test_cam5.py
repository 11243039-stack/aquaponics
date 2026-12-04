"""Tests for 攝影機 5 (logical 4, role 'cam4', 2026-11-14): high in the recess left of the door, looking down over the
whole room — an INSIDE camera (still inside + boxes + faces + strangers), never an ENTER of its own.
No cameras, no DB, no Telegram, no log files (handlers replaced, side effects captured, fake clock where needed).
Run: python -X utf8 test_cam5.py

  A. config + camera mapping (camera_utils, capture.refresh_camera_indices, camera_setup save)
  B. detector._feed_surv_sighting: CAM5_LIVE_SIGHTINGS off = log-only, on = inside sighting; cams 1-3 unchanged
  C. state machine: off = same decisions + "🧪 CAM5" line at an EXIT; on = presence veto (absence / door path / stale)
  D. door_logic: SHADOW_CAM5_INSIDE off = READ "log-only" and nothing else; on = inside camera (CORRECT frontal only,
     no ENTER, pending ENTER confirm, EXIT D cancel, EXIT T kept away, strangers inside)
  E. door_vision reader: names on boxes, inside hooks only with the flag, SHADOW_CAM5_READ gate, COUNT for 攝影機5
  F. app.py: /api/face/capture-* sources, /api/cameras/status, /video_feed/4
"""
import builtins
import copy
import json
import logging
import os
import random
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from detection import log_utils as lu  # noqa: E402

for _lg in (lu.detailed_logger, lu.event_logger):      # never write test lines into the real log files
    for _h in list(_lg.handlers):
        _lg.removeHandler(_h)
    _lg.addHandler(logging.NullHandler())

from detection import tuning_log as tl  # noqa: E402

for _h in list(tl._logger.handlers):                   # nor into detection/tuning_log.txt
    tl._logger.removeHandler(_h)
tl._logger.addHandler(logging.NullHandler())

from access_control import door_logic as dl  # noqa: E402

for _h in list(dl._logger.handlers):                   # nor into detection/door_shadow_log.txt
    dl._logger.removeHandler(_h)
SINK = []
dl.test_sink = SINK

from access_control import config as acfg  # noqa: E402
from access_control import door_gate as dg  # noqa: E402
from access_control import state as st  # noqa: E402
from access_control import state_machine as sm  # noqa: E402

# The 2026-12-04 live rules (LIVE_CAM2_SOLO_ENTER … LIVE_SHADOW_ENTER) are tested in test_live_rules.py; this file checks
# the rules as they were before them (the code the flags fall back to). Never write the real detection/room_state.json.
acfg.LIVE_CAM2_SOLO_ENTER = acfg.LIVE_ABSENCE_EXIT = True
acfg.LIVE_TIMEOUT_NEEDS_DOOR = acfg.LIVE_SILENT_REENTER = acfg.LIVE_SHADOW_ENTER = False
acfg.LIVE_RESTORE_AFTER_RESTART = False
acfg.SHADOW_T_NEEDS_DOOR = False
st.save_runtime_state = lambda *a, **k: None
from detection import camera_utils as cu  # noqa: E402
from detection import config as dcfg  # noqa: E402
from detection import events, runtime  # noqa: E402
from detection import face_utils as fu  # noqa: E402

PASS, FAIL = [], []
FLAGS0 = (acfg.CAM5_LIVE_SIGHTINGS, acfg.SHADOW_CAM5_INSIDE, dcfg.SHADOW_CAM5_READ)


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


# ═══ A. config + camera mapping ══════════════════════════════════════════════════════
print("== A. config + camera mapping ==")
check("SURV_IDS has 攝影機 5 (logical 4); per-camera dicts have it", 4 in dcfg.SURV_IDS
      and 4 in dcfg.SURV_TRACK_BUFFER_SIZES and 4 in dcfg.SURV_FACE_INTERVALS and 4 in dcfg.SHADOW_COUNT_CAMS)
check("face profile for 攝影機 5 = the strict 攝影機 4 profile", fu.CAM_PROFILE.get(4) == fu.CAM_PROFILE.get(3))
check("labels: tuning log tile 5, door shadow 攝影機5, state machine 攝影機5, CAM_LABELS",
      tl.WEB_TILE[4] == 5 and 4 in tl.LOGICALS and dl.WEB[4] == "攝影機5" and sm._WEB[4] == "攝影機5"
      and 4 in acfg.CAM_LABELS)
check("calibration roles: yolo + cam1..cam4", cu.ROLES == ('yolo', 'cam1', 'cam2', 'cam3', 'cam4'))
check("flags ship log-only: CAM5_LIVE_SIGHTINGS False, SHADOW_CAM5_INSIDE False, SHADOW_CAM5_READ True",
      FLAGS0 == (False, False, True), str(FLAGS0))
check("door gate: 攝影機 5 is an inside camera, kept LAST (same max() results without a cam-4 sighting)",
      dg.INSIDE_CAMS == (1, 3, 'yolo', 4) and dl.INSIDE_CAMS[-1] == dl.CAM_TOP == 4)

GUID = "{65e8773d-8f56-11d0-a3b9-00a0c9223196}"


def path(vidpid, inst):
    return f"\\\\?\\usb#{vidpid}&mi_00#{inst}#{GUID}\\global"


P = {'yolo': path("vid_046d&pid_0825", "6&1bea6145&0&0000"), 'cam1': path("vid_09da&pid_2695", "7&1fabf1a1&0&0000"),
     'cam2': path("vid_09da&pid_2695", "6&1ef6c55d&1&0000"), 'cam3': path("vid_09da&pid_2695", "6&6abc77d&1&0000"),
     'cam4': path("vid_09da&pid_2704", "6&e81ca4b&0&0000")}
# the order DirectShow listed them on 2026-11-14 (OBS Virtual Camera has no device path)
DEVS = [{'index': 0, 'name': "Logi C270 HD WebCam", 'device_path': P['yolo']},
        {'index': 1, 'name': "A4tech FHD 1080P PC Camera", 'device_path': P['cam3']},
        {'index': 2, 'name': "A4tech FHD 1080P PC Camera", 'device_path': P['cam1']},
        {'index': 3, 'name': "A4ech FHD 1080P PC Camera", 'device_path': P['cam4']},
        {'index': 4, 'name': "A4tech FHD 1080P PC Camera", 'device_path': P['cam2']},
        {'index': 5, 'name': "OBS Virtual Camera", 'device_path': ""}]
CAL4 = {k: P[k] for k in ('yolo', 'cam1', 'cam2', 'cam3')}
CAL5 = dict(P)
_enum, _load = cu.get_cameras_with_device_path, cu.load_calibration
try:
    cu.get_cameras_with_device_path = lambda: DEVS
    cu.load_calibration = lambda: CAL5
    res, _ = cu.get_calibrated_indices(auto_calibrate=False)
    check("5 calibrated cameras + OBS → every role by device path (yolo 0, cam1 2, cam2 4, cam3 1, cam4 3)",
          res == {'yolo': 0, 'cam1': 2, 'cam2': 4, 'cam3': 1, 'cam4': 3}, str(res))
    cu.load_calibration = lambda: CAL4
    res4, _ = cu.get_calibrated_indices(auto_calibrate=False)
    check("calibration without cam4 → 攝影機 5 absent (offline), the other four unchanged",
          res4 == {'yolo': 0, 'cam1': 2, 'cam2': 4, 'cam3': 1}, str(res4))
    cu.load_calibration = lambda: CAL5
    cu.get_cameras_with_device_path = lambda: [d for d in DEVS if d['index'] != 3]
    resu, _ = cu.get_calibrated_indices(auto_calibrate=False)
    check("攝影機 5 unplugged → cam4 absent, never guessed onto another camera", 'cam4' not in resu
          and resu == {'yolo': 0, 'cam1': 2, 'cam2': 4, 'cam3': 1}, str(resu))

    from detection import capture  # noqa: E402
    _gci = capture.get_calibrated_indices
    asked = []      # capture opens with CAP_MSMF → it must ask for MSMF indices (2026-11-27)
    capture.get_calibrated_indices = lambda **kw: (asked.append(kw.get('backend')),
                                                   ({'yolo': 0, 'cam1': 2, 'cam2': 4, 'cam3': 1, 'cam4': 3}, DEVS))[1]
    capture.refresh_camera_indices()
    check("capture.refresh_camera_indices → SURV_CAM_IDX has 攝影機 5", capture.SURV_CAM_IDX == {1: 2, 2: 4, 3: 1, 4: 3}
          and capture.YOLO_CAM_IDX == 0, str(capture.SURV_CAM_IDX))
    check("capture asks for the MSMF order (the backend it opens with)", asked == ['msmf'], str(asked))
    capture.get_calibrated_indices = lambda **kw: ({'yolo': 0, 'cam1': 2, 'cam2': 4, 'cam3': 1}, DEVS)
    capture.refresh_camera_indices()
    check("…not calibrated → logical 4 = None (offline), others unchanged", capture.SURV_CAM_IDX == {1: 2, 2: 4, 3: 1, 4: None},
          str(capture.SURV_CAM_IDX))
    capture.get_calibrated_indices = _gci
    check("capture state has an entry for 攝影機 5 (frames lock, online flag, frame count)",
          4 in capture.surv_locks and 4 in capture.surv_online and 4 in capture.surv_frame_counts)
finally:
    cu.get_cameras_with_device_path, cu.load_calibration = _enum, _load

# camera_setup.save_with_confirmation with 5 roles, on a temporary calibration file
import camera_setup as cs  # noqa: E402

tmpdir = tempfile.mkdtemp(prefix="cam5_cal_")
CALF = os.path.join(tmpdir, "camera_calibration.json")
fake = types.ModuleType("camera_utils")
fake.CALIBRATION_FILE = CALF
fake.get_cameras_with_device_path = lambda: DEVS
fake.load_calibration = lambda: json.load(open(CALF)) if os.path.exists(CALF) else {}
_mods, _input = sys.modules.get("camera_utils"), builtins.input
sys.modules["camera_utils"] = fake
builtins.input = lambda prompt="": "SAVE"
try:
    json.dump(CAL4, open(CALF, "w"), indent=2)
    cs.YOLO_IDX, cs.SURV_IDX_MAP = 0, {1: 2, 2: 4, 3: 1, 4: 3}
    cs.save_with_confirmation()
    saved = json.load(open(CALF))
    check("camera_setup: SAVE writes all 5 roles (cam4 = the PID 2704 camera) and keeps the old file as .bak",
          saved == CAL5 and json.load(open(CALF + ".bak")) == CAL4, str(saved))
    json.dump(CAL4, open(CALF, "w"), indent=2)
    cs.SURV_IDX_MAP = {1: 2, 2: 4, 3: 1, 4: None}
    cs.save_with_confirmation()
    check("camera_setup: 攝影機 5 missing → refuses, file untouched", json.load(open(CALF)) == CAL4)
    cs.SURV_IDX_MAP = {1: 2, 2: 4, 3: 1, 4: 2}
    cs.save_with_confirmation()
    check("camera_setup: two roles on one index → refuses, file untouched", json.load(open(CALF)) == CAL4)
    check("camera_setup: roles list = yolo + cam1..cam4", cs.ROLES == cu.ROLES)
finally:
    builtins.input = _input
    if _mods is None:
        sys.modules.pop("camera_utils", None)
    else:
        sys.modules["camera_utils"] = _mods


# ═══ B. detector._feed_surv_sighting ══════════════════════════════════════════════════
print("\n== B. detector: 攝影機 5 sightings ==")
from detection import detector as det  # noqa: E402

SIGHT, DPR = [], []
_orig_det = (det.update_sighting, det.update_occupancy_last_seen, det._cast_vote, det.dprint_on_change)
det.update_sighting = lambda *a, **k: SIGHT.append(("sight", a, k))
det.update_occupancy_last_seen = lambda n: SIGHT.append(("occ", n))
det._cast_vote = lambda cam, folder: True
det.dprint_on_change = lambda key, state, msg, **k: DPR.append(msg)
img = np.zeros((480, 640, 3), np.uint8)
RES = {'name': "TT", 'face_folder': "std2", 'status': "authorized", 'confidence': 0.66}
try:
    acfg.CAM5_LIVE_SIGHTINGS = False
    st.cam5_shadow_seen.clear()
    events.last_recognized_frames.pop("std2", None)
    det._feed_surv_sighting(4, "TT", RES, False, False, img)
    check("flag off: no update_sighting, no occupancy, no event-capture frame",
          not SIGHT and "std2" not in events.last_recognized_frames, str(SIGHT))
    check("flag off: remembered for the EXIT line + a '🧪 CAM5' line", "std2" in st.cam5_shadow_seen
          and DPR and DPR[-1].startswith("🧪 CAM5 (攝影機5) sees TT") and "log-only" in DPR[-1], str(DPR[-1:]))
    acfg.CAM5_LIVE_SIGHTINGS = True
    det._feed_surv_sighting(4, "TT", RES, False, False, img)
    check("flag on: update_sighting(std2, TT, 4) with no door / exit-zone flag + occupancy",
          SIGHT == [("sight", ("std2", "TT", 4), {'confidence': 0.66, 'in_door': False}), ("occ", "TT")], str(SIGHT))
    calls = {}
    for flag in (False, True):
        acfg.CAM5_LIVE_SIGHTINGS = flag
        SIGHT.clear()
        det._feed_surv_sighting(2, "TT", RES, True, True, img)
        det._feed_surv_sighting(3, "TT", RES, True, False, img)
        calls[flag] = list(SIGHT)
    check("攝影機 3 / 4 sightings are the same with the flag on or off", calls[False] == calls[True]
          and len(calls[False]) == 4, str(calls[False]))
    check("detector buffers exist for every surveillance camera",
          set(det.best_frame_buffers) == set(dcfg.SURV_IDS) == set(det.best_frame_locks))
finally:
    det.update_sighting, det.update_occupancy_last_seen, det._cast_vote, det.dprint_on_change = _orig_det
    acfg.CAM5_LIVE_SIGHTINGS = FLAGS0[0]


# ═══ C. state machine ══════════════════════════════════════════════════════════════════
print("\n== C. state machine ==")
CLOCK = [datetime(2026, 11, 14, 14, 0).timestamp()]
_real_time, _real_sleep = time.time, time.sleep
LOG, ERRS, CALLS, DPRINT = [], [], [], []


class FakeDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(CLOCK[0])


class SyncThread:
    def __init__(self, target, args=(), daemon=None, kwargs=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


_sm_orig = {k: getattr(sm, k) for k in ("elog", "log_error", "_do_notify_enter", "_do_notify_exit", "record_entry",
                                        "record_exit", "threading", "datetime", "dprint_on_change", "print")
            if hasattr(sm, k)}
_st_orig = {k: getattr(st, k) for k in ("elog", "log_error", "log_room_event", "record_exit", "threading")}
_save_cap = events._save_event_capture


def wire():
    sm.elog = LOG.append
    sm.log_error = lambda key, msg, interval=60: ERRS.append(msg)
    sm._do_notify_enter = lambda *a: CALLS.append(("notify ENTER",) + a)
    sm._do_notify_exit = lambda *a: CALLS.append(("notify EXIT", a[0], a[1], round(a[2]), a[3]))
    sm.record_entry = lambda name: CALLS.append(("record_entry", name))
    sm.record_exit = lambda name: CALLS.append(("record_exit", name))
    sm.threading = types.SimpleNamespace(Thread=SyncThread, Lock=__import__("threading").Lock)
    sm.datetime = FakeDT
    sm.dprint_on_change = lambda key, state, msg, **k: DPRINT.append(msg)
    st.elog = LOG.append
    st.log_error = lambda key, msg, interval=60: ERRS.append(msg)
    st.log_room_event = lambda *a: CALLS.append(("db",) + a)
    st.record_exit = lambda name: CALLS.append(("record_exit", name))
    st.threading = types.SimpleNamespace(Thread=SyncThread, Lock=__import__("threading").Lock)
    events._save_event_capture = lambda *a, **k: None


def unwire():
    for k, v in _sm_orig.items():
        setattr(sm, k, v)
    for k, v in _st_orig.items():
        setattr(st, k, v)
    events._save_event_capture = _save_cap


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


def person(name, entered_ago, seen, pending_ago=None, door_ago=None):
    """inside; seen = {cam: seconds ago} (cam 4 = 攝影機 5)"""
    now = CLOCK[0]
    cams = (1, 2, 3, 'yolo') + ((4,) if 4 in seen else ())
    return {
        'name': name, 'inside': True,
        'entered_at': FakeDT.now() - timedelta(seconds=entered_ago),
        'entered_at_timestamp': now - entered_ago,
        'last_seen': {c: (now - seen[c] if c in seen else 0) for c in cams},
        'last_confidence': {c: (0.62 if c in seen else 0.0) for c in cams},
        'exit_pending': pending_ago is not None,
        'exit_started_at': now - pending_ago if pending_ago is not None else 0,
        'last_door_seen': now - door_ago if door_ago is not None else 0,
        'last_exit_zone_seen': 0,
    }


def fresh(live=False):
    acfg.CAM5_LIVE_SIGHTINGS = live
    acfg.LIVE_EXIT_NEEDS_DOOR, acfg.LIVE_ENTER_NEEDS_DOOR = False, False   # gate log-only: these are not gate tests
    st.person_state.clear()
    st.cam5_shadow_seen.clear()
    st.cam1_last_unknown_time = 0.0
    LOG.clear(), ERRS.clear(), CALLS.clear(), DPRINT.clear()
    dg._reset_for_tests()
    dg._health.update(hb=CLOCK[0], ok_since=CLOCK[0] - 3600, why="")


def exits():
    return [c for c in CALLS if c[0] == "notify EXIT"]


_gate_flags = (acfg.LIVE_EXIT_NEEDS_DOOR, acfg.LIVE_ENTER_NEEDS_DOOR)
time.time = lambda: CLOCK[0]
wire()
try:
    # C1 flag off: the absence EXIT happens exactly as before + the 🧪 line
    fresh(live=False)
    CLOCK[0] -= 10
    st.note_cam5_shadow("std2", 0.64)          # 攝影機 5 saw TT 10 s before the EXIT
    CLOCK[0] += 10
    st.person_state["std2"] = person("TT", entered_ago=900, seen={2: 60}, pending_ago=20)
    tick()
    c5 = [l for l in LOG if l.startswith("🧪 CAM5")]
    check("off: absence EXIT goes ahead (攝影機 5 is not a sighting)", len(exits()) == 1 and not st.person_state["std2"]["inside"])
    check("off: '🧪 CAM5 | TT | EXIT (absence): 攝影機5 saw them 10s before … would have kept them inside'",
          len(c5) == 1 and "EXIT (absence)" in c5[0] and "10s before" in c5[0] and "kept them inside" in c5[0], str(c5))
    check("off: the 🧪 line comes after the 🚪 EXIT line", LOG.index(c5[0]) > next(i for i, l in enumerate(LOG)
                                                                                 if l.startswith("🚪 EXIT")))
    fresh(live=False)
    st.person_state["std2"] = person("TT", entered_ago=900, seen={2: 60}, pending_ago=20)
    tick()
    check("off: nobody at 攝影機 5 → the same EXIT, no 🧪 line", len(exits()) == 1 and not [l for l in LOG if "CAM5" in l])

    # C2 flag on: seen only by 攝影機 5 → stays; once it lost them → the absence path as for any camera
    fresh(live=True)
    st.person_state["std2"] = person("TT", entered_ago=900, seen={2: 600, 4: 5})
    tick()
    x_stay = not exits() and not st.person_state["std2"]["exit_pending"]
    adv(60); tick()
    x_pend = st.person_state["std2"]["exit_pending"] and not exits()
    adv(16); tick()
    check("on: 攝影機 5 sees them → no EXIT; 60 s unseen → pending; +16 s → EXIT (absence)",
          x_stay and x_pend and len(exits()) == 1, str(CALLS))
    check("on: the EXIT's last camera is 攝影機 5 (room_events.cam_id 4)", exits() and exits()[0][4] == 4, str(exits()))
    check("on: no 🧪 line (the flag is on)", not [l for l in LOG if l.startswith("🧪 CAM5")])

    # C3 flag on: pending EXIT cancelled while only 攝影機 5 still sees them
    fresh(live=True)
    st.person_state["std2"] = person("TT", entered_ago=900, seen={2: 120, 4: 10}, pending_ago=20)
    tick()
    check("on: pending EXIT + 攝影機 5 saw them 10 s ago → no EXIT, pending cleared",
          not exits() and not st.person_state["std2"]["exit_pending"], str(CALLS))

    # C4 flag on: door path — seen at the door 40 s ago, only 攝影機 5 still sees them → no EXIT, says CAM5
    fresh(live=True)
    st.person_state["std2"] = person("TT", entered_ago=900, seen={1: 40, 4: 8}, door_ago=40)
    tick()
    check("on: door path vetoed by 攝影機 5 ('no EXIT — CAM5(攝影機5) still visible')",
          not exits() and any("CAM5(攝影機5) still visible" in m for m in DPRINT), str(DPRINT[-2:]))
    fresh(live=False)
    st.person_state["std2"] = person("TT", entered_ago=900, seen={1: 40}, door_ago=40)
    tick()
    check("off: the same door-path case without 攝影機 5 data → EXIT (door path), as before",
          len(exits()) == 1 and any("seen in door, then disappeared" in l for l in LOG if l.startswith("🚪"))
          and any("EXIT (door path)" in l for l in LOG if l.startswith("🚧")), str(LOG[:2]))

    # C5 equivalence: without a cam-4 sighting the inside-camera max() is the old one
    rnd = random.Random(5)
    same = True
    for _ in range(3000):
        ls = {c: rnd.choice([0, 0, rnd.uniform(1, 1e6)]) for c in (1, 2, 3, 'yolo')}
        new = sm._last_inside({'last_seen': ls})
        old = max(((float(ls.get(c, 0)), c) for c in (1, 3, 'yolo')), key=lambda x: x[0])
        same &= new == old
    check("no cam-4 sighting → _last_inside identical to the old (1, 3, 'yolo') result on 3000 random states", same)

    # C6 stale cleanup
    fresh(live=False)
    CLOCK[0] -= 100
    st.note_cam5_shadow("std2", 0.6)
    CLOCK[0] += 100
    st.person_state["std2"] = person("TT", entered_ago=3600, seen={2: 400})
    st._cleanup_stale_occupants()
    c5 = [l for l in LOG if l.startswith("🧪 CAM5")]
    check("off: stale EXIT as before + '🧪 CAM5 … EXIT (stale): 攝影機5 saw them 100s before … would have come later'",
          any(l.startswith("🚪 EXIT  | TT | stale") for l in LOG) and len(c5) == 1 and "EXIT (stale)" in c5[0]
          and "100s before" in c5[0] and "come later" in c5[0], str(LOG))
    fresh(live=True)
    st.person_state["std2"] = person("TT", entered_ago=3600, seen={2: 400, 4: 100})
    st._cleanup_stale_occupants()
    check("on: 攝影機 5 saw them 100 s ago → no stale EXIT", st.person_state["std2"]["inside"] and not LOG, str(LOG))
    fresh(live=False)
    CLOCK[0] -= 2000
    st.note_cam5_shadow("std2", 0.6)
    CLOCK[0] += 2000
    st.person_state["std2"] = person("TT", entered_ago=3600, seen={2: 400})
    st._cleanup_stale_occupants()
    check("off: 攝影機 5 sighting older than 15 min → no 🧪 line (nothing it would change)",
          any(l.startswith("🚪 EXIT") for l in LOG) and not [l for l in LOG if "CAM5" in l])
finally:
    unwire()
    time.time = _real_time
    acfg.CAM5_LIVE_SIGHTINGS = FLAGS0[0]
    acfg.LIVE_EXIT_NEEDS_DOOR, acfg.LIVE_ENTER_NEEDS_DOOR = _gate_flags
    st.person_state.clear()
    st.cam5_shadow_seen.clear()


# ═══ D. door_logic ═════════════════════════════════════════════════════════════════════
print("\n== D. door_logic ==")


def kinds(kind, who=None):
    return [s for s in SINK if s[0] == kind and (who is None or s[1] == who)]


def dfresh(inside_flag):
    acfg.SHADOW_CAM5_INSIDE = inside_flag
    dl._reset_for_tests()
    SINK.clear()


def read(cam, ts, who="X", conf=0.62, fw=60, yaw=5, pitch=0, near=False, track=1, area=0.05, first=None):
    dl.on_read(cam, ts, who, who, True, conf=conf, face_w=fw, yaw=yaw, pitch=pitch, near=near, track=track,
               area=area, track_first_ts=ts if first is None else first)


def enter_via_A(who, t):
    read(2, t, who)
    read(3, t + 4, who)


t = datetime(2026, 11, 14, 14, 0).timestamp()
try:
    dfresh(False)
    read(4, t)
    rl = kinds("READ")
    check("off: 攝影機 5 read → one READ line '攝影機5 … log-only', no person entry, no CORRECT",
          len(rl) == 1 and rl[0][2].startswith("攝影機5 t1") and "log-only (SHADOW_CAM5_INSIDE=False)" in rl[0][2]
          and "X" not in dl._people and not kinds("CORRECT"), str(SINK))
    dfresh(False)
    enter_via_A("X", t)
    last_any = dl._people["X"]["last_any"]
    read(4, t + 600)
    check("off: a 攝影機 5 read of someone inside changes nothing (EXIT T clock not refreshed)",
          dl._people["X"]["last_any"] == last_any)

    dfresh(True)
    read(4, t, yaw=5, pitch=10)
    cr = kinds("CORRECT", "X")
    check("on, door shut: frontal 攝影機 5 read of someone outside → CORRECT (silent, notify no)",
          len(cr) == 1 and "攝影機5 read" in cr[0][2] and cr[0][2].endswith("notify no (silent fix)")
          and dl.snapshot()['inside'] == ["X"], str(SINK))
    check("on: never an ENTER of its own", not kinds("ENTER") and not kinds("PENDING"))
    dfresh(True)
    read(4, t, yaw=50, track=3); read(4, t + 1, yaw=55, track=3)
    check("on: side-on read (yaw 50°) → one HINT per track, no CORRECT",
          len(kinds("HINT", "X")) == 1 and "攝影機5 corrects on frontal faces only" in kinds("HINT")[0][2]
          and not kinds("CORRECT"))
    dfresh(True)
    read(4, t, yaw=5, pitch=-50)
    check("on: looking-down read (pitch −50°) → no CORRECT", not kinds("CORRECT"))
    dfresh(True)
    dl.on_door(True, t); read(4, t + 1)
    check("on, door open: 攝影機 5 read of someone outside → nothing (no CORRECT / ENTER / PENDING)",
          not kinds("CORRECT") and not kinds("ENTER") and not kinds("PENDING"))
    dfresh(True)
    dl.on_door(True, t); dl.on_door(False, t + 3); read(4, t + 3.5)
    check("on: within SHADOW_SETTLE_SEC after the shut → not yet inside evidence", not kinds("CORRECT"))

    # pending ENTER (rule A, door open) confirmed by 攝影機 5 after the door shut
    dfresh(True)
    dl.on_door(True, t); read(2, t - 3); read(3, t + 2, track=7)
    x_pend = bool(kinds("PENDING")) and not kinds("ENTER")
    dl.on_door(False, t + 5); read(4, t + 8, track=9)
    en = kinds("ENTER", "X")
    check("on: PENDING ENTER confirmed by a 攝影機 5 read after the door shut",
          x_pend and len(en) == 1 and "攝影機5 read" in en[0][2], str(SINK[-3:]))
    dfresh(False)
    dl.on_door(True, t); read(2, t - 3); read(3, t + 2, track=7)
    dl.on_door(False, t + 5); read(4, t + 8, track=9)
    check("off: the same 攝影機 5 read does not confirm it", not kinds("ENTER"))

    # EXIT D candidate cancelled by 攝影機 5
    dfresh(True)
    enter_via_A("X", t); read(1, t + 100, near=True, fw=80, yaw=5, track=4)
    dl.on_door(True, t + 103); dl.on_door(False, t + 106); read(4, t + 110, track=9)
    check("on: EXIT D candidate cancelled by a 攝影機 5 read after the door shut",
          len(kinds("CAND")) == 1 and len(kinds("CANCEL")) == 1 and "攝影機5 read" in kinds("CANCEL")[0][2])

    # EXIT T kept away
    for flag in (False, True):
        dfresh(flag)
        enter_via_A("X", t)
        for k in (30, 60, 90):
            read(4, t + k * 60, track=k)
        dl.tick(t + 100 * 60)
        e = kinds("EXIT", "X")
        if flag:
            check("on: 攝影機 5 reads every 30 min keep EXIT T away (100 min after the ENTER: still inside)",
                  not e and dl.snapshot()['inside'] == ["X"], str(e))
        else:
            check("off: the same reads do not → EXIT T", len(e) == 1 and "rule T" in e[0][2], str(e))

    # identified 攝影機 5 track seen every frame (on_track_seen) = evidence only with the flag
    dfresh(True)
    enter_via_A("X", t)
    dl.on_track_seen(4, t + 3000, 5, 0.04, "X")
    check("on: identified 攝影機 5 track in view refreshes EXIT T", dl._people["X"]["last_any"] == t + 3000)
    dfresh(False)
    enter_via_A("X", t)
    dl.on_track_seen(4, t + 3000, 5, 0.04, "X")
    check("off: not", dl._people["X"]["last_any"] < t + 3000)

    # strangers inside
    NOTES = []
    _dl_hooks = (dl.notify_fn, dl.photo_saver, dl.guest_store, dl.live_inside_fn)
    dl.notify_fn = lambda text, photo: NOTES.append(text)
    dl.photo_saver = lambda name, jpg: f"guest/{name}"
    dl.guest_store, dl.live_inside_fn = None, None
    emb = np.ones(512, np.float32) / np.sqrt(512)
    try:
        dfresh(False)
        dl.on_stranger_seen(4, t + 100, emb, b"\xff\xd8x", 60.0)
        check("off: stranger face at 攝影機 5 → nothing (no GUEST / GUESTHINT, no Telegram)",
              not kinds("GUEST") and not kinds("GUESTHINT") and not NOTES)
        dfresh(True)
        dl.on_stranger_seen(4, t + 100, emb, b"\xff\xd8x", 60.0)
        g = kinds("GUEST", "late")
        check("on, door shut, no member inside: stranger face at 攝影機 5 → late 陌生人 + Telegram",
              len(g) == 1 and "at 攝影機5" in g[0][2] and NOTES and "陌生人" in NOTES[0], str(SINK[-2:]))
        dfresh(True)
        NOTES.clear()
        enter_via_A("std2", t)
        dl.on_stranger_seen(4, t + 100, emb, b"\xff\xd8x", 60.0)
        check("on: with a member inside → GUESTHINT only, no Telegram", not kinds("GUEST") and kinds("GUESTHINT")
              and "攝影機5" in kinds("GUESTHINT")[0][2] and not NOTES)
        dfresh(True)
        NOTES.clear()
        dl.on_door(True, t + 90)
        dl.on_stranger_seen(4, t + 100, emb, b"\xff\xd8x", 60.0)
        check("on, door open: a stranger face at 攝影機 5 proves nothing → no row, no Telegram",
              not kinds("GUEST") and not NOTES)
    finally:
        dl.notify_fn, dl.photo_saver, dl.guest_store, dl.live_inside_fn = _dl_hooks
    dl.on_count(4, t, 2, None, "t1 X centre h0.40 face 40px")
    check("COUNT line names 攝影機5", kinds("COUNT") and kinds("COUNT")[-1][1] == "攝影機5")
    dl.on_track_end(4, {'tid': 3, 'first_ts': t, 'last_ts': t + 5, 'obs': 3, 'first_area': 0.03, 'last_area': 0.03,
                        'max_area': 0.03, 'reads': ["X 0.61"], 'faces': 1, 'ident': "X", 'near': False,
                        'direction': 'still', 'guest': None})
    check("TRACK line names 攝影機5", kinds("TRACK") and kinds("TRACK")[-1][1] == "攝影機5 t3")
finally:
    acfg.SHADOW_CAM5_INSIDE = FLAGS0[1]
    dl._reset_for_tests()
    SINK.clear()


# ═══ E. door_vision reader ═══════════════════════════════════════════════════════════════
print("\n== E. door_vision reader ==")
from detection import door_vision as dv  # noqa: E402

rd = dv._Reader()
rd.app = object()                                   # "model loaded" — rd.read is stubbed below
_db_ready, _orig_dv = fu._db_ready, (dl.on_read, dl.on_track_seen, dv._note_guest_face)
fu._db_ready = True
ONREAD, SEEN, GUESTF = [], [], []
dl.on_read = lambda cam, ts, folder, name, ok, **k: ONREAD.append((cam, folder))
dl.on_track_seen = lambda cam, ts, tid, area, ident: SEEN.append((cam, ident))
dv._note_guest_face = lambda cam, ts, t, r, img: GUESTF.append(cam)
emb5 = np.ones(512, np.float32) / np.sqrt(512)
rd.read = lambda cam, im, box: {'face': True, 'fw': 70.0, 'fh': 80.0, 'accepted': True, 'best': "std2", 'best_d': 0.36,
                                'second': None, 'second_d': None, 'yaw': 5.0, 'pitch': 10.0, 'det': 0.8,
                                'reason': None, 'emb': emb5}
B1 = (300, 100, 380, 330)
try:
    for flag in (False, True):
        acfg.SHADOW_CAM5_INSIDE = flag
        ONREAD.clear(), SEEN.clear(), GUESTF.clear()
        rd.trackers[4] = dv.Tracker()
        rd.process(4, 100.0, img, [B1])
        tr = next(iter(rd.trackers[4].tracks.values()))
        names = dv.capture.surv_box_names.get(4)
        if not flag:
            check("off: 攝影機 5 track read → identity std2 (name on its web box), on_read(4, std2)",
                  tr['ident'] == "std2" and names and names[0][1] == "std2" and ONREAD == [(4, "std2")], f"{ONREAD} {names}")
            check("off: no on_track_seen, no guest-face data for 攝影機 5", not SEEN and not GUESTF, f"{SEEN} {GUESTF}")
        else:
            check("on: on_track_seen(4, std2) every frame + guest-face data", SEEN == [(4, "std2")] and GUESTF == [4],
                  f"{SEEN} {GUESTF}")
    # SHADOW_CAM5_READ gate on the hooks
    _started, _dsh = dv._started[0], dcfg.DOOR_SHADOW
    dv._started[0], dcfg.DOOR_SHADOW = True, True
    try:
        for flag in (False, True):
            dcfg.SHADOW_CAM5_READ = flag
            with dv._pending_lock:
                dv._pending.clear(), dv._still.clear()
            dv.submit_surv(4, 200.0, img, [])
            dv.note_still(4, 201.0)
            with dv._pending_lock:
                got = (4 in dv._pending, 4 in dv._still)
            check(f"SHADOW_CAM5_READ={flag}: 攝影機 5 frames {'reach' if flag else 'do not reach'} the reader",
                  got == (flag, flag), str(got))
            dv.submit_surv(2, 200.0, img, [])
            with dv._pending_lock:
                check(f"SHADOW_CAM5_READ={flag}: 攝影機 3 frames always reach it", 2 in dv._pending)
    finally:
        dv._started[0], dcfg.DOOR_SHADOW = _started, _dsh
        dcfg.SHADOW_CAM5_READ = FLAGS0[2]
        with dv._pending_lock:
            dv._pending.clear(), dv._still.clear()
    # COUNT for 攝影機 5 (real door_logic.on_count)
    dl.on_read, dl.on_track_seen, dv._note_guest_face = _orig_dv
    acfg.SHADOW_CAM5_INSIDE = False
    rd.app = None
    rd.trackers[4] = dv.Tracker()
    rd.count_state.clear()
    _online = dv.capture.surv_online.get(4)
    dv.capture.surv_online[4] = True
    SINK.clear()
    rd.process(4, 300.0, img, [B1, (40, 120, 120, 330)])
    rd.still(4, 302.5)
    c = kinds("COUNT", "攝影機5")
    check("COUNT: 2 people in 攝影機 5 view → 'COUNT | 攝影機5 | 2 people in view (first count)'",
          len(c) == 1 and c[0][2].startswith("2 people in view (first count)"), str(SINK))
    dcfg.SHADOW_CAM5_READ = False
    SINK.clear()
    rd.count_state.clear()
    rd.still(4, 310.0); rd.still(4, 313.0)
    check("SHADOW_CAM5_READ=False → no COUNT line for 攝影機 5", not kinds("COUNT"))
    dv.capture.surv_online[4] = _online
finally:
    fu._db_ready = _db_ready
    dl.on_read, dl.on_track_seen, dv._note_guest_face = _orig_dv
    acfg.SHADOW_CAM5_INSIDE = FLAGS0[1]
    dcfg.SHADOW_CAM5_READ = FLAGS0[2]


# ═══ F. app.py ═════════════════════════════════════════════════════════════════════════
print("\n== F. app.py ==")
import app as appmod  # noqa: E402

check("_surv_source: cam1..cam4 → 1..4; cam5 / cam / yolo / junk → None",
      [appmod._surv_source(s) for s in ("cam1", "cam2", "cam3", "cam4")] == [1, 2, 3, 4]
      and all(appmod._surv_source(s) is None for s in ("cam5", "cam", "yolo", "camx", "", None)))
c = appmod.app.test_client()
with c.session_transaction() as s:
    s["user_id"], s["username"] = 1, "test"
_frames = dict(appmod.capture.surv_frames)
_online = dict(appmod.capture.surv_online)
try:
    appmod.capture.surv_online.update({1: True, 2: False, 3: True, 4: True})
    r = c.get('/api/cameras/status')
    check("/api/cameras/status has '4' (攝影機 5)", r.status_code == 200 and r.get_json() == {"1": True, "2": False,
                                                                                         "3": True, "4": True},
          str(r.get_json()))
    appmod.capture.surv_frames[4] = b"\xff\xd8cam5"
    r = c.get('/api/face/capture-entry?cam=cam4')
    check("/api/face/capture-entry?cam=cam4 → the 攝影機 5 frame", r.status_code == 200 and r.data == b"\xff\xd8cam5")
    r = c.get('/api/face/capture-entry?cam=cam5')
    check("…?cam=cam5 (no such camera) → 503", r.status_code == 503)
    check("/video_feed/5 → 400, /video_feed/4 accepted (route only, stream not read)",
          c.get('/video_feed/5').status_code == 400 and 4 in appmod.dcfg.SURV_IDS)
finally:
    appmod.capture.surv_frames.clear()
    appmod.capture.surv_frames.update(_frames)
    appmod.capture.surv_online.clear()
    appmod.capture.surv_online.update(_online)

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:")
    for f in FAIL:
        print("  " + f)
sys.exit(1 if FAIL else 0)
