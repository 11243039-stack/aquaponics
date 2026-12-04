"""Tests for the 攝影機設定 page (camera_map.py + /api/cameras/* in app.py + capture.freeze_calibration), 2026-12-04.

Run: python -X utf8 test_camera_map.py — temporary calibration file, fake camera lists (no camera is listed or opened),
no DB, no Telegram, no real log lines. The real detection/camera_calibration.json is never read or written.
  A. short ids, same-device rule        B. snapshot (what the page shows)
  C. validate (the save rules)          D. save (version, backup, read-back, restore, pending)
  E. capture: freeze keeps this run on the old mapping, ROLE_PATHS
  F. routes (login, flag, map, preview, save, conflict, no confirm)
"""
import json
import logging
import os
import sys
import tempfile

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

from detection import camera_utils as cu  # noqa: E402

REAL_FILE = cu.CALIBRATION_FILE
with open(REAL_FILE, 'rb') as f:
    REAL_BYTES = f.read()
TMP = tempfile.mkdtemp(prefix="camera_map_test_")
cu.CALIBRATION_FILE = os.path.join(TMP, "camera_calibration.json")

G = "#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\\global"
LOGI = r"\\?\usb#vid_046d&pid_0825&mi_00#6&1bea6145&0&0000" + G
A = r"\\?\usb#vid_09da&pid_2695&mi_00#6&1ef6c55d&1&0000" + G       # root port 10
B = r"\\?\usb#vid_09da&pid_2695&mi_00#7&1fabf1a1&0&0000" + G       # hub port 4
C = r"\\?\usb#vid_09da&pid_2695&mi_00#6&6abc77d&1&0000" + G        # root port 5
FIVE = r"\\?\usb#vid_09da&pid_2704&mi_00#6&e81ca4b&0&0000" + G
A2 = r"\\?\usb#vid_09da&pid_2695&mi_00#6&1ef6c55d&2&0000" + G      # A after pnputil: instance counter bumped
NEW = r"\\?\usb#vid_09da&pid_2695&mi_00#6&99999999&0&0000" + G     # an A4tech on a port never used before
SAVED = {'yolo': LOGI, 'cam1': A, 'cam2': B, 'cam3': C, 'cam4': FIVE}

DEVICES = []                                           # DirectShow list the fakes return


def dshow(*paths):
    DEVICES[:] = [{'index': i, 'name': 'A4tech' if 'pid_2695' in p else 'cam', 'device_path': p} for i, p in enumerate(paths)]
    return DEVICES


def mf_list():
    return [{'index': len(DEVICES) - 1 - i, 'name': d['name'], 'key': cu.dev_key(d['device_path'])}
            for i, d in enumerate(DEVICES)]                # Media Foundation order reversed (as after 11-18)


cu.get_cameras_with_device_path = lambda: list(DEVICES)
cu.get_msmf_devices = mf_list


def write_cal(d):
    with open(cu.CALIBRATION_FILE, 'w', encoding='utf-8') as f:
        json.dump(d, f, indent=2)


def read_cal():
    with open(cu.CALIBRATION_FILE, encoding='utf-8') as f:
        return json.load(f)


dshow(LOGI, A, B, C, FIVE)
write_cal(SAVED)
import camera_map as cm  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


# ═══ A ═══════════════════════════════════════════════════════════════════════════
print("== A. ids ==")
check("short id = vid:pid · port hash", cm.short_id(A) == "09DA:2695 · 6&1ef6c55d", cm.short_id(A))
check("Logitech short id", cm.short_id(LOGI) == "046D:0825 · 6&1bea6145", cm.short_id(LOGI))
check("same device: exact path", cm._same_device(A, A))
check("same device: only the instance counter differs (same USB port)", cm._same_device(A, A2))
check("another port is another device", not cm._same_device(A, B) and not cm._same_device(A, NEW))
check("empty is never the same device", not cm._same_device(None, A) and not cm._same_device("", ""))

