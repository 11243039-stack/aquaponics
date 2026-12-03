import threading
import time

import requests
from datetime import datetime

from db.repos import log_room_event
from detection.config import ACTIVE_START, ACTIVE_END, CHAT_ID, TELEGRAM_TOKEN
from detection.log_utils import elog, log_error
from . import config as cfg
from . import rules
from .config import CAM_LABELS, ENTER_NOTIFY_COOLDOWN

last_telegram_sent = 0
telegram_thread_pool = []
max_telegram_threads = 3

_last_enter_notify = {}
_enter_notify_lock = threading.Lock()

# 每人進出 Telegram 冷卻（cfg.PERSON_NOTIFY_COOLDOWN_SEC）
# face_folder → {'sent_at', 'sent_kind', 'held': (kind, msg, name) | None, 'held_count', 'timer'}
_person_notify = {}
_person_notify_lock = threading.Lock()


def _redact(text):
    """requests 的例外訊息含完整 URL（內有 bot token）→ 寫 log 前先遮掉。"""
    text = str(text)
    return text.replace(TELEGRAM_TOKEN, "***") if TELEGRAM_TOKEN else text


def _first_line(message):
    return str(message).splitlines()[0][:60] if message else ""


def send_telegram_notification(message, image_path=None, retries=0):
    """Send notification to Telegram in a separate thread with rate limiting.
    retries = extra attempts 5 s apart after a failure (0 = one attempt, the old behaviour)."""
    global telegram_thread_pool, max_telegram_threads

    # Clean up finished threads
    telegram_thread_pool = [t for t in telegram_thread_pool if t.is_alive()]

    # Check if we have too many active threads
    if len(telegram_thread_pool) >= max_telegram_threads:
        print("⚠️ TELEGRAM: 太多活躍線程，跳過此次發送")
        log_error("telegram:dropped",
                  f"⚠️ TELEGRAM | dropped (>= {max_telegram_threads} sends in flight): {_first_line(message)}")
        return

    def send_async():
        try:
            for attempt in range(retries + 1):
                if attempt:
                    time.sleep(5)
                if send_once():
                    break
        finally:
            try:
                telegram_thread_pool.remove(threading.current_thread())
            except ValueError:
                pass

    def send_once():
        try:
            if image_path:
                url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
                with open(image_path, "rb") as img:
                    response = requests.post(url,
                        data={"chat_id": CHAT_ID, "caption": message},
                        files={"photo": img}, timeout=15)
                if response.status_code == 200:
                    print("✅ TELEGRAM: 圖片通知發送成功")
                else:
                    print(f"❌ TELEGRAM: 發送失敗，狀態碼: {response.status_code}")
                    log_error("telegram:http",
                              f"❌ TELEGRAM | HTTP {response.status_code}: {_first_line(message)}")
            else:
                url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
                response = requests.post(url,
                    data={"chat_id": CHAT_ID, "text": message}, timeout=10)
                if response.status_code == 200:
                    print("✅ TELEGRAM: 文字通知發送成功")
                else:
                    print(f"❌ TELEGRAM: 發送失敗，狀態碼: {response.status_code}")
                    log_error("telegram:http",
                              f"❌ TELEGRAM | HTTP {response.status_code}: {_first_line(message)}")
            return response.status_code == 200
        except Exception as e:
            print(f"❌ TELEGRAM: 發送失敗 - {_redact(e)}")
            log_error("telegram:error",
                      f"❌ TELEGRAM | {type(e).__name__}: {_redact(e)} — {_first_line(message)}")
            return False

    # Send in background thread to avoid blocking
    thread = threading.Thread(target=send_async, daemon=True)
    telegram_thread_pool.append(thread)
    thread.start()


def _person_event(face_folder, name, kind, msg):
    """ENTER/EXIT 的 Telegram 出口（每人冷卻）。

    kind = 'ENTER' / 'EXIT'；msg = 要送的文字，None = 這次本來就不送（例如上班時間的 ENTER），
    但它仍是此人的最新狀態 —— 冷卻結束時要用最新狀態判斷要不要補送。
    冷卻外：照舊立即送。冷卻中：先扣住，冷卻結束時只送最後一筆，且只在它和上次通知的狀態不同時才送。
    """
    if cfg.PERSON_NOTIFY_COOLDOWN_SEC <= 0:
        if msg:
            send_telegram_notification(msg)
        return
    send_now = None
    with _person_notify_lock:
        now = time.time()
        st = _person_notify.setdefault(face_folder, {
            'sent_at': 0.0, 'sent_kind': None, 'held': None, 'held_count': 0, 'timer': None})
        if now - st['sent_at'] >= cfg.PERSON_NOTIFY_COOLDOWN_SEC:
            if msg:
                st['sent_at'], st['sent_kind'] = now, kind
                send_now = msg
        else:
            st['held'] = (kind, msg, name)
            st['held_count'] += 1
            if st['timer'] is None:
                delay = max(0.1, st['sent_at'] + cfg.PERSON_NOTIFY_COOLDOWN_SEC - now)
                st['timer'] = threading.Timer(delay, _flush_person_event, args=(face_folder,))
                st['timer'].daemon = True
                st['timer'].start()
            if msg:
                elog(f"🔕 NOTIFY | {name} | {kind} Telegram held "
                     f"(cooldown {cfg.PERSON_NOTIFY_COOLDOWN_SEC}s after the {st['sent_kind']} message)")
    if send_now:
        send_telegram_notification(send_now)


