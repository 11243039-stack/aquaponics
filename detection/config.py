import os
from dotenv import load_dotenv
load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
CHAT_ID        = os.getenv("CHAT_ID", "")

# ── Cooldown ──
COOLDOWN_SECONDS = 10

# ── Confidence Threshold ──
MIN_CONFIDENCE = 0.70

# ── เวลาทำงาน 08:00 - 17:00 ──
ACTIVE_START = "08:00"
ACTIVE_END   = "17:00"

# ── จำนวนคน ──
MIN_PERSON_COUNT = 1

# ── Log ──
ENABLE_LOG = True
LOG_FILE = "detection_log.txt"

# ── IoU Tracking ──────────────────────────────────────────────────
IOU_THRESHOLD       = 0.25  # primary: IoU threshold for cross-frame matching
CENTER_DIST_LIMIT   = 0.20  # fallback: max center movement as fraction of frame width

# ── Motion Detection (gate YOLO when nothing moves) ────────────────
MOTION_PIXEL_THRESHOLD = 1000   # pixel change count = motion (≈0.33% of 640×480)
MOTION_FORCED_INTERVAL = 30     # force inference every 30s regardless of motion

# ── Cameras ────────────────────────────────────────────────────────
SURV_IDS = [1, 2, 3]

# ── Cameras that skip face recognition (e.g. exit cam sees only legs) ──
CAM_NO_FACE_RECOGNITION = set()  # Enable face rec on all cameras (was {2} for cam2/室內)

# ── Per-camera face-buffer size ────────────────────────────────────
SURV_TRACK_BUFFER_SIZES = {1: 3, 2: 5, 3: 2}  # cam1 backup=more buffer, cam2 no face rec, cam3 smaller buffer

# ── Detect / face-rec rate limits ──────────────────────────────────
SURV_DETECT_INTERVAL   = 0.5  # sec: surv detect loop interval
SURV_FACE_INTERVALS    = {1: 1.0, 2: 1.0, 3: 1.0}  # sec: face rec rate limit per cam
BEST_FRAME_BUFFER_SIZE = 5

# ── Track buffer: per track_id keep N recent face crops + identity ──
TRACK_BUFFER_SIZE     = 2          # max crops per track
TRACK_CLEANUP_TIMEOUT = 5.0        # seconds without sighting → remove track
# ── Group B (2026-10-25): one flag per fix, False = log-only (writes "🧪 Bx" lines to detailed_log.txt
#    showing where the new logic would decide differently; the decision itself stays the old one) ──
FRESH_TRACK_IDS       = False      # B1 cam 2-4 tracker: True = track ids never repeat, a motion-skipped cycle keeps tracks,
                                   #    a track (and its cached identity) is dropped only after TRACK_MAX_MISSES YOLO runs
                                   #    without it → a new person can no longer inherit the previous person's identity
TRACK_MAX_MISSES      = 2          # B1: YOLO runs in a row (~0.5 s each) a track may be missed before it is gone
YOLO_SIGHTING_CURRENT_ONLY = False # B2 攝影機 1: True = feed update_sighting only for tracks in the current frame
MULTI_PERSON_SIGHTINGS     = False # B3 cam 2-4: True = every identified person in the frame reaches update_sighting,
                                   #    each with the zone flags of their own box (False = only the last one, first box)
UNKNOWN_DEFER_SEC     = 8          # wait N sec before sending "unknown" alert (CAM1 entrance door)

# ── Minimum face crop size (pixels) per camera — skip tiny faces (far away) ──
# Only process face recognition if crop width >= this threshold
MIN_FACE_CROP_WIDTH = {1: 80}  # cam1 (entrance): ignore faces smaller than 80px wide

# ── Tuning log (ทดสอบ/ปรับมุมกล้อง — log-only ไม่มีผลกับการตรวจจับ) ───
# เขียนรายละเอียดการตรวจจับทุกกล้องไป detection/tuning_log.txt
TUNING_LOG              = True
TUNING_LOG_KEEP_DAYS    = 3     # จำนวนไฟล์ลงวันที่ที่เก็บ (หมุนรายวัน)

# ── Capture file retention ─────────────────────────────────────────
CAPTURE_CAM2_KEEP_HOURS  = 24   # cam2 frames (saved every ~3s — high volume)
CAPTURE_DETECT_KEEP_DAYS = 7    # YOLO detection captures
CAPTURE_UNKNOWN_MAX      = 200  # max unknown-person captures to keep
CAPTURE_EVENT_KEEP_DAYS  = 30   # ENTER/EXIT event captures (entry_* / exit_*) — เดิมไม่เคยลบ