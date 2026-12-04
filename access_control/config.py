# ── Unified Access Control ─────────────────────────────────────
ENTRY_WINDOW_SEC       = 12   # sighting must be < N sec old to count for ENTER (solo rules + cam1+cam2 cross)
CAM2_SOLO_CONFIDENCE   = 0.55 # min confidence for ANY solo ENTER (cam1 solo / cam2 solo / yolo solo); cross has no conf test
PRESENCE_WINDOW_SEC    = 30   # person must be seen within N sec → still inside
EXIT_WINDOW_SEC        = 8    # cam3 "recent" window — only used in log signatures, not in any decision
EXIT_CONFIRM_DELAY_SEC = 15   # wait N sec for presence to clear before logging EXIT
EXIT_MAX_WAIT_SEC      = 30   # NOTE: practically unreachable — the EXIT_CONFIRM (15 s) branch resolves exit_pending first
UNKNOWN_COOLDOWN_SEC   = 300  # min sec (5 min) between unknown-person alerts per camera
# Old live "發現不明人士" Telegram (攝影機 2 track unidentified ≥ UNKNOWN_DEFER_SEC). 11-05..11-10 it fired 19 times; 13 had
# a member's face read (shadow) within ±30 s or a live ENTER within ±60 s — mostly the member being alerted on. Both
# real guests on 11-10 were caught by the guest feature (SHADOW_GUEST_*). False (2026-11-10, user OK) = no Telegram,
# no photo, no "left" message; system_events.log still gets `UNKNOWN | camN | alert off — would send` at the same
# cooldown. True = old behaviour.
LIVE_UNKNOWN_ALERT     = False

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
# 2026-12-03 (user asked): ENTER Telegram also during work hours (ACTIVE_START–ACTIVE_END, 08:00–17:00).
# Until then an authorized ENTER in work hours went to the dashboard / DB only, while every EXIT was sent, so the
# chat showed "離開" with no "進入". Notification only — no ENTER/EXIT decision changes; the per-person cooldown
# above still applies. False = old behaviour.
NOTIFY_ENTER_IN_WORK_HOURS = True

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
LIVE_EXIT_NEEDS_DOOR  = True   # G1: an EXIT (door / exit-zone / absence paths, stale cleanup) only after a door opening
                               #     since the last INSIDE sighting (攝影機 2 / 4 / 1); stale cleanup without one waits
                               #     LIVE_GATE_NO_DOOR_STALE_SEC unseen (silent EXIT, like the desk timeout).
                               #     ENFORCED 2026-11-13 (user "เปิด ⭐ ออก"): log-only 11-08..11-12 had 3 "would hold",
                               #     2 ended "seen again" (fake EXITs avoided), 0 real exits held. False = log-only again.
LIVE_ENTER_NEEDS_DOOR = True   # G2: an ENTER resting on 攝影機 3 alone (cam2 solo, cam1+cam2 cross) only with a door
                               #     opening at / after that read; cam1 solo (攝影機 2) and yolo solo are inside cameras
                               #     ENFORCED 2026-12-04 (user OK): log-only 11-27..12-04 had 73 cam2 solo ENTERs,
                               #     71 "would hold", 68 of them ended as fake ENTER/EXIT pairs (corridor passers-by);
                               #     real entrants delayed 3–52 s. False = log-only again.
LIVE_GATE_TOL_SEC     = 5      # slack between sighting times (stamped after face-rec) and door samples
LIVE_GATE_NO_DOOR_STALE_SEC = 3600  # G1: no door opening → "left" only after N s with no camera seeing them
LIVE_GATE_FOLLOW_SEC  = 60     # G2: an ENTER hold ends ("no ENTER") once 攝影機 3 has not seen them for N s
# 🧪 LEAVE (2026-12-03, LOG-ONLY, never changes a decision): 攝影機 2 looks INTO the room, so it also reads the faces of
# people walking OUT, and a 'cam1 solo' ENTER can rest on them (12-03 /test trial 35: ENTER 17:37:19, 4 s after the
# person had left through door #36). True = every 'cam1 solo' ENTER gets a "🧪 LEAVE | name | ENTER (cam1 solo): …"
# line in system_events.log (ok / would hold / not checked: door_gate.leaving_check — a door opening around the ENTER and
# no inside sighting after it shut) and is followed for LIVE_GATE_FOLLOW_SEC → one "… then: …" line (seen inside →
# the ENTER was right / no inside sighting → walked out / EXIT by the old rule). False = no lines.
LIVE_ENTER_LEAVING_LOG = True