# ═══ B ═══════════════════════════════════════════════════════════════════════════
print("== B. snapshot ==")
online = {'yolo': True, 'cam1': True, 'cam2': True, 'cam3': False, 'cam4': True}
s = cm.snapshot(cu.get_cameras_with_device_path(), mf_list(), dict(SAVED), online)
check("5 positions in order 攝影機 1–5", [r['tile'] for r in s['roles']] == [1, 2, 3, 4, 5])
check("5 lenses lettered A–E", [d['key'] for d in s['devices']] == list("ABCDE"))
check("lens shows which position shows it now (only when that position is online)",
      [d['shown_by'] for d in s['devices']] == ['yolo', 'cam1', 'cam2', None, 'cam4'], [d['shown_by'] for d in s['devices']])
check("MSMF index matched by device, not by DirectShow order",
      [d['msmf_index'] for d in s['devices']] == [4, 3, 2, 1, 0])
check("saved camera found for every position", all(r['saved_present'] for r in s['roles']))
check("settings are per position (攝影機 2 has the 80-px crop rule, 攝影機 1 runs at 10 fps)",
      s['roles'][1]['settings']['min_crop'] == 80 and s['roles'][0]['settings']['fps'] == 10
      and s['roles'][2]['settings']['min_crop'] is None)
check("version = hash of the file, no pending save", s['version'] == cm.version() and s['pending'] is None)
dshow(LOGI, A2, B, FIVE)                               # C unplugged, A re-created on the same port
s = cm.snapshot(cu.get_cameras_with_device_path(), mf_list(), {}, {})
check("unplugged saved camera → saved_present None", s['roles'][3]['saved_present'] is None)
check("counter-bumped camera still found, as its current path", s['roles'][1]['saved_present'] == A2)
write_cal({})
os.remove(cu.CALIBRATION_FILE)
s = cm.snapshot(cu.get_cameras_with_device_path(), None, {}, {})
check("no file → file_exists False, nothing saved, MF list missing → no MSMF index",
      not s['file_exists'] and all(r['saved'] is None for r in s['roles'])
      and all(d['msmf_index'] is None for d in s['devices']))

# ═══ C ═══════════════════════════════════════════════════════════════════════════
print("== C. validate ==")
devs = dshow(LOGI, A, B, C, FIVE)


def refused(name, mapping, saved=SAVED, devices=None):
    try:
        cm.validate(mapping, devices or devs, saved)
        check(name, False, "accepted")
    except ValueError as e:
        check(name + f" ({e})", True)


swap = {**SAVED, 'cam1': B, 'cam2': A}
out, ch = cm.validate(swap, devs, SAVED)
check("swap 攝影機 2 ↔ 3 → 2 changes", [c[0] for c in ch] == ['cam1', 'cam2'], ch)
check("same as saved → no changes", cm.validate(dict(SAVED), devs, SAVED)[1] == [])
refused("a position left empty", {**SAVED, 'cam3': ''})
refused("a position missing", {k: v for k, v in SAVED.items() if k != 'cam4'})
refused("two positions, one camera", {**SAVED, 'cam1': B})
refused("two positions, one camera (counter variant)", {**SAVED, 'cam1': A2, 'cam2': A}, devices=dshow(LOGI, A, A2, B, C, FIVE))
devs = dshow(LOGI, A, B, C, FIVE)
refused("a camera that is not plugged in (and not this position's own)", {**SAVED, 'cam3': NEW})
refused("unknown key", {**SAVED, 'cam9': NEW})
refused("not an object", [A, B])
devs = dshow(LOGI, A, B, FIVE)                         # C unplugged
out, ch = cm.validate(dict(SAVED), devs, SAVED)
check("an unplugged camera may keep its own position", ch == [] and out['cam3'] == C)
refused("…but not move to another position", {**SAVED, 'cam1': C, 'cam3': A}, devices=devs)

# ═══ D ═══════════════════════════════════════════════════════════════════════════
print("== D. save ==")
devs = dshow(LOGI, A, B, C, FIVE)
write_cal(SAVED)
v0 = cm.version()
FROZE = []
try:
    cm.save(swap, "0000", "tester", devs)
    check("stale version → LookupError", False, "accepted")
