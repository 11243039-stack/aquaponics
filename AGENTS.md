# AGENTS.md — Aquaponics + Access Control (PROJECT-2026-main)

## 1. What this project is
Flask monolith (`app.py` ~1163 lines) combining:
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
- `CAMERA_MAPPING.md` and `camera_device_map.py` printout are STALE — do not trust. Use `python camera_setup.py` (STEP 2) to visually verify which physical camera is on which tile.
- Runtime backend is `cv2.CAP_MSMF`. Setup/test scripts use `CAP_DSHOW` — indices can differ between backends.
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
- ENTER (when `inside==False`): `cam1_solo (conf≥0.65)` OR `cam2_solo (≥0.65)` OR `yolo_solo (≥0.65)` OR `cam1+cam2 cross` within `ENTRY_WINDOW_SEC=12s`. Single camera can trigger ENTER. No sequence required.
- EXIT (when `inside==True`): since 2026-09-26 `EXIT_NEW_LOGIC=True` — door-zone/exit-zone paths (`last_door_seen`/`last_exit_zone_seen` + disappearance, with yolo-desk veto + `MIN_STAY_SEC=30` guard) run FIRST; the old absence path (`PRESENCE 30s` → `exit_pending` → `EXIT_CONFIRM 15s` → `EXIT_MAX_WAIT 30s` timeout) still runs as fallback in the same tick. Details in §11 Phase 2 hotfixes.
- `cam3` variable (`EXIT_WINDOW_SEC=8s`) is computed but not used in the decision beyond `cam3_still_sees` veto in new-logic paths.
- `detector.py:767-787` CAM4 proxy: unidentified body on logical cam3 sets `exit_pending` on longest-unseen insiders (cross-ref, no face needed). This is the only "last-camera = exit" behavior and lives outside the state machine.
- Occupancy: `record_entry`/`record_exit` maintain `room_occupants`; `_cleanup_stale_occupants` (300s, skips `last==yolo`) is a safety net.

## 6. INTENDED spec (user) vs gap
- Intended: last-seen decides (last=cam1 → inside; last=cam2/3/4 → exited); enter sequence `2+3+4 → 1`; exit `2+3+4` together; door-zone + disappearance = exit; walkway pass-through filtered; other-cam-still-sees vetoes EXIT.
- Gap: no sequence check, no ROI/polygon anywhere in repo (only face-size "penalty zone"), EXIT takes ~45s minimum and misses fast exits, walk-past corrupts state.

## 7. Zone calibration (in progress)
- Tool: `calibrate_zone.py` — pass LOGICAL id: `python calibrate_zone.py --cam 2` calibrates web 攝影機 3. Click = add point, right-click/`z` = undo, `c` = clear, `s` = save to `detection/zones.json` (normalized 0–1 coords), `q` = quit. Falls back to latest `detection/captures/*camN*.jpg` if live grab fails.
- `detection/zones.json` EXISTS (2026-09-26): cam1 has a `door` polygon (wide bottom strip 0.1–0.9 × 0.7–1.0), cam2 has an `exit` polygon. Current values are rough — re-calibrate before trusting them. Zone data feeds `surv_detect_loop` (foot-point in polygon) → `update_sighting(in_door/in_exit_zone)` → `last_door_seen`/`last_exit_zone_seen` in `state.py`, used by Phase 2 EXIT (§11). `ZONE_ENFORCE` is still False (drop-walkway not enforced). YOLO cam has no zone → cannot mark `last_door_seen` (see §11 known limitation).
- If a camera is moved, re-run calibration for that cam.

## 8. Key tuning knobs
- `access_control/config.py`: `ENTRY_WINDOW 12`, `CAM2_SOLO_CONF 0.65`, `PRESENCE 30`, `EXIT_CONFIRM 15`, `EXIT_MAX_WAIT 30`, `MIN_STAY 30`, `STALE 300`, `VOTE_REQUIRED 1 / WINDOW 12`.
- `detection/config.py`: `MIN_CONFIDENCE 0.70`, `SURV_DETECT_INTERVAL 0.5s`, `SURV_FACE_INTERVALS 1s`, `TRACK_CLEANUP 5s`, `UNKNOWN_DEFER 8s`.

