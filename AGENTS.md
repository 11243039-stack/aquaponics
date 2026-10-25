# AGENTS.md — Aquaponics + Access Control (PROJECT-2026-main)

## 1. What this project is
Flask monolith (`app.py` ~1190 lines) combining:
- Aquaponics sensor dashboard (tanks, pH/temp/DO, alerts, Telegram)
- 4-camera person access control: YOLOv8 person detect + face recognition → ENTER/EXIT → occupancy → Telegram + DB log

Stack: Flask + OpenCV (MSMF backend at runtime) + Ultralytics YOLOv8n + face embeddings in `faces_db/` + MySQL (`alltankdata`) + Telegram bot.

## 2. File map (read in this order)
- `app.py` — routes, startup (`init_system`), video_feed endpoints
- `detection/capture.py` — camera open/read threads, `YOLO_CAM_IDX` / `SURV_CAM_IDX`
- `detection/camera_utils.py` + `detection/camera_calibration.json` — device-path calibration (source of truth for indices)
- `detection/detector.py` — `yolo_capture_loop`, `face_recognition_loop`, `surv_detect_loop(cam_id)`, CAM4 proxy
- `detection/face_utils.py` — `recognize_face`, quality gates, vote/buffer
- `detection/config.py` — detect thresholds, buffers, intervals
- `access_control/state_machine.py` — sole ENTER/EXIT decider (`unified_state_machine`, 1s tick)
- `access_control/state.py` — `person_state`, `room_occupants`, sightings, stale cleanup
- `access_control/config.py` — ENTRY/EXIT windows, cooldowns, `CAM_LABELS`
- `access_control/notifications.py`, `access_control/rules.py` — Telegram + time-based auth rules
- `db/connection.py`, `db/repos.py`, `db/schema.py`, `database_setup.sql`
- Frontend: `index.html`, `tank.html`, `personnel.html`, `history.html`, `login.html`, `register.html`

## 3. Camera mapping — READ THIS FIRST (confusing)
Three numbering schemes exist. Web labels are offset by one from logical IDs:

| Web tile (`index.html`) | Route | Logical ID (code) | Role (`CAM_LABELS`) | Physical index |
|---|---|---|---|---|
| 攝影機 1 | `/video_feed` | `yolo` | 全景 (overview/desk) | `YOLO_CAM_IDX` (auto) |
| 攝影機 2 | `/video_feed/1` | `1` | 入口 (entrance) | `SURV_CAM_IDX[1]` |
| 攝影機 3 | `/video_feed/2` | `2` | 室內 (indoor) | `SURV_CAM_IDX[2]` |
| 攝影機 4 | `/video_feed/3` | `3` | 出口 (exit) | `SURV_CAM_IDX[3]` |

- Runtime truth = `detection/camera_calibration.json` (USB device-path → role) via `get_calibrated_indices()`. Physical indices change on USB replug; roles follow device paths.
- **Never guess a camera index** (fixed 2026-09-26): when the calibration file exists, a role whose device path is not currently found resolves to `None` → that camera stays OFFLINE with a warning. The old name-based fallback (which had `Logitech→cam2` while the real box is `Logitech→yolo`, so `yolo` and `cam2` could both land on index 0) now runs ONLY when `camera_calibration.json` is missing (fresh install), maps `Logitech→yolo` + A4tech sorted → `cam1/cam2/cam3`, then auto-saves. Every `cv2.VideoCapture(...)` in `capture.py`/`detector.py` is guarded against `None` and retries every 15–30 loops, so a replugged camera comes back on its own.
- Measured live indices (MSMF, 2026-09-26): `yolo=0 (Logitech C270), cam1=2, cam2=3, cam3=1`. Re-check: `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"`.
- `CAMERA_MAPPING.md` and `camera_device_map.py` printout are STALE — do not trust. Use `python camera_setup.py` (STEP 2) to visually verify which physical camera is on which tile (stop `app.py` first — it holds the cameras). Since 2026-10-01 `camera_setup.py` reads its mapping from `camera_calibration.json` by default (`YOLO_IDX/SURV_IDX_MAP = None`); explicit indices are only for remapping. STEP 2 previews with MSMF (what app.py opens; indices still come from DirectShow enumeration, so a wrong room in STEP 2 = MSMF/DSHOW order mismatch). Save is offered only if all 4 previews were shown; it refuses incomplete or duplicate mappings, shows old→new device ids (vid/pid + instance, name, index), requires typing `SAVE`, writes `camera_calibration.json.bak` first, writes exactly the confirmed paths and restores the backup if the read-back differs. (Before this fix it had hard-coded `{1:1,2:2,3:3}` and a `y` would overwrite the real mapping.)
- Runtime backend is `cv2.CAP_MSMF`. Index enumeration (camera_utils/pygrabber) and most setup/test scripts use DirectShow (`CAP_DSHOW`) — indices can differ between backends. Exception: `camera_setup.py` STEP 2 previews with MSMF (what app.py opens).
- Current calibration file maps `yolo`=Logitech (`...1bea6145`), `cam1`=A4tech `...26daa0e0`, `cam2`=A4tech `...19364c92`, `cam3`=A4tech `...2e385a7b`.

