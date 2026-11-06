# ── Unified Access Control ─────────────────────────────────────
ENTRY_WINDOW_SEC       = 12   # sighting must be < N sec old to count for ENTER (solo rules + cam1+cam2 cross)
CAM2_SOLO_CONFIDENCE   = 0.55 # min confidence for ANY solo ENTER (cam1 solo / cam2 solo / yolo solo); cross has no conf test
PRESENCE_WINDOW_SEC    = 30   # person must be seen within N sec → still inside
EXIT_WINDOW_SEC        = 8    # cam3 "recent" window — only used in log signatures, not in any decision
EXIT_CONFIRM_DELAY_SEC = 15   # wait N sec for presence to clear before logging EXIT
EXIT_MAX_WAIT_SEC      = 30   # NOTE: practically unreachable — the EXIT_CONFIRM (15 s) branch resolves exit_pending first
UNKNOWN_COOLDOWN_SEC   = 300  # min sec (5 min) between unknown-person alerts per camera

# ── Occupancy ──────────────────────────────────────────────────────
STALE_OCCUPANT_SEC = 300  # ถ้าคนไม่ถูก detect นานเกินนี้ → ถือว่าออกไปแล้ว (safety net)
# 2026-11-05 (problem 3, "desk-stuck"): the stale check skips anyone whose last camera is 攝影機 1 (desk), and
# it used to skip them FOREVER — someone who left while 攝影機 1 was the last camera to see them stayed "inside"
# (6 times 10-27..11-05, up to 30 h; on 11-05 a 30-h std2 ghost showed up on the web next to a guest).
# N > 0 = the desk exception ends after N s with no camera seeing them → EXIT like any stale one (DB row +
# system_events.log, no Telegram); same 60 min as the door shadow's EXIT T. 0 = old behaviour (never).
DESK_STALE_SEC = 3600

# ── Multi-frame voting: force-accept if face rec can't decide but keeps seeing same candidate ──
SURV_VOTE_CAMS        = set()       # which cameras use voting (CAM1 entrance = ambiguous-prone)
SURV_VOTE_THRESHOLD   = {1: 8}      # N consistent frames → force accept (cam1=8)

# ── Voting: cam2 / cam3 (and cam1 when CAM1_SEEN_AS_DOOR=False) pass through _cast_vote ──
VOTE_REQUIRED      = 1    # single recognition enough (face rec already has quality gates) → voting is a no-op
VOTE_WINDOW_SEC    = 12   # votes older than this are discarded

# ── Notifications ──────────────────────────────────────────────────
ENTER_NOTIFY_COOLDOWN = 60  # seconds between Telegram ENTER alerts per person
MIN_STAY_SEC          = 30  # never allow EXIT within N sec of entering
# 2026-10-27: at most one ENTER/EXIT Telegram per person per N sec. The first one goes out at once; ENTER/EXITs during
# the cooldown are held, and when it ends only the final one is sent — and only if it differs from the last message
# (a 30-s ENTER/EXIT flap no longer sends one message per EXIT). DB rows / system_events.log are unchanged.
# 0 = off (old behaviour: every EXIT and every non-work-hours ENTER is sent).
PERSON_NOTIFY_COOLDOWN_SEC = 600

# ── Phase flags (safe rollout, see AGENTS.md §11) ──
# ZONE_ENFORCE / PENDING_ENTER: NOT IMPLEMENTED — only printed in logs; changing them has NO effect.
ZONE_ENFORCE   = False  # Phase 1b (drop walkway frames): not implemented — placeholder, no effect
EXIT_NEW_LOGIC = True   # Phase 2: door / exit-zone EXIT paths (state_machine.py) — the only live phase flag
PENDING_ENTER  = False  # Phase 3 (PENDING ENTER): not implemented — placeholder, no effect
# B4 (2026-10-25): cam1_solo is blocked for ENTRY_WINDOW_SEC after an unidentified track at cam1.
# False (log-only) = any unidentified track blocks, incl. the entrant's own first frames;
# True = only a track still unidentified after UNKNOWN_DEFER_SEC (a real stranger) blocks.
CAM1_BLOCK_PERSISTENT_UNKNOWN_ONLY = False

# ── Live door gate (2026-11-06, access_control/door_gate.py) ──
# The live rules ask the door monitor (detection/door_vision.py) whether the door really opened. Replay 10-31..11-05:
# of 145 live EXITs only 33 had a door opening ≤ 120 s before, of 106 "cam2 solo" ENTERs only 19 had one within ±60 s
# — the rest were people sitting unseen for 30 s (EXIT) and people in the corridor outside (ENTER).
# False = log-only: every live EXIT and every gated ENTER gets a "🚧 GATE | name | …" line in system_events.log
# (ok / would hold / not checked), and a "would hold" is followed until it is clear what enforcing would have done
# ("… then: …"). The gate needs a healthy door monitor since the reference time, else the old rule decides.
LIVE_EXIT_NEEDS_DOOR  = False  # G1: an EXIT (door / exit-zone / absence paths, stale cleanup) only after a door opening
                               #     since the last INSIDE sighting (攝影機 2 / 4 / 1); stale cleanup without one waits
                               #     LIVE_GATE_NO_DOOR_STALE_SEC unseen (silent EXIT, like the desk timeout)
LIVE_ENTER_NEEDS_DOOR = False  # G2: an ENTER resting on 攝影機 3 alone (cam2 solo, cam1+cam2 cross) only with a door
                               #     opening at / after that read; cam1 solo (攝影機 2) and yolo solo are inside cameras
LIVE_GATE_TOL_SEC     = 5      # slack between sighting times (stamped after face-rec) and door samples
LIVE_GATE_NO_DOOR_STALE_SEC = 3600  # G1: no door opening → "left" only after N s with no camera seeing them
LIVE_GATE_FOLLOW_SEC  = 60     # G2: an ENTER hold ends ("no ENTER") once 攝影機 3 has not seen them for N s

# ── Names (2026-11-06, user OK) ──
# detector.py / notifications.py imported access_rules_cache by value (fc52ca9 module split), so they always saw []:
# every name was the face folder (std2 instead of TT) and the per-person access windows were never checked.
SHOW_DISPLAY_NAMES     = True   # authorized_personnel.name on the web / Telegram / logs; False = folder names (old)
ENFORCE_ACCESS_WINDOWS = False  # access_start–access_end + is_active → "unauthorized" + 🚨 Telegram. False = everyone
                                # authorized (as before, a 🧪 line says who would not be): the DB windows are not right
                                # yet (std2 08:00–17:00 would be flagged every evening)

CAM_LABELS = {1: "入口", 2: "室內", 3: "出口", 'yolo': "全景"}

# ── Door-zone substitutes (cameras that can't use zones.json polygons) ──
# cam1 (入口) ส่องระดับเอวขึ้นไป — ไม่เห็นพื้น จึงใช้ foot-point polygon ไม่ได้
# (foot-point กลายเป็น "ขอบล่างของตัวที่ถูกตัด" ซึ่งลอยตามระยะห่างจากกล้อง)
# แต่ FOV ของ cam1 มองเฉพาะช่องประตู → จำหน้าสำเร็จที่ cam1 = อยู่ที่ประตูเสมอ
# True  = sighting ที่ cam1 mark last_door_seen ทันที (แทน polygon)
# False = กลับไปใช้ polygon ของ zones.json ตามเดิม
CAM1_SEEN_AS_DOOR = True

# ── CAM4 proxy (2026-10-30) ──
# Old rule in detector.py: 攝影機 4 (logical 3) sees a body whose face it cannot read → mark the insiders that
# other cameras have not seen longest as exit_pending. 攝影機 4 now hangs INSIDE facing the door, so it sees
# guests and people's backs all day → that would push real insiders toward EXIT.
# False = skip it (a 🧪 line in detailed_log.txt says who it would have marked); True = old behaviour.
CAM4_EXIT_PROXY = False

# ── Door shadow (2026-10-30) — LOG-ONLY decider access_control/door_logic.py, see AGENTS.md §11 ──
# Writes detection/door_shadow_log.txt only; never changes person_state, the DB or Telegram.
SHADOW_LOG_KEEP_DAYS       = 14     # daily files kept (one week of shadow run + margin)
SHADOW_ENTER_SEQ_SEC       = 15     # ENTER A: 攝影機 3 read, then 攝影機 4 read of the same person within N s
SHADOW_ORDER_TOLERANCE_SEC = 3      # reads come from different threads → allow this much out-of-order
SHADOW_EPISODE_GRACE_SEC   = 10     # ENTER B / counting: door episode = open … close + N s
SHADOW_EPISODE_SUMMARY_SEC = 20     # write the EPISODE line N s after the door closed
SHADOW_FRONTAL_MAX_YAW     = 35     # ENTER B "frontal": |yaw| and |pitch| (degrees, InsightFace 3D pose)
SHADOW_FRONTAL_MAX_PITCH   = 35
SHADOW_FRONTAL_MIN_FACE    = 28     # ENTER B "clear": face width in px (640×480 frames)
SHADOW_CAM3_MAX_YAW        = 35     # 攝影機 3 counts a read only if the person looks at it (user rule 2026-10-31):
SHADOW_CAM3_MAX_PITCH      = 35     #   |yaw| and |pitch| ≤ N degrees; side-on passers-by are logged and ignored
SHADOW_CAM2_MAX_YAW        = 35     # 攝影機 2 starts an exit check only for a close face (SHADOW_NEAR_FACE_W,
SHADOW_CAM2_MAX_PITCH      = 35     #   detection/config.py) that looks at it (user rule 2026-10-31); anyone else
                                    #   in its view is only tracked and counted (inside evidence, never an exit)
SHADOW_SETTLE_SEC          = 1.0    # door shut for N s → 攝影機 2/4 sightings prove "inside" (core principle)
SHADOW_ENTER_CONFIRM_GROWTH = 1.25  # PENDING ENTER confirmed while the door is open if the 攝影機 4 track grew ×N (walked in)
SHADOW_PENDING_AFTER_CLOSE_SEC = 20 # … otherwise needs an inside sighting within N s after the door shut, else NOENTER
SHADOW_PENDING_MAX_SEC     = 120    # … and never waits longer than N s (door propped open)
SHADOW_EXIT_DOOR_WINDOW_SEC = 15    # EXIT D: 攝影機 2 near-door read at most N s before the door opens
SHADOW_EXIT_CONFIRM_SEC    = 15     # EXIT D: not seen inside for N s after the door closed
SHADOW_DOOR_OPEN_MAX_SEC   = 60     # EXIT D: door propped open → stop waiting for "closed" after N s
# EXIT D 攝影機 3 check (2026-11-03, user OK): someone who just went out is right outside when the door shuts, so
# 攝影機 3 (door leaf, looks out) sees them; after an ENTER the corridor is empty. Logs 10-30..11-01: 7/7 exits yes,
# 0/6 entries. False = only written on the EXIT line ("would block"); True = no EXIT D without someone outside.
SHADOW_EXIT_NEEDS_CAM3     = False
SHADOW_CAM3_OUT_PRE_SEC    = 1.5    # … a 攝影機 3 person box from N s before the door counted as shut (its last frames)
SHADOW_CAM3_OUT_POST_SEC   = 5      # … up to N s after it (an entrant passed 攝影機 3 ≈ 3 s before the shut)
SHADOW_TIMEOUT_MIN         = 60     # EXIT T: no read/presence anywhere for N minutes
SHADOW_NIGHT_CLOSE         = "03:00"  # EXIT N: close everyone still inside once a night
SHADOW_STATE_LOG_SEC       = 600    # STATE heartbeat line every N s
# Guests (2026-11-05): after each door opening, the 攝影機 4 "in" tracks whose face is clearly nobody in faces_db
# are counted as people ("person-N", numbered per day) with a photo in detection/guest_captures/, listed on the
# web with entry + exit time; 陌生人 → Telegram (see below). Never touches person_state / the DB. Data 10-30..11-05 (shadow TRACK lines, faces ≥ 40 px): a member's own rejected reads
# at 攝影機 4 reach similarity 0.28–0.47 (median 0.44); unidentified tracks' best read median 0.22, p75 0.28.
SHADOW_GUEST_LOG           = True   # False = guests off: no GUEST lines, no rows, no Telegram (reader data stays)
SHADOW_GUEST_MIN_FACE      = 40     # a face counts as a clear stranger face from N px wide
SHADOW_GUEST_MAX_SIM       = 0.35   # stranger = no read of the track came this close to any member (else "unsure")
SHADOW_GUEST_SAME_SIM      = 0.40   # two stranger tracks are the same person if their mean faces are this similar
SHADOW_GUEST_QUIET_HOURS   = ("08:00", "17:00")  # 訪客 (came with / met a member) → Telegram only outside these hours
# 2026-11-05 evening (user): 訪客 = a member came in with them OR is already inside; 陌生人 = neither → Telegram at
# once with the photo. Replay 10-30..11-05: 10 openings with strangers, 0 would have been 陌生人 (7 with the stricter
# "came in with" only — at least 2 wrong: the shadow missed the member at the door). The old live
# "發現不明人士" alert stays on next to it for 2–3 days (user), then compare.
SHADOW_GUEST_NOTIFY        = True   # False = GUEST lines say "would (off: …)", nothing is sent
SHADOW_GUEST_NOTIFY_COOLDOWN_SEC = 600  # one message per face group per N s
SHADOW_GUEST_MEMBER_RECENT_MIN   = 30   # a member read / seen inside within N min counts as "inside" (→ 訪客)
SHADOW_GUEST_WEB           = True   # /api/guests/today + the 今日訪客 list on index.html