## 9. Run / test
- `python app.py` (needs `.env`: `TELEGRAM_TOKEN`, `CHAT_ID`, `SECRET_KEY`; MySQL up; `database_setup.sql` applied).
- `python check_cameras.py` — list working indices. `python camera_setup.py` — visual STEP1 discover / STEP2 verify role mapping.
- Camera-logic smoke check (no app/DB needed, `-X utf8` because startup prints emoji): `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"` → must print `0 {1: 2, 2: 3, 3: 1}`; `python -m py_compile detection/camera_utils.py detection/capture.py detection/detector.py`.
- `python test_db.py`, `python test_cameras.py`, `python test_face_recog.py`, `python test_face_capture.py`, `python test_telegram_all.py`.
- Captures: `detection/captures/` (`entry_cam1_*`, `exit_cam3_*`, `exit_yolo_*`, `unknown_cam*`). Note: filenames use old role names (`exit_cam3` ≈ exit cam) — verify against web tiles before trusting a filename.
- Logs: `detection/detailed_log.txt` — debug log, **1-week retention**: `TimedRotatingFileHandler(when="W0", backupCount=1)` + `LOG_KEEP_DAYS=7` in `detection/log_utils.py` (rolls Mon 00:00, stale file rotated on startup, old `detailed_log.txt.*` purged). `system_events.log` (key events, 2MB×3), `detection_log_analysis.txt`.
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

### Phase 0 — Safety net (no behavior change) ✅ DONE 2026-09-23
- Add flags in `access_control/config.py`: `ZONE_ENFORCE=False`, `EXIT_NEW_LOGIC=False`, `PENDING_ENTER=False`.
- Add compare-log in `state_machine.py`: `old_decision vs new_decision` per tick; decision still follows OLD logic.
- Files: `access_control/config.py`, `access_control/state_machine.py` (log lines only).
- Accept: run 3–7 days, zero new errors, Telegram/DB/dashboard identical.
- Rollback: N/A (nothing enforced).

### Phase 1 — ROI spatial filter (lowest risk, highest payoff) ✅ DONE
- Calibrate `door` polygons via `calibrate_zone.py` → `detection/zones.json` (normalized 0–1). Re-run per cam if moved.
- Step 1a log-only: in `surv_detect_loop`, compute foot-point `(cx,y2)`, log `DROP walkway` vs `KEEP door` but still forward everything to the state machine as today.
- Step 1b enforce (`ZONE_ENFORCE=True`): drop walkway frames before face-rec / CAM4 proxy / `update_sighting`.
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
2. **`state_machine.py` log spam**: `↩️ EXIT CANCELLED — still visible (door logic)` printed EVERY 1s tick for every insider, because "door-cooled + still seen" is the NORMAL steady state of anyone inside. Misread as "system keeps trying to EXIT". Fix: full `print` only when `exit_pending` was actually set (transition tick); otherwise `dprint` (debug-gated).
3. **yolo-desk veto added to EXIT_NEW_LOGIC branch**: last-seen cam == `'yolo'` (desk, blind to other cams) → no auto-EXIT from door path or exit-zone path; falls through to old logic which has the same `at_desk` veto. Mirrors the old-logic desk rule (was missing in Phase 2 → false-EXIT risk while sitting at desk).
4. **MIN_STAY guard added to EXIT_NEW_LOGIC branch**: `MIN_STAY_SEC` grace now also gates the door path and exit-zone path (it previously existed only in the old absence path) → a fresh entrant seen in door then lost by cam2/3/yolo within ~15s no longer gets EXITed right after entering (the real "เข้าแล้วกลายเป็นออก" hole). On guard, falls through to old logic which re-applies the same grace.
- **Current flags**: `ZONE_ENFORCE=False`, `EXIT_NEW_LOGIC=True` (enforced, with guards 3+4 above), `PENDING_ENTER=False`, `CAM1_SEEN_AS_DOOR=True`.
- **cam1 door signal (2026-09-26)**: cam1 (入口) is mounted waist-height and sees NO floor → foot-point polygons are meaningless for it (foot-point = bottom edge of the torso crop, which floats with distance from camera; the old bottom-strip polygon `0.7–1.0` accidentally behaved as a "very close to camera" proximity gate). Replaced by flag `CAM1_SEEN_AS_DOOR=True` (`access_control/config.py`): any successful face recognition at cam1 marks `last_door_seen` directly (detector.py cam1 branch passes `in_door=True`, skipping the polygon check). Rollback: set flag `False` → back to zones.json polygon. The cam1 `door` polygon in zones.json is UNUSED while the flag is True (kept as fallback data).
- **Pending: re-calibrate cam2 `exit` zone**: cam2 (室內) DOES see the floor, but its current `exit` polygon was clicked mid-frame (y ≈ 0.37–0.56 = torso level, wrong). Re-run `python calibrate_zone.py --cam 2 --zone exit` and click the FLOOR area where a person heading out actually walks. Until then the exit-zone EXIT path may mis-mark `last_exit_zone_seen`.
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
