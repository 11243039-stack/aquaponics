"""High-resolution capture helpers (config.HIRES_CAPTURE, 2026-12-03).

The camera is opened at HIRES_SIZE; every frame is split into
  lo = HIRES_VIEW region resized to 640×480 (the old field of view → everything downstream unchanged)
  hi = the full-resolution frame, kept only for face crops.
Box coordinates always live in lo space (640×480); to_hi() maps them into hi.
Nothing here raises into a capture loop: on any problem the caller gets (frame, None) = old behaviour.
"""
import threading
import time

import cv2

from . import config as cfg
from .log_utils import elog, dprint, log_error

LO_W, LO_H = 640, 480
_warned = set()


def mode():
    m = getattr(cfg, "HIRES_CAPTURE", "off")
    return m if m in ("log", "on") else "off"


def open_size(cam):
    """(w, h) to ask the camera for."""
    if mode() == "off":
        return (LO_W, LO_H)
    return tuple(cfg.HIRES_SIZE.get(cam, (LO_W, LO_H)))


def split(cam, frame):
    """frame as read from the camera → (lo 640×480, hi or None)."""
    try:
        h, w = frame.shape[:2]
        if (w, h) == (LO_W, LO_H):
            return frame, None
        if mode() != "off" and (w, h) == tuple(cfg.HIRES_SIZE.get(cam, (0, 0))):
            x, y, vw, vh = cfg.HIRES_VIEW[cam]
            lo = cv2.resize(frame[y:y + vh, x:x + vw], (LO_W, LO_H), interpolation=cv2.INTER_AREA)
            return lo, frame
        if (cam, w, h) not in _warned:
            _warned.add((cam, w, h))
            elog(f"📷 HIRES | camera {cam} delivers {w}x{h} (asked {open_size(cam)}) — resized to 640x480, "
                 f"no high-res face crops")
        return cv2.resize(frame, (LO_W, LO_H), interpolation=cv2.INTER_AREA), None
    except Exception as e:
        log_error(f"hires:split{cam}", f"⚠️ HIRES | split failed cam {cam}: {type(e).__name__}: {e}")
        return frame, None


def scale(cam):
    """hi px per lo px (≈2.25 A4tech, ≈1.74 C270)."""
    x, y, vw, vh = cfg.HIRES_VIEW.get(cam, (0, 0, LO_W, LO_H))
    return vw / LO_W


def to_hi(cam, xyxy):
    """(x1, y1, x2, y2) in lo px → same box in hi px."""
    x, y, vw, vh = cfg.HIRES_VIEW[cam]
    sx, sy = vw / LO_W, vh / LO_H
    x1, y1, x2, y2 = (float(v) for v in xyxy)
    return (x + x1 * sx, y + y1 * sy, x + x2 * sx, y + y2 * sy)


class HiBox:
    """Stand-in for an ultralytics box (only .xyxy[0] is used by the crop helpers)."""
    def __init__(self, xyxy):
        self.xyxy = [list(xyxy)]


# ── 🧪 log mode: 640 read vs high-res read, per camera (summary every HIRES_SUMMARY_SEC) ──
_lock = threading.Lock()
_stats = {}
_since = {}


def tally(kind, cam, lo_who, hi_who):
    """kind = 'live' | 'shadow'. Writes the hourly summary line for that kind when it is due."""
    try:
        now = time.time()
        lines = []
        with _lock:
            st = _stats.setdefault(kind, {})
            s = st.setdefault(cam, {"n": 0, "lo": 0, "hi": 0, "hi_only": {}, "lo_only": 0, "differ": 0})
            s["n"] += 1
            s["lo"] += bool(lo_who)
            s["hi"] += bool(hi_who)
            if hi_who and not lo_who:
                s["hi_only"][hi_who] = s["hi_only"].get(hi_who, 0) + 1
            elif lo_who and not hi_who:
                s["lo_only"] += 1
            elif lo_who and hi_who and lo_who != hi_who:
                s["differ"] += 1
            since = _since.setdefault(kind, now)
            if now - since >= cfg.HIRES_SUMMARY_SEC:
                mins = (now - since) / 60
                for c, v in sorted(st.items(), key=lambda kv: str(kv[0])):
                    tile = 1 if c == 'yolo' else c + 1
                    lines.append(f"🧪 HIRES {kind} 攝影機 {tile} last {mins:.0f} min: {v['n']} face reads — "
                                 f"640 identified {v['lo']}, HD identified {v['hi']} (HD only {v['hi_only'] or 0}, "
                                 f"640 only {v['lo_only']}, different person {v['differ']}) — HIRES_CAPTURE={mode()}")
                st.clear()
                _since[kind] = now
        for line in lines:
            dprint(line)
    except Exception as e:
        log_error("hires:tally", f"⚠️ HIRES | tally failed: {type(e).__name__}: {e}")
