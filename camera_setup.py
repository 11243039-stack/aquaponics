"""
Camera Setup & Verification Tool
---------------------------------
STEP 1 — Scans all camera indices 0-15 (using DirectShow) and shows
         each one so you can identify which index belongs to which role.

STEP 2 — Shows each role's camera (opened with MSMF, the backend app.py uses,
         so you see what the web tiles will show) so you can confirm the
         mapping, then optionally saves it to detection/camera_calibration.json.
         Saving is offered only if all 5 cameras were actually shown.
         Indices come from DirectShow enumeration (camera_utils); STEP 2 opens
         the MSMF index of the same device (the two orders can differ — they did
         after the 2026-11-18 reboot).

Role mapping source:
  By default the mapping is read from detection/camera_calibration.json
  (the same file app.py uses), so STEP 2 verifies what the system really runs.
  Only when remapping after moving USB cables: run STEP 1, then set
  YOLO_IDX / SURV_IDX_MAP below to explicit indices, run STEP 2, and save.

Stop app.py first — it holds the cameras open.
"""

import cv2
import json
import os
import shutil
import sys

sys.stdout.reconfigure(encoding='utf-8')

# ─── CONFIGURATION ─────────────────────────────────────────────
# None = use detection/camera_calibration.json (recommended).
# Set explicit DirectShow indices ONLY when remapping, e.g.
#   YOLO_IDX = 0;  SURV_IDX_MAP = {1: 2, 2: 4, 3: 1, 4: 3}
YOLO_IDX     = None   # physical index for 攝影機 1 (全景 / YOLO)
SURV_IDX_MAP = None   # {logical_id: physical_index} — 1 = 攝影機 2, 2 = 攝影機 3, 3 = 攝影機 4, 4 = 攝影機 5
# ───────────────────────────────────────────────────────────────

# Logical id → label shown on the web dashboard (index.html); roles as they hang since 2026-10-15 / 11-14
WEB_LABEL = {
    'yolo': "攝影機 1 (全景/desk)",
    1:      "攝影機 2 (door leaf, looks in)",
    2:      "攝影機 3 (door leaf, looks out)",
    3:      "攝影機 4 (inside, faces the door)",
    4:      "攝影機 5 (high corner, whole room)",
}
SURV_LOGICAL = (1, 2, 3, 4)
ROLES = ('yolo',) + tuple(f'cam{i}' for i in SURV_LOGICAL)

CONFIG_SOURCE = "manual"


def resolve_config():
    """Fill YOLO_IDX / SURV_IDX_MAP from camera_calibration.json when not set manually.

    Returns False when the mapping cannot be resolved completely.
    """
    global YOLO_IDX, SURV_IDX_MAP, CONFIG_SOURCE
    if YOLO_IDX is not None and SURV_IDX_MAP is not None:
        CONFIG_SOURCE = "manual (values set in camera_setup.py)"
        return True
    try:
        from detection.camera_utils import get_calibrated_indices, load_calibration
    except Exception as e:
        print(f"  ⚠️  cannot import detection.camera_utils: {e}")
        return False
    if not load_calibration():
        print("  ⚠️  detection/camera_calibration.json not found — run STEP 1, then set")
        print("      YOLO_IDX / SURV_IDX_MAP in camera_setup.py to explicit indices.")
        return False
    mapping, _ = get_calibrated_indices(auto_calibrate=False)
    YOLO_IDX = mapping.get('yolo')
    SURV_IDX_MAP = {i: mapping.get(f'cam{i}') for i in SURV_LOGICAL}
    CONFIG_SOURCE = "detection/camera_calibration.json"
    missing = [r for r in ROLES if mapping.get(r) is None]
    if missing:
        print(f"  ⚠️  calibrated camera(s) not plugged in: {missing}")
        return False
    return True


def scan_cameras(max_idx=16):
    """Scan using DirectShow (same backend as check_cameras.py)."""
    print(f"  Scanning index 0-{max_idx-1} with DirectShow backend...")
    found = []
    for i in range(max_idx):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
        if cap.isOpened():
            ret, _ = cap.read()
            if ret:
                w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                found.append((i, w, h))
                print(f"    ✅  index {i}  —  {w}x{h}")
            else:
                print(f"    ⚠️  index {i}  —  opened but no frame")
        cap.release()
    return found


SHOWN, FAILED, QUIT = "shown", "failed", "quit"


