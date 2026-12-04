import json
import os
import threading
import time
from datetime import datetime

from db.repos import log_room_event
from detection.events import _save_capture
from detection.log_utils import dprint_on_change, elog, log_error
from . import config as cfg
from . import door_gate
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


# ── 攝影機 5 log-only (CAM5_LIVE_SIGHTINGS=False, 2026-11-14) ──
# Who 攝影機 5 identified and when. Never read by a decision — only by the "🧪 CAM5" line written at an EXIT
# (state_machine._execute_exit, stale cleanup): "攝影機5 saw them Ns before" = an EXIT the flag would have stopped
# or delayed. With the flag True its sightings go to update_sighting instead and this stays empty.
cam5_shadow_seen = {}    # face_folder -> (ts, conf)
cam5_shadow_lock = threading.Lock()


def note_cam5_shadow(face_folder, conf):
    with cam5_shadow_lock:
        cam5_shadow_seen[face_folder] = (time.time(), float(conf or 0.0))


def cam5_would_line(face_folder, name, now, what):
    """'🧪 CAM5 …' line for an EXIT of someone 攝影機 5 saw shortly before (log-only), else None. Never raises."""
    try:
        if cfg.CAM5_LIVE_SIGHTINGS:
            return None
        with cam5_shadow_lock:
            seen = cam5_shadow_seen.get(face_folder)
        if not seen or now - seen[0] > 900:
            return None
        age = now - seen[0]
        if age < cfg.PRESENCE_WINDOW_SEC:
            then = "would have kept them inside (攝影機5 still sees them)"
        else:
            then = "the EXIT would have come later (its absence timer starts at that sighting)"
        return (f"🧪 CAM5  | {name} | {what}: 攝影機5 saw them {age:.0f}s before (conf {seen[1]:.2f}) → "
                f"CAM5_LIVE_SIGHTINGS=True {then}")
    except Exception as e:
        log_error("cam5:would", f"⚠️ CAM5 | log-only line failed: {type(e).__name__}: {e}")
        return None


def cam_db_id(cam):
    """Logical camera id → room_events.cam_id (INT): 'yolo'/unknown → 0, 1/2/3/4 as is."""
    return cam if isinstance(cam, int) else 0


