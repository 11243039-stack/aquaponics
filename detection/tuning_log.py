"""🎛 Tuning log — ไฟล์แยกสำหรับทดสอบปรับมุมกล้อง/ความชัด/พารามิเตอร์ detection+face-rec

เขียนเฉพาะไฟล์ (ไม่ print เว้นแต่ตั้ง ECHO_CONSOLE) ไปที่ detection/tuning_log.txt
หมุนไฟล์รายวัน (midnight) เก็บย้อนหลัง TUNING_LOG_KEEP_DAYS วัน (logging ลบไฟล์เก่าเอง)
เปิด/ปิดทั้งระบบด้วย TUNING_LOG ใน detection/config.py
Log-only 100% — ไม่มีโค้ดอ่านค่าจากโมดูลนี้กลับมา ปิดได้ทุกเมื่อไม่มีผลกับการตรวจจับ

รูปแบบแต่ละบรรทัดให้อ่านง่าย:
  <เวลา> | กล้องเว็บ <N> = <logical>(<บทบาท>) อินเด็กซ์ <M> | <ชื่อเหตุการณ์(รหัส)> | <รายละเอียด>
  ตัวอย่าง: 2026-10-25 14:10:01 | กล้องเว็บ 3 = cam2(室內) อินเด็กซ์ 3 | ตรวจพบ(DET) | ...

หัวของวันละหนึ่งครั้ง เขียนตาราง mapping กล้องจาก camera_calibration.json:
  กล้องเว็บที่เท่าไหร่ = logical id อะไร บทบาทว่าอะไร อินเด็กซ์กายภาพ/อุปกรณ์ตัวไหน
"""
import logging
import os
import threading
import time
from logging.handlers import TimedRotatingFileHandler

from . import config as cfg

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tuning_log.txt")

_logger = logging.getLogger("aquaponics_tuning")
_logger.setLevel(logging.DEBUG)
_logger.propagate = False

if not _logger.handlers and cfg.TUNING_LOG:
    _fh = TimedRotatingFileHandler(
        FILE, encoding="utf-8",
        when="midnight",                       # หมุน 00:00 รายวัน
        backupCount=cfg.TUNING_LOG_KEEP_DAYS,  # เก็บไฟล์เก่า N วัน
        utc=False,
    )
    _fh.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_fh)

# สคริปต์ทดสอบแยก (tuning_test.py) ตั้ง True เพื่อพิมพ์ทุกบรรทัดขึ้น console ด้วย
ECHO_CONSOLE = False

# ── แผนที่กล้อง: หน้าเว็บ ↔ logical id (ตาม AGENTS.md §3 กล้องเว็บโยก 1 จาก logical) ──
# เว็บกล้อง 1 = yolo(全景), 2 = cam1(入口), 3 = cam2(室內), 4 = cam3(出口), 5 = cam4(室內高處, 2026-11-14)
WEB_TILE = {'yolo': 1, 1: 2, 2: 3, 3: 4, 4: 5}
ROLE_NAME = {'yolo': '全景/มุมกว้าง', 1: '入口/ประตูเข้า', 2: '室內/ห้องใน', 3: '出口/ประตูออก',
             4: '室內高處/มุมสูงทั้งห้อง'}
LOGICALS = ('yolo', 1, 2, 3, 4)

_cam_meta = None          # {logical: {web, role, index, device}}
_meta_lock = threading.Lock()
# อินเด็กซ์ที่ capture.py เปิดกล้องอยู่จริง (อัปเดตทุกครั้งที่เปิด/ต่อกล้องใหม่) — ใช้แทนค่าที่อ่านจาก
# camera_calibration.json ตอนเริ่มโปรแกรม เพราะเสียบสาย USB ใหม่แล้วอินเด็กซ์เปลี่ยนได้ระหว่างรัน
_opened_index = {}        # {logical: index}
_device_names = {}        # {index: device name} จากการ enumerate ครั้งล่าสุด
_last_mapping = [None]


def _resolve_cameras():
    """Resolve แผนที่กล้องจาก camera_calibration.json (แคชหนึ่งครั้งต่อ process พอสำหรับ log)
    สำเร็จ → {logical: {'web','role','index','device'}} ; ล้มเหลว → แผนที่โดยไม่มีอินเด็กซ์"""
    logicals = LOGICALS
    meta = {}
    index_by_role = {}
    device_name = {}
    try:
        from .camera_utils import get_calibrated_indices
        mapping, devices = get_calibrated_indices(auto_calibrate=False, backend='msmf')   # = what capture opens
        index_by_role = dict(mapping)
        for d in devices:
            device_name[d['index']] = d.get('name') or '—'
        _device_names.clear()
        _device_names.update(device_name)
    except Exception:
        pass   # enumerate เมาเทีย not available → log แบบไม่มีอินเด็กซ์ก็ยังใช้ได้
    for lg in logicals:
        idx = index_by_role.get(lg if lg == 'yolo' else f'cam{lg}')
        meta[lg] = {
            'web': WEB_TILE.get(lg, '?'),
            'role': ROLE_NAME.get(lg, '?'),
            'index': idx if idx is not None else 'ออฟไลน์',
            'device': device_name.get(idx, '—') if idx is not None else '—',
        }
    return meta


