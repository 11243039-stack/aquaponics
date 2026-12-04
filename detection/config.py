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
# Logical ids of the surveillance cameras (web tile = logical + 1). 4 = 攝影機 5 (2026-11-14): mounted high in the
# recess left of the door (seen walking in), looking down over the whole room; role 'cam4' in camera_calibration.json.
# Its people go to the live ENTER/EXIT rules / door shadow only through access_control/config.py CAM5_LIVE_SIGHTINGS /
# SHADOW_CAM5_INSIDE (both log-only for now); a camera that is not calibrated / not plugged in stays offline.
SURV_IDS = [1, 2, 3, 4]
# 攝影機設定 page /cameras (2026-12-04, camera_map.py): a logged-in user picks which plugged-in camera sits at which
# position; the file is written with backup + read-back, app.py uses it after a restart (door shut). False = page off.
CAMERA_WEB_REMAP = True

# ── Web view only (2026-11-02): person boxes on the 攝影機 2/3/4 streams, like 攝影機 1 ──
# Drawn on a separate copy for /video_feed/<id>; detection, event captures and face enrollment keep the
# raw frame. Boxes = the last YOLO run of surv_detect_loop; a name only when the door shadow read the face.
SURV_DRAW_BOXES  = True
SURV_BOX_MAX_AGE = 35   # sec: a motion-skipped (still) scene keeps the last run's boxes up to the forced run (30 s)

# ── Cameras that skip face recognition (e.g. exit cam sees only legs) ──
CAM_NO_FACE_RECOGNITION = set()  # Enable face rec on all cameras (was {2} for cam2/室內)

# ── Per-camera face-buffer size ────────────────────────────────────
SURV_TRACK_BUFFER_SIZES = {1: 3, 2: 5, 3: 2, 4: 3}  # cam1 backup=more buffer, cam2 no face rec, cam3 smaller buffer

# ── Detect / face-rec rate limits ──────────────────────────────────
SURV_DETECT_INTERVAL   = 0.5  # sec: surv detect loop interval
SURV_FACE_INTERVALS    = {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}  # sec: face rec rate limit per cam
BEST_FRAME_BUFFER_SIZE = 5

# ── Track buffer: per track_id keep N recent face crops + identity ──
TRACK_BUFFER_SIZE     = 2          # max crops per track
TRACK_CLEANUP_TIMEOUT = 5.0        # seconds without sighting → remove track
# ── Group B (2026-10-25): one flag per fix, False = log-only (writes "🧪 Bx" lines to detailed_log.txt
#    showing where the new logic would decide differently; the decision itself stays the old one) ──
FRESH_TRACK_IDS       = True       # ENFORCED 2026-12-03 16:28 (user OK; G1 enforced since 11-13 covers the old blocker). B1 cam 2-4 tracker: True = track ids never repeat, a motion-skipped cycle keeps tracks,
                                   #    a track (and its cached identity) is dropped only after TRACK_MAX_MISSES YOLO runs
                                   #    without it → a new person can no longer inherit the previous person's identity
TRACK_MAX_MISSES      = 2          # B1: YOLO runs in a row (~0.5 s each) a track may be missed before it is gone
YOLO_SIGHTING_CURRENT_ONLY = True  # B2 攝影機 1: True = feed update_sighting only for tracks in the current frame
                                   #    (enforced 2026-11-05: 96 log-only "🧪 B2" lines 10-27..11-05; a stale track
                                   #    lives ≤ ~5 s while someone is in view, but after an empty room it re-sighted
                                   #    the previous person — hours old — the moment anyone appeared)
MULTI_PERSON_SIGHTINGS     = False # B3 cam 2-4: True = every identified person in the frame reaches update_sighting,
                                   #    each with the zone flags of their own box (False = only the last one, first box)
UNKNOWN_DEFER_SEC     = 8          # wait N sec before sending "unknown" alert (CAM1 entrance door)

# ── Minimum face crop size (pixels) per camera — skip tiny faces (far away) ──
# Only process face recognition if crop width >= this threshold
MIN_FACE_CROP_WIDTH = {1: 80}  # cam1 (entrance): ignore faces smaller than 80px wide

