"""Tests for the 攝影機 2/3/4 wide face crop (SURV_WIDE_FACE_CROP, 2026-11-10, log-only).
No cameras, no Telegram, no log files: the face model is a fake unless --model is given.
  A. the flag is on (enforced 2026-12-04)
  B. recognize_face(quiet=True) returns the same result as a normal read and writes no log line
  C. _wide_face_crop = door_vision.wide_crop of the YOLO box
  D. _crop_compare: CROP line, per-camera tallies, the summary, and it never raises
  E. the live path: flag off → old crop + comparison, flag on → wide crop, no comparison
  --model: the real face model on detection/captures/*.jpg — quiet and normal reads must agree
Run: python -X utf8 test_wide_crop.py [--model]"""
import glob
import inspect
import logging
import os
import sys
import types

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
from detection import door_vision  # noqa: E402
from detection import face_utils as fu  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


# ═══ A ═══════════════════════════════════════════════════════════════════════════
print("== A. flag ==")
check("SURV_WIDE_FACE_CROP is on (enforced 2026-12-04)", dcfg.SURV_WIDE_FACE_CROP is True)
check("summary interval set", dcfg.CROP_COMPARE_SUMMARY_SEC > 0)

# ═══ B. recognize_face quiet ═════════════════════════════════════════════════════
print("== B. recognize_face(quiet=True) ==")
LOG = []
real = {k: getattr(fu, k) for k in ("_get_app", "_ensure_db", "dprint", "dprint_on_change")}
real_tl = (fu.tl.tlog, fu.tl.tlog_change)
fu.dprint = lambda *a, **k: LOG.append(("dprint", a))
fu.dprint_on_change = lambda *a, **k: LOG.append(("dpoc", a))
fu.tl.tlog = lambda *a, **k: LOG.append(("tlog", a))
fu.tl.tlog_change = lambda *a, **k: LOG.append(("tlogc", a))
fu._ensure_db = lambda: None

rng = np.random.default_rng(1)
E1 = rng.normal(size=512).astype(np.float32); E1 /= np.linalg.norm(E1)
E2 = rng.normal(size=512).astype(np.float32); E2 /= np.linalg.norm(E2)


def face(det=0.9, size=120, emb=E1):
    return types.SimpleNamespace(det_score=det, bbox=np.array([0, 0, size, size], np.float32), embedding=emb)


FACES = []
fu._get_app = lambda: types.SimpleNamespace(get=lambda img: list(FACES))
with fu._db_lock:
    saved_db = dict(fu._db)
    fu._db.clear()
    fu._db.update({"std2": [E1], "std002": [E2]})
RULES = [{"name": "TT", "face_folder": "std2", "access_start": "00:00", "access_end": "23:59", "is_active": True}]
img = np.zeros((120, 120, 3), np.uint8)
cases = {"no face": [], "low quality": [face(det=0.1)], "too small": [face(size=8)],
         "match": [face()], "reject (far)": [face(emb=(0.3 * E1 + E2) / np.linalg.norm(0.3 * E1 + E2))]}
for label, faces in cases.items():
    FACES[:] = faces
    LOG.clear()
    loud = fu.recognize_face(img, RULES, cam_id=2)
    n_loud = len(LOG)
    LOG.clear()
    quiet = fu.recognize_face(img, RULES, cam_id=2, quiet=True)
    check(f"{label}: same result, quiet writes nothing (normal wrote {n_loud})",
          loud == quiet and not LOG and n_loud > 0, (loud, quiet, LOG))
FACES[:] = [face()]
check("match → TT / std2", fu.recognize_face(img, RULES, cam_id=2, quiet=True).get("face_folder") == "std2")
with fu._db_lock:
    fu._db.clear()
    fu._db.update(saved_db)
for k, v in real.items():
    setattr(fu, k, v)
fu.tl.tlog, fu.tl.tlog_change = real_tl

# ═══ C–E need the detector module ═════════════════════════════════════════════════
try:
    from detection import detector as det
except Exception as e:                                   # ultralytics missing etc.
    print(f"  (C–E skipped: {type(e).__name__}: {e})")
    det = None

