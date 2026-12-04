import os
import threading
import time
from datetime import datetime

import cv2
import numpy as np
from ultralytics import YOLO

from access_control import config as acc_cfg
from access_control import notifications
from access_control.notifications import _do_notify_unknown_left
from access_control import rules
from access_control.rules import _ensure_access_rules
from access_control.state import (
    update_occupancy_last_seen,
    update_sighting,
    update_unknown_sighting,
)
from access_control import state as st
from access_control.state_machine import _cast_vote
from db.repos import insert_detection_log

from . import capture
from . import config as cfg
from . import door_vision   # 🧪 door-logic shadow (log-only — cfg.DOOR_SHADOW)
from . import events
from . import runtime
from .face_utils import recognize_face
from .log_utils import dprint, dprint_on_change, elog, iprint, log_error
from . import tuning_log as tl   # 🎛 log ปรับจูน (log-only — ปิดได้ด้วย cfg.TUNING_LOG)
from . import hires              # HIRES_CAPTURE: high-res face crops (2026-12-03)
from . import face_pool          # 🧪 FACE_POOL: several reads of one track judged together (log-only)
from . import face_utils as fu

# YOLO models
model = None          # YOLO cam — uses track() (single thread, no lock needed)
surv_model = None     # Surv cams 1,2,3 — uses model() (shared with model_infer_lock)
lock = threading.Lock()
model_infer_lock = threading.Lock()  # only for surv cams (protect surv_model)

# Detection stats
current_person_count = 0
daily_detection_total = 0
last_detection_timestamp = "-"
# Per-frame zone check result.
# NOTE: ใน surv_detect_loop ชื่อนี้เป็น function-local (Python กำหนดค่าในฟังก์ชัน = local)
# → กล้อง 1/2/3 ใช้ค่าจากเฟรมตัวเองเสมอ ถูกต้องแล้ว
# ส่วน yolo / face_recognition loops อ่านค่า global นี้ซึ่งเป็น False ตลอด
# (zones.json ยังไม่มีโซน "yolo" → YOLO cam จึง mark last_door_seen ไม่ได้ — เป็น data limitation ไม่ใช่ false-exit)
current_frame_in_door = False


def _rules():
    """Personnel rules for recognize_face — read live from the rules module. Until 2026-11-06 this file imported
    access_rules_cache by value, which stays [] after every refresh: names were face folders (std2, not TT) and
    access windows were never checked. SHOW_DISPLAY_NAMES / ENFORCE_ACCESS_WINDOWS off = [] as before."""
    return rules.access_rules_cache if (acc_cfg.SHOW_DISPLAY_NAMES or acc_cfg.ENFORCE_ACCESS_WINDOWS) else []


def _folder_of(result, name):
    """Face folder of an identified result: recognize_face returns it since 2026-11-06; reverse lookup by name
    (folder = name with [] rules) for anything older."""
    return result.get("face_folder") or next(
        (r["face_folder"] for r in rules.access_rules_cache if r["name"] == name), name)


# Face recognition globals
face_results             = {}
face_pending_frame       = None
face_pending_hi          = None   # HIRES_CAPTURE: full-res frame of face_pending_frame (or None)
face_pending_items       = []
face_pending_lock        = threading.Lock()
face_work_event          = threading.Event()

# Track buffer globals (YOLO cam)
track_crop_buffer     = {}         # {track_id: [crop_img, ...]}
track_identity        = {}         # {track_id: {name, status, confidence}}
track_last_seen       = {}         # {track_id: timestamp}
track_first_seen      = {}         # {track_id: timestamp} — used for deferred unknown alert
track_buffer_lock     = threading.Lock()
face_recognition_ran_once = False   # True after first recognition cycle completes

# Best-frame buffers: keep up to N frames per surv cam, pick sharpest for recognition
best_frame_buffers = {c: [] for c in cfg.SURV_IDS}
best_frame_locks   = {c: threading.Lock() for c in cfg.SURV_IDS}


def _compute_iou(box_a, box_b):
    """IoU between two YOLO boxes (tensor with xyxy format)."""
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    a_area = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    b_area = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
    return inter / (a_area + b_area - inter + 1e-8)


def _match_boxes(prev_boxes, curr_boxes, iou_thresh=None, frame_width=640, start_id=None):
    """
    Match current frame boxes to previous tracks.
    1. Primary: IoU (threshold 0.15) — high overlap = same track
    2. Fallback: center distance (threshold 20% of frame width) — catches fast walkers
    prev_boxes: list of (box_xyxy, track_id)
    curr_boxes: list of box (xyxy tensor)
    Returns: {curr_idx: track_id}
    """
    if iou_thresh is None:
        iou_thresh = cfg.IOU_THRESHOLD
    center_limit_px = frame_width * cfg.CENTER_DIST_LIMIT  # 640*0.20 = 128px

    matched   = {}
    used_tids = set()
    next_id = (max([tid for _, tid in prev_boxes], default=0) + 1) if prev_boxes else 1
    if start_id is not None:          # B1: caller keeps a per-camera counter so ids never repeat
        next_id = max(next_id, start_id)

    for ci, cb in enumerate(curr_boxes):
        cb_xyxy = [float(cb[0]), float(cb[1]), float(cb[2]), float(cb[3])]
        cx = (cb_xyxy[0] + cb_xyxy[2]) / 2
        cy = (cb_xyxy[1] + cb_xyxy[3]) / 2

        best_iou     = 0.0
        best_dist    = float("inf")
        best_tid_iou = None
        best_tid_center = None

        for pb, ptid in prev_boxes:
            if ptid in used_tids:
                continue
            pb_xyxy = [float(pb[0]), float(pb[1]), float(pb[2]), float(pb[3])]

            # Primary: IoU
            iou = _compute_iou(cb_xyxy, pb_xyxy)
            if iou > best_iou and iou >= iou_thresh:
                best_iou     = iou
                best_tid_iou = ptid

            # Fallback: center distance
            px = (pb_xyxy[0] + pb_xyxy[2]) / 2
            py = (pb_xyxy[1] + pb_xyxy[3]) / 2
            dist = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
            if dist < best_dist and dist < center_limit_px:
                best_dist     = dist
                best_tid_center = ptid

        # Prefer IoU match; fall back to center distance
        chosen_tid = best_tid_iou if best_tid_iou is not None else best_tid_center

        if chosen_tid is not None:
            matched[ci] = chosen_tid
            used_tids.add(chosen_tid)

    # New tracks for unmatched current boxes
    for ci in range(len(curr_boxes)):
        if ci not in matched:
            matched[ci] = next_id
            next_id += 1

    return matched


def _crop_face_from_box(img, box, head_ratio=0.30):
    """Crop head region from a YOLO bounding box. Returns (crop, ok).
    head_ratio: fraction of box height to crop from top (lower = more focused on face area)."""
    x1, y1, x2, y2 = map(int, box.xyxy[0])
    box_h   = y2 - y1
    head_y2 = min(img.shape[0], y1 + int(box_h * head_ratio))
    margin  = max(10, int(box_h * 0.05))
    crop_y1 = max(0, y1 - margin)
    crop_x1 = max(0, x1)
    crop_x2 = min(img.shape[1], x2)
    face_img = img[crop_y1:head_y2, crop_x1:crop_x2]
    if face_img.size == 0:
        return None, False
    return face_img, True


def _wide_face_crop(img, box):
    """SURV_WIDE_FACE_CROP: the door shadow's upper-body crop (door_vision.wide_crop) of a YOLO box.
    Returns (crop, ok) like _crop_face_from_box."""
    crop = door_vision.wide_crop(img, tuple(map(float, box.xyxy[0])))[0]
    return (crop, True) if crop.size else (None, False)


def _cut(img, box, wide):
    return _wide_face_crop(img, box) if wide else _crop_face_from_box(img, box)


def _live_face_crop(cam, lo_img, hi_img, box, wide):
    """The live face crop of one YOLO box (box in 640×480 coords). HIRES_CAPTURE="on" + a high-res frame: the same
    crop cut from the high-res frame (box mapped by hires.to_hi); otherwise from the 640×480 frame (old path).
    Returns (crop, ok, scale): scale = high-res px per 640×480 px of the crop (1.0 = 640×480 crop)."""
    if hires.mode() == "on" and hi_img is not None:
        try:
            crop, ok = _cut(hi_img, hires.HiBox(hires.to_hi(cam, box.xyxy[0])), wide)
            if ok:
                return crop, ok, hires.scale(cam)
        except Exception as ex:
            log_error(f"hires:crop{cam}", f"⚠️ HIRES | high-res crop failed cam {cam}: {type(ex).__name__}: {ex}")
    crop, ok = _cut(lo_img, box, wide)
    return crop, ok, 1.0


