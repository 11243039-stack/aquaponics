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
- `access_control/door_gate.py` — live door gate: did the door really open? (§5, 2026-11-06, log-only)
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
- Measured live indices (MSMF, 2026-10-30, all 4 plugged): `yolo=0, cam1=3, cam2=1, cam3=2` (2026-09-26 values were `0 {1:2, 2:3, 3:1}` — A4tech indices shift on replug/reboot, roles come from device paths). Re-check: `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"`.
- **Physical layout since ≈2026-10-15** (user; checked against captures 2026-10-27/30). The `CAM_LABELS` roles in the table above are the OLD layout and are wrong now.
  - 攝影機 2 (logical 1) and 攝影機 3 (logical 2) are clipped to the door LEAF at its narrow glass window, about 1.5 m high.
  - 攝影機 2 looks INTO the lab and sees the faces of people walking out. 攝影機 3 looks OUT through the glass at the corridor and sees the faces of people arriving; glass reflections cause the blue streaks.
  - The door opens inward. In a photo taken from inside it swings to the RIGHT (toward the cabinet). Both door cameras turn with it, so while the door is open neither sees the doorway.
  - 攝影機 4 (logical 3) is inside, about 2.5–3 m in front of the door, and faces it, on the door axis or slightly left in that photo (never on the swing side). It sees entrants frontally and leavers from behind. It is connected since 2026-10-30.
  - 攝影機 1 (yolo) is the desk overview.
  - **Second door (user, 2026-11-03):** the lab has a second door into a classroom, at the far right end of the 攝影機 2 view. No camera watches it, and no rule knows about it.
    - People can leave or come back through it without the main door opening. On 11-01 the user was seen walking away outside at 12:35 and 12:37 and was back inside 1–6 min later with no main-door opening.
    - So "the main door did not open = still inside" is NOT safe. Someone in the classroom just goes unseen and is caught by EXIT T (60 min).
  - Intended roles: 攝影機 3 = first read outside; 攝影機 4 = confirm + count (both directions); 攝影機 2 = faces of people leaving; 攝影機 1 = still inside. Implemented log-only as the door shadow (§11).
- `CAMERA_MAPPING.md` and `camera_device_map.py` printout are STALE — do not trust. Use `python camera_setup.py` (STEP 2) to visually verify which physical camera is on which tile (stop `app.py` first — it holds the cameras). Since 2026-10-01 `camera_setup.py` reads its mapping from `camera_calibration.json` by default (`YOLO_IDX/SURV_IDX_MAP = None`); explicit indices are only for remapping. STEP 2 previews with MSMF (what app.py opens; indices still come from DirectShow enumeration, so a wrong room in STEP 2 = MSMF/DSHOW order mismatch). Save is offered only if all 4 previews were shown; it refuses incomplete or duplicate mappings, shows old→new device ids (vid/pid + instance, name, index), requires typing `SAVE`, writes `camera_calibration.json.bak` first, writes exactly the confirmed paths and restores the backup if the read-back differs. (Before this fix it had hard-coded `{1:1,2:2,3:3}` and a `y` would overwrite the real mapping.)
- Runtime backend is `cv2.CAP_MSMF`. Index enumeration (camera_utils/pygrabber) and most setup/test scripts use DirectShow (`CAP_DSHOW`) — indices can differ between backends. Exception: `camera_setup.py` STEP 2 previews with MSMF (what app.py opens).
- **Resolution test, 2026-10-27, MSMF, with app.py stopped.** All capture code still requests 640×480. Faces measured that day were a median 29–34 px against the recognizer's 112×112 input.
  - **640×480 is a centre crop.** It shows only part of each sensor, so higher modes show more of the scene and make objects bigger. Magnification was measured with ORB feature matches.
  - **攝影機 1 (C270).** 1280×720 and 1280×960 both give ×1.74. 1280×960 has the full field of view, wider than 640×480 in both directions.
  - **攝影機 2/3 (A4tech).** 1280×720 gives ×1.50 and 1920×1080 gives ×2.25. Asking for 1280×960 returns 1280×800 (×1.68). At 1920×1080, the 640×480 view covers x 238–1677 with full height.
  - **Frame rate and load.** Every mode ran at 30 fps with 0 read failures. Running all three at once at app rates (C270 1280×960 @10, A4techs 1080p @5) gave 0 failures and 0.46 CPU cores for capture.
  - **Per-frame cost.** YOLOv8n (~35–42 ms) and InsightFace on a head crop (~25 ms) cost about the same at every resolution. JPEG q50 encode is 0.8 ms at 640×480 and 5 ms at 1080p, but frames grow from 13–33 KB to 127–142 KB, so web streams should be downscaled.
  - **What a switch needs.** Scale or move the motion gate (`MOTION_PIXEL_THRESHOLD` counts pixels), re-check pixel thresholds (`MIN_FACE_CROP_WIDTH`, `CAM_PROFILE.min_size`), and recalibrate or transform `zones.json`, because the field of view changes.
  - 攝影機 3 shows strong blue light streaks (reflections) and is dark at night (mean brightness 55/255).
  - Scripts: `cam_res_test.py` and `res_analyze.py`, kept in the session scratchpad and not committed.
- **A4tech IDs can swap on a reboot with NO cable moved (found 2026-10-27).** Every A4tech (VID 09DA / PID 2695) reports the same serial `SN0001`.
  - Windows gives the serial-based ID (interface `6&26daa0e0`, parent `USB\VID_09DA&PID_2695\SN0001`) to whichever A4tech it enumerates first. The others get port-based IDs (root port 2 → `6&a197f95`, external hub port 4 → `7&1fabf1a1`).
  - So "device path = USB port" only holds for the port-based ones.
  - On 2026-10-27 the reboot moved `26daa0e0` from the hub (entrance) camera to the root-port-2 camera. Result: 攝影機 2 silently showed the 攝影機 3 camera, and 攝影機 3 went offline.
  - **Check the physical port:** `Get-PnpDeviceProperty -InstanceId <parent> -KeyName DEVPKEY_Device_LocationPaths`.
  - **Permanent fix (needs admin, not applied yet):** set `HKLM\SYSTEM\CurrentControlSet\Control\usbflags\IgnoreHWSerNum09DA2695` = binary `01`, then replug or reboot. After that every A4tech gets a port-based ID, and the calibration must use them (`cam2` = `6&a197f95`).
  - Until it is applied: after every reboot, compare the web tiles with the expected views before trusting ENTER/EXIT.
