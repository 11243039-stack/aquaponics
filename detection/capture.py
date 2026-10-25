import time
import threading
import os

import cv2

from . import events
from . import runtime
from .camera_utils import get_calibrated_indices
from .log_utils import dprint, iprint, elog, log_error
from . import config
from . import tuning_log as tl   # log-only: บันทึกอินเด็กซ์กล้องที่เปิดจริง

# ── Surveillance cameras: logical ID → physical index ──────────
YOLO_CAM_IDX = 0
SURV_CAM_IDX = {1: 1, 2: 2, 3: 3}

# ── YOLO camera ────────────────────────────────────────────────
yolo_cap         = None
yolo_frame       = None
yolo_frame_count = 0
yolo_lock        = threading.Lock()
yolo_online      = False
yolo_prev_gray   = None
yolo_last_forced = 0

# ── Surveillance cameras: shared capture state ─────────────────
surv_caps         = {}
surv_frames       = {}
surv_frame_counts = {i: 0 for i in config.SURV_IDS}
surv_locks        = {i: threading.Lock() for i in config.SURV_IDS}
surv_online       = {i: False for i in config.SURV_IDS}


def refresh_camera_indices():
    """Update YOLO_CAM_IDX and SURV_CAM_IDX from live camera enumeration.

    A role whose calibrated camera is not present resolves to None (offline).
    Never guess an index — a wrong index feeds the wrong room's frames into
    the access-control logic.
    """
    global YOLO_CAM_IDX, SURV_CAM_IDX
    try:
        mapping, _ = get_calibrated_indices()
        YOLO_CAM_IDX = mapping.get('yolo')
        SURV_CAM_IDX = {
            1: mapping.get('cam1'),
            2: mapping.get('cam2'),
            3: mapping.get('cam3'),
        }
        print(f"📷 Camera indices refreshed: YOLO={YOLO_CAM_IDX}, "
              f"攝影機={SURV_CAM_IDX}")
        tl.note_mapping({'yolo': YOLO_CAM_IDX, **SURV_CAM_IDX})
    except Exception as e:
        print(f"⚠️ Camera index refresh failed: {e}")

refresh_camera_indices()


def _flush_camera(cap, n=5):
    """Discard initial frames with delay to let MSMF warm up."""
    for _ in range(n):
        cap.read()
        time.sleep(0.05)


def init_yolo_camera():
    """Initialize or reinitialize the YOLO camera."""
    global yolo_cap, yolo_online
    if YOLO_CAM_IDX is None:
        yolo_online = False
        print("  ⚠️  YOLO CAM: no calibrated index (camera unplugged?) — skipping init")
        return
    try:
        if yolo_cap is not None:
            yolo_cap.release()
        c = cv2.VideoCapture(YOLO_CAM_IDX, cv2.CAP_MSMF)
        if c.isOpened():
            c.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
            c.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            c.set(cv2.CAP_PROP_BUFFERSIZE,   1)
            _flush_camera(c)
            yolo_cap    = c
            yolo_online = True
            tl.note_camera_opened('yolo', YOLO_CAM_IDX)
            print(f"  ✅ YOLO CAM (index {YOLO_CAM_IDX}): Online")
        else:
            c.release()
            print(f"  ⚠️  YOLO CAM (index {YOLO_CAM_IDX}): 未找到")
    except Exception as e:
        print(f"  ❌ YOLO CAM: Error - {e}")
        yolo_online = False


def init_surveillance_cameras():
    """Initialize all surveillance cameras (1, 2, 3) with staggered delay."""
    global surv_caps, surv_online
    for cam_id in config.SURV_IDS:
        phys_idx = SURV_CAM_IDX.get(cam_id)
        if phys_idx is None:
            surv_online[cam_id] = False
            print(f"  ⚠️  攝影機 {cam_id}: no calibrated index (unplugged?) — skipping init")
            continue
        try:
            if surv_caps.get(cam_id) is not None:
                surv_caps[cam_id].release()
            time.sleep(0.8)   # stagger: don't open all cameras simultaneously
            c = cv2.VideoCapture(phys_idx, cv2.CAP_MSMF)
            if c.isOpened():
                c.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
                c.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                c.set(cv2.CAP_PROP_BUFFERSIZE,   1)
                _flush_camera(c)
                surv_caps[cam_id]   = c
                surv_online[cam_id] = True
                tl.note_camera_opened(cam_id, phys_idx)
                print(f"  ✅ 攝影機 {cam_id} (index {phys_idx}): Online")
            else:
                c.release()
                print(f"  ⚠️  攝影機 {cam_id} (index {phys_idx}): 未找到 (Offline)")
        except Exception as e:
            print(f"  ❌ 攝影機 {cam_id}: Error - {e}")
            surv_online[cam_id] = False


def close_all_cameras():
    global yolo_cap, yolo_online, surv_caps, surv_online
    if yolo_cap is not None:
        try:
            yolo_cap.release()
            yolo_online = False
            print(f"📹 YOLO CAM (index {YOLO_CAM_IDX}): 已關閉")
        except Exception as e:
            print(f"❌ YOLO CAM: 關閉失敗 - {e}")
        yolo_cap = None
    for cam_id, c in list(surv_caps.items()):
        try:
            c.release()
            surv_online[cam_id] = False
            print(f"📹 攝影機 {cam_id}: 已關閉")
        except Exception as e:
            print(f"❌ 攝影機 {cam_id}: 關閉失敗 - {e}")
    surv_caps.clear()