def _pool_live(cam, tid, eo, result, now):
    """🧪 FACE_POOL (log-only): one live face read of track tid into its pool. eo = recognize_face's emb_out (empty
    when no face passed the gates → only counted). Nothing reads the pooled answer; it never raises."""
    try:
        if face_pool.mode() == "off":
            return
        ok = result.get("name") and result.get("status", "unknown") != "unknown"
        single = (result.get("face_folder") or result.get("name")) if ok else None
        jc = 0 if cam == 'yolo' else cam
        face_pool.add('live', cam, tid, eo, single, now, lambda e, fw, fh: fu.judge_embedding(e, jc, fw, fh))
    except Exception as e:
        log_error("pool:live", f"⚠️ POOL | live cam {cam} failed (log-only): {type(e).__name__}: {e}")


def _hires_compare(cam, tid, hi_img, box, wide, old_result, old_crop):
    """🧪 HIRES_CAPTURE="log": read the same crop cut from the high-res frame (quiet recognize_face) and log how it
    compares with the live 640×480 read. Never changes a decision, never raises."""
    if hires.mode() != "log" or hi_img is None:
        return
    try:
        crop, ok = _cut(hi_img, hires.HiBox(hires.to_hi(cam, box.xyxy[0])), wide)
        new = recognize_face(crop, _rules(), cam_id=0 if cam == 'yolo' else cam, quiet=True) if ok             else {"status": "unknown"}
        o, h = _crop_who(old_result), _crop_who(new)
        tl.tlog(cam, 'HIRES',
                f"tid={tid} 640 {old_crop.shape[1]}x{old_crop.shape[0]}px → {_crop_txt(old_result)} | "
                f"HD {crop.shape[1] if ok else 0}x{crop.shape[0] if ok else 0}px → {_crop_txt(new)}")
        hires.tally('live', cam, o, h)
    except Exception as ex:
        log_error("hires:compare", f"⚠️ HIRES | compare failed (log-only): {type(ex).__name__}: {ex}")


# 🧪 SURV_WIDE_FACE_CROP=False: live top-30 % read vs a quiet wide-crop read, per camera (summary every N s)
_crop_lock  = threading.Lock()
_crop_stats = {}
_crop_since = [time.time()]


def _crop_who(r):
    return (r.get("face_folder") or r.get("name")) if r.get("name") and r.get("status") != "unknown" else None


def _crop_txt(r):
    who = _crop_who(r)
    if who:
        return f"{who} {r.get('confidence', 0):.2f}"
    return f"unknown(cand {r.get('candidate')} {r.get('candidate_confidence', 0)})" if r.get("candidate") else "unknown"


def _crop_compare(cam_id, tid, img, box, old_result, old_crop):
    """Log-only: read the wide crop of the current frame (quiet recognize_face) and log how it compares with the
    live read of the top-30 % crop. Never changes a decision, never raises."""
    try:
        wide, ok = _wide_face_crop(img, box)
        new = recognize_face(wide, _rules(), cam_id=cam_id, quiet=True) if ok else {"status": "unknown"}
        o, w = _crop_who(old_result), _crop_who(new)
        tl.tlog(cam_id, 'CROP',
                f"tid={tid} top30 {old_crop.shape[1]}x{old_crop.shape[0]}px → {_crop_txt(old_result)} | "
                f"wide {wide.shape[1] if ok else 0}x{wide.shape[0] if ok else 0}px → {_crop_txt(new)}")
        now = time.time()
        with _crop_lock:
            s = _crop_stats.setdefault(cam_id, {"n": 0, "old": 0, "wide": 0, "wide_only": {}, "old_only": 0,
                                                "differ": 0})
            s["n"] += 1
            s["old"] += bool(o)
            s["wide"] += bool(w)
            if w and not o:
                s["wide_only"][w] = s["wide_only"].get(w, 0) + 1
            elif o and not w:
                s["old_only"] += 1
            elif o and w and o != w:
                s["differ"] += 1
            if now - _crop_since[0] < cfg.CROP_COMPARE_SUMMARY_SEC:
                return
            mins = (now - _crop_since[0]) / 60
            lines = [f"🧪 CROP 攝影機 {c + 1} (logical {c}) last {mins:.0f} min: {v['n']} live face reads — "
                     f"top-30% crop identified {v['old']}, wide crop {v['wide']} (wide only {v['wide_only'] or 0}, "
                     f"top-30% only {v['old_only']}, different person {v['differ']}) — SURV_WIDE_FACE_CROP=False"
                     for c, v in sorted(_crop_stats.items())]
            _crop_stats.clear()
            _crop_since[0] = now
        for line in lines:
            dprint(line)
    except Exception as ex:
        log_error("crop:compare", f"⚠️ CROP | compare failed (log-only): {type(ex).__name__}: {ex}")