def _flush_person_event(face_folder):
    """冷卻結束：扣住的最後一筆若和上次通知的狀態不同 → 補送（附註合併筆數）。"""
    send = None
    with _person_notify_lock:
        st = _person_notify.get(face_folder)
        if not st:
            return
        held, n = st['held'], st['held_count']
        st['held'], st['held_count'], st['timer'] = None, 0, None
        if not held:
            return
        kind, msg, name = held
        if msg and kind != st['sent_kind']:
            st['sent_at'], st['sent_kind'] = time.time(), kind
            send = msg + f"\n🔕 冷卻期間合併 {n} 筆進出紀錄，此為最後狀態"
    if send:
        send_telegram_notification(send)
        elog(f"🔔 NOTIFY | {name} | held {kind} sent after cooldown ({n} ENTER/EXIT merged)")
    else:
        elog(f"🔕 NOTIFY | {name} | {n} ENTER/EXIT merged during cooldown, "
             f"final {kind} = nothing new to send")


def _do_notify_unknown_left(cam_id):
    """Send notification when a previously-alerted unknown person has left the room."""
    ts = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    cam_label = CAM_LABELS.get(cam_id, str(cam_id))
    msg = (f"✅ 不明人士已離開\n"
           f"📷 攝影機: {cam_label}\n"
           f"🕐 {ts}\n"
           f"📍 IoT Lab")
    send_telegram_notification(msg)
    print(f"✅ UNKNOWN LEFT: cam{cam_id} — ไม่มีบุคคลนิรนามในห้องอีกต่อไป")


def _do_notify_enter(name, face_folder, cam_id=1):
    """cam_id = 觸發 ENTER 的鏡頭（寫進 room_events.cam_id；0 = yolo/全景）。"""
    # Debounce: skip Telegram if notified recently for same person
    with _enter_notify_lock:
        last = _last_enter_notify.get(face_folder, 0)
        # 每人冷卻開著時不用這個 60 秒防抖：它會直接丟掉 ENTER，冷卻結束時就補送不到「人其實在室內」的最後狀態
        if cfg.PERSON_NOTIFY_COOLDOWN_SEC <= 0 and time.time() - last < ENTER_NOTIFY_COOLDOWN:
            log_room_event("ENTER", name, face_folder, cam_id)
            print(f"🚪 ENTER logged: {name} (Telegram skipped — cooldown)")
            return
        _last_enter_notify[face_folder] = time.time()

    ts  = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    now_str = datetime.now().strftime("%H:%M")

    # Check authorization status — only with ENFORCE_ACCESS_WINDOWS (2026-11-06). The old by-value import of
    # access_rules_cache was always [] → everyone was authorized; that stays so until the DB windows are right.
    rule = next(
        (r for r in rules.access_rules_cache if r.get("face_folder") == face_folder),
        None,
    ) if cfg.ENFORCE_ACCESS_WINDOWS else None
    is_active = rule.get("is_active", True) if rule else True
    start = rule.get("access_start", "00:00") if rule else "00:00"
    end   = rule.get("access_end",   "23:59") if rule else "23:59"
    authorized = is_active and (start <= now_str <= end)
    in_business_hours = ACTIVE_START <= now_str <= ACTIVE_END

    # Case 1: Authorized entry during work hours → no Telegram (dashboard only), unless NOTIFY_ENTER_IN_WORK_HOURS
    if authorized and in_business_hours and getattr(cfg, "NOTIFY_ENTER_IN_WORK_HOURS", False):
        msg = f"✅ {name} 進入實驗室\n🕐 {ts}\n📍 IoT Lab"
        _person_event(face_folder, name, "ENTER", msg)
        log_room_event("ENTER", name, face_folder, cam_id)
        print(f"🚪 ENTER logged: {name}")
        return
    if authorized and in_business_hours:
        log_room_event("ENTER", name, face_folder, cam_id)
        print(f"🚪 ENTER logged: {name} (Telegram skipped — work hours)")
        _person_event(face_folder, name, "ENTER", None)
        return

    # Case 2: Authorized but outside work hours → notify after-hours
    if authorized and not in_business_hours:
        icon = "⚠️"
        status_tag = " (非上班時間)"
    # Case 3: Unauthorized (person deactivated or wrong time slot)
    else:
        icon = "🚨"
        status_tag = " (未授權進入)"

    msg = f"{icon} {name} 進入實驗室{status_tag}\n🕐 {ts}\n📍 IoT Lab"
    _person_event(face_folder, name, "ENTER", msg)
    log_room_event("ENTER", name, face_folder, cam_id)
    print(f"🚪 ENTER logged: {name}")


def _do_notify_exit(name, face_folder, duration_sec, cam_id=3):
    """cam_id = 最後看到此人的鏡頭（寫進 room_events.cam_id；0 = yolo/全景）。"""
    ts   = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
    mins = int(duration_sec // 60)
    msg  = (f"🚶 {name} 離開實驗室\n"
            f"🕐 {ts}\n"
            f"⏱ 停留 {mins} 分鐘\n"
            f"📍 IoT Lab")
    _person_event(face_folder, name, "EXIT", msg)
    log_room_event("EXIT", name, face_folder, cam_id)
    print(f"🚪 EXIT logged: {name} (duration {mins} min)")