def new_person_state(name):
    """A fresh person_state entry (outside, never seen)."""
    return {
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


def update_sighting(face_folder, name, cam_id, confidence=0.0, in_door=False, in_exit_zone=False):
    """Record that cam_id just saw face_folder. Called by all detection loops."""
    with person_state_lock:
        if face_folder not in person_state:
            person_state[face_folder] = new_person_state(name)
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

    if not cfg.LIVE_UNKNOWN_ALERT:
        # guests are reported by the door shadow (訪客 / 陌生人); keep the line for comparison
        elog(f"⚠️ UNKNOWN | cam{cam_id} | alert off (LIVE_UNKNOWN_ALERT=False) — would send 發現不明人士")
        return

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


def _to_float(v):
    try:
        return float(v)
    except Exception:
        return 0.0


def _stale_gate(ff, st, now, gone, what="stale"):
    """G1 (LIVE_EXIT_NEEDS_DOOR, 2026-11-06) for the stale safety net → (go ahead?, gate line or None).
    No door opening since the last inside sighting (攝影機 2 / 4 / 1) → "left" only after
    LIVE_GATE_NO_DOOR_STALE_SEC unseen — or (LIVE_TIMEOUT_NEEDS_DOOR, 2026-12-04) not at all until a door opening;
    what = "desk timeout" for the desk rule, which goes through here only with that flag.
    Log-only: always go ahead, the line says what enforcing would do. Never raises: an error = go ahead (old rule)."""
    try:
        if cfg.LIVE_EXIT_NEEDS_DOOR and not door_gate.settle_restored(st, now):
            return False, None              # kept inside across a restart, the door monitor is not ready yet
        last_in = max(_to_float(st['last_seen'].get(c, 0)) for c in door_gate.INSIDE_CAMS)
        in_from = door_gate.note_inside_from(st, last_in, _to_float(st.get('entered_at_timestamp') or 0))
        verdict, why = door_gate.exit_check(now, last_in, in_from)
        wait_min = cfg.LIVE_GATE_NO_DOOR_STALE_SEC // 60
        no_timeout = cfg.LIVE_TIMEOUT_NEEDS_DOOR
        wait_txt = "for a door opening" if no_timeout else f"until {wait_min} min unseen"
        if verdict is False and (gone < cfg.LIVE_GATE_NO_DOOR_STALE_SEC or no_timeout):
            if cfg.LIVE_EXIT_NEEDS_DOOR:
                dprint_on_change(f"gate_stale:{ff}", round(last_in),
                                 f"🚧 GATE {st['name']}: {what} EXIT held — {why}; waits {wait_txt}",
                                 heartbeat=3600)
                ref = round(max(last_in, in_from))
                if gone >= cfg.LIVE_GATE_NO_DOOR_STALE_SEC and st.get('timeout_held_ref') != ref:
                    st['timeout_held_ref'] = ref    # one line per person and sighting: the old rule's EXIT time
                    elog(f"🚧 GATE  | {st['name']} | EXIT ({what}): {gone / 60:.0f} min unseen but {why} "
                         f"→ stays inside (LIVE_TIMEOUT_NEEDS_DOOR; the old rule would EXIT now)")
                return False, None
            return True, (f"🚧 GATE  | {st['name']} | EXIT ({what}): would hold — {why} "
                          f"→ if enforced: waits {wait_txt}")
        if verdict is False:
            return True, f"🚧 GATE  | {st['name']} | EXIT ({what}): timeout — {why}, {gone / 60:.0f} min unseen"
        return True, f"🚧 GATE  | {st['name']} | EXIT ({what}): {'ok' if verdict else 'not checked'} — {why}"
    except Exception as e:
        log_error("gate:stale", f"⚠️ GATE | stale check failed: {type(e).__name__}: {e}")
        return True, None


def _cleanup_stale_occupants():
    """
    Safety net: ถ้าคน inside อยู่นานแต่ไม่ถูกกล้องตรวจจับเกิน STALE_OCCUPANT_SEC
    → ถือว่าออกไปแล้ว (ป้องกัน count ค้าง) และบันทึก EXIT event

    ข้อยกเว้น: ถ้ากล้องที่เห็นล่าสุดคือ 攝影機 1 (YOLO, cam_id=0) → ไม่ถือว่าออก
    เพราะโต๊ะทำงานอยู่ใต้กล้อง 攝影機 1 (มุมอับ) กล้องอื่นจะไม่เห็นคนที่กำลังนั่งทำงาน
    — แต่ไม่เกิน DESK_STALE_SEC (2026-11-05): ไม่มีกล้องไหนเห็นนานกว่านั้น → ออก (0 = ข้ามตลอดไปแบบเดิม)
    Door gate G1 (2026-11-06): the 300-s rule also needs a door opening since the last inside sighting,
    else it waits LIVE_GATE_NO_DOOR_STALE_SEC (enforced only with LIVE_EXIT_NEEDS_DOOR; _stale_gate).
    """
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
                gate_lines = []
                # the desk timeout is already DESK_STALE_SEC; with LIVE_TIMEOUT_NEEDS_DOOR it needs a door opening too
                if last_cam != 'yolo' or cfg.LIVE_TIMEOUT_NEEDS_DOOR:
                    go, line = _stale_gate(ff, st, now, gone, "desk timeout" if last_cam == 'yolo' else "stale")
                    if not go:
                        continue
                    if line:
                        gate_lines.append(line)
                g = st.pop("gate_exit", None)   # an EXIT held by the state machine ends here
                if g is not None and not g.get("watch"):
                    gate_lines.append(f"🚧 GATE  | {st['name']} | EXIT ({g['path']}) then: stale EXIT after the "
                                      f"hold of {now - g['since']:.0f}s")
                elif g is not None:             # log-only, re-entered since, this EXIT replaces it
                    gate_lines.append(f"🚧 GATE  | {st['name']} | EXIT ({g['path']}) then: superseded by a "
                                      f"stale EXIT {now - g['since']:.0f}s later")
                e = st.get("gate_enter")        # a log-only ENTER still followed: this EXIT ends it
                if e is not None and e.get("watch"):
                    st.pop("gate_enter")
                    gate_lines.append(f"🚧 GATE  | {st['name']} | ENTER ({e['reason']}) then: stale EXIT "
                                      f"{now - e['since']:.0f}s later, before a door opening or an inside-camera "
                                      f"ENTER → if enforced: never entered")
                stale.append((ff, st["name"], last_cam, gone, gate_lines))
                st["inside"]          = False
                st["entered_at"]      = None
                st["exit_pending"]    = False
                st["exit_started_at"] = 0
                print(f"⏱️ STALE DETECTED: {st['name']} ff={ff} last_seen={st.get('last_seen')} last_cam={last_cam} any_seen={any_seen}")
    for ff, name, last_cam, gone, gate_lines in stale:
        record_exit(name)  # also removes from room_occupants
        threading.Thread(target=log_room_event,
                         args=("EXIT", name, ff, cam_db_id(last_cam)), daemon=True).start()
        # 舊寫法只 print → system_events.log 裡 ENTER/EXIT 對不起來
        if last_cam == 'yolo':
            why = f"desk timeout: no camera saw them for {gone / 60:.0f} min (last cam yolo, DESK_STALE_SEC={DESK_STALE_SEC})"
        else:
            why = f"stale: no camera saw them for > {STALE_OCCUPANT_SEC}s (last cam {last_cam})"
        elog(f"🚪 EXIT  | {name} | {why}")
        for line in gate_lines:
            elog(line)
        cam5 = cam5_would_line(ff, name, time.time(), "EXIT (stale)")   # 🧪 log-only, None when nothing to say
        if cam5:
            elog(cam5)
        print(f"⏱️ OCCUPANCY STALE: {name} ถูกลบ (ไม่เห็นนานเกิน)")

# ── Kept inside across an app.py restart (LIVE_RESTORE_AFTER_RESTART, 2026-12-04) ──
# The state machine writes who is inside (and when each camera last saw them) every 15 s; 'ts' = app.py was alive then.
# At the next start repos.restore_person_state asks restore_after_restart: the open sessions (room_occupants_log) of
# people in this file stay inside when app.py was down ≤ LIVE_RESTORE_MAX_DOWN_SEC — no EXIT, no ENTER, no Telegram.
RUNTIME_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "detection", "room_state.json")
RUNTIME_SAVE_SEC = 15
_runtime_saved = [0.0]
restored_folders = []    # face folders kept inside at this start (the door shadow is told after it starts)