def yolo_capture_loop():
    """Background thread: capture from YOLO_CAM_IDX, run YOLO, store in yolo_frame."""
    global model, current_person_count, daily_detection_total, last_detection_timestamp
    global face_pending_frame, face_pending_items, face_recognition_ran_once, face_pending_hi
    global best_frame_buffers

    frame_interval = 1.0 / 10   # 10 fps target
    detect_every   = 3
    local_count    = 0
    last_boxes     = []          # list of boxes (used only for drawing & counting)
    last_track_ids = []          # parallel list of track_id per box
    idle_loops     = 0
    last_frame_time = 0

    while runtime.running:
        try:
            t0 = time.time()

            if capture.yolo_cap is None:
                idle_loops += 1
                # Refresh camera indices in case USB re-enumeration happened
                if idle_loops >= 30:
                    idle_loops = 0
                    capture.refresh_camera_indices()
                    print(f"🔄 YOLO CAM (index {capture.YOLO_CAM_IDX}): 嘗試重新初始化...")
                    capture.init_yolo_camera()
                time.sleep(0.5)
                continue

            success, img = capture.yolo_cap.read()
            if not success:
                print(f"⚠️ YOLO CAM (index {capture.YOLO_CAM_IDX}): read() failed — going offline")
                capture.yolo_online = False
                time.sleep(3)   # wait longer for MSMF driver to release
                try:
                    capture.yolo_cap.release()
                except Exception:
                    pass
                capture.yolo_cap = None
                time.sleep(1)   # extra gap after release before re-open
                capture.refresh_camera_indices()
                if capture.YOLO_CAM_IDX is None:
                    print("⚠️ YOLO CAM: no calibrated index (unplugged?) — waiting")
                    time.sleep(1)
                    continue
                now = time.time()
                if last_frame_time > 0 and (now - last_frame_time) > 3:
                    print(f"🔄 YOLO CAM (index {capture.YOLO_CAM_IDX}): 強制重新連接 (逾時 {now - last_frame_time:.1f}s)")
                new_cap = cv2.VideoCapture(capture.YOLO_CAM_IDX, cv2.CAP_MSMF)
                if new_cap.isOpened():
                    new_cap.set(cv2.CAP_PROP_FRAME_WIDTH,  hires.open_size('yolo')[0])
                    new_cap.set(cv2.CAP_PROP_FRAME_HEIGHT, hires.open_size('yolo')[1])
                    new_cap.set(cv2.CAP_PROP_BUFFERSIZE,   1)
                    capture._flush_camera(new_cap)
                    time.sleep(1)   # warmup before going online
                    capture.yolo_cap    = new_cap
                    capture.yolo_online = True
                    last_frame_time = time.time()
                    tl.note_camera_opened('yolo', capture.YOLO_CAM_IDX)
                    elog(f"📷 YOLO | reconnected (index {capture.YOLO_CAM_IDX})")
                else:
                    new_cap.release()
                continue

            last_frame_time = time.time()
            img, hi = hires.split('yolo', img)   # HIRES_CAPTURE: lo = old 640×480 view, hi = full frame (or None)

            local_count += 1

            # ── Motion gate: skip YOLO if nothing moved ──
            run_yolo_now = False
            if model is not None and local_count % detect_every == 0:
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                if capture.yolo_prev_gray is not None:
                    diff = cv2.absdiff(capture.yolo_prev_gray, gray)
                    _, thresh = cv2.threshold(diff, 30, 255, cv2.THRESH_BINARY)
                    motion_px = cv2.countNonZero(thresh)
                else:
                    motion_px = 999999  # first frame → run
                capture.yolo_prev_gray = gray

                now_t = time.time()
                force_run = (now_t - capture.yolo_last_forced) > cfg.MOTION_FORCED_INTERVAL
                run_yolo_now = motion_px > cfg.MOTION_PIXEL_THRESHOLD or force_run

            if run_yolo_now:
                capture.yolo_last_forced = time.time()
                try:
                    # YOLO cam uses its own model instance — no lock needed
                    results = model.track(img, classes=[0], persist=True, verbose=False)
                    raw_boxes = [b for b in results[0].boxes
                                 if float(b.conf[0]) >= cfg.MIN_CONFIDENCE]
                    last_boxes = []
                    last_track_ids = []
                    for b in raw_boxes:
                        tid = int(b.id[0]) if b.id is not None else None
                        last_boxes.append(b)
                        last_track_ids.append(tid)
                except Exception as e:
                    print(f"❌ AI DETECTION: {e}")
                    log_error("yolo_detect", f"❌ YOLO | detection error {type(e).__name__}: {e}")
                    last_boxes = []
                    last_track_ids = []

                with lock:
                    current_person_count = len(last_boxes)

                # 人數沒變就不寫（舊寫法每偵一行 → 10 萬行雜訊）
                n_persons = len(last_boxes)
                if n_persons:
                    max_c = max(float(b.conf[0]) for b in last_boxes)
                    dprint_on_change(
                        "yolo_presence", n_persons,
                        f"🔍 CAM[yolo]: detected {n_persons} person(s), max_conf={max_c:.2f}",
                        heartbeat=300, ip=True,
                    )
                else:
                    dprint_on_change(
                        "yolo_presence", 0,
                        "🔍 CAM[yolo]: no person detected",
                        heartbeat=300,
                    )

                # 🎛 TUNING: รายละเอียดการตรวจจับกล้องมุมกว้าง
                if last_boxes:
                    det_parts = ", ".join(
                        f"tid={last_track_ids[i] if i < len(last_track_ids) else '?'} "
                        f"xy={[round(v, 1) for v in map(float, b.xyxy[0])]} "
                        f"conf={float(b.conf[0]):.3f}"
                        for i, b in enumerate(last_boxes)
                    )
                    tl.tlog('yolo', 'DET',
                            f"[{det_parts}] motion_px={motion_px} force={force_run}")
                else:
                    tl.tlog_change("tun:yolo:idle", 0, 'yolo', 'IDLE',
                                   f"no person (motion_px={motion_px}, force={force_run})",
                                   heartbeat=60)

                # Trigger face recognition every 5 YOLO detections (~1.5 s)
                if last_boxes and local_count % (detect_every * 5) == 0:
                    with face_pending_lock:
                        face_pending_frame = img.copy()
                        face_pending_hi    = hi
                        face_pending_items = list(zip(last_track_ids, last_boxes))
                        face_work_event.set()

                if last_boxes:
                    now = time.time()
                    # Save image + log to detection_logs (for history image lookup)
                    if now - notifications.last_telegram_sent >= cfg.COOLDOWN_SECONDS:
                        count = len(last_boxes)
                        daily_detection_total += count
                        last_detection_timestamp = time.strftime("%Y/%m/%d %H:%M:%S")

                        ts             = time.strftime("%Y%m%d_%H%M%S")
                        image_filename = f"detection_{ts}.jpg"
                        image_path     = os.path.join("detection", "captures", image_filename)
                        cv2.imwrite(image_path, img)

                        with track_buffer_lock:
                            current_tracks = track_identity.copy()
                        primary  = next(iter(current_tracks.values()), {"name": None, "status": "unknown"})
                        p_name   = primary.get("name")
                        p_status = primary.get("status", "unknown")

                        insert_detection_log(count, image_filename, p_name, p_status)

                        notifications.last_telegram_sent = now

                    # Feed YOLO-cam sightings into unified state machine (via track_identity)
                    with track_buffer_lock:
                        current_tracks = track_identity.copy()
                    # B2: track_identity also holds tracks that already left the frame (it is only
                    # cleaned when face-rec work arrives) → their names were "seen" again on every
                    # YOLO run → phantom 'yolo solo' ENTER / desk veto for someone who left.
                    in_frame   = {t for t in last_track_ids if t is not None}
                    fed_names  = set()
                    stale_only = {}
                    for tid, r in current_tracks.items():
                        r_name   = r.get("name")
                        r_status = r.get("status", "unknown")
                        if r_name and r_status != "unknown":
                            if tid in in_frame:
                                fed_names.add(r_name)
                            else:
                                stale_only.setdefault(r_name, tid)
                                if cfg.YOLO_SIGHTING_CURRENT_ONLY:
                                    continue
                            folder = _folder_of(r, r_name)
                            update_sighting(folder, r_name, 'yolo',
                                            confidence=r.get("confidence", 0.0),
                                            in_door=current_frame_in_door)
                            if tid in in_frame:
                                door_vision.note_yolo_presence(folder, r_name)
                    for s_name, s_tid in stale_only.items():
                        if s_name not in fed_names:
                            dprint_on_change(
                                f"b2:{s_name}", s_tid,
                                f"🧪 B2 YOLO: {s_name} sighted via track {s_tid}, which is not in this frame "
                                f"(stale identity) — "
                                + ("skipped (YOLO_SIGHTING_CURRENT_ONLY=True)" if cfg.YOLO_SIGHTING_CURRENT_ONLY
                                   else "YOLO_SIGHTING_CURRENT_ONLY=True would skip it"),
                                heartbeat=60,
                            )
                    # Unknown tracks are handled deferred via _cleanup_stale_tracks
                    # so we don't call update_unknown_sighting here anymore

            # Draw bounding boxes with face recognition labels (via track_id)
            with track_buffer_lock:
                draw_track = track_identity.copy()

            for i, box in enumerate(last_boxes):
                x1, y1, x2, y2 = map(int, box.xyxy[0])
                tid   = last_track_ids[i] if i < len(last_track_ids) else None
                info  = draw_track.get(tid) if tid is not None else None
                if info:
                    status = info.get("status", "unknown")
                    name   = info.get("name") or ""
                    if status == "authorized":
                        color = (0, 200, 0)
                        label = f"Authorized: {name}"
                    elif status == "unauthorized":
                        color = (0, 0, 220)
                        label = f"Unauth: {name}"
                    else:
                        color = (0, 140, 255)
                        label = "Unknown"
                else:
                    color = (0, 255, 0)
                    label = f"Person {float(box.conf[0]):.0%}"
                cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
                (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
                cv2.rectangle(img, (x1, y1 - th - 10), (x1 + tw + 4, y1), color, -1)
                cv2.putText(img, label, (x1 + 2, y1 - 5),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)

            # Store raw frame for event captures
            with events.event_capture_lock:
                events.latest_raw_frames['yolo'] = img.copy()

            ret, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 50])
            if ret:
                with capture.yolo_lock:
                    capture.yolo_frame        = buf.tobytes()
                    capture.yolo_hires        = hi
                    capture.yolo_frame_count += 1

            elapsed = time.time() - t0
            sleep_t = frame_interval - elapsed
            if sleep_t > 0:
                time.sleep(sleep_t)
        except Exception as e:
            print(f"❌ YOLO CAPTURE LOOP CRASHED: {e}")
            log_error("yolo_loop", f"❌ YOLO | capture loop error {type(e).__name__}: {e}")
            time.sleep(1)


def _cleanup_stale_tracks():
    """Remove tracks that haven't been seen for TRACK_CLEANUP_TIMEOUT seconds.
    Also fire deferred unknown alerts for tracks that remained unidentified."""
    global track_first_seen

    now = time.time()

    # Fire deferred unknown alerts for confirmed-unknown tracks
    with track_buffer_lock:
        # ถ้ามี track ไหนถูกจำได้แล้ว → ไม่ต้อง alert unknown
        any_identified = bool(track_identity)
        fire_tids = []
        for tid, first_seen in list(track_first_seen.items()):
            if tid in track_identity:
                track_first_seen.pop(tid, None)  # identified → cancel alert
                continue
            if now - first_seen < cfg.UNKNOWN_DEFER_SEC:
                continue
            # Still alive & still unknown after defer period → fire alert
            if not any_identified:
                fire_tids.append(tid)
            track_first_seen.pop(tid, None)

        stale = [tid for tid, t in track_last_seen.items()
                 if now - t > cfg.TRACK_CLEANUP_TIMEOUT]
        for tid in stale:
            track_crop_buffer.pop(tid, None)
            track_identity.pop(tid, None)
            track_last_seen.pop(tid, None)
            track_first_seen.pop(tid, None)

    # Fire alerts outside lock
    # YOLO cam unknown alerts disabled — it's an overview camera, faces are always too small.
    # Unknown person detection is handled by CAM1 (entrance door) in surv_detect_loop.
    for tid in fire_tids:
        print(f"🔔 DEFERRED: YOLO track {tid} unknown after {cfg.UNKNOWN_DEFER_SEC}s (suppressed — CAM1 handles unknown alerts)")
        with capture.yolo_lock:
            yolo_img_bytes = capture.yolo_frame
        yolo_img = None
        if yolo_img_bytes:
            yolo_img = cv2.imdecode(np.frombuffer(yolo_img_bytes, np.uint8), cv2.IMREAD_COLOR)

    if stale:
        print(f"🧹 TRACK: cleaned {len(stale)} stale track(s)")


