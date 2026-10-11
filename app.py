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
from detection.detector import lock
from detection.face_utils import (
    save_face_image, delete_face_folder, list_face_photos,
    get_first_photo_path, delete_face_photo, analyze_face_for_guide,
    face_photo_path, is_reserved_name,
)
from detection.log_utils import elog
from db import config as dbconfig
from db import repos, schema
from db.connection import get_db_connection, get_tank_db_connection
from access_control import state as st
from access_control import state_machine
from access_control.notifications import send_telegram_notification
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


@app.route('/api/send-trend-alert', methods=['POST'])
@login_required
def send_trend_alert():
    try:
        data = request.get_json()
        tank_id  = data.get('tank_id', '?')
        sensor   = data.get('sensor', '')
        value    = data.get('value', '')
        direction = data.get('direction', '')
        eta_sec  = data.get('eta_sec', 0)
        message = (
            f"⚠️ 趨勢預警！\n"
            f"{direction}\n"
            f"🐟 魚缸 {tank_id} - {sensor}：{value}\n"
            f"⏱ 預計約 {eta_sec} 秒後超出標準範圍\n"
            f"🕐 {time.strftime('%Y/%m/%d %H:%M:%S')}\n"
            f"📍 魚菜共生監控系統"
        )
        send_telegram_notification(message)
        return jsonify({'ok': True})
    except Exception as e:
        print(f"❌ TREND ALERT: {e}")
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


@app.route('/api/sensor-data')
@login_required
def get_sensor_data():
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM sensordata ORDER BY timestamp DESC LIMIT 1")
            result = cursor.fetchone()
        print("✅ GET DATA: Sensor data retrieved successfully")
        return jsonify(normalize_sensor_data(result) or {})
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve sensor data - {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        connection.close()


@app.route('/api/detection-stats')
@login_required
def get_detection_stats():
    try:
        with lock:
            stats = {
                'current_people': detector.current_person_count,
                'daily_total': detector.daily_detection_total,
                'last_detection': detector.last_detection_timestamp
            }
        return jsonify(stats)
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve detection stats - {e}")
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
    elog("🔄 ROOM RESET | manual reset by admin")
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


@app.route('/api/occupancy')
@login_required
def api_occupancy():
    """Event-based occupancy (from ENTER/EXIT events, more reliable than camera detection)"""
    occ = st.get_occupancy()
    now = time.time()
    return jsonify({
        "count": len(occ),
        "persons": [
            {
                "name":       name,
                "entry_time": datetime.fromtimestamp(info["entry_time"]).strftime("%Y/%m/%d %H:%M:%S"),
                "last_seen":  datetime.fromtimestamp(info["last_seen"]).strftime("%Y/%m/%d %H:%M:%S"),
                "seconds_since_seen": int(now - info["last_seen"]),
            }
            for name, info in occ.items()
        ]
    })


@app.route('/api/room/events')
@login_required
def get_room_events():
    conn = None
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
        conn  = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, event_type, person_name, face_folder, cam_id, "
                "DATE_FORMAT(timestamp, '%%Y/%%m/%%d %%H:%%i:%%S') AS timestamp "
                "FROM room_events ORDER BY timestamp DESC LIMIT %s",
                (limit,)
            )
            events_list = cur.fetchall()
        return jsonify({"events": events_list})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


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
        if search:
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
            for r in rows:
                fn = r.get("image_filename")
                r["image_url"] = f"/detection-image/{fn}" if fn else None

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


@app.route('/api/face/capture-entry')
@login_required
def capture_entry_frame():
    """Return a live JPEG from the requested camera source.
    Query param: ?cam=yolo|cam1|cam2|cam3  (default yolo)
    Uses per-camera frame buffers (surv_frames / yolo_frame) directly.
    """
    source = request.args.get('cam', 'yolo')
    buf = None
    if source == 'yolo':
        with capture.yolo_lock:
            buf = capture.yolo_frame
    elif source == 'cam1':
        with capture.surv_locks[1]:
            buf = capture.surv_frames.get(1)
    elif source == 'cam2':
        with capture.surv_locks[2]:
            buf = capture.surv_frames.get(2)
    elif source == 'cam3':
        with capture.surv_locks[3]:
            buf = capture.surv_frames.get(3)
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
    elif source in ('cam1', 'cam2', 'cam3'):
        cid = int(source[-1])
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
            cursor.execute(f"SELECT * FROM `{table}` ORDER BY timestamp DESC LIMIT 1")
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


@app.route('/api/sensor-history/<int:hours>')
@login_required
def get_sensor_history(hours):
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT * FROM sensordata
                WHERE timestamp >= DATE_SUB(NOW(), INTERVAL %s HOUR)
                ORDER BY timestamp ASC
            """, (hours,))
            results = cursor.fetchall()
        normalized_results = [normalize_sensor_data(row) for row in results]
        print(f"✅ GET DATA: Retrieved {len(normalized_results)} records for last {hours} hours")
        return jsonify(normalized_results)
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve history data - {e}")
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


@app.route('/register')
def register_page():
    if 'user_id' in session:
        return redirect('/')
    return send_file('register.html')


@app.route('/api/register', methods=['POST'])
def api_register():
    data = request.get_json()
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    if not username or not password:
        return jsonify({'error': '請填寫所有欄位'}), 400
    if len(username) < 3:
        return jsonify({'error': '帳號至少需要 3 個字元'}), 400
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
        return jsonify({'message': '註冊成功'})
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


@app.route('/api/sensor-history/tank/<int:tank_id>/<int:hours>')
@login_required
def get_tank_sensor_history(tank_id, hours):
    if tank_id not in VALID_TANKS:
        return jsonify({'error': 'Invalid tank ID'}), 400
    table = VALID_TANKS[tank_id]
    connection = get_tank_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"""
                SELECT * FROM `{table}`
                WHERE `Timestamp` >= DATE_SUB(NOW(), INTERVAL %s HOUR)
                ORDER BY `Timestamp` ASC
            """, (hours,))
            results = cursor.fetchall()
        normalized = []
        for r in results:
            nr = normalize_sensor_data(r)
            ts = nr.get('timestamp')
            if ts and hasattr(ts, 'strftime'):
                nr['timestamp'] = ts.strftime('%Y-%m-%dT%H:%M:%S')
            normalized.append(nr)
        return jsonify(normalized)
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


@app.route('/api/detection-history')
@login_required
def get_detection_history():
    page  = request.args.get('page',  1,  type=int)
    limit = request.args.get('limit', 12, type=int)
    offset = (page - 1) * limit
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT * FROM detection_logs
                ORDER BY timestamp DESC
                LIMIT %s OFFSET %s
            """, (limit, offset))
            results = cursor.fetchall()
            cursor.execute("SELECT COUNT(*) as total FROM detection_logs")
            total = cursor.fetchone()['total']
            cursor.execute("""
                SELECT COUNT(*) as today
                FROM detection_logs
                WHERE DATE(timestamp) = CURDATE()
            """)
            today = cursor.fetchone()['today']
        for r in results:
            if r.get('timestamp'):
                r['timestamp'] = r['timestamp'].strftime('%Y-%m-%d %H:%M:%S')
        return jsonify({'data': results, 'total': total, 'today': today, 'page': page})
    except Exception as e:
        print(f"❌ GET DATA: Failed to retrieve detection history - {e}")
        return jsonify({'error': str(e)}), 500
    finally:
        connection.close()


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