def _cam_key(k):
    return 'yolo' if k == 'yolo' else int(k)


def save_runtime_state(now=None, force=False, path=None):
    """Who is inside → room_state.json (.tmp + fsync + os.replace). Call WITHOUT person_state_lock held. Never raises."""
    now = time.time() if now is None else now
    if not force and now - _runtime_saved[0] < RUNTIME_SAVE_SEC:
        return
    _runtime_saved[0] = now
    try:
        with person_state_lock:
            people = {ff: {
                'name': s['name'],
                'entered_at': _to_float(s.get('entered_at_timestamp')),
                'last_seen': {str(k): _to_float(v) for k, v in s.get('last_seen', {}).items()},
                'last_confidence': {str(k): _to_float(v) for k, v in s.get('last_confidence', {}).items()},
                'last_door_seen': _to_float(s.get('last_door_seen')),
                'last_exit_zone_seen': _to_float(s.get('last_exit_zone_seen')),
            } for ff, s in person_state.items() if s.get('inside')}
        p = path or RUNTIME_FILE
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({'ts': now, 'people': people}, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except Exception as e:
        log_error("state:runtime_save", f"⚠️ STATE | room_state.json not written: {type(e).__name__}: {e}", interval=3600)


def load_runtime_state(path=None):
    try:
        with open(path or RUNTIME_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get('people'), dict) else None
    except (OSError, ValueError):
        return None


def restore_after_restart(rows, now=None, path=None):
    """rows = the open sessions [{'face_folder', 'person_name', 'entered_at' (datetime or None)}].
    → (kept, why): kept = [(face_folder, name)] now inside again; the other rows are for the caller to close (old way);
    why = text for the log (how long app.py was down, or why nobody was kept). Never raises (error = keep nobody)."""
    now = time.time() if now is None else now
    try:
        if not cfg.LIVE_RESTORE_AFTER_RESTART:
            return [], "LIVE_RESTORE_AFTER_RESTART off"
        data = load_runtime_state(path)
        if not data:
            return [], "no detection/room_state.json"
        down = now - _to_float(data.get('ts'))
        if down > cfg.LIVE_RESTORE_MAX_DOWN_SEC or down < -60:
            return [], f"app.py was down {down / 60:.0f} min (> {cfg.LIVE_RESTORE_MAX_DOWN_SEC // 60} min)"
        saved = data['people']
        kept = []
        with person_state_lock:
            for r in rows:
                ff, name = r.get('face_folder'), r.get('person_name')
                sv = saved.get(ff)
                if not ff or not sv:
                    continue        # not inside at the last save → closed the old way
                s = new_person_state(name or sv.get('name') or ff)
                ent = r.get('entered_at')
                ent_ts = ent.timestamp() if hasattr(ent, 'timestamp') else (_to_float(sv.get('entered_at')) or now)
                for k, v in (sv.get('last_seen') or {}).items():
                    s['last_seen'][_cam_key(k)] = _to_float(v)
                for k, v in (sv.get('last_confidence') or {}).items():
                    s['last_confidence'][_cam_key(k)] = _to_float(v)
                s.update(inside=True, entered_at=datetime.fromtimestamp(ent_ts), entered_at_timestamp=ent_ts,
                         last_door_seen=_to_float(sv.get('last_door_seen')),
                         last_exit_zone_seen=_to_float(sv.get('last_exit_zone_seen')),
                         gate_in_from=now, restored_at=now)     # G1: door_gate.settle_restored
                person_state[ff] = s
                kept.append((ff, s['name'], ent_ts))
        with occupancy_lock:
            for ff, name, ent_ts in kept:
                room_occupants[name] = {"entry_time": ent_ts, "last_seen": now}
        restored_folders[:] = [ff for ff, _, _ in kept]
        return [(ff, name) for ff, name, _ in kept], f"app.py was down {down:.0f}s"
    except Exception as e:
        log_error("state:restore", f"⚠️ STATE | restore after restart failed: {type(e).__name__}: {e}", interval=0)
        return [], f"restore failed ({type(e).__name__})"