if det:
    class Box:
        def __init__(self, x1, y1, x2, y2):
            self.xyxy = [np.array([x1, y1, x2, y2], np.float32)]

    frame = np.arange(480 * 640 * 3, dtype=np.uint32).reshape(480, 640, 3).astype(np.uint8)

    print("== C. _wide_face_crop ==")
    for b in [(100, 50, 220, 470), (0, 0, 640, 480), (500, 300, 640, 480)]:
        crop, ok = det._wide_face_crop(frame, Box(*b))
        ref = door_vision.wide_crop(frame, b)[0]
        check(f"box {b} → same pixels as door_vision.wide_crop", ok and crop.shape == ref.shape
              and np.array_equal(crop, ref), (crop.shape if ok else None, ref.shape))
    crop, ok = det._crop_face_from_box(frame, Box(100, 50, 220, 470))
    wide, _ = det._wide_face_crop(frame, Box(100, 50, 220, 470))
    check("tall box (someone close): wide crop is taller than the top-30 % crop",
          wide.shape[0] > crop.shape[0], (wide.shape, crop.shape))
    crop, ok = det._wide_face_crop(frame, Box(700, 10, 720, 40))
    check("box outside the frame → not ok", ok is False)

    print("== D. _crop_compare ==")
    TL, ERR, DP = [], [], []
    real_d = (det.recognize_face, det.tl.tlog, det.dprint, det.log_error, det._rules)
    NEW = [{}]
    det.recognize_face = lambda img, rules, cam_id=None, quiet=False: (NEW[0] if quiet else 1 / 0)
    det.tl.tlog = lambda cam, ev, msg: TL.append((cam, ev, msg))
    det.dprint = DP.append
    det.log_error = lambda key, msg, interval=60: ERR.append((key, msg))
    det._rules = lambda: []
    det._crop_stats.clear()
    det._crop_since[0] = __import__("time").time()
    unk = {"name": None, "status": "unknown", "confidence": 0.0, "candidate": "std2", "candidate_confidence": 0.41}
    tt = {"name": "TT", "face_folder": "std2", "status": "authorized", "confidence": 0.58}
    jb = {"name": "jiabao", "face_folder": "std002", "status": "authorized", "confidence": 0.61}
    old_crop = np.zeros((40, 120, 3), np.uint8)
    b = Box(100, 50, 220, 470)
    for old, new in [(unk, tt), (unk, tt), (unk, unk), (tt, unk), (tt, jb), (tt, tt)]:
        NEW[0] = new
        det._crop_compare(2, 7, frame, b, old, old_crop)
    check("one CROP line per read, in the tuning log", len(TL) == 6 and all(e == 'CROP' for _, e, _ in TL), TL)
    check("CROP line shows both crops and results",
          "top30 120x40px → unknown(cand std2 0.41)" in TL[0][2] and "→ std2 0.58" in TL[0][2], TL[0])
    s = det._crop_stats.get(2, {})
    check("tallies: 6 reads, top-30% 3, wide 4, wide only {std2: 2}, top-30% only 1, different 1",
          s == {"n": 6, "old": 3, "wide": 4, "wide_only": {"std2": 2}, "old_only": 1, "differ": 1}, s)
    check("no summary before CROP_COMPARE_SUMMARY_SEC", not DP, DP)
    det._crop_since[0] -= dcfg.CROP_COMPARE_SUMMARY_SEC + 1
    NEW[0] = unk
    det._crop_compare(2, 8, frame, b, unk, old_crop)
    check("summary for 攝影機 3 (logical 2) after the interval, stats reset",
          len(DP) == 1 and DP[0].startswith("🧪 CROP 攝影機 3 (logical 2)") and "7 live face reads" in DP[0]
          and not det._crop_stats, DP)
    det.recognize_face = lambda *a, **k: 1 / 0
    det._crop_compare(1, 9, frame, b, unk, old_crop)
    check("a failing read never raises — log_error once", len(ERR) == 1 and ERR[0][0] == "crop:compare", ERR)
    det._crop_compare(1, 9, frame, Box(700, 10, 720, 40), unk, old_crop)
    check("no wide crop (box off frame) → logged as unknown, no error",
          len(ERR) == 1 and TL[-1][2].endswith("wide 0x0px → unknown"), (ERR, TL[-1]))
    det.recognize_face, det.tl.tlog, det.dprint, det.log_error, det._rules = real_d
    det._crop_stats.clear()

    print("== E. live path ==")
    src = inspect.getsource(det.surv_detect_loop)
    # 2026-12-03: the crop goes through _live_face_crop (HIRES_CAPTURE); off/log = these same 640×480 crops
    # (behaviour checked in test_hires.py part C)
    check("flag off → old crop of the best-buffered frame, flag on → wide crop of the current frame",
          "wide = cfg.SURV_WIDE_FACE_CROP" in src
          and "crop_lo, crop_hi = (img, hi) if wide else (rec_img, rec_hi)" in src
          and "face_img, ok, crop_scale = _live_face_crop(cam_id, crop_lo, crop_hi, box, wide)" in src)
    fr = np.arange(480 * 640 * 3, dtype=np.uint32).reshape(480, 640, 3).astype(np.uint8)
    bx = Box(100, 50, 220, 470)
    check("_cut(…, wide=False) = _crop_face_from_box, _cut(…, wide=True) = _wide_face_crop",
          np.array_equal(det._cut(fr, bx, False)[0], det._crop_face_from_box(fr, bx)[0])
          and np.array_equal(det._cut(fr, bx, True)[0], det._wide_face_crop(fr, bx)[0]))
    i_live = src.index("result = recognize_face(face_img, _rules(), cam_id=cam_id")   # 2026-12-03: + emb_out (FACE_POOL)
    after = src[i_live:i_live + 600]
    check("comparison right after the live read, only with the flag off",
          after.count("if not cfg.SURV_WIDE_FACE_CROP:") == 1
          and "_crop_compare(cam_id, tid, img, box, result, face_img)   # 🧪 log-only" in after)
    check("the live read is not quiet (its log lines stay)", "quiet" not in src[i_live:i_live + 70])

# ═══ --model: the real face model on saved captures ═══════════════════════════════
if "--model" in sys.argv:
    print("== model ==")
    files = sorted(glob.glob(os.path.join(ROOT, "detection", "captures", "*.jpg")))[-20:]
    if not files:
        print("  (skipped: no captures)")
    import cv2
    LOG.clear()
    fu.tl.tlog = lambda *a, **k: None
    fu.tl.tlog_change = lambda *a, **k: None
    same = 0
    for f in files:
        im = cv2.imread(f)
        if im is None:
            continue
        a = fu.recognize_face(im, [], cam_id=1)
        b = fu.recognize_face(im, [], cam_id=1, quiet=True)
        same += a == b
    check(f"quiet and normal reads agree on {len(files)} captures", same == len(files), same)
    fu.tl.tlog, fu.tl.tlog_change = real_tl

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
