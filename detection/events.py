import os
import threading
from datetime import datetime

import cv2

from .log_utils import log_error

# ── Event capture system — store correct camera images per event type ──
entry_event_capture  = None   # cam2 frame saved when ENTER fires
exit_event_capture   = None   # cam3 frame saved when EXIT fires
latest_event_type    = None   # 'ENTER' or 'EXIT' — web picks right image
latest_event_person  = None   # name of person who triggered the event
event_capture_lock   = threading.Lock()
latest_raw_frames    = {1: None, 2: None, 3: None, 'yolo': None}  # latest BGR frame per camera
last_recognized_frames = {}  # {face_folder: frame} — frame ที่จำหน้าสำเร็จล่าสุด ใช้ capture event

cam2_capture_path = None   # latest frame captured by Camera 2
cam2_capture_lock = threading.Lock()

CAPTURES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "detection", "captures")


def _save_capture(frame_img, prefix="capture"):
    """Save a frame to detection/captures/ and return the path, or None."""
    if frame_img is None:
        return None
    try:
        ts       = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{prefix}_{ts}.jpg"
        path     = os.path.join(CAPTURES_DIR, filename)
        cv2.imwrite(path, frame_img)
        return path
    except Exception:
        return None


def _save_cam2_capture(frame):
    """Save a Camera-2 frame and update the dashboard capture globals."""
    global cam2_capture_path
    os.makedirs(CAPTURES_DIR, exist_ok=True)
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(CAPTURES_DIR, f"cam2_{ts}.jpg")
    cv2.imwrite(path, frame)
    with cam2_capture_lock:
        cam2_capture_path = path


def _save_event_capture(event_type, face_folder=None):
    """
    Save the best available frame for the event.
    ใช้ frame จากตอนที่จำหน้าสำเร็จก่อน (last_recognized_frames)
    fallback → latest_raw_frames จากกล้องที่เหมาะสม
    """
    global entry_event_capture, exit_event_capture, latest_event_type
    # NOTE: frames เป็น numpy ndarray → ห้ามใช้ `A or B` เลือก fallback
    # (bool(ndarray) → ValueError ทุกครั้งที่มี ENTER/EXIT → state machine
    #  tick พัง → Telegram notify thread ไม่เคยถูก start)
    # ต้องเช็ค is None อย่างชัดเจน และห้ามให้ error ของ capture หลุดไปพัง caller
    if event_type not in ("ENTER", "EXIT"):
        return
    try:
        os.makedirs(CAPTURES_DIR, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        fallback_cam = 1 if event_type == "ENTER" else 3
        prefix       = "entry_cam1" if event_type == "ENTER" else "exit_cam3"
        with event_capture_lock:
            frame = last_recognized_frames.get(face_folder) if face_folder else None
            if frame is None:
                frame = latest_raw_frames.get(fallback_cam)
            if frame is not None:
                path = os.path.join(CAPTURES_DIR, f"{prefix}_{ts}.jpg")
                cv2.imwrite(path, frame)
                if event_type == "ENTER":
                    entry_event_capture = path
                else:
                    exit_event_capture = path
    except Exception as e:
        # event capture เป็น secondary — ห้ามพัง state machine tick ที่เรียกมา
        print(f"⚠️ EVENT CAPTURE: save failed for {event_type}: {e}")
        log_error("event_capture", f"⚠️ EVENT CAPTURE | save failed for {event_type}: {e}")