"""Tests for high-resolution capture (HIRES_CAPTURE, 2026-12-03; 攝影機 2–5 Full HD, 攝影機 1 HD).
No cameras, no Telegram, no DB, no log files. The face model is a fake.
  A. hires module: flag values, open sizes, split geometry (the 640×480 frame = the old field of view),
     odd camera sizes, box mapping, the hourly 🧪 HIRES summary
  B. every camera open in capture.py / detector.py asks hires.open_size (no hard-coded 640×480 left)
  C. live crops: off/log = the old 640×480 crop; on = the same crop cut from the high-res frame;
     log mode compares quietly (HIRES line + tally) and never changes the result
  D. shadow reader: on = high-res read with face sizes reported in 640-equivalent px (door_logic rules keep their
     meaning) while the size gate sees real pixels; log = 640 read decides + quiet HD read; guest photo source
  E. enrollment photo from a camera: full-res view when there is a high-res frame, the old web frame otherwise
Run: python -X utf8 test_hires.py"""
import logging
import os
import re
import sys
import types

import cv2
import numpy as np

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

for _h in list(_dl._logger.handlers):               # nor into detection/door_shadow_log.txt
    _dl._logger.removeHandler(_h)
_dl._logger.addHandler(logging.NullHandler())

from detection import config as dcfg  # noqa: E402
from detection import hires  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