def face_recognition_loop():
    """
    Background thread: recognize faces using track-aware multi-frame buffer.
    For each track_id:
      - If already identified → skip (carry forward identity)
      - Else → crop head region, try recognize_face
      - If fail → push crop to buffer (up to TRACK_BUFFER_SIZE)
      - On next frames: try ALL buffered crops (maybe person turned toward camera later)
      - If any crop succeeds → tag track_id in track_identity → update person_state
    """
    global face_pending_frame, face_pending_items, face_results
    global face_recognition_ran_once, face_pending_hi

    while runtime.running:
        try:
            img     = None
            hi      = None
            items   = []   # list of (track_id, box)

            with face_pending_lock:
                if face_pending_frame is not None and face_pending_items:
                    img   = face_pending_frame.copy()
                    hi    = face_pending_hi
                    items = list(face_pending_items)
                    face_pending_frame = None
                    face_pending_hi    = None
                    face_pending_items = []

            if img is None:
                face_work_event.wait(timeout=0.5)
                continue

            face_work_event.clear()

            _ensure_access_rules()

            now = time.time()

            with track_buffer_lock:
                # Mark all current tracks as seen
                for tid, _ in items:
                    if tid is not None:
                        track_last_seen[tid] = now

                for tid, box in items:
                    if tid is None:
                        continue

                    # Already identified → no need to re-recognize
                    if tid in track_identity:
                        continue

                    # Record first-seen for deferred unknown alert
                    if tid not in track_first_seen:
                        track_first_seen[tid] = now

                    # Crop head region from current frame (HIRES_CAPTURE="on": cut from the high-res frame)
                    face_img, ok, crop_scale = _live_face_crop('yolo', img, hi, box, wide=False)
                    if not ok:
                        continue

                    # 🎛 TUNING: พยายามจับหน้า (กล้องมุมกว้าง)
                    tl.tlog('yolo', 'FACETRY',
                            f"tid={tid} crop={face_img.shape[1]}x{face_img.shape[0]}px source=current"
                            f"{' HD' if crop_scale != 1.0 else ''}")

                    # Try recognize on the current crop
                    eo = {}
                    result = recognize_face(face_img, _rules(), cam_id=0, emb_out=eo)
                    _pool_live('yolo', tid, eo, result, now)                           # 🧪 FACE_POOL (log-only)
                    _hires_compare('yolo', tid, hi, box, False, result, face_img)   # 🧪 HIRES_CAPTURE="log" only
                    name   = result.get("name")
                    status = result.get("status", "unknown")

                    if name and status != "unknown":
                        # ✅ Identified!
                        track_identity[tid] = result
                        track_crop_buffer.pop(tid, None)  # clear buffer
                        track_first_seen.pop(tid, None)   # cancel pending unknown alert
                        elog(f"👁  YOLO | {name} ({status}) conf={result.get('confidence',0):.2f}")
                        # Feed into state machine
                        folder = _folder_of(result, name)
                        update_sighting(folder, name, 'yolo', confidence=result.get("confidence", 0.0),
                                                    in_door=current_frame_in_door)
                        update_occupancy_last_seen(name)
                        door_vision.note_yolo_read(folder, name, result.get("confidence", 0.0))
                    else:
                        # ❌ Not identified yet → save crop to buffer for retry later
                        buf = track_crop_buffer.setdefault(tid, [])
                        buf.append(face_img)
                        if len(buf) > cfg.TRACK_BUFFER_SIZE:
                            buf.pop(0)

                        # Try ALL buffered crops — maybe an older frame had a better angle
                        identified = False
                        for idx, old_crop in enumerate(buf):
                            result2 = recognize_face(old_crop, _rules(), cam_id=0)
                            name2   = result2.get("name")
                            status2 = result2.get("status", "unknown")
                            if name2 and status2 != "unknown":
                                track_identity[tid] = result2
                                track_crop_buffer.pop(tid, None)
                                track_first_seen.pop(tid, None)  # cancel pending unknown
                                print(f"✅ TRACK {tid}: identified via buffer[{idx}] as {name2} ({status2})")
                                folder = _folder_of(result2, name2)
                                update_sighting(folder, name2, 'yolo', confidence=result2.get("confidence", 0.0),
                                                    in_door=current_frame_in_door)
                                update_occupancy_last_seen(name2)
                                door_vision.note_yolo_read(folder, name2, result2.get("confidence", 0.0))
                                identified = True
                                break

                        if not identified:
                            if result["status"] == "unknown":
                                tl.tlog('yolo', 'FACERES',
                                        f"tid={tid} status=unknown cand={result.get('candidate')}"
                                        f"({result.get('candidate_confidence')}) ambiguous={result.get('ambiguous_with')}")
                                dprint_on_change(
                                    f"yolo_track_pending:{tid}", len(buf),
                                    f"⏳ TRACK {tid}: not yet identified (buffered {len(buf)} crops)",
                                    heartbeat=120,
                                )

            # Build latest_face_list from track_identity for dashboard
            with track_buffer_lock:
                current_tracks = track_identity.copy()
            now_str = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
            with st.latest_face_lock:
                if current_tracks:
                    st.latest_face_list = [
                        {
                            "name":        r.get("name"),
                            "status":      r.get("status", "unknown"),
                            "confidence":  r.get("confidence", 0.0),
                            "detected_at": now_str,
                        }
                        for r in current_tracks.values()
                    ]
                else:
                    st.latest_face_list = []

            _cleanup_stale_tracks()

            face_recognition_ran_once = True
        except Exception as e:
            # 舊版這個迴圈沒有 try/except：任何一個例外（update_sighting、_cleanup_stale_tracks、
            # 名單建構…）都會讓 攝影機 1 的人臉辨識 thread 永久停止，而且只留在 console。
            print(f"❌ FACE LOOP (yolo): {e}")
            log_error("face_loop", f"❌ YOLO | face recognition loop error {type(e).__name__}: {e}")
            time.sleep(1)


