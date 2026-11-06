import time

from db.connection import get_db_connection
from detection.log_utils import dprint, dprint_on_change, log_error

# Re-bound (not mutated) on every refresh → other modules must read rules.access_rules_cache, never a copy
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
        # 只在規則真的變動時寫 log（舊寫法每 60s 一行 → 4.7 萬行雜訊）
        dprint_on_change(
            "access_rules",
            tuple((r["face_folder"], r["access_start"], r["access_end"], r["is_active"])
                  for r in access_rules_cache),
            f"🔄 ACCESS RULES: refreshed ({len(access_rules_cache)} personnel)",
            heartbeat=3600,
        )
    except Exception as e:
        print(f"⚠️ ACCESS RULES: refresh failed - {e}")
        log_error("access_rules", f"⚠️ ACCESS RULES | refresh failed: {e}", interval=300)
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass


def display_name(face_folder):
    """authorized_personnel.name for a face folder (std2 → TT); the folder itself when unknown or the cache is
    still empty. Read through this module: access_rules_cache is re-bound on every refresh, so a
    `from access_control.rules import access_rules_cache` copy stays [] forever (the fc52ca9 bug)."""
    return next((r["name"] for r in access_rules_cache if r.get("face_folder") == face_folder), face_folder)


def invalidate_rules_cache():
    """Force the access-rules cache to rebuild on the next read."""
    global access_rules_cache_time
    access_rules_cache_time = 0.0