def texture(w, h, seed=0):
    """Smooth random texture: resizing it keeps it recognisable (used to compare crops across resolutions)."""
    rng = np.random.default_rng(seed)
    small = rng.integers(0, 255, (h // 40 + 2, w // 40 + 2, 3), dtype=np.uint8)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC)


SAVED_MODE = dcfg.HIRES_CAPTURE

# ═══ A. hires module ═══════════════════════════════════════════════════════════
print("== A. hires module ==")
check("default is log-only (\"log\")", dcfg.HIRES_CAPTURE == "log")
for m, want in (("off", "off"), ("log", "log"), ("on", "on"), ("ON", "off"), (True, "off"), (None, "off")):
    dcfg.HIRES_CAPTURE = m
    check(f"HIRES_CAPTURE={m!r} → mode {want}", hires.mode() == want)
dcfg.HIRES_CAPTURE = "off"
check("off → every camera opens at 640×480",
      all(hires.open_size(c) == (640, 480) for c in ('yolo', 1, 2, 3, 4)))
dcfg.HIRES_CAPTURE = "log"
check("log → 攝影機 1 1280×960, 攝影機 2–5 1920×1080",
      hires.open_size('yolo') == (1280, 960) and all(hires.open_size(c) == (1920, 1080) for c in (1, 2, 3, 4)))
check("HIRES_VIEW inside HIRES_SIZE and 4:3 for every camera",
      all(0 <= x and 0 <= y and x + w <= dcfg.HIRES_SIZE[c][0] and y + h <= dcfg.HIRES_SIZE[c][1]
          and abs(w / h - 4 / 3) < 0.01 for c, (x, y, w, h) in dcfg.HIRES_VIEW.items()))
check("scale: A4tech 2.25, C270 ≈ 1.74 (measured 2026-12-03)",
      hires.scale(1) == 2.25 and abs(hires.scale('yolo') - 1.742) < 0.01, (hires.scale(1), hires.scale('yolo')))

# split: a marker at a known lo position must land there
for cam in ('yolo', 1, 4):
    W, H = dcfg.HIRES_SIZE[cam]
    hi = np.full((H, W, 3), 40, np.uint8)
    lx1, ly1, lx2, ly2 = 300, 200, 340, 260                     # marker in 640×480 coords
    hx1, hy1, hx2, hy2 = (int(round(v)) for v in hires.to_hi(cam, (lx1, ly1, lx2, ly2)))
    hi[hy1:hy2, hx1:hx2] = 255
    lo, hi_out = hires.split(cam, hi)
    ys, xs = np.where(lo[:, :, 0] > 150)
    got = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
    check(f"split cam {cam}: 640×480 out, hi kept, marker lands at {got} ≈ (300, 200, 340, 260)",
          lo.shape == (480, 640, 3) and hi_out is hi and all(abs(a - b) <= 1 for a, b in zip(got, (300, 200, 340, 260))),
          (lo.shape, got))
    # content outside the view never reaches lo
    hi2 = np.zeros((H, W, 3), np.uint8)
    x, y, w, h = dcfg.HIRES_VIEW[cam]
    hi2[:, :x] = 255
    hi2[:, x + w:] = 255
    hi2[:y] = 255
    hi2[y + h:] = 255
    check(f"split cam {cam}: pixels outside HIRES_VIEW are cut off", hires.split(cam, hi2)[0].max() == 0)

warned = []
_elog = hires.elog
hires.elog = warned.append
lo640 = np.zeros((480, 640, 3), np.uint8)
lo, hi_out = hires.split(1, lo640)
check("a 640×480 frame passes through untouched (camera fell back / mode off)", lo is lo640 and hi_out is None)
odd = texture(1280, 720)
lo, hi_out = hires.split(1, odd)
check("an unexpected size (1280×720) → resized to 640×480, no high-res crops", lo.shape == (480, 640, 3) and hi_out is None)
hires.split(1, odd)
check("… and logged once, not every frame", len(warned) == 1 and "1280x720" in warned[0], warned)
dcfg.HIRES_CAPTURE = "off"
lo, hi_out = hires.split(1, texture(1920, 1080))
check("mode off + a 1920×1080 frame anyway → resized, no hi", lo.shape == (480, 640, 3) and hi_out is None)
dcfg.HIRES_CAPTURE = "log"
check("split never raises (None frame → (None, None))", hires.split(1, None) == (None, None))
hires.elog = _elog

b = (100.0, 50.0, 220.0, 470.0)
hb = hires.to_hi(2, b)
check("to_hi(cam 2): x = 240 + 2.25·x, y = 2.25·y", np.allclose(hb, (465, 112.5, 735, 1057.5)), hb)
check("HiBox looks like an ultralytics box (.xyxy[0])", list(hires.HiBox(hb).xyxy[0]) == list(hb))

# tally / summary
lines = []
_dp = hires.dprint
hires.dprint = lines.append
hires._stats.clear()
hires._since.clear()
hires.tally('live', 1, None, "std2")
hires.tally('live', 1, "std2", "std2")
hires.tally('live', 1, "std2", None)
hires.tally('live', 1, "std2", "std002")
hires.tally('live', 'yolo', None, None)
check("no summary before HIRES_SUMMARY_SEC", not lines)
hires._since['live'] -= dcfg.HIRES_SUMMARY_SEC + 1
hires.tally('live', 1, None, None)
s1 = [l for l in lines if "攝影機 2" in l]
check("summary: one line per camera, web numbers (logical 1 → 攝影機 2, yolo → 攝影機 1)",
      len(lines) == 2 and s1 and any("攝影機 1 " in l for l in lines), lines)
check("summary counts: 5 reads, 640 identified 3, HD 3, HD only {std2: 1}, 640 only 1, different 1",
      s1 and "5 face reads" in s1[0] and "640 identified 3" in s1[0] and "HD identified 3" in s1[0]
      and "HD only {'std2': 1}" in s1[0] and "640 only 1" in s1[0] and "different person 1" in s1[0], s1)
check("summary resets the tallies", not hires._stats.get('live'))
hires.dprint = _dp

# ═══ B. every camera open goes through hires.open_size ════════════════════════
print("== B. camera opens ==")
for f in ("detection/capture.py", "detection/detector.py"):
    src = open(f, encoding="utf-8").read()
    sets = re.findall(r"\.set\(cv2\.CAP_PROP_FRAME_(?:WIDTH|HEIGHT),\s*([^)]*\)?\[\d\])\)", src)
    hard = re.findall(r"\.set\(cv2\.CAP_PROP_FRAME_(?:WIDTH|HEIGHT),\s*\d+\)", src)
    check(f"{f}: {len(sets)} size sets, all hires.open_size(...), none hard-coded",
          sets and not hard and all(s.startswith("hires.open_size(") for s in sets), (sets, hard))
src = open("detection/capture.py", encoding="utf-8").read()
check("capture.surv_capture_loop splits every frame before encoding/storing it",
      src.index("img, hi = hires.split(cam_id, img)") < src.index("events.latest_raw_frames[cam_id] = img.copy()"))
check("… and stores the high-res frame next to the JPEG, under the same lock",
      "surv_frames[cam_id]       = buf.tobytes()\n                    surv_hires[cam_id]        = hi" in src)
src = open("detection/detector.py", encoding="utf-8").read()
check("detector.yolo_capture_loop splits the frame before the motion gate / YOLO",
      src.index("img, hi = hires.split('yolo', img)") < src.index("results = model.track(img"))

# ═══ C. live crops ═════════════════════════════════════════════════════════════
try:
    from detection import detector as det
except Exception as e:
    print(f"  (C skipped: {type(e).__name__}: {e})")
    det = None

if det:
    print("== C. live crops ==")

    class Box:
        def __init__(self, x1, y1, x2, y2):
            self.xyxy = [np.array([x1, y1, x2, y2], np.float32)]

    HI = texture(1920, 1080, seed=3)
    LO, _ = hires.split(2, HI)
    box = Box(200, 60, 330, 470)
    for m in ("off", "log"):
        dcfg.HIRES_CAPTURE = m
        for wide in (False, True):
            crop, ok, sc = det._live_face_crop(2, LO, HI, box, wide)
            ref = det._cut(LO, box, wide)[0]
            check(f"{m}, {'wide' if wide else 'top-30%'}: the old 640×480 crop (same pixels), scale 1",
                  ok and sc == 1.0 and crop.shape == ref.shape and np.array_equal(crop, ref))
    dcfg.HIRES_CAPTURE = "on"
    for wide in (False, True):
        crop, ok, sc = det._live_face_crop(2, LO, HI, box, wide)
        ref = det._cut(LO, box, wide)[0]
        small = cv2.resize(crop, (ref.shape[1], ref.shape[0]), interpolation=cv2.INTER_AREA)
        diff = float(np.abs(small.astype(int) - ref.astype(int)).mean())
        check(f"on, {'wide' if wide else 'top-30%'}: cut from the high-res frame, ≈2.25× the size, same picture "
              f"(mean diff {diff:.1f})",
              ok and sc == 2.25 and abs(crop.shape[1] / ref.shape[1] - 2.25) < 0.05
              and abs(crop.shape[0] / ref.shape[0] - 2.25) < 0.1 and diff < 6,
              (crop.shape, ref.shape, diff))
    crop, ok, sc = det._live_face_crop(2, LO, None, box, False)
    check("on, but no high-res frame → the old crop", ok and sc == 1.0 and np.array_equal(crop, det._cut(LO, box, False)[0]))
    crop, ok, sc = det._live_face_crop('yolo', *hires.split('yolo', texture(1280, 960, 5)), box, False)
    check("on, 攝影機 1: scale ≈ 1.74", ok and abs(sc - 1.742) < 0.01, sc)

    # _hires_compare
    TL, READS = [], []
    _rf, _tlog, _tally = det.recognize_face, det.tl.tlog, hires.tally
    det.tl.tlog = lambda *a, **k: TL.append(a)
    TALLY = []
    hires.tally = lambda *a: TALLY.append(a)

    def fake_recognize(img, rules=None, cam_id=None, quiet=False):
        READS.append((img.shape, cam_id, quiet))
        return {"name": "TT", "face_folder": "std2", "status": "authorized", "confidence": 0.71} \
            if img.shape[1] > 200 else {"name": None, "status": "unknown", "confidence": 0.0}

    det.recognize_face = fake_recognize
    old = {"name": None, "status": "unknown", "confidence": 0.0}
    old_crop = det._cut(LO, box, False)[0]
    for m in ("off", "on"):
        dcfg.HIRES_CAPTURE = m
        TL.clear(); READS.clear(); TALLY.clear()
        det._hires_compare(2, 7, HI, box, False, old, old_crop)
        check(f"compare with HIRES_CAPTURE={m}: does nothing", not TL and not READS and not TALLY)
    dcfg.HIRES_CAPTURE = "log"
    TL.clear(); READS.clear(); TALLY.clear()
    det._hires_compare(2, 7, HI, box, False, old, old_crop)
    check("log: one quiet read of the high-res crop with the camera's own profile",
          len(READS) == 1 and READS[0][1] == 2 and READS[0][2] is True and READS[0][0][1] > 2 * old_crop.shape[1], READS)
    check("log: HIRES line '640 … → unknown | HD … → std2 0.71'",
          TL and TL[0][0] == 2 and TL[0][1] == 'HIRES' and "→ unknown | HD" in TL[0][2] and "→ std2 0.71" in TL[0][2], TL)
    check("log: tallied as live (640 none, HD std2)", TALLY == [('live', 2, None, 'std2')], TALLY)
    TL.clear(); READS.clear(); TALLY.clear()
    det._hires_compare('yolo', 3, texture(1280, 960), box, False, old, old_crop)
    check("log, 攝影機 1: read with profile 0, tallied as 'yolo'", READS and READS[0][1] == 0 and TALLY[0][1] == 'yolo',
          (READS, TALLY))
    TL.clear(); READS.clear(); TALLY.clear()
    det._hires_compare(2, 7, None, box, False, old, old_crop)
    check("log, no high-res frame → nothing", not TL and not READS and not TALLY)
    det.recognize_face = lambda *a, **k: 1 / 0
    ERR = []
    _le = det.log_error
    det.log_error = lambda *a, **k: ERR.append(a)
    det._hires_compare(2, 7, HI, box, False, old, old_crop)
    check("log: a failing read never raises (log_error instead)", len(ERR) == 1, ERR)
    det.log_error = _le
    det.recognize_face, det.tl.tlog, hires.tally = _rf, _tlog, _tally

    src = open("detection/detector.py", encoding="utf-8").read()
    check("surv loop: MIN_FACE_CROP_WIDTH is checked in 640×480 px (crop width / scale)",
          "face_img.shape[1] / crop_scale < min_crop_w" in src)
    check("surv loop: the best-frame buffer keeps the high-res frame with the 640×480 one",
          "(score, img.copy(), list(raw_boxes), hi)" in src and "rec_hi  = best_entry[3]" in src)
    check("surv loop: the shadow gets the high-res frame", "door_vision.submit_surv(cam_id, now, img, raw_boxes, hi=hi)" in src)

# ═══ D. shadow reader ══════════════════════════════════════════════════════════
print("== D. shadow reader ==")
from detection import door_vision as dv  # noqa: E402
from detection import face_utils as fu  # noqa: E402

rng = np.random.default_rng(1)
E1 = rng.normal(size=512).astype(np.float32)
E1 /= np.linalg.norm(E1)


class FakeDet:
    """A face centred in the crop, FACE_FRAC of the crop width wide."""
    def __init__(self):
        self.calls = []

    def detect(self, crop, max_num=0, metric='default'):
        h, w = crop.shape[:2]
        self.calls.append((w, h))
        fw = FACE_FRAC[0] * w
        x1, y1 = (w - fw) / 2, 0.1 * h
        return np.array([[x1, y1, x1 + fw, y1 + fw, 0.9]], np.float32), None


class FakeModel:
    def __init__(self, key):
        self.key = key

    def get(self, crop, f):
        if self.key == 'recognition':
            f['embedding'] = E1.copy()
        else:
            f['pose'] = np.array([2.0, 3.0, 0.0], np.float32)


FACE_FRAC = [0.12]
rd = dv._Reader()
rd.app = types.SimpleNamespace(det_model=FakeDet(),
                               models={'landmark_3d_68': FakeModel('lm'), 'recognition': FakeModel('recognition')})
with fu._db_lock:
    saved_db = dict(fu._db)
    fu._db.clear()
    fu._db.update({"std2": [E1]})
HI = texture(1920, 1080, seed=9)
LO, _ = hires.split(1, HI)
B = (200.0, 60.0, 330.0, 470.0)
r_lo = rd.read(1, LO, B)
r_hi = rd.read(1, LO, B, hi=HI)
check(f"640 read: face {r_lo['fw']:.1f}px, accepted std2", r_lo['face'] and r_lo['accepted'] and r_lo['best'] == "std2")
check(f"HD read: crop ≈2.25× bigger ({rd.app.det_model.calls[-1]} vs {rd.app.det_model.calls[-2]})",
      abs(rd.app.det_model.calls[-1][0] / rd.app.det_model.calls[-2][0] - 2.25) < 0.05)
check(f"HD read: face size reported in 640-equivalent px ({r_hi['fw']:.1f} ≈ {r_lo['fw']:.1f})",
      abs(r_hi['fw'] - r_lo['fw']) < 1.0 and abs(r_hi['fh'] - r_lo['fh']) < 1.0, (r_hi['fw'], r_lo['fw']))
# size gate: 攝影機 2 min_size 18 → a 12-px (640) face is too small at 640 but 27 px real in HD
FACE_FRAC[0] = 0.08
r_lo = rd.read(1, LO, B)
r_hi = rd.read(1, LO, B, hi=HI)
check(f"size gate on real pixels: a {r_lo['fw']:.0f}px (640) face is 'small' at 640 …",
      r_lo['reason'] == 'small', r_lo['reason'])
check(f"… but is read in HD (real {r_hi['fw'] * 2.25:.0f}px) and reported as {r_hi['fw']:.0f}px",
      r_hi['accepted'] and abs(r_hi['fw'] - r_lo['fw']) < 1.0, (r_hi['reason'], r_hi['fw']))
FACE_FRAC[0] = 0.12

TL2, TALLY2 = [], []
_tl2, _tally2 = dv.tl.tlog, hires.tally
dv.tl.tlog = lambda *a, **k: TL2.append(a)
hires.tally = lambda *a: TALLY2.append(a)
dcfg.HIRES_CAPTURE = "log"
n = len(rd.app.det_model.calls)
r = rd._read_one(1, LO, B, HI)
check("log: the 640 read decides (crop size = 640 crop)", rd.app.det_model.calls[n][0] < rd.app.det_model.calls[n + 1][0]
      and r['accepted'], rd.app.det_model.calls[n:])
check("log: + one HD read, HIRES line + shadow tally", len(rd.app.det_model.calls) == n + 2 and TL2
      and TL2[-1][1] == 'HIRES' and "shadow 640 → std2" in TL2[-1][2] and TALLY2[-1] == ('shadow', 1, 'std2', 'std2'),
      (TL2, TALLY2))
dcfg.HIRES_CAPTURE = "on"
n, nt = len(rd.app.det_model.calls), len(TL2)
r = rd._read_one(1, LO, B, HI)
check("on: one HD read only, nothing logged", len(rd.app.det_model.calls) == n + 1 and len(TL2) == nt
      and rd.app.det_model.calls[-1][0] > 300)
dcfg.HIRES_CAPTURE = "off"
n = len(rd.app.det_model.calls)
r = rd._read_one(1, LO, B, HI)
check("off (stray hi): one 640 read", len(rd.app.det_model.calls) == n + 1 and rd.app.det_model.calls[-1][0] < 200)
dv.tl.tlog, hires.tally = _tl2, _tally2

# process(): what reaches read() and the guest photo
from access_control import door_logic as dl  # noqa: E402

CALLS, GUEST = [], []
_orig = (dl.on_read, dl.on_track_seen, dv._note_guest_face, dl.on_track_end, dl.on_count, dl.on_outside_frame)
dl.on_read = lambda *a, **k: None
dl.on_track_seen = lambda *a, **k: None
dl.on_track_end = lambda *a, **k: None
dl.on_count = lambda *a, **k: None
dl.on_outside_frame = lambda *a, **k: None
dv._note_guest_face = lambda cam, ts, t, r, img, photo_box=None: GUEST.append((img.shape, photo_box))
real_read = rd.read
rd.read = lambda cam, img, box, hi=None: CALLS.append(hi is not None) or real_read(cam, img, box, hi=hi)
_db_ready = fu._db_ready
fu._db_ready = True
for m, want_hi, want_photo in (("on", [True], (1080, 1920, 3)), ("log", [False, True], (480, 640, 3))):
    dcfg.HIRES_CAPTURE = m
    rd.trackers = {c: dv.Tracker() for c in dcfg.SURV_IDS}
    CALLS.clear(); GUEST.clear()
    rd.process(1, 1000.0, LO, [B], HI)
    check(f"process {m}: reads {want_hi} (True = HD)", CALLS == want_hi, CALLS)
    check(f"process {m}: guest photo from the {'high-res' if want_photo[0] > 480 else '640×480'} frame",
          GUEST and GUEST[0][0] == want_photo and (GUEST[0][1] is not None) == (m == "on"), GUEST)
rd.trackers = {c: dv.Tracker() for c in dcfg.SURV_IDS}
CALLS.clear(); GUEST.clear()
rd.process(1, 2000.0, LO, [B])
check("process without hi: the old call (no hi argument)", CALLS == [False] and GUEST and GUEST[0][1] is None)
fu._db_ready = _db_ready
(dl.on_read, dl.on_track_seen, dv._note_guest_face, dl.on_track_end, dl.on_count, dl.on_outside_frame) = _orig
rd.read = real_read

# submit_surv keeps the high-res frame with the queued item
_started = dv._started[0]
dv._started[0] = True
dv._pending.clear()
dv.submit_surv(1, 5.0, LO, [], hi=HI)
check("submit_surv(hi=…) queues (ts, img, boxes, hi)", dv._pending.get(1, (None,) * 4)[3] is HI)
dv.submit_surv(1, 6.0, LO, [])
check("submit_surv without hi queues hi=None", len(dv._pending[1]) == 4 and dv._pending[1][3] is None)
dv._pending.clear()
dv._started[0] = _started
with fu._db_lock:
    fu._db.clear()
    fu._db.update(saved_db)

# ═══ E. enrollment photo from a camera ═════════════════════════════════════════
print("== E. enrollment frame ==")
from detection import capture  # noqa: E402

capture.surv_hires[2] = HI
jpg = capture.hires_view_jpeg(2)
img = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR) if jpg else None
x, y, w, h = dcfg.HIRES_VIEW[2]
check("hires_view_jpeg: the 640×480 field of view at full resolution (1440×1080)",
      img is not None and img.shape == (h, w, 3), None if img is None else img.shape)
check("… same picture as the view region (JPEG q92: mean diff < 3)",
      img is not None and float(np.abs(img.astype(int) - HI[y:y + h, x:x + w].astype(int)).mean()) < 3)
capture.surv_hires[2] = None
check("no high-res frame → None (caller sends the old web frame)", capture.hires_view_jpeg(2) is None)
capture.yolo_hires = texture(1280, 960)
yimg = cv2.imdecode(np.frombuffer(capture.hires_view_jpeg('yolo'), np.uint8), cv2.IMREAD_COLOR)
check("攝影機 1: 1115×836", yimg.shape == (836, 1115, 3), yimg.shape)
capture.yolo_hires = None

try:
    import app as appmod
    c = appmod.app.test_client()
    r = c.get('/api/face/capture-entry?cam=cam2')
    check("capture-entry without login → refused", r.status_code in (302, 401), r.status_code)
    with c.session_transaction() as s:
        s["user_id"], s["username"] = 1, "test"
    capture.surv_hires[2] = HI
    with capture.surv_locks[2]:
        capture.surv_frames[2] = cv2.imencode('.jpg', LO)[1].tobytes()
    r = c.get('/api/face/capture-entry?cam=cam2')
    got = cv2.imdecode(np.frombuffer(r.data, np.uint8), cv2.IMREAD_COLOR)
    check("capture-entry cam2 with a high-res frame → 1440×1080 photo", r.status_code == 200 and got.shape == (1080, 1440, 3),
          (r.status_code, None if got is None else got.shape))
    capture.surv_hires[2] = None
    r = c.get('/api/face/capture-entry?cam=cam2')
    got = cv2.imdecode(np.frombuffer(r.data, np.uint8), cv2.IMREAD_COLOR)
    check("capture-entry cam2 without one → the old 640×480 web frame", r.status_code == 200 and got.shape == (480, 640, 3))
    with capture.yolo_lock:
        capture.yolo_frame, capture.yolo_hires = cv2.imencode('.jpg', LO)[1].tobytes(), None
    r = c.get('/api/face/capture-entry?cam=yolo')
    check("capture-entry yolo without a high-res frame → the old web frame", r.status_code == 200)
    with capture.surv_locks[2]:
        capture.surv_frames.pop(2, None)
    check("capture-entry of a camera with nothing → 503", c.get('/api/face/capture-entry?cam=cam2').status_code == 503)
except Exception as e:
    check(f"app routes ({type(e).__name__}: {e})", False)

dcfg.HIRES_CAPTURE = SAVED_MODE
print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
for f in FAIL:
    print("  FAILED:", f)
sys.exit(1 if FAIL else 0)
