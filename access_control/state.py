import threading
import time
from datetime import datetime

from db.repos import log_room_event
from detection.events import _save_capture
from detection.log_utils import elog
from .config import CAM_LABELS, DESK_STALE_SEC, STALE_OCCUPANT_SEC, UNKNOWN_COOLDOWN_SEC
from .notifications import send_telegram_notification

person_state      = {}
person_state_lock = threading.Lock()

# ── Event-Based Occupancy Counter ────────────────────────────
room_occupants    = {}   # {person_name: {"entry_time": float, "last_seen": float}}
occupancy_lock    = threading.Lock()

# ── Unknown-person alert state ───────────────────────────────
unknown_last_alert = {}  # {cam_id: last_alert_timestamp}
unknown_alert_lock = threading.Lock()
unknown_alert_active = {}    # {cam_id: {"alerted_at": float, "left_notified": bool}}
unknown_last_seen   = {}    # {cam_id: float} — last time any person was detected by cam
cam1_last_unknown_time = 0.0  # timestamp when cam1 (entrance) last detected an unknown person (rule picked by B4 flag)
cam1_last_any_unknown_time = 0.0         # B4: any unidentified track at cam1 (old rule)
cam1_last_persistent_unknown_time = 0.0  # B4: track unidentified for >= UNKNOWN_DEFER_SEC (new rule)

# ── Dashboard lists ──────────────────────────────────────────
latest_face_list          = []   # list of {name, status, confidence, detected_at}
latest_face_lock          = threading.Lock()
cam2_face_list            = []   # latest recognition results from Camera 2
cam2_face_lock            = threading.Lock()


def cam_db_id(cam):
    """Logical camera id → room_events.cam_id (INT): 'yolo'/unknown → 0, 1/2/3 as is."""
    return cam if isinstance(cam, int) else 0


def update_sighting(face_folder, name, cam_id, confidence=0.0, in_door=False, in_exit_zone=False):
    """Record that cam_id just saw face_folder. Called by all detection loops."""
    with person_state_lock:
        if face_folder not in person_state:
            person_state[face_folder] = {
                "name":            name,
                "inside":          False,
                "entered_at":      None,
                "entered_at_timestamp": None,
                "last_seen":       {1: 0, 2: 0, 3: 0, 'yolo': 0},
                "last_confidence": {1: 0.0, 2: 0.0, 3: 0.0, 'yolo': 0.0},
                "exit_pending":    False,
                "exit_started_at": 0,
                "last_door_seen":  0,  # timestamp when last seen in door zone
                "last_exit_zone_seen": 0,  # timestamp when last seen in exit zone
            }
            print(f"🆕 STATE: new person_state for {face_folder} ({name})")
        st = person_state[face_folder]
        st['last_seen'][cam_id]       = time.time()
        st['last_confidence'][cam_id] = confidence
        st['name']                    = name
        if in_door:
            st['last_door_seen']      = time.time()
        if in_exit_zone:
            st['last_exit_zone_seen'] = time.time()
        print(f"📝 update_sighting: {name} cam={cam_id} conf={confidence:.2f} in_door={in_door} in_exit={in_exit_zone} inside={st['inside']} exit_pending={st['exit_pending']} last_seen={st['last_seen']}")


def update_unknown_sighting(cam_id, frame_img=None):
    """Alert once per UNKNOWN_COOLDOWN_SEC per camera when an unknown person is seen."""
    now = time.time()
    with unknown_alert_lock:
        if now - unknown_last_alert.get(cam_id, 0) < UNKNOWN_COOLDOWN_SEC:
            return
        unknown_last_alert[cam_id] = now

    with unknown_alert_lock:
        unknown_alert_active[cam_id] = {"alerted_at": now, "left_notified": False}

    img_path  = _save_capture(frame_img, f"unknown_cam{cam_id}")
    cam_label = CAM_LABELS.get(cam_id, str(cam_id))
    msg = (f"⚠️ 發現不明人士！\n"
           f"📷 攝影機: {cam_label}\n"
           f"🕐 {datetime.now().strftime('%Y/%m/%d %H:%M:%S')}\n"
           f"📍 IoT Lab")
    send_telegram_notification(msg, img_path)
    elog(f"⚠️ UNKNOWN | cam{cam_id} | alert sent")


def record_entry(name):
    """เรียกเมื่อ ENTER event ยืนยันแล้ว — เพิ่มคนใน occupancy"""
    with occupancy_lock:
        if name not in room_occupants:
            room_occupants[name] = {
                "entry_time": time.time(),
                "last_seen":  time.time(),
            }
            print(f"✅ OCCUPANCY: {name} ENTER — ตอนนี้ {len(room_occupants)} คนในห้อง: {list(room_occupants.keys())}")
        else:
            print(f"⚠️ OCCUPANCY: {name} already in room_occupants, updating last_seen")
            room_occupants[name]["last_seen"] = time.time()