except LookupError:
    check("stale version → LookupError, file untouched", read_cal() == SAVED)
ch, bk = cm.save(dict(SAVED), v0, "tester", devs, before_write=FROZE.append)
check("no change → nothing written, no backup, freeze not called", ch == [] and bk is None and not FROZE)
ch, bk = cm.save(swap, v0, "tester", devs, before_write=FROZE.append)
check("swap saved: file = new mapping", read_cal() == swap, read_cal())
check("backup holds the old file", bk and os.path.exists(bk) and json.load(open(bk, encoding='utf-8')) == SAVED)
check("freeze called with the OLD mapping before the write", FROZE == [SAVED])
check("pending: who + 2 changes with short ids",
      cm._pending.get('by') == "tester" and [c['tile'] for c in cm._pending['changes']] == [2, 3]
      and cm._pending['changes'][0]['new'] == cm.short_id(B))
check("describe() names positions and ports", cm.describe(ch).startswith("攝影機 2: 09DA:2695 · 6&1ef6c55d → 09DA:2695 · 7&1fabf1a1"))
check("no .tmp left behind", not os.path.exists(cu.CALIBRATION_FILE + ".tmp"))
# write fails → old file back
v1 = cm.version()
real_replace = cm.os.replace


def boom(a, b):
    raise OSError("disk full")


cm.os.replace = boom
try:
    cm.save(dict(SAVED), v1, "tester", devs)
    check("write failure → OSError", False, "no error")
except OSError:
    check("write failure → OSError, the file before the attempt is back", read_cal() == swap)
cm.os.replace = real_replace
# read-back differs → restored
real_load = cm.load
cm.load = lambda: {} if FLIP[0] else real_load()
FLIP = [False]
orig_dump = cm.json.dump


def dump_then_flip(obj, f, **kw):
    orig_dump(obj, f, **kw)
    FLIP[0] = True


cm.json.dump = dump_then_flip
try:
    cm.save(dict(SAVED), cm.version(), "tester", devs)
    check("read-back mismatch → OSError", False, "no error")
except OSError:
    cm.load = real_load
    check("read-back mismatch → OSError, old file restored", read_cal() == swap)
cm.json.dump = orig_dump
cm.load = real_load

# ═══ E ═══════════════════════════════════════════════════════════════════════════
print("== E. capture ==")
cm._reset_for_tests()
write_cal(SAVED)
dshow(LOGI, A, B, C, FIVE)
from detection import capture  # noqa: E402

capture._frozen_calibration = None
capture.refresh_camera_indices()
check("refresh: indices from the file (MSMF order)", capture.SURV_CAM_IDX.get(1) == 3 and capture.YOLO_CAM_IDX == 4,
      (capture.YOLO_CAM_IDX, capture.SURV_CAM_IDX))
check("ROLE_PATHS = which camera each position shows", capture.ROLE_PATHS == SAVED, capture.ROLE_PATHS)
capture.freeze_calibration(dict(SAVED))
write_cal(swap)                                         # the page wrote the swap
capture.refresh_camera_indices()
check("after freeze: a reconnect keeps the old mapping until restart",
      capture.SURV_CAM_IDX.get(1) == 3 and capture.ROLE_PATHS['cam1'] == A, (capture.SURV_CAM_IDX, capture.ROLE_PATHS))
capture.freeze_calibration(dict(swap))
check("a second save does not move the freeze (it stays at what this run started with)",
      capture._frozen_calibration == SAVED)
capture._frozen_calibration = None
capture.refresh_camera_indices()
check("no freeze (= restart) → the new file is used", capture.ROLE_PATHS['cam1'] == B and capture.SURV_CAM_IDX.get(1) == 2)
capture.freeze_calibration({})
check("an empty old file never freezes", capture._frozen_calibration is None)

# ═══ F ═══════════════════════════════════════════════════════════════════════════
print("== F. routes ==")
import app as appmod  # noqa: E402

