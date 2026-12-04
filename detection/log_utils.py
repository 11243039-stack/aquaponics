import glob
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler

LOG_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(LOG_DIR, "detailed_log.txt")
# 保留期限：只留最近一星期，舊的每週自動滾掉（renew）
LOG_KEEP_DAYS = 7


def _purge_old_logs(stale_current=False):
    """刪掉 detailed_log.txt.* 舊輪替檔；可選：目前檔已過期就先輪替。"""
    cutoff = time.time() - LOG_KEEP_DAYS * 86400
    if stale_current:
        try:
            if os.path.exists(LOG_FILE) and os.path.getmtime(LOG_FILE) < cutoff:
                for h in detailed_logger.handlers:
                    if isinstance(h, TimedRotatingFileHandler):
                        h.doRollover()
                        break
        except Exception:
            pass
    removed = 0
    for path in glob.glob(glob.escape(LOG_FILE) + ".*"):
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


# ── Debug logger (existing) ───────────────────────────────────────
detailed_logger = logging.getLogger("aquaponics_detailed")
detailed_logger.setLevel(logging.DEBUG)

if not detailed_logger.handlers:
    fh = TimedRotatingFileHandler(
        LOG_FILE, encoding="utf-8",
        when="W0",            # 每週一 00:00 輪替
        backupCount=1,        # 只留上一份（舊的一份），更舊的自動刪除
        utc=False,
    )
    fh.setFormatter(logging.Formatter("%(asctime)s %(message)s",
                                      datefmt="%Y-%m-%d %H:%M:%S"))
    detailed_logger.addHandler(fh)
    # 開機時：目前這份若已超過保留期限（停機期間跨過輪替）→ 換新檔；
    # 再清掉超過期限的舊輪替檔
    _purge_old_logs(stale_current=True)


# ── Event logger — key events only (ENTER/EXIT/camera/face/error) ─
EVENT_LOG = os.path.join(os.path.dirname(LOG_DIR), "system_events.log")
event_logger = logging.getLogger("aquaponics_events")
event_logger.setLevel(logging.INFO)

if not event_logger.handlers:
    efh = RotatingFileHandler(
        EVENT_LOG, encoding="utf-8", mode="a",
        maxBytes=2 * 1024 * 1024,   # 2 MB max
        backupCount=3,               # keep 3 old files
    )
    efh.setFormatter(logging.Formatter(
        "%(asctime)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    ))
    event_logger.addHandler(efh)


VERBOSE = False

# {key: (state, last_logged_time)} — 供 dprint_on_change 判斷是否要寫
_change_cache = {}


def dprint(*args, **kwargs):
    msg = " ".join(str(a) for a in args)
    detailed_logger.debug(msg)
    if VERBOSE:
        print(*args, **kwargs, file=sys.stderr)


def iprint(*args, **kwargs):
    msg = " ".join(str(a) for a in args)
    detailed_logger.info(msg)
    print(*args, **kwargs)


def dprint_on_change(key, state, msg, heartbeat=0, ip=False):
    """只在 state 變化時寫 log（key = 追蹤對象）。

    狀態不變且未達 heartbeat 秒 → 完全不寫（避免每秒重複同一行）。
    heartbeat>0 → 狀態不變時最多每 N 秒補記一行，證明程式還活著。
    ip=True → 同時印到 console。
    """
    now = time.time()
    prev = _change_cache.get(key)
    if (prev is not None and prev[0] == state
            and (heartbeat <= 0 or now - prev[1] < heartbeat)):
        return
    _change_cache[key] = (state, now)
    if len(_change_cache) > 512:          # 防止 key 無限累積
        _change_cache.clear()
        _change_cache[key] = (state, now)
    if ip:
        iprint(msg)
    else:
        dprint(msg)


def elog(msg: str):
    """Write a key event to system_events.log and stdout."""
    event_logger.info(msg)
    print(msg)


# {key: (last_written_time, suppressed_count)} — 供 log_error 節流
_error_throttle = {}
_error_throttle_lock = threading.Lock()


def log_error(key, msg, interval=60):
    """把錯誤寫進 system_events.log（只寫檔，不重複 print — 呼叫端原本的 print 保留）。

    同一個 key 每 interval 秒最多寫一行；期間被略過的次數會附在下一行，
    避免迴圈每秒出錯時把 log 灌爆。
    """
    now = time.time()
    with _error_throttle_lock:
        last, suppressed = _error_throttle.get(key, (0.0, 0))
        if now - last < interval:
            _error_throttle[key] = (last, suppressed + 1)
            return
        _error_throttle[key] = (now, 0)
    if suppressed:
        msg = f"{msg} (+{suppressed} more in last {interval}s)"
    event_logger.warning(msg)