def surv_capture_loop(cam_id, phys_idx):
    """cam_id = logical display ID (1/2/3), phys_idx = physical camera index."""
    global surv_frames, surv_frame_counts, surv_online, surv_caps
    frame_interval = 1.0 / 5
    surv_idle_loops  = 0
    consecutive_fail = 0   # transient read() failures before real reconnect
    while runtime.running:
        try:
            t0 = time.time()
            cap_obj = surv_caps.get(cam_id)
            if not cap_obj:
                surv_idle_loops += 1
                if surv_idle_loops >= 30:
                    surv_idle_loops = 0
                    refresh_camera_indices()
                    cur_idx = SURV_CAM_IDX.get(cam_id, phys_idx)
                    if cur_idx is None:
                        print(f"⚠️ 攝影機 {cam_id}: no calibrated index (unplugged?) — waiting")
                        time.sleep(0.5)
                        continue
                    print(f"🔄 攝影機 {cam_id} (index {cur_idx}): 嘗試重新初始化...")
                    c = cv2.VideoCapture(cur_idx, cv2.CAP_MSMF)
                    if c.isOpened():
                        c.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
                        c.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                        c.set(cv2.CAP_PROP_BUFFERSIZE,   1)
                        _flush_camera(c)
                        surv_caps[cam_id]   = c
                        surv_online[cam_id] = True
                        consecutive_fail    = 0
                        tl.note_camera_opened(cam_id, cur_idx)
                        print(f"🔄 攝影機 {cam_id} (index {cur_idx}): 重新初始化成功")
                    else:
                        c.release()
                time.sleep(0.5)
                continue

            success, img = cap_obj.read()

            if not success:
                consecutive_fail += 1
                print(f"⚠️ CAM{cam_id}: read() failed (#{consecutive_fail})")
                if consecutive_fail < 12:
                    # Transient failure — wait briefly and retry without reconnecting
                    time.sleep(0.3)
                    continue
                # Persistent failure → full reconnect
                print(f"⚠️ CAM{cam_id}: {consecutive_fail} consecutive failures — disconnecting")
                consecutive_fail = 0
                surv_online[cam_id] = False
                time.sleep(3)   # wait longer for MSMF driver to release
                old_cap = surv_caps.get(cam_id)
                if old_cap:
                    try:
                        old_cap.release()
                    except Exception:
                        pass
                surv_caps[cam_id] = None
                time.sleep(1)   # extra gap after release before re-open
                refresh_camera_indices()
                cur_idx = SURV_CAM_IDX.get(cam_id, phys_idx)
                if cur_idx is None:
                    print(f"⚠️ CAM{cam_id}: no calibrated index (unplugged?) — waiting")
                    time.sleep(0.5)
                    continue
                new_cap = cv2.VideoCapture(cur_idx, cv2.CAP_MSMF)
                if new_cap.isOpened():
                    new_cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                    new_cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                    new_cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    _flush_camera(new_cap)
                    time.sleep(1)   # warmup before going online
                    surv_caps[cam_id]   = new_cap
                    surv_online[cam_id] = True
                    tl.note_camera_opened(cam_id, cur_idx)
                    elog(f"📷 CAM{cam_id} | reconnected (index {cur_idx})")
                else:
                    new_cap.release()
                continue

            consecutive_fail = 0

            # Debug: log frame mean for cameras 2,3
            if cam_id >= 2 and surv_frame_counts.get(cam_id, -1) < 5:
                print(f"📊 SURV CAM{cam_id}: mean={img.mean():.2f} shape={img.shape}")

            # Store raw frame for entry/exit event captures
            with events.event_capture_lock:
                events.latest_raw_frames[cam_id] = img.copy()

            ret, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 50])
            if ret:
                with surv_locks[cam_id]:
                    surv_frames[cam_id]       = buf.tobytes()
                    surv_frame_counts[cam_id] += 1
                if surv_frame_counts[cam_id] <= 3:
                    print(f"📸 SURV CAM{cam_id}: frame #{surv_frame_counts[cam_id]} stored (size={len(buf)}B)")

            elapsed = time.time() - t0
            sleep_t = frame_interval - elapsed
            if sleep_t > 0:
                time.sleep(sleep_t)
        except Exception as e:
            print(f"❌ SURV CAM {cam_id} CAPTURE LOOP CRASHED: {e}")
            log_error(f"capture:{cam_id}", f"❌ CAM{cam_id} | capture loop error {type(e).__name__}: {e}")
            time.sleep(1)


def generate_yolo_stream():
    """Yield cached YOLO frames — one generator per HTTP client."""
    last_count = -1
    try:
        while runtime.running:
            count = yolo_frame_count
            if count != last_count:
                last_count = count
                with yolo_lock:
                    f = yolo_frame
                if f:
                    yield (b'--frame\r\n'
                           b'Content-Type: image/jpeg\r\n\r\n' + f + b'\r\n')
            else:
                time.sleep(0.05)
    except GeneratorExit:
        pass


def generate_surv_stream(cam_id):
    last_count = -1
    _dbg = 0
    try:
        while runtime.running:
            online = surv_online.get(cam_id)
            if not online:
                if _dbg < 3:
                    print(f"🎥 CAM{cam_id} gen: surv_online=False — waiting")
                    _dbg += 1
                time.sleep(0.1)
                continue
            count = surv_frame_counts.get(cam_id, 0)
            fsize = len(surv_frames.get(cam_id, b'')) if count > 0 else 0
            if _dbg < 3:
                print(f"🎥 CAM{cam_id} gen: count={count} last={last_count} online={online} fsize={fsize}")
                _dbg += 1
            if count != last_count:
                last_count = count
                with surv_locks[cam_id]:
                    frame_bytes = surv_frames.get(cam_id)
                if frame_bytes:
                    yield (b'--frame\r\n'
                           b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
            else:
                time.sleep(0.05)
    except GeneratorExit:
        pass