def _feed_surv_sighting(cam_id, name, result, in_door_flag, in_exit_flag, rec_img):
    """Send one identified person from a surveillance camera to the state machine.

    Same per-camera rules as before (moved out of surv_detect_loop so B3 can call it
    once per person): cam2 / cam3 go through _cast_vote, cam1 marks the door when
    CAM1_SEEN_AS_DOOR, cam3 still passes no exit-zone flag.
    cam4 = 攝影機 5 (2026-11-14): an INSIDE camera. CAM5_LIVE_SIGHTINGS=False (log-only) → no sighting, no occupancy,
    no event-capture frame; only remembered for the "🧪 CAM5" line the state machine writes at an EXIT. True → the
    else branch below (vote, update_sighting without door / exit-zone flags: zones.json has no '4').
    """
    status = result.get("status")
    face_folder = _folder_of(result, name)
    conf = result.get("confidence", 0.0)
    if cam_id == 4 and not acc_cfg.CAM5_LIVE_SIGHTINGS:
        st.note_cam5_shadow(face_folder, conf)
        dprint_on_change(
            f"cam5_would:{face_folder}", "seen",
            f"🧪 CAM5 (攝影機5) sees {name} ({status}) conf={conf:.2f} — log-only "
            f"(CAM5_LIVE_SIGHTINGS=True would update_sighting as an inside camera)",
            heartbeat=300,
        )
        return
    print(f"👁️  CAM{cam_id} sees {name} ({status}) conf={conf:.2f} → calling update_sighting")

    if cam_id == 2:
        if _cast_vote(cam_id, face_folder):
            print(f"📝 CAM2: vote passed, update_sighting + occupancy for {name}")
            update_sighting(face_folder, name, cam_id, confidence=conf,
                                            in_door=in_door_flag,
                                            in_exit_zone=in_exit_flag)
            update_occupancy_last_seen(name)
        else:
            print(f"📝 CAM2: vote NOT passed for {name}")
    elif cam_id == 3:
        if _cast_vote(cam_id, face_folder):
            print(f"📝 CAM3: vote passed, update_sighting + occupancy for {name}")
            update_sighting(face_folder, name, cam_id, confidence=conf,
                                            in_door=in_door_flag)
            update_occupancy_last_seen(name)
        else:
            print(f"📝 CAM3: vote NOT passed for {name}")
    else:
        # cam1 (入口) ส่องระดับเอวขึ้นไป — ไม่เห็นพื้น → foot-point polygon ใช้ไม่ได้
        # (foot-point = ขอบล่างของตัวที่ถูกตัด ลอยตามระยะห่างจากกล้อง)
        # แต่ FOV ของ cam1 มองเฉพาะช่องประตู → CAM1_SEEN_AS_DOOR=True:
        # จำหน้าสำเร็จที่ cam1 = อยู่ที่ประตู → mark last_door_seen ทันที
        if cam_id == 1 and acc_cfg.CAM1_SEEN_AS_DOOR:
            print(f"📝 CAM1: seen-as-door (face recognized) → marking door for {name}")
            update_sighting(face_folder, name, cam_id, confidence=conf,
                                            in_door=True,
                                            in_exit_zone=False)
            update_occupancy_last_seen(name)
        elif _cast_vote(cam_id, face_folder):
            print(f"📝 CAM{cam_id}: vote passed, update_sighting + occupancy for {name}")
            update_sighting(face_folder, name, cam_id, confidence=conf,
                                            in_door=in_door_flag)
            update_occupancy_last_seen(name)
        else:
            print(f"📝 CAM{cam_id}: vote NOT passed for {name}")
    events.last_recognized_frames[face_folder] = rec_img.copy()


