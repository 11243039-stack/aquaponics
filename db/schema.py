from .connection import get_db_connection


def init_users_table():
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    username VARCHAR(50) UNIQUE NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            connection.commit()
        print("✅ DB: users table ready")
    except Exception as e:
        print(f"❌ DB: Failed to init users table - {e}")
    finally:
        connection.close()


def init_detection_logs():
    import os
    os.makedirs(os.path.join("detection", "captures"), exist_ok=True)
    os.makedirs("faces_db", exist_ok=True)
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS detection_logs (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    person_count INT DEFAULT 1,
                    image_filename VARCHAR(255),
                    person_name VARCHAR(100) DEFAULT NULL,
                    access_status ENUM('authorized','unauthorized','unknown') DEFAULT 'unknown'
                )
            """)
            # Add columns to existing table if they were created before this update
            for col_sql in [
                "ALTER TABLE detection_logs ADD COLUMN person_name VARCHAR(100) DEFAULT NULL",
                "ALTER TABLE detection_logs ADD COLUMN access_status ENUM('authorized','unauthorized','unknown') DEFAULT 'unknown'",
            ]:
                try:
                    cursor.execute(col_sql)
                except Exception:
                    pass
            connection.commit()
        print("✅ DB: detection_logs table ready")
    except Exception as e:
        print(f"❌ DB: Failed to init detection_logs - {e}")
    finally:
        connection.close()


def init_room_tables():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS room_events (
                    id          INT AUTO_INCREMENT PRIMARY KEY,
                    event_type  ENUM('ENTER','EXIT') NOT NULL,
                    person_name VARCHAR(100),
                    face_folder VARCHAR(100),
                    cam_id      INT,
                    timestamp   DATETIME DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS room_occupants_log (
                    face_folder VARCHAR(100) PRIMARY KEY,
                    person_name VARCHAR(100),
                    entered_at  DATETIME
                )
            """)
            conn.commit()
        print("✅ DB: room tables ready")
    except Exception as e:
        print(f"❌ DB: room tables init failed - {e}")
    finally:
        conn.close()


def init_authorized_personnel_table():
    connection = get_db_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS authorized_personnel (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    employee_id VARCHAR(50) UNIQUE,
                    role VARCHAR(100) DEFAULT '',
                    face_folder VARCHAR(100) DEFAULT '',
                    access_start TIME DEFAULT '08:00:00',
                    access_end TIME DEFAULT '17:00:00',
                    is_active TINYINT(1) DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            connection.commit()
        print("✅ DB: authorized_personnel table ready")
    except Exception as e:
        print(f"❌ DB: Failed to init authorized_personnel table - {e}")
    finally:
        connection.close()