## 4. Detection pipeline
1. `capture.surv_capture_loop` / `yolo_capture_loop` grab frames at 5fps (surv) / 10fps (yolo), store JPEG bytes + `latest_raw_frames`.
2. Motion gate (`MOTION_PIXEL_THRESHOLD=1500`, force every 30s) skips YOLO when static.
3. YOLOv8n person boxes → custom IoU + center-distance tracker (`_match_boxes`, `IOU_THRESHOLD=0.25`).
4. Best-frame buffer (score = conf*0.6 + sharpness*0.4) → head crop (`_crop_face_from_box`, top 30%) → `recognize_face`.
5. Per-track crop buffers retry across frames; CAM1 has extra multi-frame vote force-accept (`SURV_VOTE_CAMS={1}`, threshold 5).
6. On identified: `update_sighting(face_folder, name, cam_id, conf)` + `update_occupancy_last_seen`. CAM1 unknown sustained → `update_unknown_sighting` (Telegram, 5-min cooldown per cam).
7. YOLO cam unknown alerts are suppressed; CAM1 handles unknown.

## 5. Access control logic (CURRENT — not the intended spec)
`access_control/state_machine.py:unified_state_machine` ticks every 1s per `person_state[face_folder]`:
- ENTER (when `inside==False`): `cam1_solo (conf≥0.55)` OR `cam2_solo (≥0.55)` OR `yolo_solo (≥0.55)` OR `cam1+cam2 cross` (no conf test) within `ENTRY_WINDOW_SEC=12s`. Single camera can trigger ENTER. No sequence required.
- EXIT (when `inside==True`): since 2026-09-26 `EXIT_NEW_LOGIC=True` — door-zone/exit-zone paths (`last_door_seen`/`last_exit_zone_seen` + disappearance, with yolo-desk veto + `MIN_STAY_SEC=30` guard) run FIRST; the old absence path (`PRESENCE 30s` → `exit_pending` → `EXIT_CONFIRM 15s` → `EXIT_MAX_WAIT 30s` timeout) still runs as fallback in the same tick. Details in §11 Phase 2 hotfixes.
- `cam3` variable (`EXIT_WINDOW_SEC=8s`) is computed but not used in the decision beyond `cam3_still_sees` veto in new-logic paths.
- `detector.py:873+` CAM4 proxy: unidentified body on logical cam3 sets `exit_pending` on longest-unseen insiders (cross-ref, no face needed). This is the only "last-camera = exit" behavior and lives outside the state machine.
- Actual thresholds (verified 2026-10-01): every solo ENTER rule needs conf ≥ `CAM2_SOLO_CONFIDENCE = 0.55` (not 0.65); cross has no conf test; `cam1_solo` is blocked for 12 s after ANY unidentified track at cam1 (including the entrant's own not-yet-recognized frames). Door-path EXIT fires at `max(door+15, last cam2/3/yolo+30, enter+30)` → typically ~30 s, not 45 s. `EXIT_MAX_WAIT` branch is practically unreachable.
- Occupancy: `record_entry`/`record_exit` maintain `room_occupants`; `_cleanup_stale_occupants` (300s, skips `last==yolo`) is a safety net.

## 6. INTENDED spec (user) vs gap
- Intended: last-seen decides (last=cam1 → inside; last=cam2/3/4 → exited); enter sequence `2+3+4 → 1`; exit `2+3+4` together; door-zone + disappearance = exit; walkway pass-through filtered; other-cam-still-sees vetoes EXIT.
- Gap: no sequence check; zones exist but are log-only / partly used (§7); door-path EXIT is ~30 s but fires on a mere 30 s absence from cam2/3/yolo (see §11 status 2026-10-01); walk-past and identity transfer corrupt state.

## 7. Zone calibration (in progress)
- Tool: `calibrate_zone.py` — pass LOGICAL id: `python calibrate_zone.py --cam 2` calibrates web 攝影機 3. Click = add point, right-click/`z` = undo, `c` = clear, `s` = save to `detection/zones.json` (normalized 0–1 coords), `q` = quit. Falls back to latest `detection/captures/*camN*.jpg` if live grab fails.
- `detection/zones.json` EXISTS: cam1 `door` polygon ≈ x 0.28–0.66 × y 0.32–0.99 (UNUSED while `CAM1_SEEN_AS_DOOR=True`; cam1 sees no floor, foot-point is pinned to the frame bottom), cam2 `exit` = floor box in front of the door x 0.535–0.67 × y 0.515–0.61 (green box in `zone_compare_cam2.jpg`). The old `point_in_poly` formula made `x_intersect ≈ cx`, so the result was effectively inverted horizontally (often True for points OUTSIDE the polygon within its y-band, False inside); it was fixed in the uncommitted working tree before 2026-09-29 — `in_door`/`in_exit`/`last_exit_zone_seen` from before the fix are unreliable. Zone data feeds `surv_detect_loop` (foot-point in polygon) → `update_sighting(in_door/in_exit_zone)` → `last_door_seen`/`last_exit_zone_seen` in `state.py`, used by Phase 2 EXIT (§11). `ZONE_ENFORCE` is NOT IMPLEMENTED (only printed in logs — changing it has no effect; same for `PENDING_ENTER`). YOLO cam has no zone → cannot mark `last_door_seen` (see §11 known limitation).
- If a camera is moved, re-run calibration for that cam.

## 8. Key tuning knobs
- `access_control/config.py`: `ENTRY_WINDOW 12`, `CAM2_SOLO_CONFIDENCE 0.55` (all solo rules), `PRESENCE 30`, `EXIT_CONFIRM 15`, `EXIT_MAX_WAIT 30`, `MIN_STAY 30`, `STALE 300`, `VOTE_REQUIRED 1 / WINDOW 12`.
- `detection/config.py`: `MIN_CONFIDENCE 0.70`, `SURV_DETECT_INTERVAL 0.5s`, `SURV_FACE_INTERVALS 1s`, `TRACK_CLEANUP 5s`, `UNKNOWN_DEFER 8s`.

## 9. Run / test
- `python app.py` (needs `.env`: `TELEGRAM_TOKEN`, `CHAT_ID`, `SECRET_KEY`; MySQL up; `database_setup.sql` applied).
- `python check_cameras.py` — list working indices. `python camera_setup.py` — visual STEP1 discover / STEP2 verify role mapping.
- Camera-logic smoke check (no app/DB needed, `-X utf8` because startup prints emoji): `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"` → must print `0 {1: 2, 2: 3, 3: 1}`; `python -m py_compile detection/camera_utils.py detection/capture.py detection/detector.py`.
- `python test_db.py`, `python test_cameras.py`, `python test_face_recog.py`, `python test_face_capture.py`, `python test_telegram_all.py`.
- Captures: `detection/captures/` (`entry_cam1_*`, `exit_cam3_*`, `exit_yolo_*`, `unknown_cam*`). Note: filenames use old role names (`exit_cam3` ≈ exit cam) — verify against web tiles before trusting a filename.
- `detection/tuning_log.txt` (เพิ่ม 2026-10-25) — 🎛 log สำหรับทดสอบ/ปรับมุมกล้อง+ความชัด: รายละเอียดการตรวจจับทุกกล้องแยกไฟล์กันวุ่นกับ `detailed_log.txt` — `DET` (box/tid/conf/motion/sharpness/score/framesrc), `IDLE` (ไม่เจอคน — เขียนเฉพาะเปลี่ยนสถานะ/ทุก 60 วิ), `ZONE` (foot-point px ต่อ cycle — ใช้ตรวจ zones.json), `FACETRY`/`FACERES` (ต่อ track รวม buffer-retry ที่ `final_result` ไม่เห็น), `FACE` (no-face/low-quality/too-small/penalty/match จาก `recognize_face`), `REJECT`/`AMBIG`/`RESULT`, `VOTE` — โมดูล `detection/tuning_log.py`, เปิด-ปิด `TUNING_LOG` + เก็บย้อนหลัง `TUNING_LOG_KEEP_DAYS=3` (หมุนรายวัน midnight) ใน `detection/config.py`. **Log-only 100%** — ไม่มีโค้ดอ่านค่าจากไฟล์/โมดูลกลับมา, ปิด flag ทำอะไรกับ ENTER/EXIT ไม่ได้. ระวัง: ใช้ `tlog` ได้เฉพาะบรรทัดต่อ cycle ที่มีคน — บรรทัดที่จะซ้ำทุกเฟรมต้องผ่าน `tlog_change` (เหมือน `dprint_on_change`) กันไฟล์บวม. เริ่มทำงานทันทีหลัง restart `app.py`. แถวแรกของไฟล์วันนี้คือ TEST smoke line (14:08) ลบสะอาดแล้ว.
- `tuning_test.py` (เพิ่ม 2026-10-25) — รันทดสอบกล้องแยกโดยไม่ต้องเปิด app.py: `python -X utf8 tuning_test.py --list` (เห็น-web/logical/index/อุปกรณ์), `--cam yolo/1/2/3` (เลือก), `--seconds N` (default 60), `--show N` (จบแล้วพิมพ์บันทึกสุดท้าย). ปิด app.py ก่อนรันทุกครั้ง. เขียน DET/ZONE/FACETRY/FACERES เข้า `detection/tuning_log.txt` เหมือนระบบหลัก + สรุปต่อกล้อง. ใช้ mapping จาก `get_calibrated_indices` ต้องส่งคีย์ `'cam1'/'cam2'/'cam3'` เสมอ (ไม่รับ int) — หน้าเว็บกล้องที่ N = logical โยก 1 หลัก. ตัว tuning log เวอร์ชันอ่านง่าย: ทุกบรรทัดขึ้นต้นด้วยกล้องเว็บ N / logical / index / บทบาท + ตาราง mapping อัตโนมัติวันละครั้ง (ต้อง restart `app.py` เพื่อโหลดฟอร์แมตใหม่นี้).
  - ตั้งแต่ 2026-10-25 (เย็น): index ในคำนำหน้าคือ index ที่ capture เปิดอยู่จริง (`tuning_log.note_camera_opened` ถูกเรียกทุกจุดที่เปิด/ต่อกล้องสำเร็จใน `capture.py`/`detector.py`) ไม่ใช่ค่าที่อ่านจาก calibration ตอนเริ่มโปรแกรม; ถ้า index เปลี่ยนหรือ `refresh_camera_indices` ได้ mapping ใหม่ จะมีบรรทัด `ข้อมูล(INFO)` "กล้องถูกเปิดใหม่ที่อินเด็กซ์…" / "แผนที่กล้องเปลี่ยน…". `tuning_log.txt` อยู่ใน `.gitignore` แล้ว.
  - **บทเรียน 2026-10-25:** ~13:00–13:42 มีการถอดเสียบสาย USB สลับช่อง → device path (ผูกกับช่อง USB ไม่ใช่ตัวกล้อง) สลับ → 13:42–15:31 logical cam1 (攝影機 2) ได้ภาพกล้องประตูออก → ตัวเลข "หน้า cam1 median 28px" ใน `FIX_PLAN_2026-10-25.md` วัดจากกล้องผิดตัว (ช่วงที่ mapping ถูก 12:54–13:42 ได้ ~35px) และช่วง 14:19–15:48 ทุก face-rec ล่มด้วย `UnboundLocalError` (เกิดจากการเพิ่มโค้ด tuning วันนั้นเอง แก้แล้ว) → ห้ามใช้ข้อมูล tuning ก่อน 2026-10-25 15:48 ตัดสินใจเรื่องความละเอียดกล้อง. หลังเสียบสายใหม่ทุกครั้ง: `python camera_setup.py` STEP 2 (ห้ามแก้ `camera_calibration.json` ด้วยสคริปต์ swap — ลบทิ้งแล้ว).
- Logs: `detection/detailed_log.txt` — debug log, **1-week retention**: `TimedRotatingFileHandler(when="W0", backupCount=1)` + `LOG_KEEP_DAYS=7` in `detection/log_utils.py` (rolls Mon 00:00, stale file rotated on startup, old `detailed_log.txt.*` purged). `system_events.log` (key events, 2MB×3), `detection_log_analysis.txt`.
- Errors: loop/DB/Telegram/face-rec errors are printed AND written to `system_events.log` via `log_error(key, msg, interval=60)` (`detection/log_utils.py`, max one line per key per interval, suppressed count appended). Before 2026-10-01 they were `print`-only, so "no errors in the log files" proved nothing. Telegram exception text is token-redacted (`notifications._redact`). Every EXIT path (incl. stale cleanup, timeout, startup restore, and each insider on `/api/room/reset`) now writes `🚪 EXIT  | name | reason` to `system_events.log` — and a normal restart logs `EXIT | startup` for every open session, so an ENTER→ENTER pair without EXIT after this change means a restart where the `room_occupants_log` row was missing (DB outage at ENTER/startup, or the notify thread died before `log_room_event`). `room_events.cam_id`: ENTER = triggering camera, EXIT = last camera that saw the person (stale cleanup included), `/api/room/reset` and startup restore = 0 (same value as yolo).
- `dprint` ALWAYS writes to `detailed_log.txt` (`VERBOSE` only controls stderr) — it is NOT "debug-gated".
- Log noise rule: repetitive lines MUST go through `dprint_on_change(key, state, msg, heartbeat=…)` (`detection/log_utils.py`) so they write only on state change (+ optional heartbeat). 2026-09-29 the file had reached 561 MB / 3.5M lines (75% per-tick `STATE`, 18% `PHASE0` "same as old") and opened painfully slowly.

## 10. Rules for next dev
- Always resolve "which camera" to (web label, logical id, physical index) explicitly — never use a bare number.
- Never reintroduce a guessed/fallback camera index when `camera_calibration.json` exists — an index pointing at the wrong physical camera silently corrupts ENTER/EXIT. Missing camera must resolve to `None`/offline.
- Do not edit `camera_calibration.json` by hand unless remapping after a USB move; prefer `camera_setup.py` STEP2 save.
- State changes only via `update_sighting` → `unified_state_machine` → `record_entry/record_exit`. Don't set `inside` elsewhere except stale cleanup.
- Face-rec bypasses (vote force, CAM4 proxy) must log with `print`/`elog` including cam id and reason.
- System is STABLE — every change ships behind its own flag, log-only first, enforce only after numbers beat old logic. One phase = one flag. If a phase regresses, turn off that flag alone.

## 11. Rollout plan (safe order — adapted from `text/ระบบแนะนำ.md`; NO Redis/Re-ID, in-memory `person_state` is enough)

**Status (2026-09-26): Phases 0–2 DONE, run live, CONFIRMED STABLE by user (system works well). Hotfixes applied (see "Phase 2 hotfixes"): event-capture crash fixed, `EXIT_NEW_LOGIC=True` (enforced) with yolo-desk veto + MIN_STAY guard. Door signal: `CAM1_SEEN_AS_DOOR=True` (face recognized at cam1 = at door). Camera-index audit done 2026-09-26 (see §3 — no-guess `None` fallback + VideoCapture guards, plain bugfix, no flag, normal mapping unchanged `0 {1:2, 2:3, 3:1}`). Remaining before Phase 3: verify cam2 `exit` polygon marks correctly (stand at door → check `📍 CAM2: foot=... in_exit=True` in detailed_log.txt). Phase 3 NOT started.**

**Status update (2026-10-01) — "STABLE" above is contradicted by the logs.** 2026-09-27→09-30 show ENTER/EXIT flapping (09-30: 57 ENTER / 56 EXIT, 24 stays ≤ 35 s) while cam1 did only 2 real face recognitions. Verified root causes (NOT fixed yet — each needs its own flag, log-only first):
1. Sticky / transferred identity at cam1–3: `surv_track_ident` is never cleared and `_match_boxes` restarts track ids at 1 after any empty frame → the next person gets the previous person's cached identity with no face-rec (evidence: every cam1 ENTER on 09-30 has conf exactly 0.63 / 0.66; 09-27..29 exactly 0.58). Fix with item 2 together — fixing 1 alone means fewer sightings → the door path EXITs real people more often.
2. Door-path EXIT is a pure "unseen by cam2/3/yolo for 30 s" rule: `CAM1_SEEN_AS_DOOR` marks the ENTER sighting itself as a door sighting and `last_door_seen` is never reset.
3. Last camera = yolo → no EXIT path ever fires (desk veto, at_desk, stale-cleanup skip) → stuck inside (09-30: std2 `gone=35490s`).
4. yolo `track_identity` is only cleaned while someone is in view → phantom 'yolo' sightings / "yolo solo" ENTER for the previous person.
5. Only ONE identified person per surveillance camera per cycle reaches `update_sighting` (`final_result`), zone foot-point uses the first box only.
6. `access_rules_cache` imported by value in `detector.py` / `notifications.py` → always `[]` → `is_active` / access windows never enforced, names = folder names, 🚨 never sent (regression from the fc52ca9 module split). Enabling it with the default 08:00–17:00 windows will flag everyone after 17:00 — fix DB windows first.
7. cam1 vote force-accepts `candidate` from below-threshold rejections (stranger → registered person after ~5 frames).
8. Face size "penalty" RAISES the distance threshold (looser for small faces): 11/55 accepted matches passed only because of it (conf 0.47–0.51).
9. Security still open: anyone can `/api/register` and every account has full rights (camera feeds, delete personnel, room reset, arbitrary Telegram via `/api/send-sensor-message`); MySQL `root` with empty password. Aquaponics alerts are computed in the browser (no open tab = no alert; N tabs = N duplicate Telegrams).
- Do NOT "fix" face_utils by moving the same-person shortcut above the threshold check — 778/1029 rejections have the same folder in top-2 (incl. dist 0.64), so it would accept strangers.
- Log analysis corrections: camera reconnects are NOT ~13/day — 5,358 of 5,383 happened on 2026-06-04 alone. ENTER−EXIT imbalance in `system_events.log` before 2026-10-01 is mostly unlogged EXITs (119 ENTER→ENTER pairs when ROOM RESET counts as an exit; ~129 without), not people stuck inside. Also: names switched from display names (June: Tongen, jiabao, TT) to folder names (Sept: Std001, std002, std2) because of item 6 — they are the SAME three people, so per-name tables double count.

**Group A fixes applied 2026-10-01 (plain bug/security/logging fixes, no ENTER/EXIT decision changed, no flag):** face_folder path guard (`face_utils._face_dir`, `face_photo_path`; `..`/`.`/''/separators and Windows aliases — 8.3 short names, junctions, `::$INDEX_ALLOCATION` — refused (trailing dot/space: see follow-ups below), rmtree only inside `faces_db/`), new personnel folder names `[\w-]` only + de-duplicated (`_2`, `_3`…) against both DB rows and existing folders on disk, `/api/room/reset` writes an EXIT row + elog per insider, `/detection-image/` path-traversal guard, `/api/sensor-history/<hours>` requires login, random `SECRET_KEY` fallback instead of a hard-coded one, `camera_setup.py` reads calibration + guarded save, `log_error` for loop/DB/Telegram/face errors, `elog` for stale/timeout/startup EXITs and VOTE FORCE, `room_events.cam_id` = triggering camera (ENTER) / last-seen camera (EXIT) with yolo = 0 (was hard-coded 1/3), `log_room_event` / `insert_detection_log` connection-failure fix, entry_/exit_ captures deleted after `CAPTURE_EVENT_KEEP_DAYS=30`, stale cleanup no longer depends on the captures dir existing, door/zone-cancel and VOTE THRESHOLD lines via `dprint_on_change`, cam1 zone log no longer says "DROP walkway". Takes effect after restarting `app.py`.
- Input-side behaviour changes (failure conditions only): (1) `insert_detection_log` used to open the MySQL connection outside its try, so during a DB outage `yolo_capture_loop` raised on every YOLO-run frame and the continuous per-frame yolo feed (`update_sighting` for all `track_identity`) was skipped — only newly identified tracks still reached the state machine via `face_recognition_loop`. Now the error is caught and the per-frame yolo feed keeps flowing. (2) `cleanup.py` runs stale cleanup in its own try, so a capture-retention error (e.g. a locked file) no longer skips that cycle's stale EXIT.
**Group B (2026-10-25) — implemented LOG-ONLY, all flags `False`, NOT enforced yet.** Each fix has its own flag; with the flag `False` the decision is byte-for-byte the old one (verified: old vs new detector replayed through 11 scripted scenarios → identical call sequences) and a `🧪 Bx` line in `detailed_log.txt` shows where the new rule would differ. Simulation tests: 29/29 (flag OFF reproduces the bug, flag ON fixes it).
| Flag | File | Fixes (status-update item) | `🧪` log when OFF | ON behaviour |
|---|---|---|---|---|
| `FRESH_TRACK_IDS` (B1) + `TRACK_MAX_MISSES=2` | `detection/config.py` | 1 — identity transfer | `🧪 B1 CAMn: new track t inherits cached identity X … without face-rec` | cam 2–4 track ids never repeat; a motion-skipped cycle keeps tracks; a track and its cached identity are dropped only after YOLO misses it `TRACK_MAX_MISSES`+1 runs in a row (~1.5 s); a still person keeps their id across motion skips. (Replaces the earlier blanket "clear on empty detection" draft.) |
| `YOLO_SIGHTING_CURRENT_ONLY` (B2) | `detection/config.py` | 4 — 攝影機 1 stale identity | `🧪 B2 YOLO: X sighted via track t, which is not in this frame` | yolo loop feeds `update_sighting` only for track ids in the current frame |
| `MULTI_PERSON_SIGHTINGS` (B3) | `detection/config.py` | 5 — one person per camera per cycle | `🧪 B3 CAMn: also identified [...] but only X reaches update_sighting` / zone-from-first-box line | every identified person (one per name, best conf) is fed, each with the zone flags of their own box (`_feed_surv_sighting` = the old per-camera branch, moved out unchanged) |
| `CAM1_BLOCK_PERSISTENT_UNKNOWN_ONLY` (B4) | `access_control/config.py` | entrant blocks own cam1_solo | `🧪 B4 X: cam1_solo blocked=… (any) vs blocked=… (persistent)` (state machine) | cam1_solo is blocked only by a track unidentified for ≥ `UNKNOWN_DEFER_SEC` (a real stranger); `state.cam1_last_any_unknown_time` / `cam1_last_persistent_unknown_time` are always recorded |
- **Not in Group B yet (need team decisions):** door-path EXIT rule (item 2 — needs door layout / which camera sees faces on the way out), desk timeout (item 3 — how many minutes unseen = left), vote fix (vote is disabled anyway: `SURV_VOTE_CAMS=set()`), cam3 exit-zone flag (`_feed_surv_sighting` cam3 branch still passes no `in_exit_zone`).
- **Enable order** (one at a time, after the cameras are re-wired and verified with `camera_setup.py` STEP 2, ≥ 2–3 days of `🧪` lines each): B2 → B3 → B1 together with the door-path EXIT fix (item 2) → B4. **B1 must not be enforced before item 2 is fixed** — fewer (correct) sightings make the current 30-s door rule EXIT real people more often. **B4 after B1** — while identities still transfer, removing the self-block would only make the false ENTERs happen sooner. Judge B1 by: count of `🧪 B1 … inherits` lines with a long "id last seen" gap (= real transfers) vs short gaps (same person re-detected).
- Follow-ups 2026-10-11: `_face_dir` again accepts legacy names whose only difference is Windows' trailing dot/space stripping (e.g. old row `John_Jr.` → folder `John_Jr`; refusing it made such people un-listable and un-deletable while still recognized) — new names can't produce this; Windows device names (NUL/CON/COM1…) refused (`face_utils.is_reserved_name`, add_personnel appends `_person`); `face_recognition_loop` body wrapped in try/except + `log_error` (an exception used to kill the 攝影機 1 face thread for good).

### Phase 0 — Safety net (no behavior change) ✅ DONE 2026-09-23
- Add flags in `access_control/config.py`: `ZONE_ENFORCE=False`, `EXIT_NEW_LOGIC=False`, `PENDING_ENTER=False`.
- Add compare-log in `state_machine.py`: `old_decision vs new_decision` per tick; decision still follows OLD logic.
- Files: `access_control/config.py`, `access_control/state_machine.py` (log lines only).
- Accept: run 3–7 days, zero new errors, Telegram/DB/dashboard identical.
- Rollback: N/A (nothing enforced).

### Phase 1 — ROI spatial filter (lowest risk, highest payoff) ✅ DONE
- Calibrate `door` polygons via `calibrate_zone.py` → `detection/zones.json` (normalized 0–1). Re-run per cam if moved.
- Step 1a log-only: in `surv_detect_loop`, compute foot-point `(cx,y2)`, log `DROP walkway` vs `KEEP door` but still forward everything to the state machine as today.
- Step 1b enforce (`ZONE_ENFORCE=True`): drop walkway frames before face-rec / CAM4 proxy / `update_sighting`. **NOT IMPLEMENTED** — no code reads `ZONE_ENFORCE` except log strings; only step 1a (log-only) exists.
- Files: `detection/zones.json` (new), `detection/detector.py` (one check before CAM4 proxy + `update_sighting`).
- Accept: walkway pass-through dropped >90%; real door entries never dropped; face-rec GPU time down.
- Rollback: set `ZONE_ENFORCE=False` or rename `zones.json` → old behavior instantly.

### Phase 2 — EXIT = last_door_seen + disappearance + other-cam veto ✅ DONE (enforced 2026-09-26)
- Add `last_door_seen` timestamp per person in `access_control/state.py` (set when foot-point is in `door`).
- New EXIT rule (behind `EXIT_NEW_LOGIC`): EXIT only if `seen in door` AND then no `cam2/cam3/yolo` for confirm window (cam1/entrance is EXCLUDED from the veto — seeing someone at the door is normal during both enter and exit). Also an exit-zone path (`last_exit_zone_seen`, cam2's `exit` polygon in zones.json). Disappear-without-door stays INSIDE (generalizes the current `last==yolo` desk exception to all blind spots).
- Keep old absence path (`PRESENCE 30s + CONFIRM 15s + MAX_WAIT 30s`) as fallback timeout so nobody gets stuck INSIDE.
- Files: `access_control/state.py` (new field), `access_control/state_machine.py` (EXIT branch only).
- Accept: true exits confirm faster (<20s vs 45s); blind-spot false EXITs = 0; nobody stuck overnight (stale cleanup still fires).
- Rollback: `EXIT_NEW_LOGIC=False`.

#### Phase 2 hotfixes (2026-09-26) — 4 fixes applied after first live run
1. **`detection/events.py` crash — root cause of `❌ STATE MACHINE: error - The truth value of an array...`**: `_save_event_capture` picked fallback via `(last_recognized_frames.get(...)) or latest_raw_frames.get(...)` on numpy frames → `ValueError` on EVERY ENTER/EXIT → the tick aborted right after `record_entry` → Telegram notify threads never started (no ENTER/EXIT alerts at all) and event captures never saved. NOTE: state/occupancy were NOT corrupted — `state['inside']=True` runs BEFORE the capture call; the "state stuck at EXIT" reading of the log was wrong. Fix: explicit `is None` checks + whole function wrapped in try/except, so capture failure can never break a state-machine tick again. Plain bugfix, no flag.
2. **`state_machine.py` log spam**: `↩️ EXIT CANCELLED — still visible (door logic)` printed EVERY 1s tick for every insider, because "door-cooled + still seen" is the NORMAL steady state of anyone inside. Misread as "system keeps trying to EXIT". Fix: full `print` only when `exit_pending` was actually set (transition tick); otherwise `dprint` — which still wrote one line/second/insider to `detailed_log.txt` (dprint is not gated); changed to `dprint_on_change` on 2026-10-01.
3. **yolo-desk veto added to EXIT_NEW_LOGIC branch**: last-seen cam == `'yolo'` (desk, blind to other cams) → no auto-EXIT from door path or exit-zone path; falls through to old logic which has the same `at_desk` veto. Mirrors the old-logic desk rule (was missing in Phase 2 → false-EXIT risk while sitting at desk).
4. **MIN_STAY guard added to EXIT_NEW_LOGIC branch**: `MIN_STAY_SEC` grace now also gates the door path and exit-zone path (it previously existed only in the old absence path) → a fresh entrant seen in door then lost by cam2/3/yolo within ~15s no longer gets EXITed right after entering (the real "เข้าแล้วกลายเป็นออก" hole). On guard, falls through to old logic which re-applies the same grace.
- **Current flags**: `ZONE_ENFORCE=False`, `EXIT_NEW_LOGIC=True` (enforced, with guards 3+4 above), `PENDING_ENTER=False`, `CAM1_SEEN_AS_DOOR=True`.
- **cam1 door signal (2026-09-26)**: cam1 (入口) is mounted waist-height and sees NO floor → foot-point polygons are meaningless for it (foot-point = bottom edge of the torso crop, which floats with distance from camera; the old bottom-strip polygon `0.7–1.0` accidentally behaved as a "very close to camera" proximity gate). Replaced by flag `CAM1_SEEN_AS_DOOR=True` (`access_control/config.py`): any successful face recognition at cam1 marks `last_door_seen` directly (detector.py cam1 branch passes `in_door=True`, skipping the polygon check). Rollback: set flag `False` → back to zones.json polygon. The cam1 `door` polygon in zones.json is UNUSED while the flag is True (kept as fallback data).
- **cam2 `exit` zone re-calibrated (working tree, zones.json mtime 2026-09-26 17:42)**: now the floor box x 0.535–0.67 × y 0.515–0.61 in front of the door (`zone_compare_cam2.jpg`, green). The committed HEAD polygon (x 0.58–0.77, y 0.035–0.60, the red door-height shape in that image) is gone. Still verify `📍 CAM2: ... in_exit=True` when standing at the door.
- **Still open**: YOLO cam cannot mark `last_door_seen` (function-local `current_frame_in_door` in `surv_detect_loop` + no `"yolo"` zone in zones.json) — harmless for now: old-logic fallback + yolo-desk veto protect insiders.
- **Re-validation checklist**: PASSED 2026-09-26 (user confirmed system stable, working well): ENTER fires Telegram (crash gone); no EXIT within 30s of ENTER; no repeated EXIT CANCELLED lines; blind-spot false EXITs = 0; stale cleanup still fires overnight.

### Phase 3 — PENDING ENTER with TTL + cancel log
- Door sighting creates `PENDING` (TTL 10–12s, reuse `ENTRY_WINDOW_SEC`); second cam confirms → `INSIDE` + Telegram + occupancy. Timeout → drop + log `Cancelled Entry` (no Telegram, no occupancy).
- PENDING never notifies and never touches `room_occupants`.
- Files: `access_control/state.py`, `access_control/state_machine.py` (ENTER branch only).
- Accept: hesitant/walk-past entries no longer ENTER; real entries still ENTER as before.
- Rollback: `PENDING_ENTER=False` (restores solo/cross ENTER).

### Phase 4+ — DEFERRED (do NOT start until 1–3 are stable)
- Direction vector + virtual exit line crossing; Guest temp IDs + tailgating handling; full enter/exit sequence check (`2+3+4 → 1`). Requires stable tracking + Re-ID — current hand-rolled IoU tracker (`_match_boxes`) is not ready.