def _cam_prefix(cam):
    """คำนำหน้ากล้องแบบอ่านง่าย ตัวครอบบังคับคือระทุกไลน์ต้องเขียนถึงกัน log ทุกเฟรม"""
    global _cam_meta
    if _cam_meta is None:
        with _meta_lock:
            if _cam_meta is None:
                _cam_meta = _resolve_cameras()
    m = _cam_meta.get(cam, {})
    web = m.get('web', '?')
    role = m.get('role', str(cam))
    idx = _opened_index.get(cam)          # อินเด็กซ์ที่เปิดอยู่จริง (ถ้า capture แจ้งมาแล้ว)
    if idx is None:
        idx = m.get('index', '—')
    return f"กล้องเว็บ {web} = {cam}({role}) อินเด็กซ์ {idx}"


def note_camera_opened(cam, idx):
    """capture.py / detector.py เรียกหลังเปิดหรือต่อกล้องใหม่สำเร็จ.

    ทำให้คำนำหน้าทุกบรรทัดแสดงอินเด็กซ์ที่ใช้อยู่จริง และถ้าอินเด็กซ์เปลี่ยนจากเดิม
    จะเขียนบรรทัด INFO ไว้ — กรณี 2026-10-25 (เสียบสายสลับช่อง) จะเห็นทันทีใน log.
    Log-only: ห้ามโยนข้อผิดพลาดกลับไปหา capture loop.
    """
    try:
        with _meta_lock:
            prev = _opened_index.get(cam)
            _opened_index[cam] = idx
        if prev is not None and prev != idx:
            tlog(cam, 'INFO', f"กล้องถูกเปิดใหม่ที่อินเด็กซ์ {idx} (เดิม {prev}) "
                              f"อุปกรณ์={_device_names.get(idx, '—')} — ตรวจว่ายังเป็นกล้องตัวเดิมไหม")
    except Exception:
        pass


def note_mapping(mapping):
    """capture.refresh_camera_indices เรียกทุกครั้งที่อ่าน camera_calibration.json ใหม่.

    mapping = {'yolo': idx, 1: idx, 2: idx, 3: idx, 4: idx} (None = ออฟไลน์). เขียน INFO เมื่อเปลี่ยน
    จากครั้งก่อน และล้างแคชคำนำหน้าเพื่อให้ตาราง mapping บรรทัดถัดไปเป็นค่าใหม่.
    """
    global _cam_meta
    try:
        key = tuple((str(k), mapping.get(k)) for k in LOGICALS)
        prev = _last_mapping[0]
        _last_mapping[0] = key
        if prev is not None and prev != key:
            with _meta_lock:
                _cam_meta = None
            old = ", ".join(f"{k}={v}" for k, v in prev)
            new = ", ".join(f"{k}={v}" for k, v in key)
            tlog('yolo', 'INFO', f"แผนที่กล้องเปลี่ยน (อ่าน camera_calibration.json ใหม่): {old} → {new}")
    except Exception:
        pass


# ชื่อเหตุการณ์: รหัสสั้น(อังกฤษ) + คำอธิบาย(ไทย) — ค้นหาด้วยรหัสได้ อ่านด้วยไทยได้
EVENT_LABEL = {
    'DET': 'ตรวจพบ(DET)',
    'IDLE': 'ไม่เห็นคน(IDLE)',
    'ZONE': 'จุดตีหน้ากับโซน(ZONE)',
    'FACETRY': 'พยายามอ่านใบหน้า(FACETRY)',
    'FACERES': 'ผลอ่านราย track(FACERES)',
    'FACE': 'ค่าใบหน้า(FACE)',
    'REJECT': 'ไม่จำได้(REJECT)',
    'AMBIG': 'คลุมเครือ(AMBIG)',
    'RESULT': 'จำได้(RESULT)',
    'VOTE': 'โหวต(VOTE)',
    'CROP': 'เทียบวิธีตัดภาพ(CROP)',
    'TEST': 'ทดสอบ(TEST)',
    'INFO': 'ข้อมูล(INFO)',
}