# ── 攝影機 2/3/4 face crop (2026-11-10, user OK "ซ่อมข้อ 1"; LOG-ONLY) ──
# The live crop is the top 30 % of the person box, cut from the best-buffered frame with the CURRENT frame's boxes:
# for anyone close to the camera that is the forehead only, and the frame may not match the box. Offline on the
# 10-30 captures: 3 of 52 boxes gave a face (0 accepted) vs 36 (18 accepted, all right) with the door shadow's crop.
# 11-10: live 攝影機 2/3/4 identified nobody; the shadow accepted 30 reads there.
# True = the shadow's crop (door_vision.wide_crop: top of the box down to min(h, 1.2 × w), 10 % side margin) on the
# current frame. False = old crop; every live attempt also reads the wide crop quietly and logs the difference
# (CROP lines in tuning_log.txt + a `🧪 CROP` summary per camera in detailed_log.txt every CROP_COMPARE_SUMMARY_SEC).
# Before True: more 攝影機 3 reads = more `cam2 solo` ENTERs of corridor passers-by — check the 攝影機 3 numbers and
# the door gate G2 (AGENTS.md §5) first.
SURV_WIDE_FACE_CROP      = True    # ENFORCED 2026-12-04 (user OK, G2 on the same day). Log-only 11-27..12-04: live
                                   # identifications top-30% → wide: 攝影機2 42→92, 攝影機3 7→174, 攝影機4 41→139,
                                   # 攝影機5 33→73; different person 2 of 3,641 reads (both: top-30% used a stale frame).
                                   # False = old top-30% crop again (with the CROP comparison lines).
CROP_COMPARE_SUMMARY_SEC = 3600

# ── High-resolution capture (2026-12-03, user asked: 攝影機 2–5 Full HD, 攝影機 1 HD) ──
# The cameras deliver 640×480 as a scaled CENTRE CROP of the sensor, so faces were ~2.25× (A4tech) / ~1.74× (C270)
# smaller than the camera can give (median live face 29–34 px). Load test 2026-12-03 19:08, app.py stopped: all 5 at
# these sizes for 60 s → 0 read failures, slowest read 35 ms, 0.6 CPU cores.
# Every frame is cut to HIRES_VIEW (= exactly the old 640×480 field of view, measured with ORB that day) and resized to
# 640×480, and THAT frame feeds everything as before (YOLO, motion gate, tracker, zones, door monitor, web, event
# captures) — same geometry, same pixel thresholds. Only face reads differ:
#   "off" = cameras opened at 640×480, exactly the old code path.
#   "log" = high-res capture; decisions still use the 640×480 face crops; every live face read and every shadow read
#           is repeated quietly on the high-res crop → HIRES lines in tuning_log.txt / door_shadow_log.txt + an hourly
#           `🧪 HIRES` summary (detailed_log.txt) "640 identified a, HD identified b, different person d".
#   "on"  = face crops come from the high-res frame (box coordinates mapped). Shadow face sizes (near-door 55 px,
#           guest 40 px, ENTER B 28 px …) are reported in 640×480-equivalent px, so those rules keep their meaning.
# A camera that does not return the asked size is used as it comes (resized to 640×480) and logged once.
HIRES_CAPTURE = "log"
HIRES_SIZE    = {'yolo': (1280, 960), 1: (1920, 1080), 2: (1920, 1080), 3: (1920, 1080), 4: (1920, 1080)}
HIRES_VIEW    = {'yolo': (80, 60, 1115, 836),          # x, y, w, h inside HIRES_SIZE (C270: ×1.742)
                 1: (240, 0, 1440, 1080), 2: (240, 0, 1440, 1080),   # A4tech: 4:3 centre, full height (×2.25)
                 3: (240, 0, 1440, 1080), 4: (240, 0, 1440, 1080)}
HIRES_SUMMARY_SEC = 3600

# ── 🧪 Several face reads of one track judged together (2026-12-03, user asked; detection/face_pool.py) ──
# One blurry / small read alone often says "unknown", and one odd frame can name the wrong member. Each track keeps the
# embeddings of its reads; their weighted mean (clear, large, frontal faces weigh more) is judged by the same rule as
# one read. "log" = nothing changes, the logs compare one read vs pooled (tuning_log POOL / POOLEND lines, hourly
# `🧪 POOL` summary in detailed_log.txt); "off" = no pooling. No "on" yet: the numbers come first.
FACE_POOL              = "log"
FACE_POOL_IDLE_SEC     = 20     # a track with no face read for N s is closed (its tally is counted)
FACE_POOL_MAX          = 10     # the newest N embeddings of a track are averaged
FACE_POOL_SPLIT_SIM    = 0.30   # cosine < N to the track's mean = far: one far read is set aside, two alike in a row
                                # = another person → new pool, never averaged. Measured 2026-12-03 on 450 captures:
                                # same person ≥ 0.36 in 99 % (one face < 50 px), different people ≤ 0.25 in 99 %
FACE_POOL_FULL_FACE_PX = 60     # a face this wide (640×480 px) counts fully; smaller ones count less (min 0.2)
FACE_POOL_SUMMARY_SEC  = 3600