def surv_detect_loop(cam_id):
    """
    Low-fps person detection + face recognition on a surveillance camera.
    Uses YOLO detection with custom IoU-based matching for cross-frame track
    continuity (avoids sharing YOLO's built-in tracker state across cameras).
    Per-track face-crop buffer retries identification across frames.
    cam1 → triggers ENTER   cam3 → triggers EXIT pending   cam2 → updates identity timestamps
    cam4 (攝影機 5) → inside presence only (CAM5_LIVE_SIGHTINGS), never an ENTER, no unknown alert
    """
    global surv_model

    # Per-camera IoU tracker state
    surv_prev_gray = None
    surv_last_forced = 0
    SURV_TRACK_BUFFER_SIZE = cfg.SURV_TRACK_BUFFER_SIZES.get(cam_id, 6)
    prev_tracks            = []  # [(box_xyxy_tensor, track_id), ...]
    surv_track_crops       = {}  # {track_id: [crop_img, ...]}
    surv_track_ident       = {}  # {track_id: {name, status, confidence}}
    surv_track_first_seen  = {}  # {track_id: timestamp} — deferred alert
    surv_vote_counts       = {}  # {candidate_folder: int} — multi-frame voting count
    surv_vote_tid_map      = {}  # {candidate_folder: track_id} — which track to tag
    surv_vote_last_seen    = {}  # {candidate_folder: timestamp} — for vote expiry
    last_face_time       = {}  # {track_id: timestamp} — face recognition rate-limit
    b1_tracks            = {}  # B1 enforce: {track_id: (box_xyxy, missed_yolo_runs)}
    b1_next_tid          = 1   # B1 enforce: ids never repeat
    b1_last_present      = {}  # B1 log-only: {track_id: last time the id was in a frame}
    surv_track_born      = {}  # B4: {track_id: first time seen} — how long a track has been unidentified

    while runtime.running:
        try:
            _ensure_access_rules()

            with capture.surv_locks[cam_id]:
                frame_bytes = capture.surv_frames.get(cam_id)
                hi          = capture.surv_hires.get(cam_id)   # HIRES_CAPTURE: full-res frame of frame_bytes

            if frame_bytes is None or surv_model is None or not capture.surv_online.get(cam_id):
                time.sleep(cfg.SURV_DETECT_INTERVAL)
                continue

            nparr = np.frombuffer(frame_bytes, np.uint8)
            img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            if img is None:
                time.sleep(cfg.SURV_DETECT_INTERVAL)
                continue

            # ── Motion gate: skip YOLO if nothing moved ──
            now = time.time()
            run_surv = False
            gray_surv = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            if surv_prev_gray is not None:
                diff = cv2.absdiff(surv_prev_gray, gray_surv)
                _, thresh = cv2.threshold(diff, 30, 255, cv2.THRESH_BINARY)
                motion_px = cv2.countNonZero(thresh)
            else:
                motion_px = 999999
            surv_prev_gray = gray_surv
            force_run = (now - surv_last_forced) > cfg.MOTION_FORCED_INTERVAL
            run_surv = motion_px > cfg.MOTION_PIXEL_THRESHOLD or force_run

            # Person detection — only if motion detected
            raw_boxes = []
            if run_surv:
                surv_last_forced = now
                with model_infer_lock:
                    results = surv_model(img, classes=[0], verbose=False)
                raw_boxes = [b for b in results[0].boxes if float(b.conf[0]) >= cfg.MIN_CONFIDENCE]

            # Match current detections to tracks
            box_xyxy = [b.xyxy[0] for b in raw_boxes]
            if cfg.FRESH_TRACK_IDS:
                # B1 enforce: ids never repeat; a motion-skipped cycle (no YOLO run) leaves the
                # tracks untouched; a track — and its cached identity — is dropped only after
                # YOLO missed it TRACK_MAX_MISSES runs in a row.
                if run_surv:
                    match = _match_boxes([(b, t) for t, (b, _) in b1_tracks.items()],
                                         box_xyxy, start_id=b1_next_tid)
                    for ci, t in match.items():
                        b1_tracks[t] = (box_xyxy[ci], 0)
                    if match:
                        b1_next_tid = max(b1_next_tid, max(match.values()) + 1)
                    seen_now = set(match.values())
                    for t in list(b1_tracks):
                        if t in seen_now:
                            continue
                        b_old, misses = b1_tracks[t]
                        if misses + 1 > cfg.TRACK_MAX_MISSES:
                            del b1_tracks[t]
                            gone = surv_track_ident.pop(t, None)
                            surv_track_first_seen.pop(t, None)
                            last_face_time.pop(t, None)
                            surv_track_crops.pop(t, None)
                            if gone and gone.get("name"):
                                dprint(f"🧪 B1 CAM{cam_id}: track {t} ({gone.get('name')}) left → identity dropped")
                        else:
                            b1_tracks[t] = (b_old, misses + 1)
                else:
                    match = {}
            else:
                prev_ids = {t for _, t in prev_tracks}
                match = _match_boxes(prev_tracks, box_xyxy)
                prev_tracks = [(box_xyxy[ci], match[ci]) for ci in sorted(match.keys())]
                # B1 log-only: a new track (id not in the previous cycle — the old tracker restarts
                # ids at 1 after every empty or motion-skipped cycle) whose id already has a cached
                # identity inherits that name with no face recognition = the identity-transfer bug.
                for ci, t in match.items():
                    ident = surv_track_ident.get(t)
                    if t not in prev_ids and ident and ident.get("name"):
                        gap = now - b1_last_present.get(t, now)
                        dprint_on_change(
                            f"b1:{cam_id}:{t}", ident.get("name"),
                            f"🧪 B1 CAM{cam_id}: new track {t} inherits cached identity {ident.get('name')} "
                            f"(conf {ident.get('confidence', 0):.2f}, id last seen {gap:.0f}s ago) without face-rec "
                            f"— FRESH_TRACK_IDS=True would run face-rec for it",
                            heartbeat=60,
                        )

            track_ids = [match[i] for i in range(len(raw_boxes))]
            for t in track_ids:
                b1_last_present[t] = now
                surv_track_born.setdefault(t, now)
            if run_surv:   # B4: forget tracks that are gone (motion-skipped cycles keep them)
                alive = set(b1_tracks) if cfg.FRESH_TRACK_IDS else set(track_ids)
                for t in list(surv_track_born):
                    if t not in alive:
                        del surv_track_born[t]
                # 🧪 door shadow: every YOLO run (also 0 boxes) → its own tracker + face reads (never raises)
                door_vision.submit_surv(cam_id, now, img, raw_boxes, hi=hi)
                capture.note_surv_boxes(cam_id, now, raw_boxes)   # web view boxes (never raises)
            else:  # 🧪 door shadow: motion-skipped → same people in view, keep their tracks (never raises)
                door_vision.note_still(cam_id, now)

            # Always buffer frames that contain people (for best-frame selection)
            if raw_boxes:
                gray      = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                sharpness = min(cv2.Laplacian(gray, cv2.CV_64F).var() / 300.0, 1.0)
                max_conf  = max(float(b.conf[0]) for b in raw_boxes)
                score     = max_conf * 0.6 + sharpness * 0.4
                with best_frame_locks[cam_id]:
                    best_frame_buffers[cam_id].append((score, img.copy(), list(raw_boxes), hi))
                    if len(best_frame_buffers[cam_id]) > cfg.BEST_FRAME_BUFFER_SIZE:
                        best_frame_buffers[cam_id].pop(0)

            if not raw_boxes:
                # Clear stale cam2 face list when no one is detected
                if cam_id == 2:
                    with st.cam2_face_lock:
                        st.cam2_face_list = []
                # Sticky-identity guard: only a real YOLO run with 0 boxes means "nobody here"
                if run_surv and surv_track_ident:
                    named = sum(1 for v in surv_track_ident.values() if v.get("name"))
                    tl.tlog_change(f"tun:cam{cam_id}:stale_ids", (len(surv_track_ident), named), cam_id, 'TRACK',
                                   f"empty detection: {len(surv_track_ident)} cached track(s), {named} named "
                                   f"(FRESH_TRACK_IDS={cfg.FRESH_TRACK_IDS}: "
                                   f"{'dropped per track after TRACK_MAX_MISSES' if cfg.FRESH_TRACK_IDS else 'kept'})")
                # Cleanup stale tracks
                surv_track_crops = {tid: buf for tid, buf in surv_track_crops.items()
                                    if tid in surv_track_ident}

                # Unknown-exit: previously alerted unknown person no longer detected
                if cam_id == 1 and st.unknown_alert_active.get(cam_id, {}).get("alerted_at"):
                    alert_state = st.unknown_alert_active[cam_id]
                    no_detect_for = now - st.unknown_last_seen.get(cam_id, now)
                    if no_detect_for >= 30 and not alert_state.get("left_notified"):
                        st.unknown_alert_active[cam_id]["left_notified"] = True
                        _do_notify_unknown_left(cam_id)

                # 🎛 TUNING: ถ่ายบุรทุกของกล้อง (ห่าง ๆ — นับจาก state change + heartbeat)
                tl.tlog_change(f"tun:cam{cam_id}:idle", 0, cam_id, 'IDLE',
                               f"no person (motion_px={motion_px}, force={force_run})", heartbeat=60)

                time.sleep(cfg.SURV_DETECT_INTERVAL)
                continue

            # 人數沒變就不寫（舊寫法每 0.5s 一行 → 極大雜訊）
            if raw_boxes:
                dprint_on_change(
                    f"cam{cam_id}_presence", len(raw_boxes),
                    f"🔍 CAM{cam_id}: detected {len(raw_boxes)} person(s), max_conf={max_conf:.2f}, sharpness={sharpness:.2f}, score={score:.3f}",
                    heartbeat=300, ip=True,
                )
            else:
                dprint_on_change(
                    f"cam{cam_id}_presence", 0,
                    f"🔍 CAM{cam_id}: detected 0 person(s)",
                    heartbeat=300,
                )

            # Track last detection time per camera (for unknown-exit logic)
            if cam_id == 1:
                st.unknown_last_seen[cam_id] = now

            # ── Select best-scoring frame from buffer for face recognition ──
            rec_img = img
            rec_hi  = hi
            rec_source = "current"
            with best_frame_locks[cam_id]:
                if best_frame_buffers[cam_id]:
                    best_entry = max(best_frame_buffers[cam_id], key=lambda x: x[0])
                    if best_entry[0] > 0.5:
                        rec_img = best_entry[1]
                        rec_hi  = best_entry[3] if len(best_entry) > 3 else None
                        rec_source = f"best({best_entry[0]:.3f})"
                    else:
                        rec_source = f"current(best_in_buffer={best_entry[0]:.3f}<=0.5)"
            dprint_on_change(
                f"cam{cam_id}_framesrc", rec_source.split("(")[0],
                f"📸 CAM{cam_id}: frame source={rec_source}, buffer_size={len(best_frame_buffers[cam_id])}",
                heartbeat=300,
            )

            # 🎛 TUNING: รายละเอียดการตรวจจับกล้องกลุ่ม 1-3 (เขียนทุก cycle ที่มีคน — สำหรับงานปรับจูน)
            tl.tlog(
                cam_id, 'DET',
                "persons=[" + ", ".join(
                    f"tid={track_ids[i]} xy={[round(v, 1) for v in map(float, b.xyxy[0])]} "
                    f"conf={float(b.conf[0]):.3f}"
                    for i, b in enumerate(raw_boxes)
                )
                + f"] motion_px={motion_px} force={force_run}"
                  f" sharpness={sharpness:.2f} score={score:.3f} framesrc={rec_source}"
            )

            # ── Phase 1: ROI spatial filter (log-only) ──
            import json as _json, os as _os
            ZONES_FILE = _os.path.join(_os.path.dirname(__file__), '..', 'detection', 'zones.json')
            zones = {}
            if _os.path.exists(ZONES_FILE):
                try:
                    with open(ZONES_FILE, "r") as f:
                        zones = _json.load(f)
                except Exception:
                    zones = {}
            cam_zone = zones.get(str(cam_id), {})
            door_poly = cam_zone.get("door", None)
            exit_poly = cam_zone.get("exit", None)

            def point_in_poly(cx, cy, poly):
                if not poly or len(poly) < 3:
                    return False
                inside = False
                for i in range(len(poly)):
                    x1, y1 = poly[i]
                    x2, y2 = poly[(i + 1) % len(poly)]
                    if ((y1 > cy) != (y2 > cy)):
                        # ray-casting: หา x ที่เส้นขอบตัดกับแนวนอนที่ cy
                        # (เดิมใช้ (cx - x1) และตัวคูณ (y2-y1)/(y2-y1) → x_intersect ≈ cx เสมอ
                        #  → ผลขึ้นกับทิศของเส้นขอบ: กลับด้านในแนวนอน — จุด "นอก" polygon (แต่อยู่ในช่วง y)
                        #  ได้ True บ่อย ส่วนจุด "ใน" polygon ได้ False → in_door/in_exit ก่อนแก้เชื่อไม่ได้)
                        x_intersect = x1 + (cy - y1) * (x2 - x1) / (y2 - y1 + 1e-8)
                        if cx < x_intersect:
                            inside = not inside
                return inside

            # Compute foot-point (center-bottom of box) for zone check
            foot_x = (box_xyxy[0][0] + box_xyxy[0][2]) / 2 if box_xyxy else 0
            foot_y = box_xyxy[0][3] if box_xyxy else 0
            # Convert normalized zone coords to frame coords
            h, w = img.shape[:2]
            door_poly_px = [[p[0] * w, p[1] * h] for p in door_poly] if door_poly else None
            exit_poly_px = [[p[0] * w, p[1] * h] for p in exit_poly] if exit_poly else None
            in_door = point_in_poly(foot_x, foot_y, door_poly_px) if door_poly_px else False
            in_exit_zone = point_in_poly(foot_x, foot_y, exit_poly_px) if exit_poly_px else False
            if cam_id == 1:
                # ZONE_ENFORCE=False → 什麼都不會被丟掉；CAM1_SEEN_AS_DOOR=True → polygon 結果根本不用
                # 舊字樣 "DROP walkway" 會讓人以為該 frame 被丟棄 / 沒標記 door
                if acc_cfg.CAM1_SEEN_AS_DOOR:
                    log_msg = ("polygon=in" if in_door else "polygon=out") + \
                              " (ignored: CAM1_SEEN_AS_DOOR — face recognized at cam1 = door)"
                else:
                    log_msg = ("door" if in_door else "walkway") + \
                              ("" if acc_cfg.ZONE_ENFORCE else " (log-only, ZONE_ENFORCE=False — nothing dropped)")
                dprint_on_change(
                    f"cam{cam_id}_zone", in_door,
                    f"📍 CAM{cam_id}: foot=({foot_x:.1f},{foot_y:.1f}) in_door={in_door} → {log_msg}",
                    heartbeat=120,
                )
            elif cam_id == 2:
                log_msg = f"IN exit zone" if in_exit_zone else f"OUT exit zone"
                dprint_on_change(
                    f"cam{cam_id}_zone", in_exit_zone,
                    f"📍 CAM{cam_id}: foot=({foot_x:.1f},{foot_y:.1f}) in_exit={in_exit_zone} → {log_msg}",
                    heartbeat=120,
                )
            current_frame_in_door = in_door  # <-- store for update_sighting calls

            def _zone_flags(b):
                """(in_door, in_exit) for one person's own box (B3) — same polygons/foot-point rule."""
                fx = (float(b[0]) + float(b[2])) / 2
                fy = float(b[3])
                return (point_in_poly(fx, fy, door_poly_px) if door_poly_px else False,
                        point_in_poly(fx, fy, exit_poly_px) if exit_poly_px else False)
            current_frame_in_exit_zone = in_exit_zone  # <-- store for update_sighting calls
            # 🎛 TUNING: เขียน foot-point ทุก cycle ที่มีคน — เอาไว้ตรวจว่ายืนตรงไหนแล้วโซนใน calibrate_zone จับได้จริงไหม
            tl.tlog(cam_id, 'ZONE',
                    f"foot=({foot_x:.0f},{foot_y:.0f})px frame={w}x{h} "
                    f"in_door={in_door} in_exit={in_exit_zone} "
                    f"door_poly={'Y' if door_poly else '-'} exit_poly={'Y' if exit_poly else '-'}")
            # ── End Phase 1 log-only ──

            # ── Per-track face recognition with crop buffer ──
            identified_any = False
            final_result   = None

            for tid, box in zip(track_ids, raw_boxes):
                if tid is None:
                    continue

                if cam_id in cfg.CAM_NO_FACE_RECOGNITION:
                    # Camera sees only legs/backs (exit cam) — skip face rec
                    surv_track_ident[tid] = {"name": None, "status": "unknown", "confidence": 0.0}
                    continue

                # Already identified in this camera session → use cached result (bypass rate-limit)
                if tid in surv_track_ident:
                    identified_any = True
                    final_result   = surv_track_ident[tid]
                    continue

                # Rate-limit NEW face recognition attempts per track
                face_interval = cfg.SURV_FACE_INTERVALS.get(cam_id, 3.0)
                if now - last_face_time.get(tid, 0) < face_interval:
                    continue
                last_face_time[tid] = now

                # Crop head region (from best available frame) — or the wide crop of this frame (SURV_WIDE_FACE_CROP)
                # HIRES_CAPTURE="on": the same crop cut from that frame's high-res copy
                wide = cfg.SURV_WIDE_FACE_CROP
                crop_lo, crop_hi = (img, hi) if wide else (rec_img, rec_hi)
                face_img, ok, crop_scale = _live_face_crop(cam_id, crop_lo, crop_hi, box, wide)
                if not ok:
                    continue

                # Minimum face crop width filter (skip tiny/distant faces) — in 640×480 px, also for a high-res crop
                min_crop_w = cfg.MIN_FACE_CROP_WIDTH.get(cam_id, 0)
                if min_crop_w and face_img.shape[1] / crop_scale < min_crop_w:
                    dprint(f"🚫 CAM{cam_id} TRACK {tid}: face crop too small ({face_img.shape[1]}px < {min_crop_w}px) — skipping")
                    # 🎛 TUNING: face เล็กเกินไป (ตามกล้องหรืออยู่ไกล) — แก้=ขยับ/หมุนกล้องเข้าหาโดยลึก
                    tl.tlog(cam_id, 'FACETRY',
                            f"tid={tid} crop={face_img.shape[1]}x{face_img.shape[0]}px SKIP(<{min_crop_w}px)")
                    continue

                # 🎛 TUNING: พยายามจับหน้า (กล้องกลุ่ม 1-3)
                tl.tlog(cam_id, 'FACETRY',
                        f"tid={tid} crop={face_img.shape[1]}x{face_img.shape[0]}px "
                        f"source={'current(wide)' if cfg.SURV_WIDE_FACE_CROP else rec_source}"
                        f"{' HD' if crop_scale != 1.0 else ''}")

                eo = {}
                result = recognize_face(face_img, _rules(), cam_id=cam_id, emb_out=eo)
                _pool_live(cam_id, tid, eo, result, now)                             # 🧪 FACE_POOL (log-only)
                if not cfg.SURV_WIDE_FACE_CROP:
                    if crop_scale != 1.0 and hi is not None:   # HIRES on: wide crop of the current high-res frame
                        _crop_compare(cam_id, tid, hi, hires.HiBox(hires.to_hi(cam_id, box.xyxy[0])), result, face_img)
                    else:
                        _crop_compare(cam_id, tid, img, box, result, face_img)   # 🧪 log-only
                _hires_compare(cam_id, tid, crop_hi, box, wide, result, face_img)   # 🧪 HIRES_CAPTURE="log" only
                r_name   = result.get("name")
                r_status = result.get("status", "unknown")
                if not (r_name and r_status != "unknown"):
                    # 🎛 TUNING: บันทึกทุกช่องรายการที่ไม่จับได้จาก track นี้ (พวก buffer-retry จะโดนจับแยก)
                    tl.tlog(cam_id, 'FACERES',
                            f"tid={tid} status=unknown cand={result.get('candidate')}"
                            f"({result.get('candidate_confidence')}) ambiguous={result.get('ambiguous_with')}")
                last_face_result = result  # capture for multi-frame voting

                if r_name and r_status != "unknown":
                    surv_track_ident[tid] = result
                    surv_track_crops.pop(tid, None)
                    surv_track_first_seen.pop(tid, None)  # cancel deferred alert
                    identified_any = True
                    final_result   = result
                    elog(f"👁  CAM{cam_id}{'(攝影機5)' if cam_id == 4 else ''} | {r_name} ({r_status}) "
                         f"conf={result.get('confidence',0):.2f}")
                else:
                    if tid not in surv_track_first_seen:
                        surv_track_first_seen[tid] = now

                    # Buffer crop for retry
                    buf = surv_track_crops.setdefault(tid, [])
                    buf.append(face_img)
                    if len(buf) > SURV_TRACK_BUFFER_SIZE:
                        buf.pop(0)

                    # Retry all buffered crops
                    for idx, old_crop in enumerate(buf):
                        result2 = recognize_face(old_crop, _rules(), cam_id=cam_id)
                        last_face_result = result2  # update with latest attempt
                        n2 = result2.get("name")
                        s2 = result2.get("status", "unknown")
                        if n2 and s2 != "unknown":
                            surv_track_ident[tid] = result2
                            surv_track_crops.pop(tid, None)
                            surv_track_first_seen.pop(tid, None)
                            identified_any = True
                            final_result   = result2
                            dprint(f"👁️  CAM{cam_id} TRACK {tid}: identified via buffer[{idx}] as {n2} ({s2})")
                            break

                    # ── Multi-frame voting for ambiguous cameras (CAM1) ──
                    # If face rec keeps rejecting due to ambiguous margin but
                    # consistently sees the same candidate → force-accept
                    if not identified_any and cam_id in acc_cfg.SURV_VOTE_CAMS:
                        candidate = last_face_result.get("candidate")
                        cand_conf = last_face_result.get("candidate_confidence", 0.0)
                        if candidate:
                            surv_vote_counts[candidate] = surv_vote_counts.get(candidate, 0) + 1
                            surv_vote_tid_map[candidate] = tid
                            surv_vote_last_seen[candidate] = now
                            vote_thresh = acc_cfg.SURV_VOTE_THRESHOLD.get(cam_id, 3)
                            tl.tlog(cam_id, 'VOTE',
                                    f"candidate={candidate} conf={cand_conf} "
                                    f"votes={surv_vote_counts[candidate]}/{vote_thresh}")
                            if surv_vote_counts[candidate] >= vote_thresh:
                                rule_vote = next(
                                    (r for r in _rules() if r.get("face_folder") == candidate),
                                    None
                                )
                                forced_name = rule_vote.get("name", candidate) if rule_vote else candidate
                                if rule_vote and acc_cfg.ENFORCE_ACCESS_WINDOWS:
                                    now_s = datetime.now().strftime("%H:%M")
                                    start = rule_vote.get("access_start", "00:00")
                                    end = rule_vote.get("access_end", "23:59")
                                    forced_status = "authorized" if start <= now_s <= end else "unauthorized"
                                else:
                                    forced_status = "authorized"
                                surv_track_ident[tid] = {"name": forced_name, "face_folder": candidate,
                                                         "status": forced_status, "confidence": cand_conf}
                                identified_any = True
                                final_result = surv_track_ident[tid]
                                surv_vote_counts.clear()
                                surv_vote_tid_map.clear()
                                surv_vote_last_seen.clear()
                                print(f"🗳️  CAM{cam_id} VOTE FORCE: {forced_name} ({vote_thresh} votes) — bypassing ambiguous reject")
                                # face-rec bypass → 必須留在 system_events.log (AGENTS.md §10)
                                elog(f"🗳️ CAM{cam_id} | VOTE FORCE {forced_name} ({vote_thresh} votes, cand_conf={cand_conf})")
                                dprint(f"🗳️  CAM{cam_id} vote details: candidate={candidate}, confidence={cand_conf}")
                        # Clean stale votes (older than 15s)
                        for vc in list(surv_vote_last_seen.keys()):
                            if now - surv_vote_last_seen[vc] > 15:
                                surv_vote_counts.pop(vc, None)
                                surv_vote_tid_map.pop(vc, None)
                                surv_vote_last_seen.pop(vc, None)

            # ── Feed into state machine + deferred unknown alert ──
            name   = final_result.get("name")   if final_result else None
            status = final_result.get("status") if final_result else "unknown"

            # ── CAM4 smart proxy: face rec ล้มเหลว → cross-reference หาว่าใครออก ──
            # หลักการ: กล้อง 4 เห็น N ร่าง → หาคนในห้องที่กล้องอื่นไม่เห็นนานสุด
            # → น่าจะเป็นคนที่กำลังออก → set exit_pending ให้คนนั้น
            # ข้อยกเว้น: ไม่นับคนที่ YOLO เห็นล่าสุด (นั่งโต๊ะ มุมอับ)
            if cam_id == 3 and not identified_any and track_ids:
                n_bodies = len(track_ids)
                with st.person_state_lock:
                    candidates = []
                    for _ff, _st in st.person_state.items():
                        if not _st.get("inside") or _st.get("exit_pending"):
                            continue
                        _last_seen = _st.get('last_seen', {})
                        # Ensure scalar comparison
                        def _to_float(v):
                            try:
                                return float(v)
                            except Exception:
                                return 0.0
                        _lac, _lat = max(
                            ((_c, _t) for _c, _t in _last_seen.items() if _to_float(_t) > 0),
                            key=lambda x: _to_float(x[1]),
                            default=(None, 0),
                        )
                        if _lac != 'yolo':  # ข้ามคนที่นั่งโต๊ะ
                            candidates.append((_ff, _st['name'], _lat))
                    candidates.sort(key=lambda x: x[2])  # น้อยสุด = ไม่เห็นนานสุด = น่าออกสุด
                    if acc_cfg.CAM4_EXIT_PROXY:
                        for _ff, _nm, _ in candidates[:n_bodies]:
                            _st = st.person_state[_ff]
                            _st['exit_pending']    = True
                            _st['exit_started_at'] = now
                            print(f"🚪 CAM4 proxy: {_nm} → EXIT PENDING ({n_bodies} body detected, cross-ref)")
                    elif candidates:
                        # 2026-10-30: 攝影機 4 hangs inside facing the door → disabled (CAM4_EXIT_PROXY=False)
                        _would = [c[1] for c in candidates[:n_bodies]]
                        dprint_on_change(
                            "cam4_proxy_off", tuple(_would),
                            f"🧪 CAM4 proxy OFF: {n_bodies} unidentified body/bodies at 攝影機 4 — would have set "
                            f"EXIT PENDING for {_would} (CAM4_EXIT_PROXY=True restores it)",
                            heartbeat=60,
                        )

            if not name or status == "unknown":
                # Only fire unknown alert if we actually attempted face recognition
                # and found a face but couldn't identify (NOT when rate-limited or cropless)
                if final_result is not None:
                    fire_alert = False
                    for tid, fs in list(surv_track_first_seen.items()):
                        if now - fs >= cfg.UNKNOWN_DEFER_SEC:
                            fire_alert = True
                            surv_track_first_seen.pop(tid, None)
                    if fire_alert and cam_id == 1:
                        update_unknown_sighting(cam_id, img)

            # ── Additional check: fire UNKNOWN for unidentified tracks even when
            #    another person in the same frame WAS identified (multi-person case)
            if cam_id == 1 and surv_track_first_seen:
                for tid, fs in list(surv_track_first_seen.items()):
                    if now - fs >= cfg.UNKNOWN_DEFER_SEC:
                        update_unknown_sighting(cam_id, img)
                        surv_track_first_seen.pop(tid, None)
                        break  # one alert per cycle (cooldown handles the rest)

            # Identified people in this cycle, one per name (highest confidence), with their own box
            people = {}
            for tid, box in zip(track_ids, raw_boxes):
                r = surv_track_ident.get(tid)
                if r and r.get("name") and r.get("status") != "unknown":
                    if r["name"] not in people or r.get("confidence", 0) > people[r["name"]][1].get("confidence", 0):
                        people[r["name"]] = (box, r)

            if cfg.MULTI_PERSON_SIGHTINGS:
                # B3 enforce: everyone identified in the frame reaches the state machine,
                # each with the zone flags of their own box.
                for p_name, (p_box, p_res) in people.items():
                    p_door, p_exit = _zone_flags(p_box.xyxy[0])
                    _feed_surv_sighting(cam_id, p_name, p_res, p_door, p_exit, rec_img)
            elif name and final_result is not None:
                _feed_surv_sighting(cam_id, name, final_result,
                                    current_frame_in_door, current_frame_in_exit_zone, rec_img)
                # B3 log-only: other identified people in the same frame get no sighting, and the
                # zone flags come from the first box, not from this person's box.
                missed = sorted(n for n in people if n != name)
                if missed:
                    dprint_on_change(
                        f"b3:{cam_id}:missed", tuple(missed),
                        f"🧪 B3 CAM{cam_id}: also identified {missed} but only {name} reaches update_sighting "
                        f"— MULTI_PERSON_SIGHTINGS=True would sight all",
                        heartbeat=60,
                    )
                if name in people:
                    own = _zone_flags(people[name][0].xyxy[0])
                    if own != (current_frame_in_door, current_frame_in_exit_zone):
                        dprint_on_change(
                            f"b3:{cam_id}:zone", (name, own),
                            f"🧪 B3 CAM{cam_id}: {name} zone from first box door/exit="
                            f"{current_frame_in_door}/{current_frame_in_exit_zone}, own box {own[0]}/{own[1]}",
                            heartbeat=60,
                        )

            # ── Track when cam1 (entrance) detects unknown → used to block cam1_solo ──
            if cam_id == 1 and raw_boxes:
                any_unknown = False
                persistent_unknown = False   # B4: unidentified for >= UNKNOWN_DEFER_SEC = a real stranger
                for tid in track_ids:
                    if tid not in surv_track_ident or surv_track_ident[tid].get("status") == "unknown":
                        any_unknown = True
                        if now - surv_track_born.get(tid, now) >= cfg.UNKNOWN_DEFER_SEC:
                            persistent_unknown = True
                if any_unknown:
                    st.cam1_last_any_unknown_time = now
                if persistent_unknown:
                    st.cam1_last_persistent_unknown_time = now
                if persistent_unknown if acc_cfg.CAM1_BLOCK_PERSISTENT_UNKNOWN_ONLY else any_unknown:
                    st.cam1_last_unknown_time = now

            # Update dashboard — cam_id==2 is the face-level camera (index 2)
            if cam_id == 2 and img is not None:
                threading.Thread(target=events._save_cam2_capture,
                                 args=(img.copy(),), daemon=True).start()
                now_str = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
                with st.cam2_face_lock:
                    st.cam2_face_list = [
                        {
                            "name":        surv_track_ident[tid].get("name"),
                            "status":      surv_track_ident[tid].get("status", "unknown"),
                            "confidence":  surv_track_ident[tid].get("confidence", 0.0),
                            "detected_at": now_str,
                        }
                        for tid in track_ids
                        if tid in surv_track_ident
                    ]

        except Exception as e:
            print(f"❌ SURV DETECT cam{cam_id}: {e}")
            log_error(f"surv_detect:{cam_id}", f"❌ CAM{cam_id} | detect loop error {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()

        time.sleep(cfg.SURV_DETECT_INTERVAL)