import os
import time

from access_control.state import _cleanup_stale_occupants
from . import config as cfg
from . import runtime
from .log_utils import _purge_old_logs, iprint, log_error


def _cleanup_capture_files(captures_dir):
    """Delete stale capture files to prevent disk fill. Returns number removed."""
    now = time.time()
    removed = 0
    for fname in os.listdir(captures_dir):
        fpath = os.path.join(captures_dir, fname)
        if not os.path.isfile(fpath):
            continue
        age = now - os.path.getmtime(fpath)
        if fname.startswith("cam2_") and age > cfg.CAPTURE_CAM2_KEEP_HOURS * 3600:
            os.remove(fpath)
            removed += 1
        elif fname.startswith("detection_") and age > cfg.CAPTURE_DETECT_KEEP_DAYS * 86400:
            os.remove(fpath)
            removed += 1
        elif fname.startswith(("entry_", "exit_")) and age > cfg.CAPTURE_EVENT_KEEP_DAYS * 86400:
            os.remove(fpath)
            removed += 1

    # Keep only newest CAPTURE_UNKNOWN_MAX unknown captures
    unk_files = sorted(
        [os.path.join(captures_dir, f) for f in os.listdir(captures_dir)
         if f.startswith("unknown_cam")],
        key=os.path.getmtime, reverse=True
    )
    for old in unk_files[cfg.CAPTURE_UNKNOWN_MAX:]:
        try:
            os.remove(old)
            removed += 1
        except Exception:
            pass
    return removed


def cleanup_old_captures():
    """Background thread (every 5 min): capture retention, stale occupants, old logs."""
    captures_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "detection", "captures"
    )
    while runtime.running:
        # 三件事各自 try：其中一件出錯（例如檔案被鎖）不能讓其他兩件跳過。
        # 舊寫法 stale cleanup 放在 `if os.path.isdir(captures_dir)` 裡 → 資料夾不在就永遠不跑。
        try:
            if os.path.isdir(captures_dir):
                removed = _cleanup_capture_files(captures_dir)
                if removed:
                    iprint(f"🗑️ CLEANUP: removed {removed} old capture file(s)")
        except Exception as e:
            print(f"⚠️ CLEANUP: {e}")
            log_error("cleanup:captures", f"⚠️ CLEANUP | capture retention failed: {e}", interval=3600)

        try:
            # Stale occupant cleanup (safety net)
            _cleanup_stale_occupants()
        except Exception as e:
            print(f"⚠️ CLEANUP: stale occupants - {e}")
            log_error("cleanup:stale", f"⚠️ CLEANUP | stale occupant cleanup failed: {e}", interval=3600)

        try:
            # 每週輪替的舊詳細 log（>7 天）清掉。
            # 注意：TimedRotatingFileHandler 的 backupCount 對
            # "detailed_log.txt.YYYY-MM-DD" 這種有點點的檔名失效
            # (Python bpo-44753 prefix 錯誤)，所以必須靠這裡定期清。
            _purge_old_logs()
        except Exception as e:
            print(f"⚠️ CLEANUP: log purge - {e}")
        time.sleep(300)  # run every 5 min (matches STALE_OCCUPANT_SEC)