ELOG, ERRS = [], []
appmod.elog = ELOG.append
appmod.log_error = lambda key, msg, interval=60: ERRS.append((key, msg))
cm._reset_for_tests()
write_cal(SAVED)
capture._frozen_calibration = None
capture.refresh_camera_indices()
capture.yolo_online = True
capture.yolo_frame = b"\xff\xd8yolo"
for i in (1, 2, 3, 4):
    capture.surv_online[i] = i != 3
    capture.surv_frames[i] = b"\xff\xd8cam" + bytes([48 + i])
c = appmod.app.test_client()
check("page without login → redirect to /login", c.get('/cameras').status_code == 302)
check("API without login → 401", c.get('/api/cameras/map').status_code == 401
      and c.post('/api/cameras/map', json={}).status_code == 401
      and c.get('/api/cameras/preview/cam1').status_code == 401)
with c.session_transaction() as sess:
    sess['user_id'] = 3
    sess['username'] = 'tester'
check("page served", c.get('/cameras').status_code == 200)
r = c.get('/api/cameras/map')
j = r.get_json()
check("GET map: 5 positions, 5 lenses, 攝影機 4 offline", r.status_code == 200 and len(j['roles']) == 5
      and len(j['devices']) == 5 and j['roles'][3]['online'] is False, j if r.status_code != 200 else "")
r = c.get('/api/cameras/preview/cam1')
check("preview = raw frame of that position, not cached", r.status_code == 200 and r.data == b"\xff\xd8cam1"
      and "no-store" in r.headers.get("Cache-Control", ""), (r.status_code, r.data[:20], dict(r.headers)))
check("preview of 攝影機 1 (yolo)", c.get('/api/cameras/preview/yolo').data == b"\xff\xd8yolo")
check("preview of an offline position → 404", c.get('/api/cameras/preview/cam3').status_code == 404)
check("preview of an unknown position → 404", c.get('/api/cameras/preview/cam9').status_code == 404)
r = c.post('/api/cameras/map', json={'mapping': swap, 'version': j['version']})
check("save without confirm → 400, file untouched", r.status_code == 400 and read_cal() == SAVED)
r = c.post('/api/cameras/map', json={'mapping': {**SAVED, 'cam1': B}, 'version': j['version'], 'confirm': True})
check("duplicate camera → 400 with a message", r.status_code == 400 and "同一個鏡頭" in r.get_json()['error'])
r = c.post('/api/cameras/map', json={'mapping': swap, 'version': 'old', 'confirm': True})
check("stale version → 409", r.status_code == 409 and read_cal() == SAVED)
r = c.post('/api/cameras/map', json={'mapping': swap, 'version': j['version'], 'confirm': True})
check("save → 200, file = swap", r.status_code == 200 and r.get_json()['saved'] and read_cal() == swap, r.get_json())
check("one 📷 CAMERA MAP line naming the user and the restart",
      len(ELOG) == 1 and ELOG[0].startswith("📷 CAMERA MAP | 攝影機 2:") and "by tester" in ELOG[0] and "restart" in ELOG[0], ELOG)
check("capture frozen on the old mapping", capture._frozen_calibration == SAVED)
j2 = c.get('/api/cameras/map').get_json()
check("GET after save: pending shown, saved = new, still showing the old cameras",
      j2['pending'] and j2['pending']['by'] == 'tester' and j2['roles'][1]['saved'] == B
      and j2['devices'][1]['shown_by'] == 'cam1')
appmod.dcfg.CAMERA_WEB_REMAP = False
check("flag off → API 404", c.get('/api/cameras/map').status_code == 404
      and c.post('/api/cameras/map', json={'confirm': True}).status_code == 404
      and c.get('/api/cameras/preview/cam1').status_code == 404)
appmod.dcfg.CAMERA_WEB_REMAP = True
with open(os.path.join(ROOT, "detection", "config.py"), encoding="utf-8") as f:
    check("flag CAMERA_WEB_REMAP = True in detection/config.py", "\nCAMERA_WEB_REMAP = True\n" in f.read())

# ═══ real file untouched ══════════════════════════════════════════════════════════
with open(REAL_FILE, 'rb') as f:
    check("the real camera_calibration.json was never touched", f.read() == REAL_BYTES)
check("no error lines", not ERRS, ERRS)

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
