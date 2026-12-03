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
- `detection/hires.py` — high-res capture split (lo 640×480 for everything, hi for face crops), `HIRES_CAPTURE` (§3, 2026-12-03)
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
| 攝影機 5 | `/video_feed/4` | `4` | 室內高處 (since 2026-11-14) | `SURV_CAM_IDX[4]` (role `cam4`) |

- Runtime truth = `detection/camera_calibration.json` (USB device-path → role) via `get_calibrated_indices()`. Physical indices change on USB replug; roles follow device paths.
- **Never guess a camera index** (fixed 2026-09-26): when the calibration file exists, a role whose device path is not currently found resolves to `None` → that camera stays OFFLINE with a warning. The old name-based fallback (which had `Logitech→cam2` while the real box is `Logitech→yolo`, so `yolo` and `cam2` could both land on index 0) now runs ONLY when `camera_calibration.json` is missing (fresh install), maps `Logitech→yolo` + A4tech sorted → `cam1/cam2/cam3`, then auto-saves. Every `cv2.VideoCapture(...)` in `capture.py`/`detector.py` is guarded against `None` and retries every 15–30 loops, so a replugged camera comes back on its own.
- Measured live indices (2026-11-14 22:50, 5 cameras): `yolo=0, cam1=2, cam2=4, cam3=1, cam4=3` — see "攝影機 5" below. (2026-11-11 19:58, after the USB re-enumeration, all 4 plugged): `yolo=0, cam1=2, cam2=3, cam3=1` (10-30: `0 {1:3, 2:1, 3:2}`; 09-26: `0 {1:2, 2:3, 3:1}` — A4tech indices shift on replug/reboot, roles come from device paths). Re-check: `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"`.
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
- **MSMF ≠ DirectShow order — every camera in the wrong role 2026-11-18 → 11-24 (found and fixed 2026-11-27 10:11).** The roles were resolved to DirectShow indices and opened with `CAP_MSMF` by the same number. After the 11-18 05:33 reboot the Media Foundation list (`MFEnumDeviceSources`) was in another order (MSMF 0..4 = cam2, cam4, yolo, cam3, cam1; DirectShow 0..4 = cam4, yolo, cam3, cam1, cam2), so for the whole app.py run 11-18 10:33 → 11-24 23:01 each tile showed another role's camera (攝影機 2 = 攝影機 4's camera, 攝影機 3 = 攝影機 2's, 攝影機 1 = 攝影機 5's, 攝影機 4 = the desk C270, 攝影機 5 = 攝影機 3's). Seen in the `door_debug` snapshots of 11-24 and 11-27 09:18 (the 攝影機 2 view showed the door from inside). **Live ENTER/EXIT, door gate, door shadow, guests and tuning data of 11-18..11-24 are unreliable.** The 50 face photos of 11-18 are still the right people (only the camera was another one).
  - **Fix.** `camera_utils.get_calibrated_indices(..., backend='msmf')` translates each role to the MSMF index of its device (`get_msmf_devices()` = MFEnumDeviceSources via ctypes, read-only, matched by `dev_key` = vid/pid/mi#instance; a device MF does not list → that role OFFLINE; the MF list unreadable → all OFFLINE, never the DirectShow number). Callers that open MSMF ask for it: `capture.refresh_camera_indices`, `tuning_log`, `tuning_test.py`, `check_camera_live.py` (its `--backend`), `camera_setup.py` STEP 2 (previews the MSMF index of the same device; STEP 1 and the saved device paths stay DirectShow). The default `backend='dshow'` is unchanged for DirectShow callers. A `NOTE: Media Foundation order differs …` line is printed when the orders differ.
  - **Checked.** One frame per role through the new indices (app.py stopped): desk, door leaf→in, door leaf→corridor, inside→door, high corner — all right; after the restart the door-monitor snapshot shows 攝影機 2 = room, 攝影機 3 = corridor. `test_camera_match.py` 16 (7 new: orders differ, device missing in MF, MF unreadable, same order), `test_cam5.py` 71 (capture asks for `msmf`), all other tests pass.
- **Resolution test, 2026-10-27, MSMF, with app.py stopped.** All capture code still requests 640×480. Faces measured that day were a median 29–34 px against the recognizer's 112×112 input.
  - **640×480 is a centre crop.** It shows only part of each sensor, so higher modes show more of the scene and make objects bigger. Magnification was measured with ORB feature matches.
  - **攝影機 1 (C270).** 1280×720 and 1280×960 both give ×1.74. 1280×960 has the full field of view, wider than 640×480 in both directions.
  - **攝影機 2/3 (A4tech).** 1280×720 gives ×1.50 and 1920×1080 gives ×2.25. Asking for 1280×960 returns 1280×800 (×1.68). At 1920×1080, the 640×480 view covers x 238–1677 with full height.
  - **Frame rate and load.** Every mode ran at 30 fps with 0 read failures. Running all three at once at app rates (C270 1280×960 @10, A4techs 1080p @5) gave 0 failures and 0.46 CPU cores for capture.
  - **Per-frame cost.** YOLOv8n (~35–42 ms) and InsightFace on a head crop (~25 ms) cost about the same at every resolution. JPEG q50 encode is 0.8 ms at 640×480 and 5 ms at 1080p, but frames grow from 13–33 KB to 127–142 KB, so web streams should be downscaled.
  - **What a switch needs.** Scale or move the motion gate (`MOTION_PIXEL_THRESHOLD` counts pixels), re-check pixel thresholds (`MIN_FACE_CROP_WIDTH`, `CAM_PROFILE.min_size`), and recalibrate or transform `zones.json`, because the field of view changes.
  - 攝影機 3 shows strong blue light streaks (reflections) and is dark at night (mean brightness 55/255).
  - Scripts: `cam_res_test.py` and `res_analyze.py`, kept in the session scratchpad and not committed.
- **High-resolution capture `HIRES_CAPTURE` (2026-12-03, user asked: 攝影機 2–5 Full HD, 攝影機 1 HD; `detection/config.py`, module `detection/hires.py`).**
  - **Modes.** `"off"` = 640×480 as before. `"log"` (now) = cameras open at `HIRES_SIZE` (攝影機 1 1280×960, others 1920×1080); every decision still uses the 640×480 face crops, and each live / shadow face read is ALSO read from the high-res frame (quiet) → `HIRES` lines in `tuning_log.txt` + an hourly `🧪 HIRES live|shadow 攝影機 N …: 640 identified a, HD identified b (HD only …, 640 only c, different person d)` line in `detailed_log.txt`. `"on"` = face crops come from the high-res frame.
  - **Split design.** `hires.split` cuts every frame into lo = the old field of view (`HIRES_VIEW`, measured: A4tech x 240–1680 of 1920, C270 80..1195 × 60..896 of 1280×960) resized to 640×480 — YOLO, motion gate, tracker, zones, door monitor, web streams and event captures see exactly the old image — and hi = the full frame, kept only for face crops (`hires.to_hi` maps a box). A camera that delivers another size is resized to 640×480 with one `📷 HIRES` warning (no high-res crops). Shadow face sizes are reported in 640-equivalent px, so the 55 / 40 / 28 px rules keep their meaning; the `CAM_PROFILE` min_size gate sees the real pixels.
  - **Enrollment.** `/api/face/capture-entry` saves the high-res view (`capture.hires_view_jpeg`) when there is one.
  - **Hardware check 2026-12-03 19:08 (app.py stopped, door shut).** All 5 cameras at these sizes together at app rates: 0 read failures, ≈0.6 CPU cores for capture. Face pixels ×2.25 (A4tech) / ×1.74 (C270).
  - **Before `"on"`.** 1–2 days of `🧪 HIRES` lines: "different person" must stay ≈0 and "HD only" should be clearly > "640 only". Rollback: `"off"` (restart).
  - Tests: `python -X utf8 test_hires.py` (77). Not active until app.py is restarted.
- **A4tech IDs can swap on a reboot with NO cable moved (found 2026-10-27).** Every A4tech (VID 09DA / PID 2695) reports the same serial `SN0001`.
  - Windows gives the serial-based ID (interface `6&26daa0e0`, parent `USB\VID_09DA&PID_2695\SN0001`) to whichever A4tech it enumerates first. The others get port-based IDs (root port 2 → `6&a197f95`, external hub port 4 → `7&1fabf1a1`).
  - So "device path = USB port" only holds for the port-based ones.
  - On 2026-10-27 the reboot moved `26daa0e0` from the hub (entrance) camera to the root-port-2 camera. Result: 攝影機 2 silently showed the 攝影機 3 camera, and 攝影機 3 went offline.
  - **Check the physical port:** `Get-PnpDeviceProperty -InstanceId <parent> -KeyName DEVPKEY_Device_LocationPaths`.
  - **Permanent fix APPLIED 2026-11-11 19:37 (user OK "แก้ถาวร").** `HKLM\SYSTEM\CurrentControlSet\Control\usbflags\IgnoreHWSerNum09DA2695` = binary `01`.
    - **Why now.** The 05:52 power loss that day moved the serial ID `6&26daa0e0` to the root-port-5 camera (攝影機 4). The calibration then showed 攝影機 4 on the 攝影機 3 tile and took 攝影機 4 offline.
    - **What actually re-enumerates.** The flag only takes effect on a real unplug/replug or a reboot. `pnputil /remove-device` + `/scan-devices` keeps the old serial ID.
    - Every A4tech now has a port-based ID: hub port 4 → `7&1fabf1a1`, root port 10 → `6&1ef6c55d`, root port 5 → `6&6abc77d&1`.
    - Check after the next reboot that `USB\VID_09DA&PID_2695\SN0001` no longer appears.
  - **`pnputil /remove-device` of a camera bumps its instance counter** (`6&1ef6c55d&0&0000` → `&1&0000`).
    - **Since 2026-11-11 `camera_utils.get_calibrated_indices` tolerates it.** When the exact path is missing, a role matches a device whose path differs ONLY in that counter (`_path_key`: same vid/pid/mi, same port hash, same interface). It must be a unique match and never a camera another role already matched exactly. It prints a `NOTE … re-save` line.
    - **Never matched:** another port (other hash), other interface, or other vid/pid. `test_camera_match.py` has 9 checks.
- Calibration since 2026-10-27 11:33 (backup `camera_calibration.json.bak-20261027_113347`): `yolo`=Logitech `6&1bea6145`, `cam1`=hub camera `7&1fabf1a1`, `cam2`=root-port-2 camera `6&26daa0e0` (serial ID, see above), `cam3`=`7&2e385a7b` (not present; 攝影機 4 not plugged in). **Updated 2026-10-30** (backup `camera_calibration.json.bak-<ts>`): 攝影機 4 reconnected and is a NEW device instance — `cam3`=`6&6abc77d&1` (A4tech, index 2, verified live = exit/door view). All 4 roles resolve; app.py picked it up without a restart (surv loop re-reads calibration every 30 idle loops / ~15 s).
- **Updated 2026-11-11 19:53 and 19:56** through `camera_setup.save_with_confirmation`, after frame grabs confirmed each view. Backups are `camera_calibration.json.bak-20261111_194358` and `.bak-20261111_195642`.
  - The final change is `cam2` = `6&1ef6c55d&1&0000` (root port 10).
  - `yolo`, `cam1` and `cam3` are unchanged.
- **攝影機 3 (root port 10) has now hung twice: 11-08 and 11-11.**
  - **Symptom.** It opens but `read()` fails, so `📷 CAM2 | reconnected` appears every ~14 s.
  - **Fix both times.** Elevated `pnputil /remove-device 'USB\VID_09DA&PID_2695\5&25C7BF93&0&10' /subtree` + `/scan-devices`, then re-save the calibration (the suffix changes).
  - The cable on the door leaf is the first suspect.
  - **Third failure, 11-11 20:30.** It came after a photo session with many door openings. At 22:13 a `pnputil /restart-device` turned it into `USB\VID_0000&PID_0001` ("device descriptor request failed").
    - Six remove + rescan rounds (22:24) did not bring it back. The fix needs a physical replug at the cable joint near the camera, or a new cable.
    - The port once held a `VID_1A40&PID_0101` hub chip, as found inside active extension cables.
    - **Until then app.py runs with 3 cameras.** 攝影機 3 is offline, so there are no `cam2 solo` ENTERs. The door monitor is not ready, so there are no door/shadow/guest episodes and the gate says "not checked".

- **攝影機 2 ↔ 攝影機 3 swapped after the 12-02 re-cabling (found and fixed 2026-12-03 11:35).**
  - **What happened.** The user unplugged and re-routed every camera cable on 12-02. The device ids stayed identical to the calibration, so nothing reported a problem, but the two door-leaf cameras came back on each other's port. The 攝影機 2 tile showed the corridor, and the 攝影機 3 tile showed the room.
  - **What made it worse on 12-03.** Two app.py were running (the 12-01 one, pid 5584, plus a second started 10:58), and they fought over the cameras. The door was also standing open when the new one learned its references, so the door monitor saw no opening between 10:59 and 11:37.
  - **Symptom in the logs.** 11:04:31 `🚪 ENTER | jiabao | cam2 solo`: 攝影機 3 was reading someone inside.
  - **Fix.** The old app.py was stopped (user OK). Frame grabs with app.py stopped confirmed the swap, then cam1 ↔ cam2 were swapped through `camera_setup.save_with_confirmation`.
    - Backups: `camera_calibration.json.bak-20261203_113554`, plus `.bak`.
    - New mapping: `cam1` = `6&1ef6c55d&1` (root port 10), `cam2` = `7&1fabf1a1` (hub port 4).
    - app.py was restarted 11:37 with the door shut. The `20261203_113838_ready` snapshot shows 攝影機 2 = room and 攝影機 3 = corridor.
  - **Data from the 12-02 re-cabling to 12-03 11:37 is unreliable** (live ENTER/EXIT, door gate, shadow, guests).
  - **Lesson.** Matching device ids do NOT prove the roles are right after a re-cabling, because the A4tech ids follow the port. Always look at the views (door_debug snapshot or `camera_setup.py` STEP 2).
- **攝影機 5 (logical 4, role `cam4`, 2026-11-14, user).** Mounted high, at the far end of the recess to the LEFT of the door as you walk in, looking down over the whole room; the door, when open, partly covers it.
  - **Device.** "A4ech FHD 1080P PC Camera" (sic), VID 09DA / PID **2704**; its instance id comes from its own serial (`USB\VID_09DA&PID_2704\SN0001` → `6&e81ca4b&0&0000`), on root port 2. The `IgnoreHWSerNum09DA2695` flag does not cover PID 2704 (fine while it is the only 2704). It cannot be opened with DirectShow (`camera_setup.py` STEP 1 shows nothing for it); MSMF, which app.py uses, opens it.
  - **Plugged in 11-11 12:00, calibrated 11-14 22:49** through `camera_setup.save_with_confirmation` (backup `camera_calibration.json.bak-20261114_224857`); the other four roles unchanged.
  - **MSMF = DirectShow order, checked 11-14 in the dark — no longer true after the 11-18 reboot** (see "MSMF ≠ DirectShow order" above; since 11-27 the runtime translates by device, so the order no longer matters). OBS Virtual Camera is DirectShow-only (MSMF does not list it).
  - **Load.** All 5 cameras at app settings (640×480, ~5 fps each) for 90 s: 0 read failures, slowest read 33 ms.
  - **Role in the logic (user 11-14): an INSIDE camera — "still inside" + boxes + faces + strangers, never an ENTER of its own.** Three switches:
    - none: capture, web tile, YOLO person boxes ("People: N"), live face reads (tuning_log, `👁 CAM4(攝影機5)` in system_events.log), CROP comparison — always on.
    - `CAM5_LIVE_SIGHTINGS` (access_control/config.py, **False** = log-only): True = identified people go to `update_sighting(…, 4)`; the absence path, door path and stale cleanup count it as "still seen" (`cam5_still_sees`), G1 counts it as an inside sighting (`door_gate.INSIDE_CAMS` has 4, last). False = `🧪 CAM5 (攝影機5) sees …` in detailed_log.txt, and every EXIT of someone it saw ≤ 15 min before gets `🧪 CAM5 | name | EXIT (path): 攝影機5 saw them Ns before → … would have kept them inside / the EXIT would have come later` in system_events.log — the numbers for switching it on.
    - `SHADOW_CAM5_READ` (detection/config.py, **True**): the door shadow tracks / reads it (names on its web boxes, READ / TRACK / COUNT 攝影機5 lines).
    - `SHADOW_CAM5_INSIDE` (access_control/config.py, **False**): True = door_logic `CAM_TOP` is an inside camera like 攝影機 2/4 (door shut ≥ `SHADOW_SETTLE_SEC`): EXIT T kept away, pending ENTER confirmed, EXIT D cancelled, CORRECT on a frontal read (`SHADOW_CAM5_MAX_*`), clear stranger faces → guests (incl. the late-stranger Telegram). False = its READ lines end "log-only (SHADOW_CAM5_INSIDE=False)" and nothing else happens.
  - With both log-only flags False every decision is the old one (test_live_gate part J vs 4606f06 still identical; test_cam5.py).
  - **Before switching on:** 2–3 days of `🧪 CAM5` lines — are the names right (faces from above are harder; its face profile is the strict 攝影機 4 one), how many EXITs would it have stopped. One flag at a time.

## 4. Detection pipeline
1. `capture.surv_capture_loop` / `yolo_capture_loop` grab frames at 5fps (surv) / 10fps (yolo), store JPEG bytes + `latest_raw_frames`.
2. Motion gate (`MOTION_PIXEL_THRESHOLD=1000`, force every 30s) skips YOLO when static.
3. YOLOv8n person boxes → custom IoU + center-distance tracker (`_match_boxes`, `IOU_THRESHOLD=0.25`).
4. Best-frame buffer (score = conf*0.6 + sharpness*0.4) → head crop (`_crop_face_from_box`, top 30%) → `recognize_face`.
5. Per-track crop buffers retry across frames; CAM1 has extra multi-frame vote force-accept (`SURV_VOTE_CAMS={1}`, threshold 5).
6. On identified: `update_sighting(face_folder, name, cam_id, conf)` + `update_occupancy_last_seen`. CAM1 unknown sustained → `update_unknown_sighting` (Telegram, 5-min cooldown per cam). **Telegram off since 2026-11-10** (`LIVE_UNKNOWN_ALERT = False`, §8): only a `would send` line in `system_events.log`.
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

- **Live door gate (2026-11-06, user OK "⭐ ทำเลย"; flags in `access_control/config.py`).**
  - **G1 is ENFORCED since 2026-11-13 14:30** (`LIVE_EXIT_NEEDS_DOOR = True`, user "เปิด ⭐ ออก").
  - **G2 is still LOG-ONLY** (`LIVE_ENTER_NEEDS_DOOR = False`).
  - **Why.** Replay 10-31..11-05 (live 🚪 lines vs shadow DOOR lines): of 145 live EXITs only 33 had a door opening ≤ 120 s before; of 106 `cam2 solo` ENTERs (攝影機 3 alone) only 19 had one within ±60 s; `cam1 solo` 40 (18), `yolo solo` 6 (5). The rest were people sitting unseen for 30 s (EXIT) and people in the corridor (ENTER) — the 30-s flapping (§11 item 2).
  - **G1 (EXIT).** Every live EXIT — door path, exit-zone path, absence and absence-timeout paths (one helper `state_machine._execute_exit`, the four copies moved there unchanged) and the 300-s stale cleanup — needs a door opening that started after the person was known to be inside and was still open at, or opened after, their last INSIDE sighting (攝影機 2 / 4 / 1; 攝影機 3 looks out). Without one the stale cleanup waits `LIVE_GATE_NO_DOOR_STALE_SEC = 3600` unseen (silent EXIT, like the desk timeout). The desk timeout, startup restore and `/api/room/reset` are not gated. MIN_STAY / desk veto still come first.
    - **"Known inside" (`person_state['gate_in_from']`, fixed 2026-11-07 before the first live run).** It is the inside-camera sighting the ENTER rested on (cam1 solo, yolo solo, cross: `state_machine._gate_entered`). For an ENTER from 攝影機 3 alone (cam2 solo) it is the first inside sighting after the ENTER (`door_gate.note_inside_from`, every tick). Until an inside camera has seen them, G1 says "not checked", because whether they came in at all is G2's question.
    - **Why.** The first version measured from the ENTER time. Replay 10-31..11-05: 97 of the 104 ENTER→EXIT pairs from 攝影機 3 alone had no door opening at all (corridor passers-by). It would have answered "would hold", so G1 enforced before G2 would have kept them "inside" until the next opening (median 49 min, 38 over 60 min). It would also have skewed the log-only numbers. And the opening a real entrant came in through counted as the one they left by (5 pairs).
  - **G2 (ENTER).** An ENTER resting on 攝影機 3 alone (`cam2 solo`, `cam1+cam2 cross`) needs a door opening at / after that 攝影機 3 read (±`LIVE_GATE_TOL_SEC = 5`). `cam1 solo` (攝影機 2) and `yolo solo` are inside cameras, not gated.
  - **Door data.** `door_vision._forward` sends every open / close / stuck to `door_gate.on_door` (with door_logic's episode number), and the door loop sends a heartbeat 4×/s. The gate answers only if the monitor has been healthy without a break since the reference time (references learned, BOTH door cameras delivering frames, heartbeat ≤ 3 s old); otherwise "not checked" → the old rule decides. It never holds anyone on missing data. 10-31..11-05 had no door-camera dropout after start-up.
  - **Log-only now.** Decisions are byte-for-byte the old ones (`test_live_gate.py` part J: 432 people × 4 ticks against commit 4606f06, 4 monitor/flag set-ups, + stale cleanup). Every live EXIT and every gated ENTER gets `🚧 GATE  | name | EXIT (door path): ok / would hold / not checked — …` in `system_events.log`; a "would hold" is followed until it is clear what enforcing would have done → one `… then: …` line (seen again → no EXIT · door #n → EXIT Ns late · 60 min → silent stale EXIT · corridor → no ENTER · old rule's EXIT first → never entered · monitor went down). `door_shadow_report.py` has a "Live door gate" section counting them.
  - **Enforced (flag True).** A held EXIT writes one `HELD` line and waits (no Telegram, no DB) for a door opening, or 60 min unseen (stale). Seen again by an inside camera → `then: seen again` and `exit_pending` is cleared (the absence path starts over). A held ENTER waits for the door; `then: … no ENTER` after `LIVE_GATE_FOLLOW_SEC = 60` without 攝影機 3.
  - **Known gaps.** A real exit through a door the monitor missed (opened only a crack, or propped open since before — the stuck re-learn) waits until the next opening or 60 min. Someone sitting unseen when the door opens for someone else can still be EXITed (much rarer than the 30-s rule). A corridor bystander in 攝影機 3 view when someone else opens the door can still ENTER. Someone who only looks in (first inside sighting while the door is open) and leaves through that same opening gets "would hold": that opening started before they were known inside. A real entrant through 攝影機 3 whom no inside camera ever sees keeps the old 30-s EXIT ("not checked").
    - **Door left standing open.** On 11-04 the door stood open ≈ 11:01–13:30; seen in the `door_debug` snapshots.
      - After 10 min the monitor re-learns the open view as "shut" (`stuck`), so people pass unseen, and each later push of the door is a new "opening". 11-04 had 6 stucks in 11 openings.
      - G1 is permissive while the monitor says "open", and holds real exits while it wrongly says "shut". Check those days in the log-only data before enforcing.
      - The evening stucks (11-03 20:57, 11-04 20:33) were lights-off false openings. The re-learn there was right: the door was shut.
      - **Pitch-black views never re-learn (seen 2026-11-14).** The lights went off at 20:23:47, which counted as door #3 "open" (snapshot: both views black). It stayed "open" until the 22:40 restart, with no `stuck` after 10 min, because stuck/learn need still views (frame-to-frame NCC ≥ 0.95) and black sensor noise never is. After the restart in the dark: `noref` for both door cameras, so state `unknown` and the gate says "not checked" (old rule) until the lights come on; then it learns within ~3 s (`DOORREF … ready`). Nobody is in the room then, so no decision changes.
  - **Enable order.** Run log-only 1–2 days, check the "Live door gate" report (would-hold EXITs that ended "seen again" = fake EXITs avoided; "door #n … EXIT Ns late" = real exits delayed), then G1, then G2 — one flag at a time. B1 (§11) may follow G1: its blocker was the 30-s door rule.
    - **G1 log-only result (11-08..11-12, 攝影機 3 offline 11-11 20:30 → 11-12 20:31).** 3 "would hold"; 2 ended "seen again" (fake EXITs avoided); 0 real exits held. All other verdicts were "ok" (real openings) or "not checked" (camera down).
    - **Next.** G2 together with `SURV_WIDE_FACE_CROP`, after 1–2 workdays with all 4 cameras. The wide crop gives about 6× more 攝影機 3 reads, which would multiply `cam2 solo` corridor ENTERs without G2.

## 6. INTENDED spec (user) vs gap
- Intended: last-seen decides (last=cam1 → inside; last=cam2/3/4 → exited); enter sequence `2+3+4 → 1`; exit `2+3+4` together; door-zone + disappearance = exit; walkway pass-through filtered; other-cam-still-sees vetoes EXIT.
- Gap: no sequence check; zones exist but are log-only / partly used (§7); door-path EXIT is ~30 s but fires on a mere 30 s absence from cam2/3/yolo (see §11 status 2026-10-01); walk-past and identity transfer corrupt state.

## 7. Zone calibration (in progress)
- Tool: `calibrate_zone.py` — pass LOGICAL id: `python calibrate_zone.py --cam 2` calibrates web 攝影機 3. Click = add point, right-click/`z` = undo, `c` = clear, `s` = save to `detection/zones.json` (normalized 0–1 coords), `q` = quit. Falls back to latest `detection/captures/*camN*.jpg` if live grab fails.
- `detection/zones.json` EXISTS: cam1 `door` polygon ≈ x 0.28–0.66 × y 0.32–0.99 (UNUSED while `CAM1_SEEN_AS_DOOR=True`; cam1 sees no floor, foot-point is pinned to the frame bottom), cam2 `exit` = floor box in front of the door x 0.535–0.67 × y 0.515–0.61 (green box in `zone_compare_cam2.jpg`). The old `point_in_poly` formula made `x_intersect ≈ cx`, so the result was effectively inverted horizontally (often True for points OUTSIDE the polygon within its y-band, False inside); it was fixed in the uncommitted working tree before 2026-09-29 — `in_door`/`in_exit`/`last_exit_zone_seen` from before the fix are unreliable. Zone data feeds `surv_detect_loop` (foot-point in polygon) → `update_sighting(in_door/in_exit_zone)` → `last_door_seen`/`last_exit_zone_seen` in `state.py`, used by Phase 2 EXIT (§11). `ZONE_ENFORCE` is NOT IMPLEMENTED (only printed in logs — changing it has no effect; same for `PENDING_ENTER`). YOLO cam has no zone → cannot mark `last_door_seen` (see §11 known limitation).
- If a camera is moved, re-run calibration for that cam.

## 8. Key tuning knobs
- `access_control/config.py`: `ENTRY_WINDOW 12`, `CAM2_SOLO_CONFIDENCE 0.55` (all solo rules), `PRESENCE 30`, `EXIT_CONFIRM 15`, `EXIT_MAX_WAIT 30`, `MIN_STAY 30`, `STALE 300`, `DESK_STALE 3600` (2026-11-05, 0 = never), `VOTE_REQUIRED 1 / WINDOW 12`.
- Door gate (§5, 2026-11-06): `LIVE_EXIT_NEEDS_DOOR` (True since 2026-11-13) / `LIVE_ENTER_NEEDS_DOOR` (False = log-only), `LIVE_GATE_TOL_SEC 5`, `LIVE_GATE_NO_DOOR_STALE_SEC 3600`, `LIVE_GATE_FOLLOW_SEC 60`.
- **🧪 LEAVE (2026-12-03, log-only, `LIVE_ENTER_LEAVING_LOG = True`; never changes a decision).** 攝影機 2 looks INTO the room, so it also reads the faces of people walking OUT, and a `cam1 solo` ENTER can rest on them (12-03 /test trial 35: ENTER 17:37:19, 4 s after the person left through door #36; G1 then held the EXIT because that opening started before "known inside"). Every `cam1 solo` ENTER gets `🧪 LEAVE | name | ENTER (cam1 solo): ok / would hold / not checked — …` in `system_events.log` (`door_gate.leaving_check`: a door opening from `ENTRY_WINDOW_SEC` before the ENTER, and no inside sighting after it shut, or still open) and is followed 60 s → one `… then:` line (seen inside → the ENTER was right · no inside sighting → if enforced: no ENTER (walked out) · EXIT by the old rule → ENTER/EXIT pair). Approximate replay 11-06..12-03 (camera-swap days left out, face reads only): 74 `cam1 solo` ENTERs, 36 right at a door opening, 25 of them never seen inside again. No enforce switch yet; build one only after the numbers. `test_live_gate.py` part L.
- **重置 also resets the shadow (2026-12-03, `SHADOW_FOLLOW_ROOM_RESET = True`).** `/api/room/reset` calls `door_logic.room_reset(user)`: everyone inside / pending in the shadow → outside, one `RESET` line each in door_shadow_log (not an EXIT, no notify, no parser counts it); someone really still there comes back with the next silent CORRECT. Before, the shadow kept the testers "inside" across 重置 on the 12-03 /test runs. The `🔄 ROOM RESET` line now names the user and the shadow result. `/test` scoring (`access_test.live_events`) ignores `🚪 EXIT … manual room reset` and `startup:` lines (trial 26 had counted a 重置 as its EXIT).
- **Names (2026-11-06, user OK).** `SHOW_DISPLAY_NAMES = True`, `ENFORCE_ACCESS_WINDOWS = False` (`access_control/config.py`).
  - **The bug.** `detector.py` / `notifications.py` imported `access_rules_cache` by value, so they always saw `[]` (§11 item 6). Every name was the face folder (std2 instead of TT), and the windows were never checked.
  - **Now.** Both read `rules.access_rules_cache` live. `recognize_face` returns `face_folder` next to the display name, so no name → folder lookup is needed. The web, Telegram, `system_events.log` and new DB rows say TT.
  - **Old rows.** `/api/room/history` shows each row with the person's current name (rows before this hold folders), and search matches both.
  - **The guest feature.** Its Telegram and web list map folders through `door_logic.display_name_fn`; its log lines keep folders. `door_shadow_report.py` maps the names back to folders from `authorized_personnel` (`--no-db` skips it).
  - **Windows stay off.** `ENFORCE_ACCESS_WINDOWS = False` keeps everyone authorized, as before, and writes `🧪 ACCESS TT: outside window 08:00-17:00 — would be unauthorized` to `detailed_log.txt`.
  - **Before turning windows on.** Fix the DB windows first: std2 08:00–17:00 would get 🚨 every evening.
  - **A rare edge.** If MySQL is down when app.py starts, names are folders until the cache loads. A person who entered under the folder name then exits under the display name: the DB rows pair by folder and stay fine, but the in-memory `room_occupants` key (unused by the web) is left behind.
- **Old unknown alert off (2026-11-10, user OK).** `LIVE_UNKNOWN_ALERT = False` (`access_control/config.py`).
  - **Why.** Between 11-05 and 11-10 the old `發現不明人士` alert (攝影機 2 track unidentified for 8 s) fired 19 times. 13 of those had a member's face read by the shadow within ±30 s, or a live ENTER within ±60 s. Example: 11-10 18:04:29, std002 read at 攝影機 2 in the same second (0.67, 222 px). The guest feature (§11) caught both real guests on 11-10.
  - **Now.** No Telegram, no `unknown_cam*` photo, no "left" message. `system_events.log` still gets `⚠️ UNKNOWN | cam1 | alert off … would send`, at the same 5-min cooldown.
  - **Rollback:** set it to `True`.
- **ENTER Telegram in work hours (2026-12-03, user asked).** `NOTIFY_ENTER_IN_WORK_HOURS = True` (`access_control/config.py`).
  - **Why.** Since version 2.4 an authorized ENTER between `ACTIVE_START`–`ACTIVE_END` (08:00–17:00, `detection/config.py`) went to the dashboard and DB only, while every EXIT was sent. The chat showed `離開` with no `進入`.
  - **Now.** The ENTER sends `✅ {name} 進入實驗室 / 🕐 time / 📍 IoT Lab` through the same per-person cooldown. Outside work hours, `⚠️ … (非上班時間)` is unchanged.
  - **What does not change.** The decision and the DB row.
  - **Test.** `test_names_web.py` D covers both settings (56 checks).
  - **Rollback.** `False`. Takes effect after an app.py restart.
- `PERSON_NOTIFY_COOLDOWN_SEC 600` (`access_control/config.py`, live since 2026-10-27 21:29) affects only Telegram ENTER/EXIT messages, never the decision.
  - **How it behaves.** At most one message per person per 10 minutes; the first goes out at once. ENTER/EXITs during the cooldown are held. When the cooldown ends, only the final one is sent, and only if it differs from the last message sent; it keeps its original time and says how many events were merged.
  - **What it replaces.** While it is on, the old 60-s ENTER debounce is bypassed, because that debounce dropped ENTERs and the final state could then never be sent.
  - **Logging.** DB rows and the `🚪` lines in `system_events.log` are unchanged. Held and flushed messages log `🔕/🔔 NOTIFY`.
  - **Testing.** Replaying 2026-10-27 sent 8 messages instead of 17. With the value set to 0, the result is identical to the old code: 644 replayed events gave the same messages and DB calls.
  - **Rollback:** set it to 0.
- 攝影機 5 (2026-11-14, §3): `CAM5_LIVE_SIGHTINGS` False, `SHADOW_CAM5_INSIDE` False, `SHADOW_CAM5_MAX_YAW/PITCH 35` (access_control/config.py); `SHADOW_CAM5_READ` True, `SURV_IDS [1, 2, 3, 4]`, `SHADOW_COUNT_CAMS (1, 4)` (detection/config.py).
- `detection/config.py`: `MIN_CONFIDENCE 0.70`, `SURV_DETECT_INTERVAL 0.5s`, `SURV_FACE_INTERVALS 1s`, `TRACK_CLEANUP 5s`, `UNKNOWN_DEFER 8s`, `SURV_WIDE_FACE_CROP False` (log-only wide face crop for 攝影機 2/3/4, §11 "Live-pipeline finding", 2026-11-10).

## 9. Run / test
- `python app.py` (needs `.env`: `TELEGRAM_TOKEN`, `CHAT_ID`, `SECRET_KEY`; MySQL up; `database_setup.sql` applied).
  - Caveat: `database_setup.sql` and most of `test_db.py` still describe a `sensordata` table that does not exist. The real tank tables are `tank1–3` (`id, Timestamp, DO_mgl, Temperature_C, pH`; filled by Node-RED; no index on `Timestamp`).
- `requirements.txt` (repo root since 2026-10-27; the old `detection/requirements.txt` had `ultrasonics` and unused deepface/tf-keras). It is pinned to the versions running on the lab PC; `pip install --dry-run --no-index -r requirements.txt` passes there.
- Small fixes 2026-10-27 (no flag; no ENTER/EXIT change):
  - **Removed routes.** `/api/sensor-data` and `/api/sensor-history/<hours>` read the missing `sensordata` table. `/api/detection-stats`, `/api/occupancy`, `/api/room/events`, `/api/detection-history` and `/api/send-trend-alert` were called by no page.
  - **Tank queries.** The latest-value query orders by `id` (≈0.2 ms instead of ≈140 ms). `id` and `Timestamp` rise together; checked, 0 rows out of order.
  - **Tank charts.** `/api/sensor-history/tank/<id>/<hours>` returns at most 720 points: the min and max of each time slice, so short out-of-range spikes stay visible. Zeros are excluded. `hours` is clamped to 1–744. The query still scans the whole table (~130–220 ms) because `Timestamp` has no index; adding one is a DB change that needs approval.
  - **index.html.** Added a 登出 button. The two 攝影機 1 switches had the same id, so the one on the card did nothing; they now stay in sync and drop the MJPEG `src` when off, which really closes the stream. Since 2026-11-03 (user asked) only one 📷 switch is left (in the 即時監控 card header since the 11-14 layout). That switch now turns off ALL four streams on that page (攝影機 1–4, `src` dropped, "攝影機已關閉" shown, 放大 disabled). It is view-only: detection keeps running, and a page reload starts with it on. The enlarge-modal title now shows the web name (`攝影機 ${camId + 1}`).
  - **tank.html.** The 7-day chart shows dates on its axis.
- **Home page layout (2026-11-14, user asked; display only — no backend change, no app.py restart).** `index.html` follows the user's own design file `aquatic.html` (untracked, demo data). The page before 11-14 is in git (e76a3dd + that day's working tree).
  - **Structure.**
    - **Sidebar.** Blue→teal; a drawer with ☰ below 1024 px (`toggleNav`). Its links go only to pages that exist: 首頁, /personnel, /history, /tank/1–3, 新增帳號, 登出.
    - **Header.** Breadcrumb, clock and 🔔 count.
    - **Title row.** Holds `#sys-pill`, which shows 攝影機 2–4 offline (`/api/cameras/status`) and the water state; the worst one sets its colour.
  - **Body.**
    - **即時監控.** Grid `#cam-wall`. A click on a small view makes it the big view (`setMainCam`, CSS only, streams do not reconnect, remembered in localStorage). 最新偵測成員 sits under the cameras; a click on its photo opens it full size.
      - **Layout (user's sketch, 2026-11-14).** The big view takes the left half; the other cameras sit 2 × 2 on the right. On phones the big view is on top, with the small views 2 per row. A 6th camera = one more tile + `style="--rows: 3"`. The height cap is `--cam-h`: max-width = cam-h × 2.6667 + 24 px.
      - **`#cam-tile-5` = 攝影機 5 (logical 4), live since 2026-11-14 22:52** — see §3 "攝影機 5". `survOnline` has 1–4; while 放大 is open, the matching tile's own stream is paused (`modalCam`): a browser opens at most 6 connections to one server, and 5 MJPEG streams + the 放大 one would leave none for the page's API calls. personnel.html has a 攝影機 5 capture button (`?cam=cam4`).
    - **人員與進出 + 最新通知.** At ≥ 1440 px they form a right column exactly as tall as 即時監控, and their lists scroll inside. Narrower, they sit side by side under the cameras: below 1440 the right column was too short.
    - **最新通知 (`#alert-list`).** Merges this page's tank alerts, 攝影機 2–4 offline/back changes (seen by this tab only) and today's guest arrivals/departures (`renderNotices`).
    - **魚菜共生水質.** One card per tank, 3 in a row when the panel is ≥ 940 px. Inside each card: 水溫 / pH / 溶氧 slots with value, status label (`metricState`) and a 24-h mini graph over the standard band (`/api/sensor-history/tank/<id>/24`, every 5 min). Below 940 px the cards stack.
    - **Width.** No max-width cap: the content fills wide screens. Before, a 1760 px cap left an empty strip on the right of wide screens.
  - **Kept.** Every id the script uses is unchanged. The state classes (`plant/fish/water-gradient`, `amber-gradient`, `bg-danger`, `sensor-fault`) keep their names and now tint a slot. `no-alert-msg` was removed on purpose (notices list).
  - **Fixed.** Tank timestamps were shown 8 h late. Flask sends local DB times labelled "GMT", and `new Date()` read them as UTC; the page now uses `parseServerTime`. tank.html had the same bug, fixed the same way with the sub-page redesign below.
  - **Not taken from the design.** No user name (no `/api/me`), no 水位 (no sensor), no 魚缸→生物過濾→種植床 drawing (illustration, not data), no clock on the camera image (it would keep running on a frozen stream).
  - **Checked.**
    - Script parses, no id lost or duplicated.
    - Scratchpad `web_guest_test.js` 32/32. It now also loads the icon helper and accepts the new chip class.
    - Screenshots with a mock API at 2560, 2133, 1920, 1440, 1280, 768 and 390 px (390 and 768 inside an iframe).
  - **Sub-pages (same day, user: "จัดการต่อให้เสร็จ"; display only).** tank / personnel / history / login / register follow the same style; the old files are in git.
    - **Shell.** tank, personnel and history share the home page's sidebar (active item; on tank.html the script picks 魚缸 N from the URL), the breadcrumb and the clock. `toggleNav` and `shellClock` sit in a small script of their own. The animated fish/leaf backgrounds are gone.
    - **tank.html.**
      - 3 value cards (水溫 / pH / 溶氧) with status labels: 正常 / 偏高 / 偏低 / 離線 / --.
      - **Fixed:** the "最後更新" time was 8 h late (`parseServerTime`). The cards said 正常 on data stopped since 10-26: they now show 離線 when the server sends `stale` (latest row older than 15 s), and the time reads "離線 · 最後資料 …".
      - The history charts (Chart.js) are unchanged, with 24-h axis times. Its standard values are still the fixed ones in `SENSORS`, not the per-tank ranges set with ⚙ on the home page (localStorage).
    - **personnel.html / history.html.** Markup, modals and scripts unchanged; only `cyan-*` → `blue-*` classes and the 4 coloured camera buttons → one `cam-btn` style. The history name column no longer wraps one character per line on phones.
      - **Edit popup fixed 2026-11-17 (user's screenshots, 20+ photos).** `#modal` was flex-centred (`sm:items-center`), so once it was taller than the screen its top (title, ✕) hung above the overlay where no scroll reaches (60 photos: card top −737 px). Now the card is `.modal-card` (max = screen height, centred with `my-auto`), title row and 取消 / 確認儲存 (`.modal-foot`) stay put, only `.modal-body` scrolls, and both photo grids (`.photo-grid`) scroll on their own after ~3 rows. The three modals were also under the sidebar (z 50 vs 60; the menu stayed clickable): now `#modal` / `#del-modal` z-70, `#capture-preview-modal` z-80 (opens over the edit popup). Checked with a mock at 1920 / 1366 / 390 px, 3 and 60 photos.
      - **5-pose capture texts fixed 2026-11-18 (user: "ซ้ายเป็นขวา … เงยต้องก้ม").** `POSE_STEPS` labels / hints / icons and `getPoseMsg` were all reversed; only the texts changed (logic identical to git HEAD with strings and comments stripped). Signs, checked on 50 enrollment photos of 11-18 against the 2D landmarks: InsightFace `yaw < 0` = nose toward the image's left = the person turned to THEIR RIGHT (camera images are not mirrored); `pitch > 0` = head tilted UP (nose near the eye line). So step 2 (key `left`) now says 向右轉, step 3 (`right`) 向左轉, step 4 (`down`) 抬頭, step 5 (`up`) 低頭. **Same reversal, not fixed yet:** the server's position hint in `face_utils.analyze_face_for_guide` (face at the image's left → 請向右移動; for a non-mirrored camera the person must move to their left).
    - **login.html / register.html.** A brand panel (≥ 1024 px) plus the form card; the form ids and scripts are unchanged. Register has a 返回首頁 link.
    - **Checked.** Every old id is still there and every `getElementById` target exists. No function was lost except tank's `updateClock`, replaced by the shell clock. Scripts parse. Screenshots with a mock API at 1440 / 1280 / 768 / 390, plus the add-person modal, the unknown-alerts tab and the login error. `curl /login` on the running app returns the new page.
    - **Sources.** Builder and mock live in the scratchpad (`build_sub.py`, `mock_sub.py`), not committed.
  - **UX pass (same day, user OK for items 1–7 of a measured review; CSS/layout only).** Measured in the browser at 1920×1080, 1366×768 and 390 px: contrast, text < 12 px, tap targets < 44 px on phones, sideways overflow.
    - **Contrast.**
      - The sidebar / login brand gradient ends darker (white text 3.1 → ≥ 5:1).
      - Active menu item: was white on light cyan, 2.0:1. It is now a darker teal.
      - LIVE badge, red labels (`--danger-fg`), the 登入 button, history greys and avatar colours all reach ≥ 4.5:1.
      - Contrast issues per page went from 6–22 to 0–1.
    - **Text.** The minimum is 12 px (guest rows, chips, slot labels, sidebar captions); 11 px only for small badges.
    - **Tap targets on phones.** Icon buttons 40 px, camera 放大 36 px, personnel row buttons 40 px, pagination 40 px, 重置 40 px.
    - **Home.**
      - The two-column top layout now starts at 1360 px (was 1440), so 1366 laptops get it.
      - The camera wall is capped at (screen height − 300 px) for the main view (`--cam-h`, min 300 px) and centred. On a 1366×650 viewport, cameras, people and notices now share the first screen; at 1920×1080 nothing changes.
      - 今日訪客 has no scroll box of its own in the right column (it was cut mid-row).
    - **Phones.**
      - 魚缸 value cards and personnel stats sit 3 in a row (compact).
      - The personnel search box gets its own line.
      - History rows become cards (name + status, then 進入 / 離開 times), so there is no sideways scroll.
    - **Not done; the user decides.**
      - Fit 1920×1080 on one screen (smaller cameras) vs. scroll to 魚菜共生水質.
      - Thumbnails cropped ~15 % (cover) vs. letterboxed.
      - 🔔 jumps to 最新通知.
      - Tank-page charts use the green band like the home page.
    - **Backup.** The pages before this pass are in the scratchpad `installed_before_ux/`.
- **Teammate's home-page pass (2026-11-16, with another AI agent; display only).** Only `index.html` changed (backups `index.html.bak-20261116` = the 11-14 page, `.bak-before-visual-refinement`, `-v2`, `.bak-before-v3`; the agent also left `.agents/`, `skills-lock.json` and git refs `refs/agents/00d00347…/checkpoints/*`, none committed). Kept: the 4 summary cards `#cmd-*-card` (在室成員 / 今日訪客 / 攝影機連線 x / 4 = 攝影機 2–5 only / 水質狀態, `updateCommandStrip`), the 最新通知 filters 全部 / 安全 / 水質 / 系統 (`setAlertFilter`, `noticeCategoryFor`), SVG ✕ instead of emoji in the modals, the shorter subtitle. Removed 11-17 (user chose "light = the other pages' look"): its 740-line colour layer "AQUATIC V3" (navy sidebar, nav section labels, English kicker) — the sidebar and title are the other pages' again, the cards / filters restyled with the shared tokens, people + notices side by side again at 768–1359 px, `--cam-h` = screen − 392 px (cards above the cameras).
- **Light / dark mode (2026-11-17, user asked; display only).** One `<!-- THEME:BEGIN … THEME:END -->` block, IDENTICAL in all 6 pages (index CRLF, others LF): it sets `html[data-theme]` from `localStorage['aq-theme']` before drawing (default light), `toggleTheme()`, follows other open tabs (`storage` event). Button: sun/moon `.theme-toggle` next to the clock (index: after 🔔), a corner `.theme-fab` on login / register.
  - **Light = each page's own CSS, untouched** (sub-pages pixel-identical to before except the button; the button has negative margins so the header keeps its height). **Dark = only `html[data-theme="dark"] …` overrides** in that block: dark tokens (`--bg/--fg/--surface…`), the shared cards / sidebar / inputs, and the Tailwind colour classes the pages use (inventory 2026-11-17, 104 classes incl. hover/focus). A new colour class or a hard-coded light colour in a page needs a dark line there.
  - **Dark = "dim" grey since the same evening** (user: the first, navy-black version "มืดเกินไป"): page `oklch(28.5% …)`, panels 32 %, cards 35.5 / 38.5 / 42 %, low chroma; the first palette is kept as scratchpad `theme/theme_block_dark1.html`.
  - Home mini graphs take colours from classes (`.mc-band / .mc-line.mc-ok …`), not attributes. Tank-page charts (Chart.js) need nothing: their colours read on both.
  - Checked: dark-mode contrast audit 0 issues on all pages (home 1920 / 1366, tank, personnel + edit popup, history + 未知人員警報 tab, login, register); toggle → saved → next page opens dark, back to light (real browser); `test_names_web.py` 54, `test_cam5.py` 70. Scratchpad: `theme/build_theme.py` (rebuilds all 6 from `theme_block.html`, idempotent, aborts on any non-matching text), `web_theme_test.js` (41 checks: one identical block per page, button, behaviour incl. blocked storage).
- **人員與進出 text bigger (2026-11-27, user: guest info too small; index.html CSS + class names only).** Sub-heads 15 px, the count badge 14 px, member chips (`.occ-name` 15 / `.occ-stay` 13 / `.occ-guests` "→ 訪客 ×N" 14 px, avatar 36 px), 今日訪客 rows (`.g-tag` 13 / `.g-who` 14 / `.g-line` 13.5 px, photo 44 px), 出入紀錄 rows (`.hist-name` 15 / `.hist-when` 13 px), the 陌生人 box 16 / 14 px, summary cards (`.cmd-label` 15 / `.cmd-meta` 14 px). Backup: scratchpad `before_people_text/index.html`. Scratchpad `web_guest_test.js` 33/33 (updated for the teammate's `updateCommandStrip` / notice filters and the ⚠️-less red box).
- **Logo A "arch" (2026-11-28, user picked A of 4 concepts in the artifact https://claude.ai/artifact/FDwxarMK613roXtwSdmHgw; display only, no app.py restart).** All 6 pages: the cyan drop `.logo-drop` → `.brand-mark` (monoline arch with a 3-leaf sprout over a wave line and a fish below, 37×55 px, viewBox `20 22 160 238`, stroke 8, in the text colour: white on the blue sidebar / login brand panel, dark on the small-screen login card in light mode) + `.brand-word` (Josefin Sans 600 21 px, uppercase, letter-spaced; the font is added to each page's Google Fonts link, falls back to Noto Sans TC). The first install the same day had it gold in a navy 44-px tile; the user found that "ไม่สวย" and asked for no background, white, bigger (`logo_a_white.py`; pages before it in scratchpad `logo2/before_white/`). Favicon: the `favicon.ico?v=2` link was a 404 (app.py has no route for it), now an inline `data:image/svg+xml` of the same mark on a navy rounded square. The THEME block is untouched. Script `scratchpad/logo2/apply_logo_a.py` (counted replacements, aborts on any mismatch); the pages before it are in scratchpad `before_logo/`.
- **Breadcrumb + page title (2026-11-17, user asked):** on index, tank, personnel and history the 首頁 / … breadcrumb is 16 px medium with a 20-px home icon (was 14 px); the page title is `text-3xl sm:text-4xl` (was 2xl / 3xl), the line under it 16 px (was 14), the title icon 58 px (`.title-leaf`, home) / 60 px (`.title-ic`, sub-pages).
- **魚菜共生水質 on the home page (2026-11-17, user asked; CSS only).** Text one step bigger (slot label 15 px, value 34 px / 27 px in narrow slots, range + status 13 px, tank name 18 px). Out of range is louder: the slot's ring pulses outwards (`danger-ring`), the value beats (`danger-beat`), the status dot blinks, and the whole tank card gets a red frame (`.tank-card:has(.bg-danger)`); all off under `prefers-reduced-motion`.
  - **⚙ 魚缸 N 標準範圍設定 = design "H", water columns (same day; the user found the first restyle "ไม่สวย", picked H from an 11-design gallery artifact).** One column per metric in the slot order 水溫 / pH / 溶氧, each in its own colour (orange / blue / teal; dark versions in the THEME block): water level = this tank's reading (`val-<m>-<tank>`; offline → 無目前數值 / 離線), dashed lines = the standard range, a state pill (標準內 / 偏高 · 會通知 / 偏低 · 會通知), − / + per edge (step 0.5 °C / 0.1; hold 0.45 s = repeat every 80 ms; min never above max; clamped to 0–50 / 0–14 / 0–20). The column's scale is a usual window (18–32 / 5.5–8.5 / 3–11) widened to show both edges and the reading (`paintTube`, `TUBE`). The edges still live in `<input type="hidden" id="s-<m>-min|max">`, so `saveSettings`, `liveUpdate`'s role and the localStorage format are unchanged. Scratchpad `theme/build_tube.py` (from the `build_rng.py` version), gallery `theme/rng_gallery.html`.
  - **The ⚙ ranges live on the server since 2026-11-17 20:20 (user: saved values must never reset; app.py restarted, pid 26156).** `tank_ranges.py` keeps them in `tank_ranges.json` next to app.py (gitignored; written to `.tmp` + fsync + `os.replace`, so a power cut never leaves half a file; missing / broken file = nothing saved → pages use defaults). Routes: `GET /api/tank-ranges` → `{"tanks": {"1": {"temp", "ph", "do", "updated_at", "updated_by"}}, "defaults"}`, `POST /api/tank-ranges/<1-3>` (login; all three metrics, numbers inside 0–50 / 0–14 / 0–20, rounded to 0.1, min > max swapped; 400 with the reason otherwise) → `⚙ RANGES | 魚缸 N | 水溫 22–27 → 22–27.5 · pH … | saved by <user>` in system_events.log. `?only_if_missing=1` = the one-time copy of a browser's old localStorage values: written only while the server has nothing for that tank (`first copy from a browser's old local settings`), so a stale browser never overwrites a later save.
    - index.html: `rangesCache` filled by `syncRanges()` at load and every 60 s (another PC's change shows up); `loadRanges` = cache → localStorage mirror → defaults; `saveSettings` is async (POST; on failure the dialog stays open with `#settings-err`, nothing changes); the dialog line says 所有電腦共用 · 上次儲存 MM/DD HH:MM（user）. tank.html: `loadTankRanges()` (load + 60 s) overrides `SENSORS` min/max, the 標準值 texts (`data-std`) and the charts' dashed lines; its fixed numbers are only the fallback now.
    - Tests: `python -X utf8 test_tank_ranges.py` (36: validation, file, first-copy rule, routes incl. login / 400 / 404 / write failure; temp file only). Browser flow checked with the mock (two browsers: old local values copied once, the second browser takes the server's).
  - **How the tank alerts work (unchanged, all in the browser, `checkAlert`):** a value outside that tank's ⚙ range (on the server since 2026-11-17; before that localStorage, PER BROWSER — on 11-17 one browser had 魚缸 2 pH 0–14, so it could never alert) → red slot, 偏高 / 偏低, tank pill 異常, a 🚨 line in 最新通知 and the 🔔 count at once; within 15 % of a limit → amber 接近上限 / 下限 (no notice). Telegram only if it stays out ≥ 30 min (🟡), again at ≥ 2 h (🔴), then ✅ on recovery; a sensor stuck at 0 for ~2 min → 感測器異常 + Telegram. Needs a home page open somewhere (none open = no alert, N tabs = N Telegrams, §11 item 9). Node-RED sends its own Telegram alerts with fixed limits (pH 6–8, 18–32 °C, DO < 4). No tank data since 10-26 (Arduinos), so nothing can turn red now.
- **Person boxes on the 攝影機 2/3/4 web streams** (2026-11-02, user asked; display only, flag `SURV_DRAW_BOXES` in `detection/config.py`).
  - **Boxes and count.** The boxes come from the last YOLO run of `surv_detect_loop`, through the hook `capture.note_surv_boxes`. The bottom-right corner shows `People: N`.
  - **Names.** The door-shadow tracker supplies a box's name (`capture.surv_box_names`, set in `door_vision._Reader.process`). A named box is dark green with the folder name. Every other box is bright green `Person NN%`, as on 攝影機 1.
  - **How long boxes stay.** A still scene (motion-skipped, so no YOLO run) keeps the last boxes for up to `SURV_BOX_MAX_AGE = 35` s. A YOLO run that finds nobody clears them.
  - **Where they are drawn.** `surv_capture_loop` draws on the frame after the raw frame is encoded and stores the result in `surv_view_frames`. `generate_surv_stream` sends that copy and falls back to the raw frame.
  - **What stays raw.** `surv_frames`, which feeds detection, face enrollment and capture-guide, and `latest_raw_frames`, which feeds event captures.
  - **Rollback:** set `SURV_DRAW_BOXES = False`.
- **Door gate tests.** `python -X utf8 test_live_gate.py` gives 122 checks (part L: 🧪 LEAVE, 2026-12-03) with no cameras, DB, Telegram or log files (part H: G1's "known inside", 2026-11-07).
  - **What it covers.** The gate logic, both flag settings on scripted scenarios with a fake clock, stale cleanup, and a raising gate (the decision goes ahead).
  - **Other parts.** door_vision → gate forwarding, and the report parsing the GATE lines.
  - **Equivalence check.** It also confirms the decisions with the flags off match commit 4606f06.
- **攝影機 5 tests.** `python -X utf8 test_cam5.py` gives 70 checks: mapping (5 roles, unplugged / not calibrated stay offline, camera_setup save), detector feed (flag off = log-only, cams 2-4 unchanged), state machine (flag off = same decisions + 🧪 line; on = presence veto in the absence / door / stale paths), door_logic (off = READ only; on = CORRECT frontal only, never ENTER, pending ENTER confirm, EXIT D cancel, EXIT T kept away, strangers inside), door_vision reader gates and COUNT, app routes.
- **Camera-matching tests.** `python -X utf8 test_camera_match.py` gives 9 checks for `get_calibrated_indices`: exact match, an instance counter bumped on the same port, and the cases that must stay offline.
- **Wide-crop tests.** `python -X utf8 test_wide_crop.py` gives 24 checks: the flag, quiet `recognize_face`, crop geometry, comparison tallies and summary, and the live path. `--model` adds a check with the real face model on `detection/captures/` (25).
- **Names and sign-up tests.** `python -X utf8 test_names_web.py` gives 54 checks (part D2: `LIVE_UNKNOWN_ALERT` on / off; end of part E: `/api/guests/today` `enabled` / `with_folders`, 2026-11-13).
  - **What it covers.** `face_utils._named_result`, `rules.display_name`, and detector `_rules` / `_folder_of`.
  - **Also.** The ENTER Telegram text with windows on / off, and the sign-up routes and room history against a fake DB that records every statement.
- **Sign-up closed (2026-11-06, user OK).** `ALLOW_PUBLIC_REGISTER = False` (`app.py`).
  - **Who can add accounts.** `/register` and `/api/register` need a logged-in user. The only exception is the first run, when the `users` table is empty.
  - **Where to do it.** The index sidebar has a 新增帳號 link (above 登出). The creator stays logged in.
  - **Login page.** `login.html` shows 立即註冊 only when `/api/register/open` says so.
  - **Usernames.** New ones must be 3–32 characters, with no `| < >` or control characters.
  - **Logging.** Every new account is logged as `👤 AUTH | account X created by Y`.
  - **Still open.** The 7 existing accounts were made while sign-up was open (May–Sept, several look like tests). Every account still has full rights, and MySQL root has no password.
- **XSS (2026-11-06).** Names and server text that go into `innerHTML` now pass `escHtml` in `index.html`, `personnel.html` and `history.html`.
  - Personnel and history `onerror` / `onclick` handlers no longer splice a name into JS. They use `data-name` / the loaded list instead: an escaped `'` turns back into `'` inside an attribute.
- `python check_cameras.py` — list working indices. `python camera_setup.py` — visual STEP1 discover / STEP2 verify role mapping.
- Camera-logic smoke check (no app/DB needed, `-X utf8` because startup prints emoji): `python -X utf8 -c "import detection.capture as c; print(c.YOLO_CAM_IDX, c.SURV_CAM_IDX)"` → prints MSMF indices since 2026-11-27: `2 {1: 4, 2: 0, 3: 3, 4: 1}` that day (the indices shift on replug/reboot — never "fix" it to an old value; check the views instead, §3 "MSMF ≠ DirectShow order"); `python -m py_compile detection/camera_utils.py detection/capture.py detection/detector.py`.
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

- **進出測試 page `/test` (2026-12-02, user asked: scenario scripts + accuracy, "in the system, checked automatically").** Read-only towards access control (no `person_state`, DB, Telegram). `access_test.py` holds 13 scenarios in 4 groups (進入 / 離開 / 不應觸發 / 訪客·陌生人: e.g. enter_one, exit_two, exit_side = known side-door gap, pass_by, peek, sit, other_leaves, guest_with, stranger_alone, guest_leave), each with steps, the expected events, a precondition and a wait.
  - **How a run is scored.** The tester picks members A/B and presses 開始 / 結束; after `結束 + wait` the server reads `system_events.log` (`🚪 ENTER/EXIT`, live = what people see) and `door_shadow_log` (`GUEST` → 訪客 / 陌生人 visits, `GUESTOUT`; shadow `ENTER/EXIT` scored apart as 參考) in `[開始 − 5 s, 結束 + wait]`. Correct = every expected event (per person in order), no extra ENTER/EXIT of the test members, guest counts exact; guest scenarios also fail on any other member's ENTER (a guest taken for a member). The tester can overrule (改為正確 / 錯誤, with a note).
  - **Summary.** 整體正確率, ENTER / EXIT recall, 誤判次數, mean time from 開始 to the decision, shadow %, per-scenario %. One run at a time; a forgotten 結束 closes after 3 h. CSV export (UTF-8 BOM).
  - **Files.** Runs in `access_tests.json` (gitignored, .tmp + os.replace). Log lines `🧪 TEST  | #n 劇本 | A=name | started by / 正確 … / 錯誤 — reasons / deleted by` in `system_events.log` (they do not match the `🚪` parsers).
  - **Page.** `test.html` = history.html's frame + THEME block (identical; builder `scratchpad/testpage/build_test_page.py`), colours only via tokens; 進出測試 menu link added to index / tank / personnel / history.
  - **Tests.** `python -X utf8 test_access_test.py` (85: scenarios, log parsing incl. rotated files, scoring, runs with a fake clock, summary, CSV, routes; temp files only).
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
  - Tests: `python -X utf8 test_door_shadow.py [--reader] [--smoke]` (2026-12-03: 195 checks without flags, 203 with `--reader --smoke` while the reader part skips itself; the smoke part stubs the guest Telegram and writes guest files to a temp folder; since 11-06 it no longer writes "DOOR SHADOW: started" into `detailed_log.txt` — the lines 11-05 17:19–23:05 and 11-06 19:57 came from test runs, not app starts). Covers decision rules with fake time, the door monitor on synthetic frames, the tracker, the 攝影機 2/3 frontal rules and COUNT through a stub reader, and monitor → door_logic forwarding.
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
- **B1 ENFORCED 2026-12-03 16:28** (`FRESH_TRACK_IDS = True`, user OK).
  - **Why now.** That day 97 `🧪 B1 … inherits cached identity TT` lines appeared: 攝影機2 46, 攝影機4 34, 攝影機5 17. Every `cam1 solo` ENTER of TT after 14:00 rested on an inherited track (conf always 0.74), long after TT's last real face read at 14:16. 重置 could not clear it, because the track kept its cached name, so TT re-ENTERed within seconds.
  - **The old blocker is gone.** The 30-s door rule is now covered by G1, enforced since 11-13.
  - **Simulation 12-02.** B1 + G2 → 0 wrong-member decisions.
  - **Rollback.** `False`, then restart.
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
- **EXIT O (2026-12-03, `SHADOW_EXIT_CAM3_READ = True`).** A frontal 攝影機 3 read of someone the shadow has inside, door shut (frame taken after the monitor's "shut"), and a door opening that started after their last inside-PROVING sighting (`last_in`: door shut ≥ settle; 攝影機 2/4 reads during an opening do not count) → EXIT O at once, notify yes. Without such an opening → `HINT … no EXIT O: …` (wrong match / classroom door). Before, this read was only `HINT … missed EXIT?` and the person stayed inside until EXIT T, so on the 12-03 /test runs people who left without a frontal near-door 攝影機 2 read came back with no ENTER (S-09 / S-13). Replay 11-08..12-03 (camera-swap days left out), per person and door opening: 33 such reads; 27 never seen inside again before the next opening (would have been EXIT O — earlier than D, or instead of a T 60 min later); 5 seen inside again with no opening seen (all 12-03 test runs, quick re-entries or the classroom door → EXIT O, then a silent CORRECT); 1 with no opening (HINT). False = the HINT says `would EXIT O`. Tests: `test_door_shadow.py` (10 checks).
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
  - **Telegram** (`SHADOW_GUEST_NOTIFY`, one message per opening, one retry, at most one per face group per `SHADOW_GUEST_NOTIFY_COOLDOWN_SEC = 600`): 陌生人 always (`⚠️ 發現陌生人進入實驗室！`); 訪客 only outside `SHADOW_GUEST_QUIET_HOURS = 08:00–17:00` (`👤 訪客進入實驗室 … 與 std002`). Sent ≈ 20 s after the door shuts (the EPISODE summary); a door propped open is summarized at 240 s. The old live `發現不明人士` alert ran next to it 11-05..11-10. It was then switched off: 13 of its 19 alerts were members (§8 `LIVE_UNKNOWN_ALERT`).
  - **Missed lone stranger (fixed 2026-11-13; flags on, user's test).** A non-member came in ALONE at 15:29 and got no alert.
    - **Why.** 攝影機 4 only had small or side-on faces (28–46 px). 攝影機 3 had a 97 px and 攝影機 2 a 205 px frontal face, but only 攝影機 4 counted. The later inside sighting just logged GUESTHINT.
    - **`SHADOW_GUEST_CAM2_AFTER_SHUT`.** When 攝影機 4 has no clear stranger face, a 攝影機 2 track counts if it started at the opening and was still seen after the shut. Door shut means inside.
    - **`SHADOW_GUEST_LATE_STRANGER`.** A clear stranger face inside, with no guest recorded and no member inside (`_members_inside`), gives a 陌生人 row and Telegram `⚠️ 發現陌生人在實驗室內！ … 室內沒有成員（未看到進門）` with the track photo.
      - It fires at most once per 10 min, and never before the last opening is summarized.
      - With a member inside it stays a GUESTHINT.
    - **Replay 10-30..11-13.** 攝影機 2 adds stranger evidence to 6 more openings (3 with no member around). The 4 earlier hints all had a member inside, so they would not have alerted.
    - `door_vision._note_guest_face` now passes the photo and face width to `on_stranger_seen`.
  - **People and visits.** Face groups are numbered per day (`person-1` …; mean faces ≥ `SHADOW_GUEST_SAME_SIM = 0.40` alike = same person, also later: `again` while inside, `back` after an exit). Each entry is a visit row with a photo (`detection/guest_captures/`, 30 days). The count is a range: at least the most stranger tracks seen at once, at most the number of face groups (5 frontal stranger faces on 11-05 captures scored 0.00–0.25 against each other, so one person can split into several groups).
  - **Exit time.** (1) door: at an opening with someone outside right after the shut (攝影機 3 check) and a stranger leaving — a clear stranger face near 攝影機 2 before it opened, or more unidentified 攝影機 4 "out" tracks than member EXITs; which guest = face match, then those who came with a member who left now, then the longest unseen. 攝影機 3 not "yes" after the shut (empty corridor, camera off, door still open) → `GUESTHINT`, stays inside. A 攝影機 4 track still in view at the summary never counts as walking out. (2) T: no clear stranger face inside (攝影機 2/4, door shut) for `SHADOW_TIMEOUT_MIN = 60` → out at the last sighting, shown as `約`. (3) N: night close 03:00. A guest 'out' whose face is seen inside again within 60 min of the exit decision (not of the estimated out time, which for T is an hour earlier) → `GUESTBACK`, inside again; a stranger face that matches no group, seen inside while no guest is in, reopens the guest who most recently left by the door rule (small faces often match nobody). Until the last door opening is summarized (≈ 20 s after the shut) a stranger face only refreshes a guest already inside: it may be someone who just came in, and the summary decides (review 2026-11-05 — before, a stranger coming back reopened their old row with no new row and no Telegram, a new stranger reopened the guest who left last, and every arrival logged a GUESTHINT). The day's list starts fresh at midnight on its own, not only at the first door opening. With several guests at once, who left is a best guess (small faces).
  - **Web.** `index.html` 在室人員 card: badge `N 人 + 訪客 M`, list 今日訪客 (photo, 訪客 / 陌生人, 進 / 出 or 仍在室內, 與 X 同行 / 室內：X). API `/api/guests/today`, photos `/guest-photo/<YYYYmmdd_HHMMSS_person-N.jpg>` (name regex only). `SHADOW_GUEST_WEB = False` hides it.
    - **Since 2026-11-13 (user's design).**
      - **Badge.** It counts the two kinds separately: `1 人 + 訪客 1 + 陌生人 2`.
      - **Member chip.** A chip shows `→ 訪客 ×N` for the guests still inside that it brought in or hosted. Each guest is counted once, under the first member it lists who is in the room. Matching uses `with_folders` (face folders, added to `/api/guests/today`), falling back to display names.
      - **Red box.** `#stranger-alert` shows `⚠️ 陌生人在室內 N 人` with entry times and photos while a 陌生人 is inside, and disappears when they are out.
      - **今日訪客.** It is always shown while the feature is on; it reads `今日尚無訪客` when empty. The API now returns `enabled`; `false` hides it.
      - **Rendering.** The parts re-rendered every second use `setHtml`, which only rebuilds on change, so photos are not re-downloaded.
      - **Stay time (2026-11-13, user asked).** Every 今日訪客 row and the red box show `已停留 N 分鐘` (inside) or `停留 N 分鐘` / `停留約 …` (left, 約 = estimated exit).
        - The text sits in `<span class="guest-dur">`, filled by `tickGuestDurations` every 15 s, so rows are not rebuilt.
        - It uses `in_ts` / `out_ts` (epoch s, added to the API); older servers fall back to today's `HH:MM:SS`.
        - The 今日訪客 heading is now `text-sm` like 在室人員.
      - **今日訪客 重置 (2026-12-03, user asked).** A 重置 button sits next to the `在室 N` badge and shows only while a guest is inside.
        - **What it does.** `POST /api/guests/reset` → `door_logic.guests_manual_out(user)`. Every visit still inside gets `out_ts` = the press time, rule `manual`.
        - **What it keeps.** Nothing is deleted: the day's list keeps every visit with its in and out times.
        - **Logging.** `GUESTOUT … rule manual: 重置 on the web by X` in door_shadow_log, and `🔄 GUEST RESET | n guest(s) …` in system_events.log.
        - **On the page.** The row shows the out time with `（手動）`.
        - **If the guest is still there.** A face seen inside again later reopens the visit (GUESTBACK), as for any out.
        - **Tests.** `test_names_web.py` has 68 checks (incl. 重置 → shadow, 2026-12-03). Since 12-03 it also detaches the door_shadow_log handler: before, its guest / reset parts wrote 16 test lines (GUESTOUT 15:10:00 by lemon, ENTER std002 'rule A: test', RESET, CORRECT) into the real `door_shadow_log.txt`; removed the same evening (backup in the session scratchpad).
      - **Not built (user's future list, 2026-11-13).** Guest visits saved to the DB (in, out, stay, photo), so they show in 出入紀錄 / history like members. Today they live only in `guests_today.json` (reset at midnight) and the logs.
      - **Tests.** Logic in `test_names_web.py`. The page JS was tested in Node against a fake DOM (scratchpad `web_guest_test.js`, 20 checks).
  - **Restart.** Today's list is kept in `detection/guests_today.json` (gitignored) and reloaded by `door_vision.start()`.
    - **An earlier day's visit comes back only if** it is still open and was seen within `SHADOW_TIMEOUT_MIN` (a restart just after midnight).
    - **Why (fixed 2026-11-11):** the 11-10 20:11 visit was restored at 11-11 19:54. Rule T closed it, and it showed in today's web list with yesterday's times.
  - Log lines: `GUEST | #27 | came in with std002: 1 person (1 stranger track, at most 1 at once) — person-1 new → 訪客 (guest) (1 track, 4 clear faces, best 112px, closest member std2 0.28, photo detection/guest_captures/20261105_170908_person-1.jpg) | notify yes (訪客 outside 08:00–17:00)`, `GUESTOUT | person-1 | guest out 17:30:05 — rule door: …`, `GUESTBACK`, `GUESTHINT` (also: a stranger face inside with no guest recorded — classroom door / missed entry). `door_shadow_report.py` has a "Guests" section.
  - **Known gap: a guest the face model takes for a member is that member** (user confirmed 2026-11-06). On 11-04 ≈ 11:00 a non-member was accepted as std2 by the live system AND the shadow, on three cameras: 攝影機3 frontal 78 px d 0.431 (threshold 0.48), 攝影機4 d 0.405 (threshold 0.50), 攝影機1 d 0.436–0.486 (threshold 0.50). The per-person margin to the next member was 0.26–0.29, so the margin check (`MARGIN_PER_PERSON_ENFORCE`) would not have stopped it either. The shadow logged ENTER std2 (rule A, notify yes); live logged `yolo solo` ENTER std2 at 11:08 (the 30-h ghost). No GUEST line is possible then. Not a logic bug; the cure is better enrollment (std2's 20 photos are from June), not a looser guest rule.
  - Rollback: `SHADOW_GUEST_NOTIFY = False` (no Telegram), `SHADOW_GUEST_WEB = False` (no web list), `SHADOW_GUEST_LOG = False` (all off).
- **Why the 30-s flapping can't happen here:** 攝影機 2 far reads (someone sitting in its view) never ENTER or EXIT anyone.
- **COUNT lines (2026-10-31, log-only, no rule reads them).** For each camera in `SHADOW_COUNT_CAMS` (detection/config.py, now `(1, 4)` = 攝影機 2 and 5) the log says how many people are in view and where.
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

**Live-pipeline finding — flag `SURV_WIDE_FACE_CROP` since 2026-11-10 (LOG-ONLY, `False`):** `_crop_face_from_box` keeps only the top 30 % of the person box. For anyone close to a camera (box cut by the frame bottom) that is the forehead only, so live reads at 攝影機 2/3/4 mostly return "no face". The crop is also cut from the best-buffered frame using the current boxes, which may not line up.
- **Evidence.** 11-10: live 攝影機 2/3/4 identified nobody (no `👁 CAMn` lines), while the shadow accepted 30 reads there. Example: 18:04:29, std002 at 攝影機 2, 0.67, 222 px; the live system sent 發現不明人士 in the same second.
- **`True`.** The live read uses the shadow's crop (`detector._wide_face_crop` = `door_vision.wide_crop`) of the current frame.
- **`False` (now).** Unchanged, but every live attempt also reads the wide crop with `recognize_face(..., quiet=True)`. `quiet` writes no tuning or debug line; the result is the same, checked on 20 captures with the real model.
  - Each comparison goes to `tuning_log.txt` as `CROP` (`tid=… top30 WxH → … | wide WxH → …`).
  - Every `CROP_COMPARE_SUMMARY_SEC = 3600`, `detailed_log.txt` gets `🧪 CROP 攝影機 N (logical n) last 60 min: … top-30% crop identified a, wide crop b (wide only {...}, top-30% only c, different person d)`.
  - Cost: one extra face read per live attempt (≤ 1/s per unidentified track).
- **Before `True`.**
  - Check the summaries: "different person" must stay ~0.
  - More 攝影機 3 reads mean more `cam2 solo` ENTERs of corridor passers-by (the 30-s flapping, §11 item 2). So turn on G2 (§5) first, or together.
  - With B1 still off, a better first read is also inherited by the next person on that track id.
- Tests: `python -X utf8 test_wide_crop.py [--model]` (24 checks; 25 with the real model).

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