# ── Live rules after the 12-04 review (user OK "2-7 ทำได้เลย"; each its own flag, False = old behaviour) ──
# Scored on the right-camera days (11-14..11-18, 11-27..12-02, 12-03 11:37..12-04) against face reads with the door shut
# (inside) and frontal 攝影機 3 reads (outside); script scratchpad merge/analyze.py.
# (6) cam2 solo = an ENTER from 攝影機 3 (looks at the corridor) alone: 73 times, 70 never seen inside within 15 min and
#     no door opening (corridor passers-by), 0 real entries. False = rule off (G2 already held most of them).
LIVE_CAM2_SOLO_ENTER = False
# (5) the old absence path (unseen 30 s by every camera → EXIT PENDING → 15 s → EXIT): 7 EXITs, 0 clearly right
#     (1 never left, 6 seen inside again after a door opening). False = off; people who leave without a door-path read
#     are closed by the 300-s stale cleanup (door opening needed, G1).
LIVE_ABSENCE_EXIT = False
# (7) the 60-min timers (stale cleanup without a door opening, desk timeout) need a door opening since the last inside
#     sighting: 7 EXIT T in the shadow were people still sitting inside, all with no door opening at all. True = nobody
#     leaves without a door opening (the classroom door / a missed opening: until the next opening); the door monitor
#     not ready = "not checked" = the old 60-min rule. False = the 60-min timers as before.
LIVE_TIMEOUT_NEEDS_DOOR = True
# (4) app.py restart: the sessions still open (room_occupants_log) stay inside when app.py was down at most
#     LIVE_RESTORE_MAX_DOWN_SEC (detection/room_state.json, written every 15 s) — no EXIT/ENTER, no Telegram. Until the
#     door monitor has learned its views (≤ LIVE_RESTORE_GATE_WAIT_SEC) nobody restored is EXITed; after that G1 measures
#     from the restart. 19 restarts on those days closed 18 sessions of people still inside. False / down longer = the
#     old "startup: closing session" EXITs. Also restores the door shadow (RESTORE lines).
LIVE_RESTORE_AFTER_RESTART = True
LIVE_RESTORE_MAX_DOWN_SEC  = 600
LIVE_RESTORE_GATE_WAIT_SEC = 120
# (2) an ENTER with no door opening in the last LIVE_SILENT_REENTER_DOOR_SEC = someone already inside whom the system had
#     lost (restart, a wrong EXIT, seen late): 32 of the live ENTERs, each sent a「進入」. True = inside again with a DB
#     row but no Telegram (a "🚪 ENTER | name | silent: …" line); door monitor not ready = a normal ENTER.
LIVE_SILENT_REENTER = True
LIVE_SILENT_REENTER_DOOR_SEC = 120
# (3) the door shadow's ENTER A (攝影機 3 then 攝影機 4) / B (攝影機 4 frontal at a door opening) also ENTER the live
#     system (normal Telegram): 61 shadow ENTERs, 43 real entries, 2 with no door and never seen inside.
LIVE_SHADOW_ENTER = True

# ── Names (2026-11-06, user OK) ──
# detector.py / notifications.py imported access_rules_cache by value (fc52ca9 module split), so they always saw []:
# every name was the face folder (std2 instead of TT) and the per-person access windows were never checked.
SHOW_DISPLAY_NAMES     = True   # authorized_personnel.name on the web / Telegram / logs; False = folder names (old)
ENFORCE_ACCESS_WINDOWS = False  # access_start–access_end + is_active → "unauthorized" + 🚨 Telegram. False = everyone
                                # authorized (as before, a 🧪 line says who would not be): the DB windows are not right
                                # yet (std2 08:00–17:00 would be flagged every evening)

CAM_LABELS = {1: "入口", 2: "室內", 3: "出口", 4: "室內高處", 'yolo': "全景"}