- Calibration since 2026-10-27 11:33 (backup `camera_calibration.json.bak-20261027_113347`): `yolo`=Logitech `6&1bea6145`, `cam1`=hub camera `7&1fabf1a1`, `cam2`=root-port-2 camera `6&26daa0e0` (serial ID, see above), `cam3`=`7&2e385a7b` (not present; 攝影機 4 not plugged in). **Updated 2026-10-30** (backup `camera_calibration.json.bak-<ts>`): 攝影機 4 reconnected and is a NEW device instance — `cam3`=`6&6abc77d&1` (A4tech, index 2, verified live = exit/door view). All 4 roles resolve; app.py picked it up without a restart (surv loop re-reads calibration every 30 idle loops / ~15 s).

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
- `detector.py` (`if cam_id == 3 and not identified_any`) CAM4 proxy: unidentified body on logical cam3 sets `exit_pending` on longest-unseen insiders (cross-ref, no face needed). This is the only "last-camera = exit" behavior and lives outside the state machine.
  - **Disabled since 2026-10-30** (`CAM4_EXIT_PROXY = False`, `access_control/config.py`). 攝影機 4 now hangs inside facing the door, so it sees guests and people's backs all day; the evening it was plugged in, insiders got `pending=True` 27 times.
  - When disabled, `🧪 CAM4 proxy OFF … would have set EXIT PENDING for [...]` goes to `detailed_log.txt`. `True` restores the old behaviour.