def show_camera(phys_idx, title_line1, title_line2="SPACE/ENTER=next   Q=quit",
                color=(0, 255, 100), backend=cv2.CAP_DSHOW):
    """Show live preview. Returns SHOWN (user advanced), FAILED (no frame) or QUIT."""
    if phys_idx is None:
        print(f"  [!] {title_line1}: no index (camera not plugged in?)")
        return FAILED
    cap = cv2.VideoCapture(phys_idx, backend)
    if not cap.isOpened():
        print(f"  [!] Cannot open camera index {phys_idx}")
        return FAILED
    result = FAILED

    cap.set(cv2.CAP_PROP_FRAME_WIDTH,  640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    print(f"  Showing: {title_line1}")
    print(f"  {title_line2}")

    while True:
        ret, frame = cap.read()
        if not ret:
            print(f"  [!] Frame read failed for index {phys_idx}")
            break

        _, w = frame.shape[:2]
        cv2.rectangle(frame, (0, 0), (w, 70), (20, 20, 20), -1)
        # OpenCV putText cannot draw CJK — keep the overlay ASCII, full label is in the console
        cv2.putText(frame, title_line1.encode('ascii', 'ignore').decode(), (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)
        cv2.putText(frame, title_line2.encode('ascii', 'ignore').decode(), (10, 58),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (160, 160, 160), 1)

        cv2.imshow("Camera Setup", frame)
        key = cv2.waitKey(30) & 0xFF

        if key in (ord(' '), 13):   # SPACE or ENTER → next
            result = SHOWN
            break
        if key == ord('q'):
            result = QUIT
            break

    cap.release()
    return result


def _role_of(idx):
    if idx == YOLO_IDX:
        return f"yolo = {WEB_LABEL['yolo']}"
    for lid, pidx in (SURV_IDX_MAP or {}).items():
        if idx == pidx:
            return f"cam{lid} = {WEB_LABEL[lid]}"
    return ""


def step1_discover(found):
    """Show every found camera in order — helps identify unknown indices."""
    print("\n─── STEP 1: Identify all cameras ─────────────────────")
    print("  กด SPACE/ENTER ดูกล้องถัดไป  |  Q ออก\n")

    for idx, w, h in found:
        role = _role_of(idx)
        label = f"index {idx}  ({w}x{h})"
        label += f"  ->  {role}" if role else "  ->  ??? (unknown)"
        print(f"  {label}")
        res = show_camera(idx, f"index {idx}  cam={role.split(' ')[0] if role else '???'}",
                          "SPACE/ENTER=next   Q=quit",
                          color=(0, 200, 255) if role.startswith("yolo") else (0, 255, 130))
        if res == QUIT:
            return False
    return True


def _msmf_index_map():
    """DirectShow index → MSMF index of the same device (2026-11-27: the two orders differed after the 11-18
    reboot, so opening MSMF with a DirectShow index showed another role's camera). None if it cannot be read."""
    try:
        from detection.camera_utils import get_cameras_with_device_path, get_msmf_devices, dev_key
    except Exception as e:
        print(f"  ⚠️  cannot import detection.camera_utils: {e}")
        return None
    mf = get_msmf_devices()
    if mf is None:
        return None
    mf_by_key = {d['key']: d['index'] for d in mf}
    return {d['index']: mf_by_key.get(dev_key(d['device_path']))
            for d in get_cameras_with_device_path() if d['device_path']}


def step2_verify():
    """Show cameras in their assigned roles (MSMF, like app.py).

    YOLO_IDX / SURV_IDX_MAP are DirectShow indices (STEP 1, the saved device paths); each preview opens the MSMF
    index of the same device. Returns True only if all roles were displayed and the user advanced past each one.
    """
    print("\n─── STEP 2: Verify role mapping ───────────────────────")
    print("  กด SPACE/ENTER ดูกล้องถัดไป  |  Q ออก   (เปิดด้วย MSMF แบบเดียวกับ app.py)\n")

    to_msmf = _msmf_index_map()
    if to_msmf is None:
        print("  ❌ อ่านลำดับกล้องของ Media Foundation ไม่ได้ — ไม่เปิดดูภาพ (อาจเปิดผิดกล้อง)")
        return False
    roles = [('yolo', YOLO_IDX, "Role: /video_feed (overview)", (0, 200, 255))]
    roles += [(lid, pidx, f"Role: /video_feed/{lid}", (0, 255, 130))
              for lid, pidx in sorted(SURV_IDX_MAP.items())]
    all_shown = True
    for role, idx, line2, color in roles:
        web_no = 1 if role == 'yolo' else role + 1
        name = 'yolo' if role == 'yolo' else f"cam{role}"
        midx = to_msmf.get(idx)
        print(f"  {name} → {WEB_LABEL[role]}  (DirectShow index {idx}, MSMF index {midx})")
        if midx is None:
            print("     ⚠️  Media Foundation ไม่เห็นกล้องตัวนี้ — ข้าม")
            all_shown = False
            continue
        res = show_camera(midx, f"{name} / web cam {web_no} (MSMF {midx})",
                          f"{line2}   SPACE/ENTER=next   Q=quit",
                          color=color, backend=cv2.CAP_MSMF)
        if res != SHOWN:
            all_shown = False
            if res == QUIT:
                break
    return all_shown


def _short_path(p):
    """'\\\\?\\usb#vid_09da&pid_2695&mi_00#6&26daa0e0&0&0000#{...}\\global' → 'vid_09da&pid_2695 6&26daa0e0'."""
    parts = str(p).split('#')
    if len(parts) >= 3:
        return f"{parts[1].split('&mi_')[0]} {parts[2].split('&0&')[0]}"
    return str(p)[-30:]


def save_with_confirmation():
    """Save the current mapping to camera_calibration.json — only after explicit confirmation."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'detection'))
    from camera_utils import CALIBRATION_FILE, get_cameras_with_device_path, load_calibration

    roles = ROLES
    role_map = {'yolo': YOLO_IDX, **{f'cam{i}': SURV_IDX_MAP.get(i) for i in SURV_LOGICAL}}
    if any(v is None for v in role_map.values()):
        print(f"  ❌ ไม่บันทึก: mapping ไม่ครบ {len(roles)} กล้อง (บทบาทที่ขาดจะกลายเป็น OFFLINE)")
        return
    if len(set(role_map.values())) != len(roles):
        print(f"  ❌ ไม่บันทึก: มี index ซ้ำกันหลายบทบาท {role_map}")
        return

    # คำนวณ device path ที่จะถูกบันทึก แล้วเทียบกับไฟล์เดิมก่อนเขียนทับ
    devices = {d['index']: d for d in get_cameras_with_device_path()}
    new_paths = {r: devices.get(role_map[r], {}).get('device_path', '') for r in roles}
    if not all(new_paths.values()):
        print("  ❌ ไม่บันทึก: หา device path ของบาง index ไม่เจอ")
        return
    if len(set(new_paths.values())) != len(roles):
        print("  ❌ ไม่บันทึก: มี 2 บทบาทชี้กล้องตัวเดียวกัน")
        return
    old_paths = load_calibration()
    if old_paths == new_paths:
        print("  ✅ mapping ตรงกับ camera_calibration.json อยู่แล้ว — ไม่ต้องบันทึก")
        return

    print("\n  ⚠️  mapping นี้ต่างจาก camera_calibration.json ปัจจุบัน:")
    for r in roles:
        old, new = old_paths.get(r, '-'), new_paths[r]
        mark = "  ← เปลี่ยน" if old != new else ""
        dev = devices[role_map[r]]
        print(f"    {r:5s} {WEB_LABEL['yolo' if r == 'yolo' else int(r[-1])]}: "
              f"{_short_path(old)} → {_short_path(new)}  ({dev['name']}, index {role_map[r]}){mark}")
    print("  ถ้าบันทึกผิด กล้องทุกตัวจะสลับบทบาท และ ENTER/EXIT จะผิดทั้งระบบ")
    if input("  พิมพ์ SAVE เพื่อยืนยันการเขียนทับ: ").strip() != "SAVE":
        print("  ❎ ยกเลิก — ไม่ได้บันทึก")
        return
    backup = CALIBRATION_FILE + ".bak"
    if os.path.exists(CALIBRATION_FILE):
        shutil.copy2(CALIBRATION_FILE, backup)
        print(f"  💾 backup เดิม → {backup}")
    # เขียนค่าที่ผู้ใช้เพิ่งยืนยันตรงๆ（ไม่ enumerate ใหม่ — กันกล้องถูกถอด/สลับระหว่างรอพิมพ์ SAVE）
    with open(CALIBRATION_FILE, 'w') as f:
        json.dump(new_paths, f, indent=2)
    if load_calibration() != new_paths:
        print("  ❌ เขียนไฟล์แล้วอ่านกลับไม่ตรง — คืนค่าไฟล์เดิม")
        if os.path.exists(backup):
            shutil.copy2(backup, CALIBRATION_FILE)
        return
    print("  ✅ บันทึก calibration แล้ว → รีสตาร์ต app.py เพื่อใช้ค่าใหม่")


def main():
    print("=" * 56)
    print("  AQUATIC  —  Camera Setup & Verification")
    print("=" * 56)
    print("  ⚠️  ปิด app.py ก่อน — app ถือกล้องอยู่ จะเปิดกล้องซ้ำไม่ได้\n")

    config_ok = resolve_config()
    print(f"  Mapping source: {CONFIG_SOURCE}")
    print(f"  yolo={YOLO_IDX}  surv={json.dumps(SURV_IDX_MAP) if SURV_IDX_MAP else None}\n")

    found = scan_cameras()
    if not found:
        print("\nไม่พบกล้องใด ปิดโปรแกรม")
        return

    indices = [i for i, w, h in found]
    print(f"\n  พบกล้องทั้งหมด {len(found)} ตัว: {indices}\n")

    if config_ok:
        required = {YOLO_IDX} | set(SURV_IDX_MAP.values())
        missing  = [i for i in required if i not in indices]
        if missing:
            print(f"  ⚠️  config ยังไม่ครบ — ไม่พบ index: {missing}")
            print("      กรุณาดู STEP 1 เพื่อหา index ที่ถูกต้อง\n")
        else:
            print("  ✅  ทุก index ใน config พร้อมใช้งาน\n")

    # Role table
    print("─" * 56)
    for idx, w, h in found:
        print(f"  index {idx}  {w}x{h:<6}  →  {_role_of(idx) or '??? not in config'}")
    print("─" * 56)

    # Choose mode
    print("\n  [1] STEP 1 — แสดงทุกกล้อง (ระบุ index ที่ไม่รู้จัก)")
    print("  [2] STEP 2 — ยืนยัน role mapping ตาม config")
    print("  [Q] ออก")
    choice = input("\n  เลือก (1/2/Q): ").strip().lower()

    if choice == '1':
        ok = step1_discover(found)
        cv2.destroyAllWindows()
        if ok:
            print("\n  ─── ถ้าต้อง remap: ตั้งค่าใน camera_setup.py แล้วรัน STEP 2 ───")
            print(f"  YOLO_IDX     = <index ของ {WEB_LABEL['yolo']}>")
            print("  SURV_IDX_MAP = {1: <index 攝影機 2>, 2: <index 攝影機 3>, 3: <index 攝影機 4>, 4: <index 攝影機 5>}")

    elif choice == '2':
        if not config_ok:
            print(f"  ❌ ไม่มี mapping ครบ {len(ROLES)} กล้อง — รัน STEP 1 แล้วตั้งค่า YOLO_IDX / SURV_IDX_MAP ก่อน")
            return
        verified = step2_verify()
        cv2.destroyAllWindows()
        print("\n" + "=" * 56)
        print("  สรุป Config ที่ใช้งาน")
        print("=" * 56)
        print(f"  yolo  = index {YOLO_IDX}  → {WEB_LABEL['yolo']}  (/video_feed)")
        for lid, pidx in sorted(SURV_IDX_MAP.items()):
            print(f"  cam{lid}  = index {pidx}  → {WEB_LABEL[lid]}  (/video_feed/{lid})")
        print()
        if not verified:
            print("  ⚠️  STEP 2 ไม่ครบ (กด Q หรือมีกล้องเปิดไม่ขึ้น) — ไม่เสนอให้บันทึก")
            print("      ถ้า app.py ยังรันอยู่ ให้ปิดก่อนแล้วรัน STEP 2 ใหม่")
        else:
            save_ans = input("  บันทึก calibration จาก config นี้? (y/N): ").strip().lower()
            if save_ans == 'y':
                save_with_confirmation()
            else:
                print("  ✅ ถ้าภาพถูกต้องทุกตัว → รัน python app.py ได้เลย")
        print("  ❌ ถ้าต้องเปลี่ยน → ตั้งค่า YOLO_IDX / SURV_IDX_MAP ในไฟล์นี้ แล้วรัน STEP 2 ใหม่")
        print("=" * 56)
    else:
        cv2.destroyAllWindows()


if __name__ == '__main__':
    main()
