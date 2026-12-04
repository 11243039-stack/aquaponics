from flask import Flask, Response, jsonify, send_file, request, session, redirect
from functools import wraps
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime
import atexit
import cv2
import os
import threading
import time
import signal
import sys
import re
import numpy as np

from detection import capture, events, runtime
from detection import cleanup as det_cleanup
from detection import config as dcfg
from detection import detector
from detection.face_utils import (
    save_face_image, delete_face_folder, list_face_photos,
    get_first_photo_path, delete_face_photo, analyze_face_for_guide,
    face_photo_path, is_reserved_name,
)
from detection.log_utils import elog, log_error
import tank_ranges
import access_test
import camera_map
from db import config as dbconfig
from db import repos, schema
from db.connection import get_db_connection, get_tank_db_connection
from access_control import config as acfg
from access_control import door_logic
from access_control import state as st
from access_control import state_machine
from access_control.notifications import send_telegram_notification
from access_control import rules as acc_rules
from access_control.rules import _ts_fmt, _ensure_access_rules, invalidate_rules_cache

app = Flask(__name__)
import os as _os
import secrets as _secrets
from dotenv import load_dotenv as _load_dotenv
_load_dotenv()
# 不再用寫死的預設 key（任何人都能用它偽造 session）。
# .env 沒設 SECRET_KEY → 每次啟動產生隨機 key：系統照常運作，只是重啟後需重新登入。
app.secret_key = _os.getenv('SECRET_KEY') or _secrets.token_hex(32)
if not _os.getenv('SECRET_KEY'):
    print("⚠️ SECURITY: SECRET_KEY not set in .env — using a random key (sessions reset on restart)")

APP_DIR      = _os.path.dirname(_os.path.abspath(__file__))
CAPTURES_DIR = _os.path.join(APP_DIR, "detection", "captures")
GUEST_DIR = _os.path.join(APP_DIR, "detection", "guest_captures")

VALID_TANKS = dbconfig.VALID_TANKS

# ── Face recognition globals remain in detection.detector / access_control.state ──


def normalize_sensor_data(row):
    if not row:
        return row
    normalized = row.copy()
    if 'ph' in row:
        normalized['pH'] = row['ph']
    if 'oxygen' in row:
        normalized['DO_mgl'] = row['oxygen']
    if 'temperature' in row:
        normalized['Temperature_C'] = row['temperature']
    # Handle capital-T Timestamp column (actual DB column name)
    if 'Timestamp' in row and 'timestamp' not in row:
        normalized['timestamp'] = row['Timestamp']
    return normalized


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            if request.path.startswith('/api/'):
                return jsonify({'error': 'Unauthorized'}), 401
            return redirect('/login')
        return f(*args, **kwargs)
    return decorated


def signal_handler(sig, frame):
    """Handle Ctrl+C to gracefully shutdown the system"""
    print("\n🛑 收到停止信號，正在關閉系統...")
    runtime.running = False

    capture.close_all_cameras()

    from access_control.notifications import telegram_thread_pool
    for thread in telegram_thread_pool:
        if thread.is_alive():
            thread.join(timeout=5)
    print("✅ Telegram 線程已清理")

    print("👋 系統已安全關閉")
    sys.exit(0)

# Register signal handler
signal.signal(signal.SIGINT, signal_handler)

# Ensure cameras are released on normal program exit
atexit.register(capture.close_all_cameras)


@app.route('/api/send-fault-alert', methods=['POST'])
@login_required
def send_fault_alert():
    try:
        data = request.get_json()
        tank_id = data.get('tank_id', '?')
        sensor  = data.get('sensor', '')
        message = (
            f"🔌 感測器異常！\n"
            f"🐟 魚缸 {tank_id} - {sensor} 持續回傳 0\n"
            f"⚠️ 感測器可能已斷線或損壞，請立即檢查\n"
            f"🕐 {time.strftime('%Y/%m/%d %H:%M:%S')}\n"
            f"📍 魚菜共生監控系統"
        )
        send_telegram_notification(message)
        return jsonify({'ok': True})
    except Exception as e:
        print(f"❌ FAULT ALERT: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/send-sensor-message', methods=['POST'])
@login_required
def send_sensor_message():
    try:
        data = request.get_json()
        message = data.get('message', '')
        if message:
            send_telegram_notification(message)
            return jsonify({'ok': True})
        return jsonify({'error': 'empty message'}), 400
    except Exception as e:
        print(f"❌ SENSOR MSG: {e}")
        return jsonify({'error': str(e)}), 500


@app.route('/api/room/reset', methods=['POST'])
@login_required
def reset_room_state():
    """Clear all in-memory room state + DB occupants log."""
    closed = []   # 重置前仍在室內的人 → 補記 EXIT，否則 log/歷史紀錄只剩 ENTER 沒有 EXIT
    with st.person_state_lock:
        for ff, state in st.person_state.items():
            if state.get('inside'):
                closed.append((ff, state.get('name')))
            state['inside']          = False
            state['entered_at']      = None
            state['entered_at_timestamp'] = None
            state['exit_pending']    = False
            state['exit_started_at'] = 0
            state.pop('gate_exit', None)     # door-gate holds / log-only follows (state_machine.py)
            state.pop('gate_enter', None)
            state.pop('gate_leave', None)    # 🧪 LEAVE follow (log-only)
            for k in state.get('last_seen', {}):
                state['last_seen'][k] = 0
    with st.occupancy_lock:
        st.room_occupants.clear()
    for ff, name in closed:
        repos.log_room_event("EXIT", name, ff, 0)
        elog(f"🚪 EXIT  | {name} | manual room reset")
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('DELETE FROM room_occupants_log')
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"⚠️ RESET: DB clear failed - {e}")
    who = session.get('username') or f"user #{session.get('user_id')}"
    shadow = ""
    if dcfg.DOOR_SHADOW and acfg.SHADOW_FOLLOW_ROOM_RESET:    # the door shadow forgets who is inside too
        try:
            out = door_logic.room_reset(who)
            shadow = f" · shadow: {', '.join(out) if out else 'nobody'} → outside"
        except Exception as e:
            log_error("reset:shadow", f"⚠️ RESET: shadow reset failed - {type(e).__name__}: {e}")
    elog(f"🔄 ROOM RESET | manual reset by {who}{shadow}")
    return jsonify({'ok': True, 'message': '在室狀態已重置'})