- Actual thresholds (verified 2026-10-01): every solo ENTER rule needs conf ≥ `CAM2_SOLO_CONFIDENCE = 0.55` (not 0.65); cross has no conf test; `cam1_solo` is blocked for 12 s after ANY unidentified track at cam1 (including the entrant's own not-yet-recognized frames). Door-path EXIT fires at `max(door+15, last cam2/3/yolo+30, enter+30)` → typically ~30 s, not 45 s. `EXIT_MAX_WAIT` branch is practically unreachable.
- Occupancy: `record_entry`/`record_exit` maintain `room_occupants`; `_cleanup_stale_occupants` (300s) is a safety net. It skips anyone whose last camera is yolo (desk), but since 2026-11-05 only until `DESK_STALE_SEC = 3600` (`access_control/config.py`): no camera for 60 min → EXIT (DB row + `🚪 EXIT | name | desk timeout …`, no Telegram). Before, the skip was forever (problem 3): 6 ghosts 10-27..11-05, up to 30 h — on 11-05 a 30-h std2 ghost sat on the web next to a guest. Replay of 10-27..11-05 STATE lines: closes all 6; one case (Std001 10-29, re-seen by a 攝影機 1 face read after 70 min) would have been EXIT + re-ENTER. `0` = old behaviour.

- **Live door gate (2026-11-06, user OK "⭐ ทำเลย"; LOG-ONLY, flags `LIVE_EXIT_NEEDS_DOOR = False`, `LIVE_ENTER_NEEDS_DOOR = False` in `access_control/config.py`).**
  - **Why.** Replay 10-31..11-05 (live 🚪 lines vs shadow DOOR lines): of 145 live EXITs only 33 had a door opening ≤ 120 s before; of 106 `cam2 solo` ENTERs (攝影機 3 alone) only 19 had one within ±60 s; `cam1 solo` 40 (18), `yolo solo` 6 (5). The rest were people sitting unseen for 30 s (EXIT) and people in the corridor (ENTER) — the 30-s flapping (§11 item 2).
  - **G1 (EXIT).** Every live EXIT — door path, exit-zone path, absence and absence-timeout paths (one helper `state_machine._execute_exit`, the four copies moved there unchanged) and the 300-s stale cleanup — needs a door opening that started after the person's ENTER and was still open at, or opened after, their last INSIDE sighting (攝影機 2 / 4 / 1; 攝影機 3 looks out). Without one the stale cleanup waits `LIVE_GATE_NO_DOOR_STALE_SEC = 3600` unseen (silent EXIT, like the desk timeout). The desk timeout, startup restore and `/api/room/reset` are not gated. MIN_STAY / desk veto still come first.
  - **G2 (ENTER).** An ENTER resting on 攝影機 3 alone (`cam2 solo`, `cam1+cam2 cross`) needs a door opening at / after that 攝影機 3 read (±`LIVE_GATE_TOL_SEC = 5`). `cam1 solo` (攝影機 2) and `yolo solo` are inside cameras, not gated.
  - **Door data.** `door_vision._forward` sends every open / close / stuck to `door_gate.on_door` (with door_logic's episode number), and the door loop sends a heartbeat 4×/s. The gate answers only if the monitor has been healthy without a break since the reference time (references learned, BOTH door cameras delivering frames, heartbeat ≤ 3 s old); otherwise "not checked" → the old rule decides. It never holds anyone on missing data. 10-31..11-05 had no door-camera dropout after start-up.
  - **Log-only now.** Decisions are byte-for-byte the old ones (`test_live_gate.py` part J: 432 people × 4 ticks against commit 4606f06, 4 monitor/flag set-ups, + stale cleanup). Every live EXIT and every gated ENTER gets `🚧 GATE  | name | EXIT (door path): ok / would hold / not checked — …` in `system_events.log`; a "would hold" is followed until it is clear what enforcing would have done → one `… then: …` line (seen again → no EXIT · door #n → EXIT Ns late · 60 min → silent stale EXIT · corridor → no ENTER · old rule's EXIT first → never entered · monitor went down). `door_shadow_report.py` has a "Live door gate" section counting them.
  - **Enforced (flag True).** A held EXIT writes one `HELD` line and waits (no Telegram, no DB) for a door opening, or 60 min unseen (stale). Seen again by an inside camera → `then: seen again` and `exit_pending` is cleared (the absence path starts over). A held ENTER waits for the door; `then: … no ENTER` after `LIVE_GATE_FOLLOW_SEC = 60` without 攝影機 3.
  - **Known gaps.** A real exit through a door the monitor missed (opened only a crack, or propped open since before — the stuck re-learn) waits until the next opening or 60 min. Someone sitting unseen when the door opens for someone else can still be EXITed (much rarer than the 30-s rule). A corridor bystander in 攝影機 3 view when someone else opens the door can still ENTER.
  - **Enable order.** Run log-only 1–2 days, check the "Live door gate" report (would-hold EXITs that ended "seen again" = fake EXITs avoided; "door #n … EXIT Ns late" = real exits delayed), then G1, then G2 — one flag at a time. B1 (§11) may follow G1: its blocker was the 30-s door rule.

## 6. INTENDED spec (user) vs gap
- Intended: last-seen decides (last=cam1 → inside; last=cam2/3/4 → exited); enter sequence `2+3+4 → 1`; exit `2+3+4` together; door-zone + disappearance = exit; walkway pass-through filtered; other-cam-still-sees vetoes EXIT.
- Gap: no sequence check; zones exist but are log-only / partly used (§7); door-path EXIT is ~30 s but fires on a mere 30 s absence from cam2/3/yolo (see §11 status 2026-10-01); walk-past and identity transfer corrupt state.

## 7. Zone calibration (in progress)
- Tool: `calibrate_zone.py` — pass LOGICAL id: `python calibrate_zone.py --cam 2` calibrates web 攝影機 3. Click = add point, right-click/`z` = undo, `c` = clear, `s` = save to `detection/zones.json` (normalized 0–1 coords), `q` = quit. Falls back to latest `detection/captures/*camN*.jpg` if live grab fails.
- `detection/zones.json` EXISTS: cam1 `door` polygon ≈ x 0.28–0.66 × y 0.32–0.99 (UNUSED while `CAM1_SEEN_AS_DOOR=True`; cam1 sees no floor, foot-point is pinned to the frame bottom), cam2 `exit` = floor box in front of the door x 0.535–0.67 × y 0.515–0.61 (green box in `zone_compare_cam2.jpg`). The old `point_in_poly` formula made `x_intersect ≈ cx`, so the result was effectively inverted horizontally (often True for points OUTSIDE the polygon within its y-band, False inside); it was fixed in the uncommitted working tree before 2026-09-29 — `in_door`/`in_exit`/`last_exit_zone_seen` from before the fix are unreliable. Zone data feeds `surv_detect_loop` (foot-point in polygon) → `update_sighting(in_door/in_exit_zone)` → `last_door_seen`/`last_exit_zone_seen` in `state.py`, used by Phase 2 EXIT (§11). `ZONE_ENFORCE` is NOT IMPLEMENTED (only printed in logs — changing it has no effect; same for `PENDING_ENTER`). YOLO cam has no zone → cannot mark `last_door_seen` (see §11 known limitation).
- If a camera is moved, re-run calibration for that cam.

## 8. Key tuning knobs
- `access_control/config.py`: `ENTRY_WINDOW 12`, `CAM2_SOLO_CONFIDENCE 0.55` (all solo rules), `PRESENCE 30`, `EXIT_CONFIRM 15`, `EXIT_MAX_WAIT 30`, `MIN_STAY 30`, `STALE 300`, `DESK_STALE 3600` (2026-11-05, 0 = never), `VOTE_REQUIRED 1 / WINDOW 12`.
- Door gate (§5, 2026-11-06): `LIVE_EXIT_NEEDS_DOOR` / `LIVE_ENTER_NEEDS_DOOR` (both False = log-only), `LIVE_GATE_TOL_SEC 5`, `LIVE_GATE_NO_DOOR_STALE_SEC 3600`, `LIVE_GATE_FOLLOW_SEC 60`.
- **Names (2026-11-06, user OK).** `SHOW_DISPLAY_NAMES = True`, `ENFORCE_ACCESS_WINDOWS = False` (`access_control/config.py`).
  - **The bug.** `detector.py` / `notifications.py` imported `access_rules_cache` by value, so they always saw `[]` (§11 item 6). Every name was the face folder (std2 instead of TT), and the windows were never checked.
  - **Now.** Both read `rules.access_rules_cache` live. `recognize_face` returns `face_folder` next to the display name, so no name → folder lookup is needed. The web, Telegram, `system_events.log` and new DB rows say TT.
  - **Old rows.** `/api/room/history` shows each row with the person's current name (rows before this hold folders), and search matches both.
  - **The guest feature.** Its Telegram and web list map folders through `door_logic.display_name_fn`; its log lines keep folders. `door_shadow_report.py` maps the names back to folders from `authorized_personnel` (`--no-db` skips it).
  - **Windows stay off.** `ENFORCE_ACCESS_WINDOWS = False` keeps everyone authorized, as before, and writes `🧪 ACCESS TT: outside window 08:00-17:00 — would be unauthorized` to `detailed_log.txt`.
  - **Before turning windows on.** Fix the DB windows first: std2 08:00–17:00 would get 🚨 every evening.
  - **A rare edge.** If MySQL is down when app.py starts, names are folders until the cache loads. A person who entered under the folder name then exits under the display name: the DB rows pair by folder and stay fine, but the in-memory `room_occupants` key (unused by the web) is left behind.
- `PERSON_NOTIFY_COOLDOWN_SEC 600` (`access_control/config.py`, live since 2026-10-27 21:29) affects only Telegram ENTER/EXIT messages, never the decision.
  - **How it behaves.** At most one message per person per 10 minutes; the first goes out at once. ENTER/EXITs during the cooldown are held. When the cooldown ends, only the final one is sent, and only if it differs from the last message sent; it keeps its original time and says how many events were merged.
  - **What it replaces.** While it is on, the old 60-s ENTER debounce is bypassed, because that debounce dropped ENTERs and the final state could then never be sent.
  - **Logging.** DB rows and the `🚪` lines in `system_events.log` are unchanged. Held and flushed messages log `🔕/🔔 NOTIFY`.
  - **Testing.** Replaying 2026-10-27 sent 8 messages instead of 17. With the value set to 0, the result is identical to the old code: 644 replayed events gave the same messages and DB calls.
  - **Rollback:** set it to 0.
- `detection/config.py`: `MIN_CONFIDENCE 0.70`, `SURV_DETECT_INTERVAL 0.5s`, `SURV_FACE_INTERVALS 1s`, `TRACK_CLEANUP 5s`, `UNKNOWN_DEFER 8s`.

## 9. Run / test
- `python app.py` (needs `.env`: `TELEGRAM_TOKEN`, `CHAT_ID`, `SECRET_KEY`; MySQL up; `database_setup.sql` applied).
  - Caveat: `database_setup.sql` and most of `test_db.py` still describe a `sensordata` table that does not exist. The real tank tables are `tank1–3` (`id, Timestamp, DO_mgl, Temperature_C, pH`; filled by Node-RED; no index on `Timestamp`).
- `requirements.txt` (repo root since 2026-10-27; the old `detection/requirements.txt` had `ultrasonics` and unused deepface/tf-keras). It is pinned to the versions running on the lab PC; `pip install --dry-run --no-index -r requirements.txt` passes there.
- Small fixes 2026-10-27 (no flag; no ENTER/EXIT change):
  - **Removed routes.** `/api/sensor-data` and `/api/sensor-history/<hours>` read the missing `sensordata` table. `/api/detection-stats`, `/api/occupancy`, `/api/room/events`, `/api/detection-history` and `/api/send-trend-alert` were called by no page.
  - **Tank queries.** The latest-value query orders by `id` (≈0.2 ms instead of ≈140 ms). `id` and `Timestamp` rise together; checked, 0 rows out of order.
  - **Tank charts.** `/api/sensor-history/tank/<id>/<hours>` returns at most 720 points: the min and max of each time slice, so short out-of-range spikes stay visible. Zeros are excluded. `hours` is clamped to 1–744. The query still scans the whole table (~130–220 ms) because `Timestamp` has no index; adding one is a DB change that needs approval.
  - **index.html.** Added a 登出 button. The two 攝影機 1 switches had the same id, so the one on the card did nothing; they now stay in sync and drop the MJPEG `src` when off, which really closes the stream. Since 2026-11-03 (user asked) only the header 📷 switch is left; the card's switch and 開啟 label were removed. That switch now turns off ALL four streams on that page (攝影機 1–4, `src` dropped, "攝影機已關閉" shown, 放大 disabled). It is view-only: detection keeps running, and a page reload starts with it on. The enlarge-modal title now shows the web name (`攝影機 ${camId + 1}`).
  - **tank.html.** The 7-day chart shows dates on its axis.
- **Person boxes on the 攝影機 2/3/4 web streams** (2026-11-02, user asked; display only, flag `SURV_DRAW_BOXES` in `detection/config.py`).
  - **Boxes and count.** The boxes come from the last YOLO run of `surv_detect_loop`, through the hook `capture.note_surv_boxes`. The bottom-right corner shows `People: N`.
  - **Names.** The door-shadow tracker supplies a box's name (`capture.surv_box_names`, set in `door_vision._Reader.process`). A named box is dark green with the folder name. Every other box is bright green `Person NN%`, as on 攝影機 1.
  - **How long boxes stay.** A still scene (motion-skipped, so no YOLO run) keeps the last boxes for up to `SURV_BOX_MAX_AGE = 35` s. A YOLO run that finds nobody clears them.
  - **Where they are drawn.** `surv_capture_loop` draws on the frame after the raw frame is encoded and stores the result in `surv_view_frames`. `generate_surv_stream` sends that copy and falls back to the raw frame.
  - **What stays raw.** `surv_frames`, which feeds detection, face enrollment and capture-guide, and `latest_raw_frames`, which feeds event captures.
  - **Rollback:** set `SURV_DRAW_BOXES = False`.
- **Door gate tests.** `python -X utf8 test_live_gate.py` gives 92 checks with no cameras, DB, Telegram or log files.
  - **What it covers.** The gate logic, both flag settings on scripted scenarios with a fake clock, stale cleanup, and a raising gate (the decision goes ahead).
  - **Other parts.** door_vision → gate forwarding, and the report parsing the GATE lines.
  - **Equivalence check.** It also confirms the decisions with the flags off match commit 4606f06.
- **Names and sign-up tests.** `python -X utf8 test_names_web.py` gives 41 checks.
  - **What it covers.** `face_utils._named_result`, `rules.display_name`, and detector `_rules` / `_folder_of`.
  - **Also.** The ENTER Telegram text with windows on / off, and the sign-up routes and room history against a fake DB that records every statement.
- **Sign-up closed (2026-11-06, user OK).** `ALLOW_PUBLIC_REGISTER = False` (`app.py`).
  - **Who can add accounts.** `/register` and `/api/register` need a logged-in user. The only exception is the first run, when the `users` table is empty.
  - **Where to do it.** The index header has a 新增帳號 link (hidden on phone width). The creator stays logged in.
  - **Login page.** `login.html` shows 立即註冊 only when `/api/register/open` says so.
  - **Usernames.** New ones must be 3–32 characters, with no `| < >` or control characters.
  - **Logging.** Every new account is logged as `👤 AUTH | account X created by Y`.
  - **Still open.** The 7 existing accounts were made while sign-up was open (May–Sept, several look like tests). Every account still has full rights, and MySQL root has no password.
- **XSS (2026-11-06).** Names and server text that go into `innerHTML` now pass `escHtml` in `index.html`, `personnel.html` and `history.html`.
  - Personnel and history `onerror` / `onclick` handlers no longer splice a name into JS. They use `data-name` / the loaded list instead: an escaped `'` turns back into `'` inside an attribute.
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

- **Door shadow (2026-10-30, log-only, §11 "Door shadow").**
  - Log: `detection/door_shadow_log.txt` (daily, kept 14 days). Line format: `time | KIND | who | detail`. KIND is one of:
    - decisions: ENTER, CORRECT, EXIT, PENDING, NOENTER, CAND, CANCEL
    - inputs: READ, TRACK, DOOR
    - summaries and reference events: EPISODE, GUEST / GUESTOUT / GUESTBACK / GUESTHINT (訪客 / 陌生人, 2026-11-05), DOORREF, DOORSCORE, COUNT (people in 攝影機 2 view, 2026-10-31)
    - housekeeping: HINT, STATE, INFO, ERROR
  - Snapshots of every door open/close/reference event go to `detection/door_debug/` (kept 3 days). Check them by eye after moving any door camera.
  - GUEST photos (the clearest stranger face of each new person) go to `detection/guest_captures/` (kept `GUEST_PHOTO_KEEP_DAYS = 30`, gitignored).
  - Report: `python -X utf8 door_shadow_report.py [--date YYYY-MM-DD] [--truth door_truth.csv --alias jiabao=std002]` reads only log files and is safe while app.py runs. It prints door stats, shadow vs live decisions, reads per camera, door episodes and a per-person timeline.
  - With `--truth` (the team's record, lines `2026-10-31 09:15:20,std002,in`) it prints accuracy = matched / (real events + extra decisions). The enforce target is ≥ 95 %.
  - Tests: `python -X utf8 test_door_shadow.py [--reader] [--smoke]` (2026-11-06: 172 checks without flags, 180 with `--reader --smoke` while the reader part skips itself; the smoke part stubs the guest Telegram and writes guest files to a temp folder; since 11-06 it no longer writes "DOOR SHADOW: started" into `detailed_log.txt` — the lines 11-05 17:19–23:05 and 11-06 19:57 came from test runs, not app starts). Covers decision rules with fake time, the door monitor on synthetic frames, the tracker, the 攝影機 2/3 frontal rules and COUNT through a stub reader, and monitor → door_logic forwarding.
    - `--reader` adds the real face model on the 2026-10-30 captures; it skips itself once those files are deleted (24 h).
    - `--smoke` runs the real `door_vision.start()` threads with fed frames.
    - The tests remove the log handler, so they write nothing to `door_shadow_log.txt`. The smoke test points `DEBUG_DIR` at a temp folder.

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
3. Last camera = yolo → no EXIT path ever fires (desk veto, at_desk, stale-cleanup skip) → stuck inside (09-30: std2 `gone=35490s`). **Fixed 2026-11-05:** `DESK_STALE_SEC = 3600` (§5 Occupancy).
4. yolo `track_identity` is only cleaned while someone is in view → phantom 'yolo' sightings / "yolo solo" ENTER for the previous person.
5. Only ONE identified person per surveillance camera per cycle reaches `update_sighting` (`final_result`), zone foot-point uses the first box only.
6. `access_rules_cache` imported by value in `detector.py` / `notifications.py` → always `[]` → `is_active` / access windows never enforced, names = folder names, 🚨 never sent (regression from the fc52ca9 module split). Enabling it with the default 08:00–17:00 windows will flag everyone after 17:00 — fix DB windows first. **Fixed 2026-11-06 for names** (`SHOW_DISPLAY_NAMES`); windows still off (`ENFORCE_ACCESS_WINDOWS = False`), §8.
7. cam1 vote force-accepts `candidate` from below-threshold rejections (stranger → registered person after ~5 frames).
8. Face size "penalty" RAISES the distance threshold (looser for small faces): 11/55 accepted matches passed only because of it (conf 0.47–0.51).
9. Security still open: anyone can `/api/register` and every account has full rights (camera feeds, delete personnel, room reset, arbitrary Telegram via `/api/send-sensor-message`); MySQL `root` with empty password. **2026-11-06:** sign-up closed to logged-in users and XSS through names fixed (§9); full rights per account and MySQL root remain. Aquaponics alerts are computed in the browser (no open tab = no alert; N tabs = N duplicate Telegrams).
- Do NOT "fix" face_utils by moving the same-person shortcut above the threshold check — 778/1029 rejections have the same folder in top-2 (incl. dist 0.64), so it would accept strangers.
- Log analysis corrections: camera reconnects are NOT ~13/day — 5,358 of 5,383 happened on 2026-06-04 alone. ENTER−EXIT imbalance in `system_events.log` before 2026-10-01 is mostly unlogged EXITs (119 ENTER→ENTER pairs when ROOM RESET counts as an exit; ~129 without), not people stuck inside. Also: names switched from display names (June: Tongen, jiabao, TT) to folder names (Sept: Std001, std002, std2) because of item 6 — they are the SAME three people, so per-name tables double count.

**Group A fixes applied 2026-10-01 (plain bug/security/logging fixes, no ENTER/EXIT decision changed, no flag):** face_folder path guard (`face_utils._face_dir`, `face_photo_path`; `..`/`.`/''/separators and Windows aliases — 8.3 short names, junctions, `::$INDEX_ALLOCATION` — refused (trailing dot/space: see follow-ups below), rmtree only inside `faces_db/`), new personnel folder names `[\w-]` only + de-duplicated (`_2`, `_3`…) against both DB rows and existing folders on disk, `/api/room/reset` writes an EXIT row + elog per insider, `/detection-image/` path-traversal guard, `/api/sensor-history/<hours>` requires login, random `SECRET_KEY` fallback instead of a hard-coded one, `camera_setup.py` reads calibration + guarded save, `log_error` for loop/DB/Telegram/face errors, `elog` for stale/timeout/startup EXITs and VOTE FORCE, `room_events.cam_id` = triggering camera (ENTER) / last-seen camera (EXIT) with yolo = 0 (was hard-coded 1/3), `log_room_event` / `insert_detection_log` connection-failure fix, entry_/exit_ captures deleted after `CAPTURE_EVENT_KEEP_DAYS=30`, stale cleanup no longer depends on the captures dir existing, door/zone-cancel and VOTE THRESHOLD lines via `dprint_on_change`, cam1 zone log no longer says "DROP walkway". Takes effect after restarting `app.py`.
- Input-side behaviour changes (failure conditions only): (1) `insert_detection_log` used to open the MySQL connection outside its try, so during a DB outage `yolo_capture_loop` raised on every YOLO-run frame and the continuous per-frame yolo feed (`update_sighting` for all `track_identity`) was skipped — only newly identified tracks still reached the state machine via `face_recognition_loop`. Now the error is caught and the per-frame yolo feed keeps flowing. (2) `cleanup.py` runs stale cleanup in its own try, so a capture-retention error (e.g. a locked file) no longer skips that cycle's stale EXIT.
**Group B (2026-10-25) — implemented LOG-ONLY, all flags `False`, NOT enforced yet.** Each fix has its own flag; with the flag `False` the decision is byte-for-byte the old one (verified: old vs new detector replayed through 11 scripted scenarios → identical call sequences) and a `🧪 Bx` line in `detailed_log.txt` shows where the new rule would differ. Simulation tests: 29/29 (flag OFF reproduces the bug, flag ON fixes it).
| Flag | File | Fixes (status-update item) | `🧪` log when OFF | ON behaviour |
|---|---|---|---|---|
| `FRESH_TRACK_IDS` (B1) + `TRACK_MAX_MISSES=2` | `detection/config.py` | 1 — identity transfer | `🧪 B1 CAMn: new track t inherits cached identity X … without face-rec` | cam 2–4 track ids never repeat; a motion-skipped cycle keeps tracks; a track and its cached identity are dropped only after YOLO misses it `TRACK_MAX_MISSES`+1 runs in a row (~1.5 s); a still person keeps their id across motion skips. (Replaces the earlier blanket "clear on empty detection" draft.) |
| `YOLO_SIGHTING_CURRENT_ONLY` (B2) | `detection/config.py` | 4 — 攝影機 1 stale identity | `🧪 B2 YOLO: X sighted via track t, which is not in this frame` | yolo loop feeds `update_sighting` only for track ids in the current frame. **Enforced 2026-11-05** (`True`): 96 `🧪 B2` lines 10-27..11-05. While someone is in view a stale track lives ≤ ~5 s (face-rec cleanup), but after an empty room the first YOLO run re-sighted the previous person, hours old. |
| `MULTI_PERSON_SIGHTINGS` (B3) | `detection/config.py` | 5 — one person per camera per cycle | `🧪 B3 CAMn: also identified [...] but only X reaches update_sighting` / zone-from-first-box line | every identified person (one per name, best conf) is fed, each with the zone flags of their own box (`_feed_surv_sighting` = the old per-camera branch, moved out unchanged) |
| `CAM1_BLOCK_PERSISTENT_UNKNOWN_ONLY` (B4) | `access_control/config.py` | entrant blocks own cam1_solo | `🧪 B4 X: cam1_solo blocked=… (any) vs blocked=… (persistent)` (state machine) | cam1_solo is blocked only by a track unidentified for ≥ `UNKNOWN_DEFER_SEC` (a real stranger); `state.cam1_last_any_unknown_time` / `cam1_last_persistent_unknown_time` are always recorded |
- **Not in Group B yet (need team decisions):** door-path EXIT rule (item 2 — needs door layout / which camera sees faces on the way out), desk timeout (item 3 — how many minutes unseen = left), vote fix (vote is disabled anyway: `SURV_VOTE_CAMS=set()`), cam3 exit-zone flag (`_feed_surv_sighting` cam3 branch still passes no `in_exit_zone`).
- **Enable order** (B2 enforced 2026-11-05; one at a time, after the cameras are re-wired and verified with `camera_setup.py` STEP 2, ≥ 2–3 days of `🧪` lines each): B2 → B3 → B1 together with the door-path EXIT fix (item 2) → B4. **B1 must not be enforced before item 2 is fixed** — fewer (correct) sightings make the current 30-s door rule EXIT real people more often. **B4 after B1** — while identities still transfer, removing the self-block would only make the false ENTERs happen sooner. Judge B1 by: count of `🧪 B1 … inherits` lines with a long "id last seen" gap (= real transfers) vs short gaps (same person re-detected).
- Follow-ups 2026-10-11: `_face_dir` again accepts legacy names whose only difference is Windows' trailing dot/space stripping (e.g. old row `John_Jr.` → folder `John_Jr`; refusing it made such people un-listable and un-deletable while still recognized) — new names can't produce this; Windows device names (NUL/CON/COM1…) refused (`face_utils.is_reserved_name`, add_personnel appends `_person`); `face_recognition_loop` body wrapped in try/except + `log_error` (an exception used to kill the 攝影機 1 face thread for good).

**Door shadow (2026-10-30) — LOG-ONLY, first version ran 2026-10-30 21:43; the revised version below (22:10 review) is live since 2026-10-31 15:15 (app.py restart); replaces the planned "item 2 door-path EXIT fix" and is the user's agreed design.** It never touches `person_state`, `room_occupants`, the DB or Telegram. The live system still uses the old rules (§5).

Flags: `DOOR_SHADOW = True` (`detection/config.py`, False = no shadow threads, no extra model). `CAM4_EXIT_PROXY = False` is the only live change (§5).

Files:
- `detection/door_vision.py`: door monitor, shadow face reader, tracker, threads.
- `access_control/door_logic.py`: the decider, pure logic, unit-tested.
- Hooks in `detector.py`, each one line and never raising:
  - `submit_surv` after every surv YOLO run
  - `note_yolo_read` on fresh 攝影機 1 recognitions
  - `note_yolo_presence` for 攝影機 1 tracks in the current frame
  - `note_still` on every motion-skipped surv cycle (2026-10-31). It is only queued; the reader thread refreshes the tracks seen in the last YOLO run. Without it a person standing still expired after 10 s and came back under a new id at the 30-s forced run.
- `app.init_system` calls `door_vision.start()`.

**1. Door monitor.**
- How it works: 攝影機 2 and 3 are on the door leaf, so an opening door swings both views away from their closed-door reference at the same time.
- Score: NCC on an 80×60 blurred grey image with person boxes masked; ≥ 0.60 = match, ≤ 0.50 = mismatch.
- **OPEN** needs every door camera swung away for 2 samples (4 Hz): all of them mismatch, or covered by a person (occluded), with at least one clear mismatch.
- **CLOSED** after 3 samples with one view back (match).
- **Why both cameras must agree (revised 22:10):** at 22:08 the lab lights were switched off. 攝影機 2 dropped to 0.16, but 攝影機 3 only to 0.70 (its glass reflections vanished). The first rule ("some mismatch, none match") took that for a 4-minute opening and made a false EXIT D.
- **Checked on that evening's real snapshots:**

  | Event | 攝影機 2 | 攝影機 3 |
  |---|---|---|
  | Real opening | 0.38 | 0.08 |
  | Real opening | 0.32 | −0.03 |
  | Lights off | 0.16 | 0.69 |

  The new rule opens for both real openings and not for the lights.
- References:
  - **Learned automatically** once a view has been still and empty for 3 s.
  - **Follow slow light changes** from background pixels only.
  - **Re-learned when one view changed alone** for 30 s while the other matched (lights switched).
  - **Both re-learned when both views changed** but the door counts as shut, for 60 s with still views (lights switched; 攝影機 3 sits "between").
  - **Re-learned when "open" lasts 10 min** with still views (stale). Since 2026-10-31 this `stuck` event also closes the door in door_logic (`door_vision._forward`). Before that only the monitor switched to "shut": door_logic kept the door open from 10-30 22:57 to 10-31 06:37 (a corridor light change under the old OPEN rule). During that time no new door episode, and so no EXIT D, was possible, and any frontal 攝影機 4 track counted as "new at the opening".
- Every change saves a snapshot to `detection/door_debug/`.
- Thresholds are first guesses; **calibrate with real door openings** (DOOR/DOORSCORE lines + snapshots).

**2. Shadow face reader.**
- **Crop:** wider than the live one — the top of the person box down to min(box height, 1.2 × box width).
- **Frame:** the current frame with its own boxes.
- **Own model:** its own InsightFace instance (detection + 3D landmarks for pose + recognition, 2 ORT threads, ≈ 0.5 GB RAM, ≈ 250 ms per read). Recognition only runs for faces big and sharp enough to be accepted.
- **Own tracker:** ids never repeat. Reads every 0.8 s; every 4 s for a track already read twice as the same member, unless it walks toward 攝影機 2; every 2 s after 5 no-face reads.
- **Acceptance:** the live rule, unchanged (`CAM_PROFILE` thresholds + margin).
- **Offline result (2026-10-30 攝影機 2/3 captures, 52 person boxes):**

  | Crop | Face found | Accepted |
  |---|---|---|
  | live top-30 % | 3 | 0 |
  | shadow (wider) | 36 | 18, all the right person |

**3. Rules (`access_control/config.py` SHADOW_*; revised 2026-10-30 22:10 after a full review).**
- **Core principle: the closed door separates inside from outside.**
  - Once the door has been shut for 1 s (`SHADOW_SETTLE_SEC`), 攝影機 2 and 4 can only see people inside. 攝影機 1 (desk) is always inside.
  - While the door is open, 攝影機 4 can see someone standing outside through the doorway, and the door-leaf cameras are turned away. So sightings during an opening prove nothing on their own.
  - This needs no knowledge of exactly where 攝影機 4 hangs.
- **ENTER A:** 攝影機 3 read, then 攝影機 4 read of the same member within 15 s (3 s order tolerance).
- **攝影機 3 counts frontal faces only** (user rule 2026-10-31; `SHADOW_CAM3_MAX_YAW/PITCH = 35`). A side-on or pose-less 攝影機 3 read is logged as `READ … | side — ignored` and used for nothing: no rule A, no track identity, not "outside at door" in EPISODE. The live system has no pose check (a lone 攝影機 3 match can still ENTER live as `cam2 solo`).
- **ENTER B:** a 攝影機 4 read that meets all of:
  - frontal (|yaw|, |pitch| ≤ 35°) and clear (face ≥ 28 px)
  - during an opening (open, or ≤ 10 s after it shut)
  - by a 攝影機 4 track that started at that opening; someone already standing in view does not count
- **Door shut at the read → ENTER at once. Door still open → PENDING.** A pending ENTER is confirmed by:
  - the same 攝影機 4 track growing ×1.25 (walked in), or
  - any inside sighting of X after the door shut: a 攝影機 2/4 read, an identified 攝影機 2/4 track, or a 攝影機 1 read or presence.
  - No sign within 20 s after it shut (120 s max) → **NOENTER**: talked at the open door, or looked in and left.
- **CORRECT:** a 攝影機 1 read of someone outside → inside, silently.
  - **Also a 攝影機 2 read with the door shut** (user OK 2026-10-31). 攝影機 2 hangs on the inside of the door leaf, so with the door shut for ≥ 1 s it sees only the room; it also turns away from the doorway when the door opens.
  - Why: on 10-31 16:52, after a restart, the shadow missed the user's real exit. 攝影機 2 had a perfect near read (frontal, 79/172 px), but the shadow had never learned they were inside. Replayed with this rule: CORRECT, then EXIT D 15 s after the door shut.
  - A single near read both corrects and starts the exit check.
  - That 攝影機 2 track's own later sightings do not count as "evidence". So if the match was wrong, EXIT T after 60 min is silent. A read by another track or another camera counts.
  - It is still never an ENTER, so it never notifies.
  - **Frontal faces only** (2026-11-01, user asked; same `SHADOW_CAM2_MAX_YAW/PITCH = 35`). A side-on or pose-less 攝影機 2 read of someone outside is logged once per track as `HINT … side-on read … no CORRECT`. Someone already inside still gets it as evidence.
    - Why: two of the 11-01 CORRECTs came from side-on reads (12:12:58 yaw +50; 12:43:28 yaw −56, 51 px, 0.63).
    - Replay of 11-01: both CORRECTs come from the next frontal read instead, 1 s and 10 s later. No ENTER or EXIT changed.
- **No ENTER from:** 攝影機 3 alone (corridor passers-by), 攝影機 2 alone, or 攝影機 4 outside an opening.
- **EXIT D:**
  1. A 攝影機 2 read "near the door": face ≥ 55 px AND frontal (|yaw|, |pitch| ≤ 35°, `SHADOW_CAM2_MAX_*`; user rule 2026-10-31). Box height is NOT used, because 32 % of all 攝影機 2 boxes are ≥ 80 % tall. A close side-on read is logged `close-but-side (no exit check)`.
     - Anyone else in 攝影機 2 view is only tracked and counted. Their reads are still inside evidence (they cancel an EXIT D and keep EXIT T away), but they never start an exit.
     - Data at the time: 7 near reads, 2 side-on (41°, 43°), neither an exit. The real exit 10-30 22:00 was frontal (−17°, +13°), so its EXIT D is unchanged.
  2. The door opens within 15 s (a read up to 3 s after opening also counts).
  3. No inside sighting for 15 s after the door shut (60 s cap if it is propped open).
  - **Only sightings after it shut cancel** (攝影機 1 also counts while it is open). Someone who turns round in the doorway is still counted as gone.
  - **攝影機 3 check ("D", 2026-11-03, user OK; log-only, flag `SHADOW_EXIT_NEEDS_CAM3 = False`).**
    - The signal: someone who just went out is right outside when the door shuts, so 攝影機 3 (door leaf, looks out) has a person box from 1.5 s before to 5 s after the shut (`SHADOW_CAM3_OUT_PRE/POST_SEC`). After an ENTER the corridor is empty: the entrant passed 攝影機 3 about 3 s before the shut.
    - Logs 10-30 → 11-01 (TRACK lines): 7/7 real exits yes, including the 10-31 16:52 exit the shadow missed. 0/6 entries yes.
    - Every EXIT D line ends with `攝影機3 check yes / no — would block / not checked`. Every EPISODE line has `攝影機3 after shut: yes|no|unknown`; `yes` with `EXIT decided 0` = a possible missed exit.
    - Not checked (EXIT D as before) when there is no 攝影機 3 frame after the shut (camera off) or the door is still open (propped).
    - `True`: a "no" turns into `CANCEL … stays inside`; EXIT T catches them if they really left. Before turning it on, check that the `no — would block` EXIT D lines were not real exits (e.g. at night, when 攝影機 3 is dark).
    - Data: `door_logic.on_outside_frame`, fed for every 攝影機 3 frame by `door_vision._Reader.process`.
- **EXIT T:** 60 min with no inside sighting. 攝影機 3 sightings do not count, because they are outside. Silent if the only evidence was one 攝影機 1 read (possible wrong match).
- **EXIT N:** 03:00 each night, silent.
- Every ENTER/EXIT/CORRECT line ends with `notify yes/no`.
- **Replay of the real 2026-10-30 22:00 exit and 22:03 entry:**
  - Shadow: EXIT D at 22:00:38; PENDING B at 22:03:24, confirmed ENTER at 22:03:30.
  - Live system for the same events: ENTER 22:00:25 + EXIT 22:00:55 (wrong) and nothing at 22:03.
- **Known gaps (log data will show how often):**
  - Someone leaving through a door that is already held open has no near-door read, so no EXIT D. They are caught by T or N. EPISODE shows "攝影機4 out: n (EXIT decided m)".
  - A tracker that passes one person's identity to another can delay an EXIT (it makes the person look still inside). It never causes a false one.
  - After a restart nobody is inside until A/B/CORRECT (攝影機 1 read, or 攝影機 2 read with the door shut).
  - A wrong CORRECT (misidentified face) makes X "inside". X's real arrival later then gives no ENTER; it shows as `HINT … 攝影機3 (outside) read while inside`. Same risk as before with 攝影機 1. Count these HINTs before enforcing.
  - Unchecked: 攝影機 4 faces the door, which has a narrow glass window at ≈ 1.5 m. With the door shut it might read a face outside through the glass, and that would count as inside evidence. Look for 攝影機4 READ lines with the door shut and nobody inside.
- **EPISODE line** after each door opening: who was outside at the door (攝影機 3), who was near the door inside (攝影機 2), and how many tracks 攝影機 4 saw going in, out or neither — member / unknown face / no face. This is the groundwork for the "person" (companion) feature; the rules agreed for that are in memory and not built yet.
- **Guests: 訪客 / 陌生人 (2026-11-05, `SHADOW_GUEST_*` in access_control/config.py).** The user tested with a guest on 11-05 and wants a non-member called a guest, never a member's name. This is the one part of the shadow that acts (Telegram + web); it never touches `person_state`, `room_occupants` or the DB. Live since the next app.py start after 2026-11-05.
  - **Who counts.** A 攝影機 4 "in" track at a door opening is a stranger when it has a clear face (frontal ≤ 35°, ≥ `SHADOW_GUEST_MIN_FACE = 40` px) and no read of it came within `SHADOW_GUEST_MAX_SIM = 0.35` of any member; closer = "unsure", not counted. Data: a member's own rejected reads at 攝影機 4 reach 0.28–0.47; unidentified tracks' best read has median 0.22. Tracks still in view at the summary count if they started at the opening (`live_tracks_fn`).
  - **訪客 vs 陌生人 (user rules).** 訪客 = a member came in with them (攝影機 3/4 read since the opening, an identified 攝影機 4 track, or a shadow ENTER) OR a member is already inside (shadow inside, seen inside / read at 攝影機 1/2 within `SHADOW_GUEST_MEMBER_RECENT_MIN = 30` min and not since a shadow EXIT, or the live `person_state`). 陌生人 = neither.
    - Replay 10-30..11-05: 10 openings with strangers → 0 陌生人. With "came in with" alone it would have been 7, at least 2 wrong (the shadow missed the member at the door, e.g. the user's own test 11-05 15:20).
  - **Telegram** (`SHADOW_GUEST_NOTIFY`, one message per opening, one retry, at most one per face group per `SHADOW_GUEST_NOTIFY_COOLDOWN_SEC = 600`): 陌生人 always (`⚠️ 發現陌生人進入實驗室！`); 訪客 only outside `SHADOW_GUEST_QUIET_HOURS = 08:00–17:00` (`👤 訪客進入實驗室 … 與 std002`). Sent ≈ 20 s after the door shuts (the EPISODE summary); a door propped open is summarized at 240 s. The old live `發現不明人士` alert stays on next to it for 2–3 days (user), then compare.
  - **People and visits.** Face groups are numbered per day (`person-1` …; mean faces ≥ `SHADOW_GUEST_SAME_SIM = 0.40` alike = same person, also later: `again` while inside, `back` after an exit). Each entry is a visit row with a photo (`detection/guest_captures/`, 30 days). The count is a range: at least the most stranger tracks seen at once, at most the number of face groups (5 frontal stranger faces on 11-05 captures scored 0.00–0.25 against each other, so one person can split into several groups).
  - **Exit time.** (1) door: at an opening with someone outside right after the shut (攝影機 3 check) and a stranger leaving — a clear stranger face near 攝影機 2 before it opened, or more unidentified 攝影機 4 "out" tracks than member EXITs; which guest = face match, then those who came with a member who left now, then the longest unseen. 攝影機 3 not "yes" after the shut (empty corridor, camera off, door still open) → `GUESTHINT`, stays inside. A 攝影機 4 track still in view at the summary never counts as walking out. (2) T: no clear stranger face inside (攝影機 2/4, door shut) for `SHADOW_TIMEOUT_MIN = 60` → out at the last sighting, shown as `約`. (3) N: night close 03:00. A guest 'out' whose face is seen inside again within 60 min of the exit decision (not of the estimated out time, which for T is an hour earlier) → `GUESTBACK`, inside again; a stranger face that matches no group, seen inside while no guest is in, reopens the guest who most recently left by the door rule (small faces often match nobody). Until the last door opening is summarized (≈ 20 s after the shut) a stranger face only refreshes a guest already inside: it may be someone who just came in, and the summary decides (review 2026-11-05 — before, a stranger coming back reopened their old row with no new row and no Telegram, a new stranger reopened the guest who left last, and every arrival logged a GUESTHINT). The day's list starts fresh at midnight on its own, not only at the first door opening. With several guests at once, who left is a best guess (small faces).
  - **Web.** `index.html` 在室人員 card: badge `N 人 + 訪客 M`, list 今日訪客 (photo, 訪客 / 陌生人, 進 / 出 or 仍在室內, 與 X 同行 / 室內：X). API `/api/guests/today`, photos `/guest-photo/<YYYYmmdd_HHMMSS_person-N.jpg>` (name regex only). `SHADOW_GUEST_WEB = False` hides it.
  - **Restart.** Today's list is kept in `detection/guests_today.json` (gitignored) and reloaded by `door_vision.start()`.
  - Log lines: `GUEST | #27 | came in with std002: 1 person (1 stranger track, at most 1 at once) — person-1 new → 訪客 (guest) (1 track, 4 clear faces, best 112px, closest member std2 0.28, photo detection/guest_captures/20261105_170908_person-1.jpg) | notify yes (訪客 outside 08:00–17:00)`, `GUESTOUT | person-1 | guest out 17:30:05 — rule door: …`, `GUESTBACK`, `GUESTHINT` (also: a stranger face inside with no guest recorded — classroom door / missed entry). `door_shadow_report.py` has a "Guests" section.
  - **Known gap: a guest the face model takes for a member is that member** (user confirmed 2026-11-06). On 11-04 ≈ 11:00 a non-member was accepted as std2 by the live system AND the shadow, on three cameras: 攝影機3 frontal 78 px d 0.431 (threshold 0.48), 攝影機4 d 0.405 (threshold 0.50), 攝影機1 d 0.436–0.486 (threshold 0.50). The per-person margin to the next member was 0.26–0.29, so the margin check (`MARGIN_PER_PERSON_ENFORCE`) would not have stopped it either. The shadow logged ENTER std2 (rule A, notify yes); live logged `yolo solo` ENTER std2 at 11:08 (the 30-h ghost). No GUEST line is possible then. Not a logic bug; the cure is better enrollment (std2's 20 photos are from June), not a looser guest rule.
  - Rollback: `SHADOW_GUEST_NOTIFY = False` (no Telegram), `SHADOW_GUEST_WEB = False` (no web list), `SHADOW_GUEST_LOG = False` (all off).
- **Why the 30-s flapping can't happen here:** 攝影機 2 far reads (someone sitting in its view) never ENTER or EXIT anyone.
- **COUNT lines (2026-10-31, log-only, no rule reads them).** For each camera in `SHADOW_COUNT_CAMS` (detection/config.py, now `(1,)` = 攝影機 2) the log says how many people are in view and where.
  - Example: `COUNT | 攝影機2 | 2 people in view (was 1) | t12 std002 centre h0.85 face 60px · t13 ? left h0.40 no face yet`. left/centre/right are as the camera sees it.
  - A line is written when the number has held 2 s (`SHADOW_COUNT_STABLE_SEC`), and every 300 s while someone is in view. The STATE line shows `in view: 攝影機2 N`.
  - The number is the tracks alive, so one missed YOLO detection does not drop a person. Someone who walks out drops off about 10 s later (expiry), sooner if YOLO misses them 3 runs in a row.
  - It counts per camera only. A room total needs merging cameras, because one person can be in two views. Not built.

**4. Enable plan.**
1. Calibrate the door monitor with real openings. Verify that the `door_debug` snapshots show the closed-door views.
2. The team records real entries/exits for 3–7 days.
3. `door_shadow_report.py --truth` must show ≥ 95 %.
4. Only then build the enforce switch: one flag that makes door_logic the decider and the old rules log-only.
5. B1 is not needed for the shadow, because it has its own tracker.

**Live-pipeline finding (not fixed yet; needs its own flag + log-only):** `_crop_face_from_box` keeps only the top 30 % of the person box. For anyone close to a camera (box cut by the frame bottom) that is the forehead only, so live reads at 攝影機 2/3/4 mostly return "no face". The crop is also cut from the best-buffered frame using the current boxes, which may not line up. The shadow READ counts per camera vs live `RESULT` counts in `tuning_log.txt` will show the size of the gain.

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