_hdr_last_date = [None]
_hdr_lock = threading.Lock()


def write_header(check_daily=True):
    """เขียนหัวเซสชัน: ตาราง mapping + อธิบายค่าที่บันทึก (วันละครั้งพอ)"""
    now = time.strftime("%Y-%m-%d")
    if check_daily:
        with _hdr_lock:
            if _hdr_last_date[0] == now:
                return
            _hdr_last_date[0] = now

    meta = _resolve_cameras()
    lines = [
        "═" * 78,
        f"🎛  TUNING SESSION {time.strftime('%Y-%m-%d %H:%M:%S')} "
        f"(รันไม่ต้องเปิด app.py — ปิดโปรแกรมแล้วอ่านบันทึกได้)",
        "แผนที่กล้อง (จาก camera_calibration.json — หน้าเว็บ กล้องที่ N แถม 1 จาก logical id):",
    ]
    for lg in LOGICALS:
        m = meta.get(lg, {})
        lines.append(
            f"  กล้องเว็บ {m.get('web','?')} = logical '{lg}' ({m.get('role','?')})"
            f" → อินเด็กซ์ {m.get('index','—')} | อุปกรณ์: {m.get('device','—')}"
        )
    lines += [
        "",
        "ค่าที่ตรวจจับและบันทึกในไฟล์นี้:",
        "  ตรวจพบ(DET)   = จำนวนคน + กล่อง x1,y1–x2,y2 ขนาด + confidence + ความชัด(sharpness) + motion",
        "  จุดตีหน้า(ZONE) = ตำแหน่งเท้า (px) + อยู่โซนในแผนที่โซน/ออกหรือไม่ (ตรวจร่วมกับ calibrate_zone.py)",
        "  พยายามอ่านใบหน้า(FACETRY) = ขนาด crop ที่ส่งให้ใบหน้า (เล็กเกิน = เห็นไกล/มุมชำร่วม)",
        "  ค่าใบหน้า(FACE)   = det_score คุณภาพ, ขนาดหน้า, penalty, ระยะ best/2nd + ค่ายอม(threshold)",
        "  จำได้/ไม่จำได้(RESULT/REJECT/AMBIG) = ผลตัดสินสุดท้ายต่อข้อพยายาม",
        "  โหวต(VOTE)     = แล้วให้คะแนนโหวตเก็บระดับ force-accept ของกล้องประตูเข้า",
        "  เทียบวิธีตัดภาพ(CROP) = ผลอ่านจากภาพตัด 30% บน (ที่ใช้จริง) เทียบกับภาพตัดกว้าง (SURV_WIDE_FACE_CROP, log-only)",
        "  ไม่เห็นคน(IDLE) = เฟรมระดับ ไม่เจอกล่อง (เขียนยาว ๆ กันไฟล์บวม)",
        "═" * 78,
    ]
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    for ln in lines:
        _logger.debug(f"{ts} {ln}" if not ln.startswith("═") else ln)
        if ECHO_CONSOLE:
            try:
                print(ln)
            except Exception:
                pass


# {key: (state, last_written_time)} — กันบรรทัดซ้ำถี่ ๆ เหมือน dprint_on_change
_change_cache = {}
_cache_lock = threading.Lock()


def tlog(cam, event, msg):
    """เขียนหนึ่งบรรทัดเสมอ (ผู้เรียกรับผิดชอบอัตราเขียนของตัวเอง — บรรทัดที่จะซ้ำให้ใช้ tlog_change)"""
    if not cfg.TUNING_LOG:
        return
    if event != 'TEST':
        try:
            write_header()   # วันใหม่ → แนบตาราง mapping ไว้ให้ไฟล์อ่านลอยตัวได้ด้วยตัวเอง
        except Exception:
            pass
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    label = EVENT_LABEL.get(event, event)
    line = f"{ts} | {_cam_prefix(cam)} | {label} | {msg}"
    _logger.debug(line)
    if ECHO_CONSOLE:
        try:
            print(line)
        except Exception:
            pass


def tlog_change(key, state, cam, event, msg, heartbeat=0):
    """เขียนเฉพาะตอน state เปลี่ยน (หรือทุก heartbeat วินาทีถ้าไม่เปลี่ยน)"""
    now = time.time()
    with _cache_lock:
        prev = _change_cache.get(key)
        if (prev is not None and prev[0] == state
                and (heartbeat <= 0 or now - prev[1] < heartbeat)):
            return
        _change_cache[key] = (state, now)
        if len(_change_cache) > 512:
            _change_cache.clear()
            _change_cache[key] = (state, now)
    tlog(cam, event, msg)