# ── Tuning log (ทดสอบ/ปรับมุมกล้อง — log-only ไม่มีผลกับการตรวจจับ) ───
# เขียนรายละเอียดการตรวจจับทุกกล้องไป detection/tuning_log.txt
TUNING_LOG              = True
TUNING_LOG_KEEP_DAYS    = 3     # จำนวนไฟล์ลงวันที่ที่เก็บ (หมุนรายวัน)

# ── Door shadow (2026-10-30) — LOG-ONLY vision for access_control/door_logic.py (detection/door_vision.py) ──
# Door monitor: 攝影機 2/3 hang on the door leaf, so when the door opens BOTH views swing away from their
# "door closed" reference at the same time. Shadow reader: its own face reads with a wider crop (the live
# top-30 % head crop cuts close-up faces in half), head pose and face size, and its own tracker whose ids
# never repeat. False = none of it runs (no threads, no extra model).
DOOR_SHADOW              = True
DOOR_CAMS                = (1, 2)   # logical ids on the door leaf (攝影機 2 looks in, 攝影機 3 looks out)
DOOR_SAMPLE_HZ           = 4        # door monitor samples per second
DOOR_NCC_MATCH           = 0.60     # similarity to the closed-door reference ≥ this = "match"
DOOR_NCC_MISMATCH        = 0.50     # ≤ this (with enough background visible) = "mismatch"
                                    # (real openings 2026-10-30: 攝影機 3 ≈ 0.0, 攝影機 2 0.33–0.40; lab lights
                                    #  off: 攝影機 2 0.16, 攝影機 3 0.70–0.91)
DOOR_MIN_VISIBLE         = 0.25     # fraction of the frame not covered by people needed to judge
DOOR_OPEN_SAMPLES        = 2        # consecutive samples with every door cam swung away → OPEN
DOOR_CLOSE_SAMPLES       = 3        # consecutive samples with one view back → CLOSED
DOOR_RELEARN_SEC         = 30       # one cam off while the other matches + stable view → re-learn its reference
DOOR_RELEARN_BOTH_SEC    = 60       # both cams off, door shut, views still → re-learn both (lights switched)
DOOR_STUCK_OPEN_SEC      = 600      # "open" this long with both views stable → references assumed stale
DOOR_DEBUG_KEEP_DAYS     = 3        # detection/door_debug/ snapshots at each door change
GUEST_PHOTO_KEEP_DAYS    = 30       # detection/guest_captures/ photos of GUEST lines (like entry_/exit_ captures)
SHADOW_READ_INTERVAL     = 0.8      # sec between face reads of the same shadow track …
SHADOW_READ_INTERVAL_KNOWN = 4.0    # … once it was read as the same member twice (unless it walks toward 攝影機 2)
SHADOW_READ_INTERVAL_NOFACE = 2.0   # … after 5 reads in a row found no face (back of the head)
SHADOW_MAX_READS_PER_FRAME = 3      # largest boxes first
SHADOW_MIN_BOX_H         = 0.15     # skip person boxes shorter than this fraction of the frame
SHADOW_NEAR_FACE_W       = 55       # 攝影機 2 read counts as "near the door": face ≥ N px wide (box height
                                    #   is no use: 32 % of all 攝影機 2 boxes are ≥ 80 % tall — people across the room)
                                    #   AND frontal (access_control/config.py SHADOW_CAM2_MAX_*, user rule 2026-10-31)
SHADOW_COUNT_CAMS        = (1, 4)   # COUNT lines (people in view + where) for these logical ids: 攝影機 2, 攝影機 5
                                    #   (攝影機 5 sees the whole room from above → its count is the room headcount)
SHADOW_CAM5_READ         = True     # the shadow reader also tracks / reads faces at 攝影機 5 (names on its web boxes,
                                    #   READ / TRACK / COUNT lines). Decisions only with SHADOW_CAM5_INSIDE
                                    #   (access_control/config.py). False = 攝影機 5 is not given to the shadow at all
SHADOW_COUNT_STABLE_SEC  = 2.0      # a new number must hold this long before it is written (no YOLO flicker)
SHADOW_COUNT_HEARTBEAT_SEC = 300    # rewrite the COUNT line every N s while someone is in view
SHADOW_PRESENCE_EVERY    = 20       # sec between "still in frame" notes per identified 攝影機 1 track
SHADOW_ORT_THREADS       = 2        # onnxruntime threads for the shadow reader's own face model

# ── Capture file retention ─────────────────────────────────────────
CAPTURE_CAM2_KEEP_HOURS  = 24   # cam2 frames (saved every ~3s — high volume)
CAPTURE_DETECT_KEEP_DAYS = 7    # YOLO detection captures
CAPTURE_UNKNOWN_MAX      = 200  # max unknown-person captures to keep
CAPTURE_EVENT_KEEP_DAYS  = 30   # ENTER/EXIT event captures (entry_* / exit_*) — เดิมไม่เคยลบ