@app.route('/api/room/status')
@login_required
def get_room_status():
    with st.person_state_lock:
        occupants = [
            {
                "face_folder": ff,
                "name":        m["name"],
                "entered_at":  m["entered_at"].strftime("%Y-%m-%d %H:%M:%S")
                               if m.get("entered_at") else None,
            }
            for ff, m in st.person_state.items()
            if m.get("inside")
        ]
    return jsonify({"count": len(occupants), "occupants": occupants})


@app.route('/api/guests/today')
@login_required
def get_guests_today():
    """Today's 訪客 / 陌生人 visits from the door shadow (entry + exit time, photo), newest first."""
    if not (dcfg.DOOR_SHADOW and acfg.SHADOW_GUEST_LOG and acfg.SHADOW_GUEST_WEB):
        return jsonify({"guests": [], "enabled": False})   # the page hides the 今日訪客 section
    return jsonify({"guests": door_logic.guests_today(), "enabled": True})


@app.route('/api/guests/reset', methods=['POST'])
@login_required
def reset_guests():
    """今日訪客 重置 (2026-12-03): guests still counted inside are marked out now; the day's list is kept."""
    if not (dcfg.DOOR_SHADOW and acfg.SHADOW_GUEST_LOG):
        return jsonify({'ok': True, 'closed': 0})
    who = session.get('username') or f"user #{session['user_id']}"
    n = door_logic.guests_manual_out(who)
    elog(f"🔄 GUEST RESET | {n} guest(s) still inside marked out by {who} (today's list kept)")
    return jsonify({'ok': True, 'closed': n})


@app.route('/guest-photo/<filename>')
@login_required
def serve_guest_photo(filename):
    # only names door_logic writes (YYYYmmdd_HHMMSS_person-N.jpg) → no path tricks possible
    if re.fullmatch(r'\d{8}_\d{6}_person-\d+\.jpg', filename):
        path = os.path.join(GUEST_DIR, filename)
        if os.path.isfile(path):
            return send_file(path, mimetype='image/jpeg')
    return jsonify({'error': 'Image not found'}), 404


@app.route('/api/face-photo/<face_folder>')
@login_required
def get_face_photo_by_folder(face_folder):
    """Serve the first available face photo for a given face_folder slug."""
    import re
    if not re.match(r'^[\w\-]+$', face_folder):
        return jsonify({"error": "invalid"}), 400
    path = get_first_photo_path(face_folder)
    if path and os.path.isfile(path):
        return send_file(path, mimetype='image/jpeg')
    return jsonify({"error": "no photo"}), 404


@app.route('/api/unknown-alerts')
@login_required
def get_unknown_alerts():
    """Return list of unknown-person captures from 攝影機 2 (cam1), newest first."""
    import glob as _glob
    captures_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "detection", "captures")
    files = sorted(
        _glob.glob(os.path.join(captures_dir, "unknown_cam1_*.jpg")),
        key=os.path.getmtime, reverse=True
    )[:50]
    results = []
    for f in files:
        fname = os.path.basename(f)
        mtime = os.path.getmtime(f)
        results.append({
            "filename": fname,
            "url":      f"/detection-image/{fname}",
            "time":     datetime.fromtimestamp(mtime).strftime("%Y/%m/%d %H:%M:%S"),
        })
    return jsonify({"alerts": results})


