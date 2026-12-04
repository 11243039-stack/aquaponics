from detection.log_utils import elog, log_error

from .connection import get_db_connection


def insert_detection_log(person_count, image_filename, person_name, access_status):
    # 連線也放進 try：MySQL 掛掉時不能把例外丟回 yolo_capture_loop
    # （否則該 frame 後面的 update_sighting 會被整段跳過）
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO detection_logs "
                "(person_count, image_filename, person_name, access_status) "
                "VALUES (%s, %s, %s, %s)",
                (person_count, image_filename, person_name, access_status)
            )
            conn.commit()
    except Exception as e:
        print(f"❌ DB: detection_logs insert failed - {e}")
        log_error("db:detection_logs", f"❌ DB | detection_logs insert failed: {e}")
    finally:
        if conn:
            conn.close()


def log_room_event(event_type, name, face_folder, cam_id):
    # conn 先設 None：連線失敗時舊寫法在 finally 觸發 UnboundLocalError
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO room_events (event_type, person_name, face_folder, cam_id) "
                "VALUES (%s, %s, %s, %s)",
                (event_type, name, face_folder, cam_id)
            )
            if event_type == "ENTER":
                cur.execute(
                    "REPLACE INTO room_occupants_log (face_folder, person_name, entered_at) "
                    "VALUES (%s, %s, NOW())",
                    (face_folder, name)
                )
            else:
                cur.execute(
                    "DELETE FROM room_occupants_log WHERE face_folder = %s",
                    (face_folder,)
                )
            conn.commit()
    except Exception as e:
        print(f"❌ DB: log_room_event failed - {e}")
        log_error("db:room_events", f"❌ DB | log_room_event {event_type} {name} failed: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def restore_person_state():
    """On startup, close out any open sessions from the previous run.

    ไม่รู้ว่าตอน shutdown คนออกไปหรือยัง → log EXIT ให้ทุกคนที่ยังอยู่ใน
    room_occupants_log แล้วล้างตาราง → fresh start ป้องกัน ENTER ซ้ำ
    """
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT face_folder, person_name FROM room_occupants_log"
            )
            rows = cur.fetchall()

        if rows:
            # 2026-12-04 (LIVE_RESTORE_AFTER_RESTART): people inside at the last save stay inside after a short stop
            from access_control import state as _st
            kept, why = _st.restore_after_restart(rows)
            for ff, name in kept:
                elog(f"🔁 RESTORE | {name} | still inside after the app.py restart ({why}) — no EXIT/ENTER, no Telegram")
            kept_ff = {ff for ff, _ in kept}
            rows = [r for r in rows if r["face_folder"] not in kept_ff]
            if rows and not kept and "off" not in why:
                elog(f"🔁 RESTORE | - | nobody kept inside ({why}) → closing {len(rows)} open session(s)")
        if rows:
            for r in rows:
                try:
                    log_room_event("EXIT", r["person_name"], r["face_folder"], 0)
                    elog(f"🚪 EXIT  | {r['person_name']} | startup: closing session left open by previous run")
                except Exception as ex:
                    print(f"⚠️ STATE RESTORE: could not log EXIT for {r['person_name']} - {ex}")
            print(f"✅ STATE RESTORE: logged EXIT for {len(rows)} person(s) from previous session")
        else:
            print("✅ STATE RESTORE: no open sessions found")

    except Exception as e:
        print(f"⚠️ STATE RESTORE: failed - {e}")
        log_error("db:restore", f"⚠️ STATE RESTORE | failed: {e}", interval=0)
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
