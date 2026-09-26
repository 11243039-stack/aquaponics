from .connection import get_db_connection


def insert_detection_log(person_count, image_filename, person_name, access_status):
    conn = get_db_connection()
    try:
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
    finally:
        conn.close()


def log_room_event(event_type, name, face_folder, cam_id):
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
    finally:
        conn.close()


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
            for r in rows:
                try:
                    log_room_event("EXIT", r["person_name"], r["face_folder"], 0)
                except Exception as ex:
                    print(f"⚠️ STATE RESTORE: could not log EXIT for {r['person_name']} - {ex}")
            print(f"✅ STATE RESTORE: logged EXIT for {len(rows)} person(s) from previous session")
        else:
            print("✅ STATE RESTORE: no open sessions found")

    except Exception as e:
        print(f"⚠️ STATE RESTORE: failed - {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass