# ── Unified Access Control ─────────────────────────────────────
ENTRY_WINDOW_SEC       = 12   # both cam1+cam2 must see person within N sec → ENTER
CAM2_SOLO_CONFIDENCE   = 0.55 # if cam2 sees with confidence >= this, ENTER without waiting cam1
PRESENCE_WINDOW_SEC    = 30   # person must be seen within N sec → still inside
EXIT_WINDOW_SEC        = 8    # cam3 must see person within N sec → EXIT candidate (hint only)
EXIT_CONFIRM_DELAY_SEC = 15   # wait N sec for presence to clear before logging EXIT
EXIT_MAX_WAIT_SEC      = 30   # max timeout for exit confirmation
UNKNOWN_COOLDOWN_SEC   = 300  # min sec (5 min) between unknown-person alerts per camera

# ── Occupancy ──────────────────────────────────────────────────────
STALE_OCCUPANT_SEC = 300  # ถ้าคนไม่ถูก detect นานเกินนี้ → ถือว่าออกไปแล้ว (safety net)

# ── Multi-frame voting: force-accept if face rec can't decide but keeps seeing same candidate ──
SURV_VOTE_CAMS        = {1}         # which cameras use voting (CAM1 entrance = ambiguous-prone)
SURV_VOTE_THRESHOLD   = {1: 5}      # N consistent frames → force accept (cam1=5)

# ── Voting: cam1 and cam3 require N consistent recognitions before update_sighting() ──
VOTE_REQUIRED      = 1    # single recognition enough (face rec already has quality gates)
VOTE_WINDOW_SEC    = 12   # votes older than this are discarded

# ── Notifications ──────────────────────────────────────────────────
ENTER_NOTIFY_COOLDOWN = 60  # seconds between Telegram ENTER alerts per person
MIN_STAY_SEC          = 30  # never allow EXIT within N sec of entering

# ── Phase flags (safe rollout — all default OFF, see AGENTS.md §11) ──
ZONE_ENFORCE   = False  # Phase 1: enforce zones.json door check (False = log-only)
EXIT_NEW_LOGIC = True  # Phase 2: EXIT requires last_door_seen + disappearance (old fallback when door N/A)
PENDING_ENTER  = False  # Phase 3: door sighting creates PENDING, needs 2nd cam

CAM_LABELS = {1: "入口", 2: "室內", 3: "出口", 'yolo': "全景"}

# ── Door-zone substitutes (cameras that can't use zones.json polygons) ──
# cam1 (入口) ส่องระดับเอวขึ้นไป — ไม่เห็นพื้น จึงใช้ foot-point polygon ไม่ได้
# (foot-point กลายเป็น "ขอบล่างของตัวที่ถูกตัด" ซึ่งลอยตามระยะห่างจากกล้อง)
# แต่ FOV ของ cam1 มองเฉพาะช่องประตู → จำหน้าสำเร็จที่ cam1 = อยู่ที่ประตูเสมอ
# True  = sighting ที่ cam1 mark last_door_seen ทันที (แทน polygon)
# False = กลับไปใช้ polygon ของ zones.json ตามเดิม
CAM1_SEEN_AS_DOOR = True