# ── 攝影機 5 (logical 4, 2026-11-14, user: an inside camera — "still inside" + boxes + faces + strangers, never an
# ENTER on its own). High in the recess left of the door (seen walking in), looking down over the whole room; the
# open door partly covers it. Its YOLO + face reads always run (web boxes, tuning_log.txt, detailed_log.txt).
# True = every person it identifies goes to update_sighting as an INSIDE camera: the absence path, stale cleanup
# and the G1 door gate count it as "seen inside" (keeps someone it sees from a fake EXIT); no ENTER rule reads it.
# False = log-only: a "🧪 CAM5" line in detailed_log.txt says who it would have sighted. Turn on after 2–3 days of
# those lines (are its names right? faces from above are harder). False changes nothing: no cam-4 sighting exists.
CAM5_LIVE_SIGHTINGS = False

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
# 攝影機 5 in the shadow (2026-11-14). The reader always tracks / reads it (detection/config.py SHADOW_CAM5_READ:
# web names, READ / TRACK / COUNT lines). True = it is an INSIDE camera like 攝影機 2/4: with the door shut ≥
# SHADOW_SETTLE_SEC its sightings keep EXIT T away, confirm a pending ENTER, cancel an EXIT D candidate; a frontal read
# of someone counted outside → CORRECT (silent); its clear stranger faces count for guests (訪客 / 陌生人, incl. the
# late-stranger Telegram). Never an ENTER of its own. False = READ lines say "log-only", nothing else changes.
SHADOW_CAM5_INSIDE         = False
SHADOW_CAM5_MAX_YAW        = 35     # CORRECT from 攝影機 5 only for a face looking at it (|yaw|, |pitch| ≤ N°), like
SHADOW_CAM5_MAX_PITCH      = 35     #   攝影機 2: it looks down, side-on or steep faces match the wrong member too easily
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
# EXIT O (2026-12-03): a frontal 攝影機 3 read of someone the shadow has inside, door shut, and a door opening since their
# last inside-proving sighting → they went out through it. Before, that read was only a HINT ("missed EXIT?") and they
# stayed inside until EXIT T (60 min) — on the 12-03 /test runs, people who left without a frontal near-door 攝影機 2 read
# came back with no ENTER. Replay 11-08..12-03 (camera-swap days left out): 33 such reads (per person and door opening),
# 27 never seen inside again before the next opening, 5 seen inside again with no opening seen (all 12-03 test runs:
# quick re-entries / the classroom door → EXIT O then a silent CORRECT), 1 without an opening (HINT only).
# True = EXIT O in the shadow (log-only like every shadow decision); False = the HINT says "would EXIT O".
SHADOW_EXIT_CAM3_READ      = True
SHADOW_TIMEOUT_MIN         = 60     # EXIT T: no read/presence anywhere for N minutes
SHADOW_T_NEEDS_DOOR        = True   # (2026-12-04) EXIT T only with a door opening since that last sighting; without one a
                                    # HINT line and they stay (EXIT N at night). 7 of 43 EXIT T had none and were still
                                    # inside. False = the 60-min rule alone.
# 重置 on the web also resets the shadow (2026-12-03). Before, /api/room/reset cleared only the live system: on the 12-03
# /test runs the shadow kept the testers "inside", so the next ENTER of a scenario never came. True = door_logic.room_reset:
# everyone inside / pending → outside, one RESET line each (not an EXIT, no notify). False = the shadow ignores 重置.
SHADOW_FOLLOW_ROOM_RESET   = True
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
# 2026-11-13: a non-member who came in ALONE got no alert. At 攝影機 4 the faces were small or side-on (28–46 px),
# while 攝影機 3 had a 97 px and 攝影機 2 a 205 px frontal face (user test, 15:29).
# Replay 10-30..11-13 (100 openings): 攝影機 2 adds a clear stranger face to 6 more openings, 3 with no member around.
# Before 11-13, all 4 "stranger face inside, no guest recorded" hints had a member inside, so 0 late alerts.
SHADOW_GUEST_CAM2_AFTER_SHUT = True  # also a clear stranger face at 攝影機 2 in a track that started at the opening and
                                     # was still seen after the shut (used only when 攝影機 4 had none)
SHADOW_GUEST_LATE_STRANGER   = True  # a clear stranger face inside (door shut), no guest recorded, no member inside
                                     # → 陌生人 row + Telegram "發現陌生人在實驗室內" (max one per 10 min). False = GUESTHINT only