def record_exit(name):
    """เรียกเมื่อ EXIT event ยืนยันแล้ว — ลบคนออกจาก occupancy"""
    with occupancy_lock:
        if name in room_occupants:
            del room_occupants[name]
            print(f"🚪 OCCUPANCY: {name} EXIT — ตอนนี้ {len(room_occupants)} คนในห้อง: {list(room_occupants.keys())}")
        else:
            print(f"⚠️ OCCUPANCY: {name} NOT in room_occupants when trying to EXIT: {list(room_occupants.keys())}")


def update_occupancy_last_seen(name):
    """อัปเดต last_seen — เรียกทุกครั้งที่กล้องเห็นคนที่อยู่ในห้อง"""
    with occupancy_lock:
        if name in room_occupants:
            room_occupants[name]["last_seen"] = time.time()


def get_occupancy():
    """คืนค่า occupancy ปัจจุบัน (ใช้ใน dashboard route)"""
    with occupancy_lock:
        return dict(room_occupants)


def _cleanup_stale_occupants():
    """
    Safety net: ถ้าคน inside อยู่นานแต่ไม่ถูกกล้องตรวจจับเกิน STALE_OCCUPANT_SEC
    → ถือว่าออกไปแล้ว (ป้องกัน count ค้าง) และบันทึก EXIT event

    ข้อยกเว้น: ถ้ากล้องที่เห็นล่าสุดคือ 攝影機 1 (YOLO, cam_id=0) → ไม่ถือว่าออก
    เพราะโต๊ะทำงานอยู่ใต้กล้อง 攝影機 1 (มุมอับ) กล้องอื่นจะไม่เห็นคนที่กำลังนั่งทำงาน
    — แต่ไม่เกิน DESK_STALE_SEC (2026-11-05): ไม่มีกล้องไหนเห็นนานกว่านั้น → ออก (0 = ข้ามตลอดไปแบบเดิม)
    """
    def _to_float(v):
        try:
            return float(v)
        except Exception:
            return 0.0

    now = time.time()
    stale = []
    with person_state_lock:
        for ff, st in list(person_state.items()):
            if not st.get("inside"):
                continue
            last_seen = st.get("last_seen", {})
            # หากล้องที่เห็นล่าสุด
            last_cam, last_ts = max(
                ((cam, ts) for cam, ts in last_seen.items() if _to_float(ts) > 0),
                key=lambda x: _to_float(x[1]),
                default=(None, 0),
            )
            gone = now - _to_float(last_ts)
            # 攝影機 1 (YOLO, cam_id=0) อยู่เหนือโต๊ะทำงาน — คนที่นั่งทำงานจะหายจากทุกกล้อง
            # แต่ไม่ได้ออกไป → ข้ามการตรวจสอบ stale (จนถึง DESK_STALE_SEC)
            if last_cam == 'yolo' and not (DESK_STALE_SEC and gone >= DESK_STALE_SEC):
                continue
            any_seen = any(
                now - _to_float(ts) < STALE_OCCUPANT_SEC
                for ts in last_seen.values()
                if _to_float(ts) > 0
            )
            if not any_seen:
                stale.append((ff, st["name"], last_cam, gone))
                st["inside"]          = False
                st["entered_at"]      = None
                st["exit_pending"]    = False
                st["exit_started_at"] = 0
                print(f"⏱️ STALE DETECTED: {st['name']} ff={ff} last_seen={st.get('last_seen')} last_cam={last_cam} any_seen={any_seen}")
    for ff, name, last_cam, gone in stale:
        record_exit(name)  # also removes from room_occupants
        threading.Thread(target=log_room_event,
                         args=("EXIT", name, ff, cam_db_id(last_cam)), daemon=True).start()
        # 舊寫法只 print → system_events.log 裡 ENTER/EXIT 對不起來
        if last_cam == 'yolo':
            why = f"desk timeout: no camera saw them for {gone / 60:.0f} min (last cam yolo, DESK_STALE_SEC={DESK_STALE_SEC})"
        else:
            why = f"stale: no camera saw them for > {STALE_OCCUPANT_SEC}s (last cam {last_cam})"
        elog(f"🚪 EXIT  | {name} | {why}")
        print(f"⏱️ OCCUPANCY STALE: {name} ถูกลบ (ไม่เห็นนานเกิน)")