@app.route('/api/room/history')
@login_required
def get_room_history():
    conn = None
    try:
        page     = max(1, int(request.args.get('page', 1)))
        per_page = min(int(request.args.get('per_page', 20)), 50)
        offset   = (page - 1) * per_page
        search   = request.args.get('search', '').strip()
        date_from = request.args.get('date_from', '')
        date_to   = request.args.get('date_to', '')

        where_parts = ["e.event_type = 'ENTER'"]
        params      = []
        if search and acfg.SHOW_DISPLAY_NAMES:
            # rows before 2026-11-06 hold the folder name (std2) → also match the person's current name (TT)
            where_parts.append("(e.person_name LIKE %s OR e.face_folder IN "
                               "(SELECT face_folder FROM authorized_personnel WHERE name LIKE %s))")
            params += [f'%{search}%', f'%{search}%']
        elif search:
            where_parts.append("e.person_name LIKE %s")
            params.append(f'%{search}%')
        if date_from:
            where_parts.append("DATE(e.timestamp) >= %s")
            params.append(date_from)
        if date_to:
            where_parts.append("DATE(e.timestamp) <= %s")
            params.append(date_to)
        where_sql = " AND ".join(where_parts)

        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS total FROM room_events e WHERE {where_sql}", params)
            total = cur.fetchone()['total']

            cur.execute(f"""
                SELECT
                    e.person_name,
                    e.face_folder,
                    e.cam_id                                                     AS entry_cam,
                    DATE_FORMAT(e.timestamp, '%%Y/%%m/%%d %%H:%%i:%%S')         AS entered_at,
                    x.cam_id                                                     AS exit_cam,
                    DATE_FORMAT(x.timestamp, '%%Y/%%m/%%d %%H:%%i:%%S')         AS exited_at,
                    TIMESTAMPDIFF(MINUTE, e.timestamp, x.timestamp)              AS duration_min,
                    (
                        SELECT dl.image_filename FROM detection_logs dl
                        WHERE dl.timestamp >= e.timestamp - INTERVAL 5 SECOND
                          AND dl.timestamp <= e.timestamp + INTERVAL 15 SECOND
                        ORDER BY ABS(TIMESTAMPDIFF(SECOND, e.timestamp, dl.timestamp))
                        LIMIT 1
                    )                                                            AS image_filename
                FROM room_events e
                LEFT JOIN room_events x
                    ON  x.face_folder  = e.face_folder
                    AND x.event_type   = 'EXIT'
                    AND x.timestamp    = (
                        SELECT MIN(r.timestamp) FROM room_events r
                        WHERE  r.face_folder = e.face_folder
                        AND    r.event_type  = 'EXIT'
                        AND    r.timestamp   > e.timestamp
                    )
                WHERE {where_sql}
                ORDER BY e.timestamp DESC
                LIMIT %s OFFSET %s
            """, params + [per_page, offset])
            rows = cur.fetchall()
            names = {}
            if acfg.SHOW_DISPLAY_NAMES:
                _ensure_access_rules()
                names = {r["face_folder"]: r["name"] for r in acc_rules.access_rules_cache}
            for r in rows:
                fn = r.get("image_filename")
                r["image_url"] = f"/detection-image/{fn}" if fn else None
                # the person's current name for every row (older rows were written with the folder name)
                r["person_name"] = names.get(r.get("face_folder"), r["person_name"])

        return jsonify({
            'records':     rows,
            'total':       total,
            'page':        page,
            'per_page':    per_page,
            'total_pages': max(1, (total + per_page - 1) // per_page),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


@app.route('/api/face/latest')
@login_required
def get_latest_face():
    # Prefer identified results; fall back to any available
    with st.cam2_face_lock:
        cam2 = list(st.cam2_face_list) if st.cam2_face_list else []
    with st.latest_face_lock:
        yolo = list(st.latest_face_list) if st.latest_face_list else []

    # CAM2 always has "unknown" even when it can't identify → check YOLO too
    cam2_has_known = any(p.get("status") != "unknown" for p in cam2)
    yolo_has_known = any(p.get("status") != "unknown" for p in yolo)

    if cam2_has_known:
        people = cam2
    elif yolo_has_known:
        people = yolo
    else:
        people = cam2 or yolo  # fallback to whatever exists

    enriched = []
    for p in people:
        item = p.copy()
        if p.get("name"):
            conn = None
            try:
                conn = get_db_connection()
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT employee_id, role, access_start, access_end "
                        "FROM authorized_personnel WHERE name=%s",
                        (p["name"],)
                    )
                    row = cur.fetchone()
                if row:
                    item["employee_id"]  = row.get("employee_id") or "-"
                    item["role"]         = row.get("role") or "-"
                    item["access_start"] = _ts_fmt(row.get("access_start"))
                    item["access_end"]   = _ts_fmt(row.get("access_end"))
            except Exception:
                pass
            finally:
                if conn:
                    try:
                        conn.close()
                    except Exception:
                        pass
        enriched.append(item)

    # Filter: ถ้ามีคนที่ identify ได้ → แสดงเฉพาะคนรู้จัก
    known = [p for p in enriched if p.get("status") != "unknown"]
    if known:
        enriched = known

    # ถ้าไม่มีคนที่ตรวจจับได้ → ไม่ส่ง capture_url (ให้หน้าเว็บแสดง placeholder)
    if not enriched:
        return jsonify({
            "people":       [],
            "capture_url":  None,
            "event_type":   None,
            "event_person": None,
        })

    # Return capture URL based on latest event type
    with events.event_capture_lock:
        ev_type   = events.latest_event_type
        ev_person = events.latest_event_person
    if ev_type == "ENTER":
        capture_url = "/api/face/latest/capture/entry"
    elif ev_type == "EXIT":
        capture_url = "/api/face/latest/capture/exit"
    else:
        # Fallback to cam2 live capture
        with events.cam2_capture_lock:
            capture_url = "/api/face/latest/capture" if events.cam2_capture_path else None
    return jsonify({
        "people":       enriched,
        "capture_url":  capture_url,
        "event_type":   ev_type,
        "event_person": ev_person,
    })


@app.route('/api/face/latest/capture')
@login_required
def get_latest_capture():
    with events.cam2_capture_lock:
        path = events.cam2_capture_path
    if path and os.path.isfile(path):
        return send_file(path, mimetype='image/jpeg')
    return jsonify({"error": "No cam2 capture yet"}), 404


@app.route('/api/face/latest/capture/entry')
@login_required
def get_entry_capture():
    with events.event_capture_lock:
        path = events.entry_event_capture
    if path and os.path.isfile(path):
        return send_file(path, mimetype='image/jpeg')
    return jsonify({"error": "No entry capture yet"}), 404


@app.route('/api/face/latest/capture/exit')
@login_required
def get_exit_capture():
    with events.event_capture_lock:
        path = events.exit_event_capture
    if path and os.path.isfile(path):
        return send_file(path, mimetype='image/jpeg')
    return jsonify({"error": "No exit capture yet"}), 404


def _surv_source(source):
    """'cam1'..'cam4' → logical surveillance id (攝影機 2..5) if it is one of dcfg.SURV_IDS, else None."""
    if isinstance(source, str) and source.startswith('cam') and source[3:].isdigit():
        cid = int(source[3:])
        if cid in dcfg.SURV_IDS:
            return cid
    return None


@app.route('/api/face/capture-entry')
@login_required
def capture_entry_frame():
    """Return a live JPEG from the requested camera source.
    Query param: ?cam=yolo|cam1|cam2|cam3|cam4  (default yolo; camN = logical N = 攝影機 N+1)
    Uses per-camera frame buffers (surv_frames / yolo_frame) directly.
    """
    source = request.args.get('cam', 'yolo')
    cid = 'yolo' if source == 'yolo' else _surv_source(source)
    # HIRES_CAPTURE log/on: the same view at full resolution (no web boxes drawn on it); else the web frame
    buf = capture.hires_view_jpeg(cid) if cid is not None else None
    if buf is None and source == 'yolo':
        with capture.yolo_lock:
            buf = capture.yolo_frame
    elif buf is None and cid is not None:
        with capture.surv_locks[cid]:
            buf = capture.surv_frames.get(cid)
    if buf is None:
        return jsonify({"error": f"Camera '{source}' not ready"}), 503
    return Response(buf, mimetype='image/jpeg')


@app.route('/api/face/capture-guide')
@login_required
def capture_guide():
    """Return a JPEG with face bounding box and position guidance drawn on it,
    or JSON with analysis data when ?fmt=json is set."""
    source = request.args.get('cam', 'yolo')
    fmt    = request.args.get('fmt')
    img = None
    if source == 'yolo':
        with capture.yolo_lock:
            if capture.yolo_frame is not None:
                img = cv2.imdecode(np.frombuffer(capture.yolo_frame, np.uint8), cv2.IMREAD_COLOR)
    elif _surv_source(source) is not None:
        cid = _surv_source(source)
        with capture.surv_locks[cid]:
            buf = capture.surv_frames.get(cid)
        if buf is not None:
            img = cv2.imdecode(np.frombuffer(buf, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        if fmt == 'json':
            return jsonify({"detected": False, "guidance": "相機尚未就緒", "ready": False})
        return jsonify({"error": f"Camera '{source}' not ready"}), 503

    guide = analyze_face_for_guide(img)

    if fmt == 'json':
        return jsonify(guide)

    bbox = guide.get("bbox")
    if bbox:
        x1, y1, x2, y2 = bbox
        color = (0, 200, 0) if guide["ready"] else (0, 0, 220)
        cv2.rectangle(img, (x1, y1), (x2, y2), color, 3)
        cx, cy = guide.get("center", (0, 0))
        cv2.circle(img, (cx, cy), 5, color, -1)

    # guidance text is shown in the frontend status div — no overlay needed

    ret, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 70])
    if not ret:
        return jsonify({"error": "Encoding failed"}), 500
    return Response(buf.tobytes(), mimetype='image/jpeg')


@app.route('/api/sensor-data/tank/<int:tank_id>')
@login_required
def get_tank_sensor_data(tank_id):
    if tank_id not in VALID_TANKS:
        return jsonify({'error': 'Invalid tank ID'}), 400
    table = VALID_TANKS[tank_id]
    connection = get_tank_db_connection()
    try:
        with connection.cursor() as cursor:
            # id 與 Timestamp 同步遞增（Node-RED 依時間順序寫入）→ 走主鍵，不用全表掃描（~140 ms → 0.2 ms）
            cursor.execute(f"SELECT * FROM `{table}` ORDER BY id DESC LIMIT 1")
            result = cursor.fetchone()
        normalized = normalize_sensor_data(result) or {}
        if result and result.get('Timestamp'):
            age = (datetime.now() - result['Timestamp']).total_seconds()
            if age > 15:
                normalized['stale'] = True
        print(f"✅ GET DATA: {table} data retrieved successfully")
        return jsonify(normalized)
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve {table} data - {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        connection.close()


@app.after_request
def add_no_cache_headers(response):
    if 'multipart/x-mixed-replace' in response.content_type:
        return response
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response


def init_system():
    from ultralytics import YOLO
    print("🤖 加載 YOLO 模型...")
    try:
        detector.model = YOLO("yolov8n.pt")
        detector.surv_model = YOLO("yolov8n.pt")
        print("✅ AI DETECTION: YOLO 模型加載成功 (YOLO cam + Surv cams แยก instance)")
        schema.init_detection_logs()
        schema.init_users_table()
        schema.init_authorized_personnel_table()
        schema.init_room_tables()
        _ensure_access_rules()
        repos.restore_person_state()
        capture.init_yolo_camera()
        capture.init_surveillance_cameras()
        # Prebuild FACE DB cache before starting recognition threads
        from detection.face_utils import _build_db
        _build_db()
        print("✅ FACE DB: prebuilt at startup")

        # Start camera capture threads (read frames from hardware)
        t_yolo = threading.Thread(target=detector.yolo_capture_loop, daemon=True)
        t_yolo.start()
        print("✅ YOLO: capture loop started")
        for cid, pidx in capture.SURV_CAM_IDX.items():
            t_surv = threading.Thread(target=capture.surv_capture_loop, args=(cid, pidx), daemon=True)
            t_surv.start()
            print(f"✅ SURV CAM{cid}: capture loop started (index {pidx})")

        t = threading.Thread(target=detector.face_recognition_loop, daemon=True)
        t.start()
        print("✅ FACE: Recognition thread started")
        for cid in dcfg.SURV_IDS:
            t2 = threading.Thread(target=detector.surv_detect_loop, args=(cid,), daemon=True)
            t2.start()
            print(f"✅ ROOM DETECT: cam{cid} thread started")
        t3 = threading.Thread(target=state_machine.unified_state_machine, daemon=True)
        t3.start()
        print("✅ STATE MACHINE: unified access control thread started")
        t4 = threading.Thread(target=det_cleanup.cleanup_old_captures, daemon=True)
        t4.start()
        print("✅ CLEANUP: capture cleanup thread started")
        if detector.door_vision.start():
            print("🧪 DOOR SHADOW: door monitor + shadow face reader + shadow decider started "
                  "(log-only → detection/door_shadow_log.txt)")
        return True
    except Exception as e:
        print(f"❌ SYSTEM: 初始化失敗 - {e}")
        return False


@app.route('/personnel')
@login_required
def personnel_page():
    return send_file('personnel.html')


@app.route('/api/personnel', methods=['GET'])
@login_required
def get_personnel():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, employee_id, role, face_folder, "
                "access_start, access_end, is_active, created_at "
                "FROM authorized_personnel ORDER BY created_at DESC"
            )
            rows = cur.fetchall()

        result = []
        for r in rows:
            folder = r.get("face_folder", "")
            r["access_start"] = _ts_fmt(r.get("access_start"))
            r["access_end"]   = _ts_fmt(r.get("access_end"))
            r["is_active"]    = bool(r.get("is_active"))
            photos            = list_face_photos(folder) if folder else []
            r["has_face"]     = len(photos) > 0
            r["photo_count"]  = len(photos)
            if r.get("created_at"):
                r["created_at"] = r["created_at"].strftime("%Y-%m-%d %H:%M:%S")
            result.append(r)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel', methods=['POST'])
@login_required
def add_personnel():
    name        = (request.form.get("name") or "").strip()
    employee_id = (request.form.get("employee_id") or "").strip()
    role        = (request.form.get("role") or "").strip()
    acc_start   = (request.form.get("access_start") or "08:00").strip()
    acc_end     = (request.form.get("access_end") or "17:00").strip()

    if not name:
        return jsonify({"error": "請填寫姓名"}), 400

    # 資料夾名只留字母/數字/底線/連字號（\w 含中文、泰文等）。
    # 舊寫法沒擋 '.' → 姓名 '..' 會變成 faces_db/.. → 刪除該人員時 rmtree 整個專案。
    face_folder = re.sub(r'[^\w\-]', "_", employee_id or name).strip("_") or "person"
    if is_reserved_name(face_folder):   # NUL / CON / COM1 … 不能當資料夾名
        face_folder = f"{face_folder}_person"

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            if employee_id:
                cur.execute(
                    "SELECT id FROM authorized_personnel WHERE employee_id = %s",
                    (employee_id,)
                )
                if cur.fetchone():
                    return jsonify({"error": "員工編號已存在"}), 409
            # 同名又沒填員工編號 → 會算出同一個資料夾，刪掉其中一人就會連另一人的照片一起刪。
            # 也要檢查磁碟：faces_db 裡沒有 DB 紀錄的舊資料夾（或只差大小寫，Windows 視為同一個）
            # 若被沿用，新舊兩人的照片會合成同一個身分。
            base_folder, n = face_folder, 2
            while True:
                cur.execute(
                    "SELECT id FROM authorized_personnel WHERE face_folder = %s",
                    (face_folder,)
                )
                in_db = cur.fetchone() is not None
                on_disk = os.path.isdir(os.path.join(APP_DIR, "faces_db", face_folder))
                if not in_db and not on_disk:
                    break
                face_folder = f"{base_folder}_{n}"
                n += 1
            cur.execute(
                "INSERT INTO authorized_personnel "
                "(name, employee_id, role, face_folder, access_start, access_end) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (name, employee_id or None, role, face_folder, acc_start, acc_end)
            )
            conn.commit()
            new_id = cur.lastrowid

        files = request.files.getlist("face_images")
        print(f"📤 ADD PERSONNEL: received {len(files)} file(s) for folder '{face_folder}'")
        for fi in files:
            print(f"   → filename='{fi.filename}' content_type='{fi.content_type}'")
            if fi and fi.filename:
                save_face_image(face_folder, fi)

        invalidate_rules_cache()
        return jsonify({"message": "新增成功", "id": new_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>', methods=['PUT'])
@login_required
def update_personnel(person_id):
    name       = (request.form.get("name") or "").strip()
    role       = (request.form.get("role") or "").strip()
    acc_start  = (request.form.get("access_start") or "08:00").strip()
    acc_end    = (request.form.get("access_end") or "17:00").strip()

    if not name:
        return jsonify({"error": "請填寫姓名"}), 400

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "找不到此人員"}), 404
            face_folder = row["face_folder"]
            cur.execute(
                "UPDATE authorized_personnel "
                "SET name=%s, role=%s, access_start=%s, access_end=%s WHERE id=%s",
                (name, role, acc_start, acc_end, person_id)
            )
            conn.commit()

        files = request.files.getlist("face_images")
        print(f"📤 UPDATE PERSONNEL: received {len(files)} file(s) for folder '{face_folder}'")
        for fi in files:
            print(f"   → filename='{fi.filename}' content_type='{fi.content_type}'")
            if fi and fi.filename:
                save_face_image(face_folder, fi)

        invalidate_rules_cache()
        return jsonify({"message": "更新成功"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>', methods=['DELETE'])
@login_required
def remove_personnel(person_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "找不到此人員"}), 404
            face_folder = row["face_folder"]
            cur.execute("DELETE FROM authorized_personnel WHERE id = %s", (person_id,))
            conn.commit()

        delete_face_folder(face_folder)
        invalidate_rules_cache()
        return jsonify({"message": "刪除成功"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>/toggle', methods=['POST'])
@login_required
def toggle_personnel(person_id):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT is_active FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "找不到此人員"}), 404
            new_status = 0 if row["is_active"] else 1
            cur.execute(
                "UPDATE authorized_personnel SET is_active=%s WHERE id=%s",
                (new_status, person_id)
            )
            conn.commit()

        invalidate_rules_cache()
        return jsonify({"message": "狀態更新成功", "is_active": bool(new_status)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>/photo')
@login_required
def get_personnel_photo(person_id):
    """Return the first available photo (used as thumbnail)."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "Not found"}), 404
        photo_path = get_first_photo_path(row["face_folder"])
        if photo_path and os.path.exists(photo_path):
            return send_file(photo_path)
        return jsonify({"error": "No photo"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>/photos')
@login_required
def get_personnel_photos(person_id):
    """Return list of all photo filenames for a person."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "Not found"}), 404
        photos = list_face_photos(row["face_folder"])
        return jsonify({"photos": photos})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>/photo/<filename>')
@login_required
def get_personnel_photo_by_name(person_id, filename):
    """Serve a specific photo by filename."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "Not found"}), 404
        # face_photo_path 會擋掉不安全的 face_folder（例如 '..' → 會讀到專案根目錄的 .env）
        photo_path = face_photo_path(row["face_folder"], filename)
        if photo_path:
            return send_file(photo_path)
        return jsonify({"error": "Photo not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/api/personnel/<int:person_id>/photo/<filename>', methods=['DELETE'])
@login_required
def delete_personnel_photo(person_id, filename):
    """Delete one specific photo from a person's folder."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder FROM authorized_personnel WHERE id = %s", (person_id,)
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "Not found"}), 404
        safe = os.path.basename(filename)
        if delete_face_photo(row["face_folder"], safe):
            invalidate_rules_cache()
            return jsonify({"message": "刪除成功"})
        return jsonify({"error": "檔案不存在"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        conn.close()


@app.route('/login')
def login_page():
    if 'user_id' in session:
        return redirect('/')
    return send_file('login.html')


# 2026-11-06 (user OK): anyone who could reach the page could make an account, and every account has full rights
# (cameras, delete personnel, room reset, Telegram). Now only a logged-in user can add an account — or anyone while
# the users table is still empty (first run). True = the old open sign-up.
ALLOW_PUBLIC_REGISTER = False
USERNAME_RE = re.compile(r'[^\x00-\x1f\x7f|<>]{3,32}')   # the name goes into system_events.log: no line breaks / "|"


def _register_open():
    """Sign-up without login: allowed only by the flag or on a fresh install (no users yet)."""
    if ALLOW_PUBLIC_REGISTER:
        return True
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM users")
            return cur.fetchone()['n'] == 0
    finally:
        conn.close()


@app.route('/register')
def register_page():
    # a logged-in user may add an account for someone else; without login only while sign-up is open
    if 'user_id' not in session:
        try:
            is_open = _register_open()
        except Exception:
            is_open = False
        if not is_open:
            return redirect('/login')
    return send_file('register.html')


@app.route('/api/register/open')
def api_register_open():
    """login.html shows its 立即註冊 link only when sign-up without login is possible."""
    try:
        return jsonify({'open': _register_open()})
    except Exception:
        return jsonify({'open': False})


@app.route('/api/register', methods=['POST'])
def api_register():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    logged_in = 'user_id' in session
    by = (session.get('username') or f"user #{session['user_id']}") if logged_in else None
    try:
        if not logged_in and not _register_open():
            return jsonify({'error': '只有已登入的成員可以新增帳號'}), 403
    except Exception as e:
        print(f"❌ AUTH: 註冊失敗 - {e}")
        return jsonify({'error': '伺服器錯誤，請稍後再試'}), 500
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    if not username or not password:
        return jsonify({'error': '請填寫所有欄位'}), 400
    if len(username) < 3:
        return jsonify({'error': '帳號至少需要 3 個字元'}), 400
    if not USERNAME_RE.fullmatch(username):
        return jsonify({'error': '帳號需 3–32 個字元，不能包含 | < > 或換行'}), 400
    if len(password) < 6:
        return jsonify({'error': '密碼至少需要 6 個字元'}), 400
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM users WHERE username = %s", (username,))
            if cursor.fetchone():
                return jsonify({'error': '此帳號已被使用'}), 409
            pw_hash = generate_password_hash(password)
            cursor.execute("INSERT INTO users (username, password_hash) VALUES (%s, %s)", (username, pw_hash))
            connection.commit()
        print(f"✅ AUTH: 新用戶註冊 - {username}")
        elog(f"👤 AUTH | account {username} created by {by or 'sign-up (no login)'}")
        # the creator stays logged in as themselves; a new sign-up goes on to the login page
        return jsonify({'message': '註冊成功', 'next': '/' if logged_in else '/login'})
    except Exception as e:
        print(f"❌ AUTH: 註冊失敗 - {e}")
        return jsonify({'error': '伺服器錯誤，請稍後再試'}), 500
    finally:
        connection.close()


@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json()
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    if not username or not password:
        return jsonify({'error': '請填寫所有欄位'}), 400
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT id, password_hash FROM users WHERE username = %s", (username,))
            user = cursor.fetchone()
        if not user or not check_password_hash(user['password_hash'], password):
            return jsonify({'error': '帳號或密碼錯誤'}), 401
        session['user_id']  = user['id']
        session['username'] = username
        print(f"✅ AUTH: 用戶登入 - {username}")
        return jsonify({'message': '登入成功'})
    except Exception as e:
        print(f"❌ AUTH: 登入失敗 - {e}")
        return jsonify({'error': '伺服器錯誤，請稍後再試'}), 500
    finally:
        connection.close()


@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')


@app.route('/tank/<int:tank_id>')
@login_required
def tank_page(tank_id):
    if tank_id not in VALID_TANKS:
        return jsonify({'error': 'Invalid tank ID'}), 400
    return send_file('tank.html')


HISTORY_MAX_POINTS = 720   # 圖表點數上限：7 天原始資料 ~6 萬點/缸 → 依時間分段
SENSOR_KEYS = ('DO_mgl', 'Temperature_C', 'pH')


@app.route('/api/sensor-history/tank/<int:tank_id>/<int:hours>')
@login_required
def get_tank_sensor_history(tank_id, hours):
    if tank_id not in VALID_TANKS:
        return jsonify({'error': 'Invalid tank ID'}), 400
    table = VALID_TANKS[tank_id]
    hours = max(1, min(hours, 24 * 31))
    # 每段送 2 點（最低、最高）→ 段數 = 上限 / 2；1h→10s（≈原始資料）, 24h→240s, 7d→1680s
    bucket_sec = max(1, -(-hours * 3600 // (HISTORY_MAX_POINTS // 2)))
    connection = get_tank_db_connection()
    try:
        with connection.cursor() as cursor:
            # 取每段的最低/最高而不是平均：平均會把短暫超標（例如 pH 9.1）抹平看不到
            # 0 = 感測器沒值（Node-RED 補 0），前端本來就當缺值不畫 → 排除
            cursor.execute(f"""
                SELECT MIN(`Timestamp`) AS t_first,
                       MAX(`Timestamp`) AS t_last,
                       MIN(NULLIF(`DO_mgl`, 0))        AS DO_mgl_lo,
                       MAX(NULLIF(`DO_mgl`, 0))        AS DO_mgl_hi,
                       MIN(NULLIF(`Temperature_C`, 0)) AS Temperature_C_lo,
                       MAX(NULLIF(`Temperature_C`, 0)) AS Temperature_C_hi,
                       MIN(NULLIF(`pH`, 0))            AS pH_lo,
                       MAX(NULLIF(`pH`, 0))            AS pH_hi
                FROM `{table}`
                WHERE `Timestamp` >= DATE_SUB(NOW(), INTERVAL %s HOUR)
                GROUP BY FLOOR(UNIX_TIMESTAMP(`Timestamp`) / %s)
                ORDER BY t_first ASC
            """, (hours, bucket_sec))
            results = cursor.fetchall()

        def _point(ts, suffix, r):
            return {
                'timestamp': ts.strftime('%Y-%m-%dT%H:%M:%S'),
                **{k: (None if r[k + suffix] is None else round(r[k + suffix], 3)) for k in SENSOR_KEYS},
            }

        rows = []
        for r in results:
            rows.append(_point(r['t_first'], '_lo', r))
            if r['t_last'] != r['t_first']:
                rows.append(_point(r['t_last'], '_hi', r))
        return jsonify(rows)
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve {table} history - {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        connection.close()


@app.route('/history')
@login_required
def history_page():
    return send_file('history.html')


@app.route('/detection-image/<filename>')
@login_required
def serve_detection_image(filename):
    # Windows 上 '..\..\.env' 不含 '/'，Flask 路由照收 → 必須自己擋路徑穿越
    safe = os.path.basename(filename)
    path = os.path.realpath(os.path.join(CAPTURES_DIR, safe))
    inside = os.path.normcase(os.path.dirname(path)) == os.path.normcase(os.path.realpath(CAPTURES_DIR))
    if safe and inside and os.path.isfile(path):
        return send_file(path)
    return jsonify({'error': 'Image not found'}), 404


@app.route('/video_feed')
@login_required
def video_feed():
    return Response(capture.generate_yolo_stream(),
                    mimetype='multipart/x-mixed-replace; boundary=frame')


@app.route('/video_feed/<int:cam_id>')
@login_required
def video_feed_surv(cam_id):
    if cam_id not in dcfg.SURV_IDS:
        return jsonify({'error': 'Invalid camera ID'}), 400
    return Response(capture.generate_surv_stream(cam_id),
                    mimetype='multipart/x-mixed-replace; boundary=frame')


@app.route('/api/cameras/status')
@login_required
def cameras_status():
    return jsonify({str(i): capture.surv_online.get(i, False) for i in dcfg.SURV_IDS})


# ── 攝影機設定 (2026-12-04): which physical camera sits at which position (camera_map.py has the details).
#    Settings stay with the position; a save takes effect after app.py is restarted with the door shut. ──
def _cam_online():
    return {'yolo': bool(capture.yolo_online), **{f'cam{i}': bool(capture.surv_online.get(i)) for i in dcfg.SURV_IDS}}


def _cam_devices():
    from detection import camera_utils as cu
    return cu.get_cameras_with_device_path()


@app.route('/cameras')
@login_required
def cameras_page():
    return send_file('cameras.html')


@app.route('/api/cameras/map')
@login_required
def cameras_map_get():
    if not getattr(dcfg, 'CAMERA_WEB_REMAP', False):
        return jsonify({'error': '攝影機設定頁已關閉（CAMERA_WEB_REMAP = False）'}), 404
    from detection import camera_utils as cu
    try:
        snap = camera_map.snapshot(_cam_devices(), cu.get_msmf_devices(), dict(capture.ROLE_PATHS), _cam_online())
    except Exception as e:
        log_error("camera_map", f"⚠️ CAMERA MAP | listing cameras failed: {type(e).__name__}: {e}")
        return jsonify({'error': '讀取攝影機清單失敗'}), 500
    return jsonify(snap)


@app.route('/api/cameras/preview/<role>')
@login_required
def cameras_preview(role):
    """The latest frame of a position (what its camera sees now), raw — no boxes."""
    if not getattr(dcfg, 'CAMERA_WEB_REMAP', False) or role not in camera_map.ROLES:
        return jsonify({'error': 'not found'}), 404
    if role == 'yolo':
        with capture.yolo_lock:
            data = capture.yolo_frame if capture.yolo_online else None
    else:
        cam = camera_map.LOGICAL[role]
        if cam not in capture.surv_locks:
            return jsonify({'error': 'not found'}), 404
        with capture.surv_locks[cam]:
            data = capture.surv_frames.get(cam) if capture.surv_online.get(cam) else None
    if not data:
        return jsonify({'error': 'no frame'}), 404
    return Response(data, mimetype='image/jpeg', headers={'Cache-Control': 'no-store'})


@app.route('/api/cameras/map', methods=['POST'])
@login_required
def cameras_map_save():
    if not getattr(dcfg, 'CAMERA_WEB_REMAP', False):
        return jsonify({'error': '攝影機設定頁已關閉（CAMERA_WEB_REMAP = False）'}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get('confirm') is not True:
        return jsonify({'error': '請先確認變更'}), 400
    who = session.get('username') or f"user #{session['user_id']}"
    try:
        changes, backup = camera_map.save(body.get('mapping'), body.get('version'), who, _cam_devices(),
                                          before_write=capture.freeze_calibration)
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except LookupError as e:
        return jsonify({'error': str(e)}), 409
    except OSError as e:
        log_error("camera_map_write", f"⚠️ CAMERA MAP | could not write the calibration file: {e}")
        return jsonify({'error': '無法寫入設定檔（舊設定已還原）'}), 500
    if changes:
        elog(f"📷 CAMERA MAP | {camera_map.describe(changes)} | saved on the web by {who}"
             f"{' (backup ' + os.path.basename(backup) + ')' if backup else ''} — used after app.py restart (door shut)")
    return jsonify({'saved': bool(changes), 'changes': len(changes), 'pending': dict(camera_map._pending) or None})


# ⚙ 魚缸 standard ranges, one copy for every browser (2026-11-17; tank_ranges.py has the details)
@app.route('/api/tank-ranges')
@login_required
def tank_ranges_get():
    return jsonify({"tanks": {str(t): r for t, r in tank_ranges.load().items()}, "defaults": tank_ranges.DEFAULTS})


@app.route('/api/tank-ranges/<int:tank_id>', methods=['POST'])
@login_required
def tank_ranges_save(tank_id):
    if tank_id not in tank_ranges.TANKS:
        return jsonify({"error": "unknown tank"}), 404
    first_copy = request.args.get('only_if_missing') == '1'
    who = session.get('username') or f"user #{session['user_id']}"
    try:
        saved, old, entry = tank_ranges.save(tank_id, request.get_json(silent=True), who, only_if_missing=first_copy)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except OSError as e:
        log_error("tank_ranges", f"⚠️ RANGES | could not write {tank_ranges.PATH}: {e}")
        return jsonify({"error": "could not write the settings file"}), 500
    if saved:
        how = "first copy from a browser's old local settings" if first_copy else "saved"
        elog(f"⚙ RANGES | 魚缸 {tank_id} | {tank_ranges.describe(old, entry)} | {how} by {who}")
    return jsonify({"saved": saved, "ranges": entry})


# ── 進出測試 (2026-12-02): scripted entry/exit test runs + accuracy. Read-only towards access control: it only reads
#    system_events.log / door_shadow_log back after each run (access_test.py has the details). ──
def _test_who():
    return session.get('username') or f"user #{session['user_id']}"


def _test_scored(t):
    elog(f"🧪 TEST  | {access_test.describe(t)} | {access_test.describe_result(t)}")


def _test_members():
    """Members for the A / B pickers: display name (what the live log says since 2026-11-06) + face folder."""
    try:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT name, face_folder, is_active FROM authorized_personnel ORDER BY id")
                rows = cur.fetchall()
        finally:
            conn.close()
        return [{"name": r["name"] if acfg.SHOW_DISPLAY_NAMES else r["face_folder"], "face_folder": r["face_folder"],
                 "active": bool(r["is_active"])} for r in rows if r.get("face_folder")]
    except Exception as e:
        log_error("access_test_members", f"⚠️ TEST  | personnel list unavailable: {type(e).__name__}: {e}")
        return []


def _test_call(fn, *args, **kwargs):
    try:
        return jsonify({"trial": fn(*args, **kwargs)})
    except KeyError:
        return jsonify({"error": "沒有這筆測試"}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except OSError as e:
        log_error("access_test_write", f"⚠️ TEST  | could not write {access_test.PATH}: {e}")
        return jsonify({"error": "無法寫入測試紀錄檔"}), 500


@app.route('/test')
@login_required
def test_page():
    return send_file('test.html')


@app.route('/api/test/setup')
@login_required
def test_setup():
    return jsonify({"scenarios": access_test.public_scenarios(), "checklist": access_test.CHECKLIST,
                    "groups": access_test.GROUPS,
                    "members": _test_members(), "pre_sec": access_test.PRE_SEC})


@app.route('/api/test/state')
@login_required
def test_state():
    return jsonify(access_test.state(on_result=_test_scored))


@app.route('/api/test/trials', methods=['POST'])
@login_required
def test_start():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "請提交測試劇本"}), 400
    scenario = body.get("scenario")
    people = body.get("people")
    if isinstance(scenario, str) and scenario in access_test.CHECKLIST_IDS:
        roles = access_test.BY_ID[scenario]["roles"]
        if roles:
            members = {m["face_folder"]: m for m in _test_members() if m["active"]}
            chosen = people if isinstance(people, dict) else {}
            people = {}
            for role in roles:
                member = chosen.get(role)
                folder = member.get("face_folder") if isinstance(member, dict) else None
                if isinstance(folder, str) and folder in members:
                    people[role] = members[folder]
    resp = _test_call(access_test.start, scenario, people, body.get("note"), _test_who())
    if isinstance(resp, Response):
        t = resp.get_json()["trial"]
        elog(f"🧪 TEST  | {access_test.describe(t)} | started by {t['by']}")
    return resp


@app.route('/api/test/trials/<int:tid>/end', methods=['POST'])
@login_required
def test_end(tid):
    return _test_call(access_test.end, tid)


@app.route('/api/test/trials/<int:tid>/judge', methods=['POST'])
@login_required
def test_judge(tid):
    body = request.get_json(silent=True) or {}
    return _test_call(access_test.judge, tid, body.get("manual"), body.get("note"), _test_who())


@app.route('/api/test/trials/<int:tid>/evaluate', methods=['POST'])
@login_required
def test_reevaluate(tid):
    return _test_call(access_test.reevaluate, tid)


@app.route('/api/test/trials/<int:tid>', methods=['DELETE'])
@login_required
def test_delete(tid):
    resp = _test_call(access_test.delete, tid)
    if isinstance(resp, Response):
        t = resp.get_json()["trial"]
        how = "cancelled" if not t.get("end_ts") else "deleted"
        elog(f"🧪 TEST  | {access_test.describe(t)} | {how} by {_test_who()}")
    return resp


@app.route('/api/test/export.csv')
@login_required
def test_export():
    state = access_test.state(on_result=_test_scored)
    checklist = request.args.get("mode") == "checklist"
    trials = state["trials"]
    if checklist:
        trials = [t for t in trials if t["scenario"] in access_test.CHECKLIST_IDS]
    data = access_test.export_csv(trials)
    name = f"access_test_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
    return Response(data, mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{name}"'})


@app.route('/')
@login_required
def index():
    print("🌐 Serving web dashboard...")
    return send_file('index.html')


if __name__ == '__main__':
    print("\n" + "="*60)
    print("🐟 AQUAPONICS MONITORING SYSTEM")
    print("="*60)
    if init_system():
        print("\n🚀 Starting server...")
        print("📍 http://0.0.0.0:5000")
        print("✅ System ready! Press Ctrl+C to stop\n")
        try:
            from waitress import serve
            print("🚀 使用 Waitress production server (threads=32)")
            serve(app, host='0.0.0.0', port=5000, threads=32, channel_timeout=300)
        except ImportError:
            print("⚠️  Waitress 未安裝，使用 Flask dev server (pip install waitress)")
            app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
    else:
        print("❌ Failed to initialize system")
        print("⚠️ Shutting down...")