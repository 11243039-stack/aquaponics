import time

from db.connection import get_db_connection
from detection.log_utils import dprint

access_rules_cache        = []
access_rules_cache_time   = 0.0


def _ts_fmt(val):
    """Convert timedelta / str to HH:MM string."""
    if val is None:
        return "00:00"
    if isinstance(val, str):
        return str(val)[:5]
    total = int(val.total_seconds())
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}"


def _ensure_access_rules():
    """Refresh access_rules_cache from DB if older than 60 s. Thread-safe."""
    global access_rules_cache, access_rules_cache_time
    if time.time() - access_rules_cache_time < 60:
        return
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name, face_folder, access_start, access_end, is_active "
                "FROM authorized_personnel"
            )
            rows = cur.fetchall()
        access_rules_cache = [
            {
                "name":         r["name"],
                "face_folder":  r["face_folder"],
                "access_start": _ts_fmt(r.get("access_start")),
                "access_end":   _ts_fmt(r.get("access_end")),
                "is_active":    bool(r.get("is_active", 1)),
            }
            for r in rows
        ]
        access_rules_cache_time = time.time()
        dprint(f"🔄 ACCESS RULES: refreshed ({len(access_rules_cache)} personnel)")
    except Exception as e:
        print(f"⚠️ ACCESS RULES: refresh failed - {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def invalidate_rules_cache():
    """Force the access-rules cache to rebuild on the next read."""
    global access_rules_cache_time
    access_rules_cache_time = 0.0