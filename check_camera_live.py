# -*- coding: utf-8 -*-
"""check_camera_live.py — ตรวจว่ากล้องแต่ละตัวติด/ใช้งานได้ และดึงภาพสดมาแสดง

พื้นฐานอุปกรณ์:
  - camera_device_map.py      → DirectShow enumeration + PnP device list
  - detection/camera_utils.py → camera_calibration.json (แหล่ง mapping จริงของ app.py)
  ไม่อนุมาน index เอง: บทบาทที่แคลิเบรตไม่เจออุปกรณ์ จะขึ้น OFFLINE

วิธีใช้ (ปิด app.py ก่อน — app ถือกล้องอยู่):
  python -X utf8 check_camera_live.py                 # ไล่แสดงทีละกล้อง (SPACE=ตัวถัดไป, Q=ออก)
  python -X utf8 check_camera_live.py --grid          # แสดงทั้ง 4 กล้องพร้อมกันในหน้าต่างเดียว
  python -X utf8 check_camera_live.py --check         # ตรวจอย่างเดียว ไม่เปิดหน้าต่าง (headless)
  python -X utf8 check_camera_live.py --cam yolo --cam 2
  python -X utf8 check_camera_live.py --index 0 --index 2   # ตรวจ index ดิบที่ enumerate ได้
  python -X utf8 check_camera_live.py --seconds 10    # อยู่กล้องละ 10 วิ แล้วไปตัวถัดไปเอง
  python -X utf8 check_camera_live.py --snap snaps    # เซฟภาพนิ่งของแต่ละกล้องลงโฟลเดอร์ snaps/

--backend msmf (default, เหมือน app.py) หรือ dshow
"""

import argparse
import os
import sys
import time

import cv2
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

from camera_device_map import get_dshow_camera_indices, get_pnp_camera_details
from detection.camera_utils import get_calibrated_indices, load_calibration

ROLES = ('yolo', 'cam1', 'cam2', 'cam3')
WEB_TILE = {'yolo': 1, 'cam1': 2, 'cam2': 3, 'cam3': 4}
ROLE_LABEL = {
    'yolo': '全景 overview',
    'cam1': '入口 entrance',
    'cam2': '室內 indoor',
    'cam3': '出口 exit',
}
SHORT_ROLE = {'yolo': 'overview', 'cam1': 'entrance', 'cam2': 'indoor', 'cam3': 'exit'}
BACKENDS = {'msmf': cv2.CAP_MSMF, 'dshow': cv2.CAP_DSHOW}
W, H = 640, 480
CELL_W, CELL_H = 512, 384


# ── device / mapping ───────────────────────────────────────────
def short_device_path(path):
    """'\\\\?\\usb#vid_09da&pid_2695&mi_00#6&26daa0e0&0&0000#{...}' → 'vid_09da&pid_2695 6&26daa0e0'."""
    parts = str(path).split('#')
    if len(parts) >= 3:
        return f"{parts[1].split('&mi_')[0]} {parts[2].split('&0&')[0]}"
    return str(path)[-30:] or '-'


def detect_running_app():
    """Return PIDs of running `python app.py` processes (it holds the cameras)."""
    try:
        import psutil
    except Exception:
        return []
    pids = []
    for proc in psutil.process_iter(['pid', 'cmdline']):
        try:
            cmd = proc.info.get('cmdline') or []
            if any(str(part).lower().replace('\\', '/').endswith('app.py') for part in cmd):
                pids.append(proc.info['pid'])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def enumerate_devices():
    """List devices from both sources used by camera_device_map.py (best effort)."""
    dshow_names, pnp = [], []
    try:
        dshow_names = get_dshow_camera_indices()
    except Exception as e:
        print(f"  ⚠️  DirectShow enumeration failed: {e}")
    try:
        pnp = get_pnp_camera_details()
    except Exception as e:
        print(f"  ⚠️  PnP enumeration failed: {e}")
    return dshow_names, pnp


def print_mapping(mapping, devices, dshow_names, pnp):
    by_index = {d['index']: d for d in devices}
    print("=" * 96)
    print("  CAMERA MAP — source: detection/camera_calibration.json")
    print("=" * 96)
    print(f"  {'web tile':<11}{'logical':<9}{'role':<19}{'index':<7}{'device':<26}state")
    print("-" * 96)
    for role in ROLES:
        idx = mapping.get(role)
        dev = by_index.get(idx) if idx is not None else None
        name = (dev or {}).get('name', '—')
        state = "calibrated" if idx is not None else "OFFLINE (device not found)"
        print(f"  {'攝影機 ' + str(WEB_TILE[role]):<11}{role:<9}{ROLE_LABEL[role]:<19}"
              f"{str(idx) if idx is not None else '-':<7}{name[:25]:<27}{state}")
    print("-" * 96)
    print(f"  DirectShow devices ({len(dshow_names)}): "
          + (", ".join(f"[{i}] {n}" for i, n in enumerate(dshow_names)) or "none"))
    print(f"  PnP cameras ({len(pnp)}): " + (", ".join(c['name'] for c in pnp) or "none"))
    print("=" * 96)


def build_entries(args, mapping):
    """Turn CLI selection into [{role, index, label, tile}]."""
    if args.index:
        return [{'role': None, 'index': i, 'label': f'raw index {i}', 'tile': None}
                for i in args.index]
    logicals = args.cam or ['yolo', '1', '2', '3']
    entries = []
    for raw in logicals:
        raw = str(raw).strip().lower()
        if raw == 'yolo':
            role = 'yolo'
        elif raw in ('1', '2', '3'):
            role = f'cam{raw}'
        else:
            raise SystemExit(f"❌ --cam ต้องเป็น 'yolo' หรือ 1/2/3 (ได้รับ: {raw})")
        entries.append({'role': role, 'index': mapping.get(role),
                        'label': f"web cam {WEB_TILE[role]} / {role} ({SHORT_ROLE[role]})",
                        'tile': WEB_TILE[role]})
    return entries


# ── camera open / probe ────────────────────────────────────────
def open_camera(index, backend, attempts=1):
    """Open index with warmup. Returns an opened VideoCapture or None."""
    if index is None:
        return None
    for attempt in range(1, attempts + 1):
        cap = cv2.VideoCapture(index, backend)
        if cap.isOpened():
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, W)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, H)
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            for _ in range(10):
                ok, frame = cap.read()
                if ok and frame is not None:
                    return cap
                time.sleep(0.05)
        cap.release()
        if attempt < attempts:
            time.sleep(0.4)
    return None


def probe(entry, backend, duration=2.0, snap_dir=None, retries=1):
    """Headless check: open, grab frames for `duration`s, report health."""
    res = {'label': entry['label'], 'index': entry['index'], 'ok': False,
           'size': '-', 'fps': 0.0, 'bright': 0.0, 'frozen': False, 'reason': ''}
    if entry['index'] is None:
        res['reason'] = 'OFFLINE — calibration has no device for this role'
        return res
    cap = open_camera(entry['index'], backend, attempts=retries)
    if cap is None:
        res['reason'] = (f'cannot open index {entry["index"]} ({backend}) — '
                         f'app.py still running, unplugged, or backend mismatch?')
        return res

    frames, reads, diffs = 0, 0, []
    last_frame = prev_gray = None
    t0 = time.time()
    while time.time() - t0 < duration:
        reads += 1
        ok, frame = cap.read()
        if not ok or frame is None:
            time.sleep(0.02)
            continue
        frames += 1
        last_frame = frame
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if prev_gray is not None and prev_gray.shape == gray.shape:
            diffs.append(float(cv2.absdiff(gray, prev_gray).mean()))
        prev_gray = gray
    elapsed = max(1e-6, time.time() - t0)
    cap.release()

    if frames == 0:
        res['reason'] = f'opened index {entry["index"]} but no frame ({reads} reads)'
        return res

    res['ok'] = True
    res['size'] = f'{last_frame.shape[1]}x{last_frame.shape[0]}'
    res['fps'] = frames / elapsed
    res['bright'] = float(cv2.cvtColor(last_frame, cv2.COLOR_BGR2GRAY).mean())
    res['frozen'] = bool(diffs) and sum(diffs) / len(diffs) < 0.3
    res['frames'] = frames

    if snap_dir:
        os.makedirs(snap_dir, exist_ok=True)
        tag = entry['role'] or f'index{entry["index"]}'
        path = os.path.join(snap_dir, f'{tag}.jpg')
        cv2.imwrite(path, last_frame)
        res['snap'] = path
    return res


def print_probe(res):
    mark = "✅" if res['ok'] and not res['frozen'] else ("⚠️ " if res['ok'] else "❌")
    if res['ok']:
        detail = (f"index {res['index']}  {res['size']}  {res['fps']:.1f} fps  "
                  f"bright {res['bright']:.0f}  "
                  f"{'FROZEN? (identical frames)' if res['frozen'] else 'LIVE'}")
    else:
        detail = res['reason']
    print(f"  {mark} {res['label']:<34} {detail}")
    if res.get('snap'):
        print(f"      saved: {res['snap']}")


# ── live display ───────────────────────────────────────────────
def draw_overlay(frame, lines):
    h, w = frame.shape[:2]
    cv2.rectangle(frame, (0, 0), (w, 26 * len(lines) + 12), (20, 20, 20), -1)
    for i, (text, color, scale) in enumerate(lines):
        cv2.putText(frame, text, (10, 24 + i * 24), cv2.FONT_HERSHEY_SIMPLEX,
                    scale, color, 2 if i == 0 else 1, cv2.LINE_AA)


def show_one(entry, backend, auto_seconds, snap_dir, retries=1):
    """Show one role live. Returns 'next' | 'quit' | 'lost' | 'reopen'."""
    if entry['index'] is None:
        print(f"  ❌ {entry['label']}: OFFLINE (calibration has no device)")
        return 'next'
    cap = open_camera(entry['index'], backend, attempts=retries)
    if cap is None:
        print(f"  ❌ {entry['label']}: cannot open index {entry['index']} ({backend})")
        print("     close app.py first, check the USB cable, or try --backend dshow")
        return 'next'

    win = "Camera Check"
    cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE)
    fps = 0.0
    prev_gray = None
    still_since = None
    last_t = time.time()
    fails = 0
    start = time.time()
    snap_taken = False
    result = 'next'

    print(f"  ▶ {entry['label']} — index {entry['index']}  "
          f"(SPACE=next  R=reopen  Q=quit)")
    try:
        while True:
            ok, frame = cap.read()
            now = time.time()
            if not ok or frame is None:
                fails += 1
                if fails > 60:
                    print(f"  ❌ {entry['label']}: frame read failed repeatedly")
                    result = 'lost'
                    break
                time.sleep(0.02)
                continue
            fails = 0

            dt = now - last_t
            last_t = now
            if dt > 0:
                inst = 1.0 / dt
                fps = inst if fps == 0 else 0.85 * fps + 0.15 * inst

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            bright = float(gray.mean())
            if prev_gray is not None and prev_gray.shape == gray.shape:
                if float(cv2.absdiff(gray, prev_gray).mean()) < 0.5:
                    still_since = still_since or now
                else:
                    still_since = None
            prev_gray = gray
            frozen = still_since is not None and now - still_since > 2.0

            if snap_dir and not snap_taken:
                os.makedirs(snap_dir, exist_ok=True)
                tag = entry['role'] or f"index{entry['index']}"
                path = os.path.join(snap_dir, f"{tag}.jpg")
                cv2.imwrite(path, frame)
                snap_taken = True
                print(f"     snapshot saved: {path}")

            if frozen:
                status, color = "FROZEN? identical frames", (0, 200, 255)
            elif fps < 3:
                status, color = "slow / reconnecting", (0, 200, 255)
            else:
                status, color = "LIVE", (0, 255, 120)

            hint = "SPACE=next  R=reopen  Q=quit"
            if auto_seconds > 0:
                left = max(0, auto_seconds - (now - start))
                hint += f"  |  next in {left:.0f}s"
                if left <= 0:
                    result = 'next'
                    cv2.imshow(win, frame)
                    cv2.waitKey(1)
                    break

            draw_overlay(frame, [
                (f"{entry['label']}  index {entry['index']}", (0, 220, 255), 0.65),
                (f"{frame.shape[1]}x{frame.shape[0]}  {fps:5.1f} fps  bright {bright:3.0f}  {status}",
                 color, 0.55),
                (hint, (170, 170, 170), 0.5),
            ])
            cv2.imshow(win, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord(' '), 13):
                result = 'next'
                break
            if key in (ord('q'), 27):
                result = 'quit'
                break
            if key == ord('r'):
                result = 'reopen'
                break
    finally:
        cap.release()
    return result


def fit_letterbox(frame, w, h):
    fh, fw = frame.shape[:2]
    scale = min(w / fw, h / fh)
    nw, nh = max(1, int(fw * scale)), max(1, int(fh * scale))
    resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
    canvas = np.zeros((h, w, 3), np.uint8)
    x, y = (w - nw) // 2, (h - nh) // 2
    canvas[y:y + nh, x:x + nw] = resized
    return canvas


def show_grid(entries, backend, snap_dir, retries=1, auto_seconds=0):
    """Show every selected camera at once in a 2x2 window. Q/ESC quits."""
    cells = []
    for entry in entries:
        cap = open_camera(entry['index'], backend, attempts=retries) if entry['index'] is not None else None
        cells.append({
            'entry': entry, 'cap': cap, 'fps': 0.0, 'last_t': time.time(),
            'prev_gray': None, 'still_since': None, 'fails': 0, 'retry_at': 0.0,
            'frame': None, 'snap_taken': False,
            'status': 'OFFLINE' if entry['index'] is None else ('open failed' if cap is None else 'warming up'),
        })
        if cap is None:
            print(f"  ❌ {entry['label']}: "
                  f"{'OFFLINE (calibration has no device)' if entry['index'] is None else 'cannot open'}")

    win = "Camera Check - all cameras"
    cv2.namedWindow(win, cv2.WINDOW_AUTOSIZE)
    result = 'next'
    start = time.time()
    try:
        while True:
            now = time.time()
            if auto_seconds > 0 and now - start > auto_seconds:
                break
            for cell in cells:
                entry = cell['entry']
                if cell['cap'] is None and entry['index'] is not None and now >= cell['retry_at']:
                    cell['cap'] = open_camera(entry['index'], backend, attempts=1)
                    cell['retry_at'] = now + 3.0
                    if cell['cap'] is not None:
                        cell['status'] = 'warming up'
                        cell['fails'] = 0

                cap = cell['cap']
                if cap is None:
                    continue
                ok, frame = cap.read()
                if not ok or frame is None:
                    cell['fails'] += 1
                    cell['status'] = 'NO FRAME'
                    if cell['fails'] > 45:
                        cap.release()
                        cell['cap'] = None
                        cell['status'] = 'open failed'
                        cell['retry_at'] = now + 3.0
                    continue

                cell['fails'] = 0
                cell['frame'] = frame
                dt = now - cell['last_t']
                cell['last_t'] = now
                if dt > 0:
                    inst = 1.0 / dt
                    cell['fps'] = inst if cell['fps'] == 0 else 0.85 * cell['fps'] + 0.15 * inst

                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                if cell['prev_gray'] is not None and cell['prev_gray'].shape == gray.shape:
                    if float(cv2.absdiff(gray, cell['prev_gray']).mean()) < 0.5:
                        cell['still_since'] = cell['still_since'] or now
                    else:
                        cell['still_since'] = None
                cell['prev_gray'] = gray
                frozen = cell['still_since'] is not None and now - cell['still_since'] > 2.0
                cell['status'] = "FROZEN?" if frozen else ("LIVE" if cell['fps'] >= 3 else "slow")

                if snap_dir and not cell['snap_taken']:
                    os.makedirs(snap_dir, exist_ok=True)
                    tag = entry['role'] or f"index{entry['index']}"
                    path = os.path.join(snap_dir, f"{tag}.jpg")
                    cv2.imwrite(path, frame)
                    cell['snap_taken'] = True
                    print(f"     snapshot saved: {path}")

            canvas = np.zeros((CELL_H * 2, CELL_W * 2, 3), np.uint8)
            for i, cell in enumerate(cells[:4]):
                row, col = divmod(i, 2)
                x0, y0 = col * CELL_W, row * CELL_H
                entry = cell['entry']

                if cell['frame'] is not None:
                    tile = fit_letterbox(cell['frame'], CELL_W, CELL_H)
                else:
                    tile = np.full((CELL_H, CELL_W, 3), (28, 28, 28), np.uint8)
                    cv2.putText(tile, "NO SIGNAL", (CELL_W // 2 - 100, CELL_H // 2),
                                cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 220), 2, cv2.LINE_AA)
                canvas[y0:y0 + CELL_H, x0:x0 + CELL_W] = tile

                color = (0, 255, 120) if cell['status'] == 'LIVE' else (
                    (0, 200, 255) if cell['status'] in ('slow', 'FROZEN?', 'warming up') else (0, 0, 220))
                cv2.rectangle(canvas, (x0, y0), (x0 + CELL_W - 1, y0 + 58), (18, 18, 18), -1)
                cv2.putText(canvas, entry['label'][:44], (x0 + 8, y0 + 24),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 1, cv2.LINE_AA)
                cv2.putText(canvas,
                            f"index {entry['index'] if entry['index'] is not None else '-'}  "
                            f"{cell['fps']:.1f} fps  {cell['status']}",
                            (x0 + 8, y0 + 48), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                            (170, 170, 170), 1, cv2.LINE_AA)
                cv2.rectangle(canvas, (x0, y0), (x0 + CELL_W - 1, y0 + CELL_H - 1),
                              (60, 60, 60), 1)

            cv2.putText(canvas, "Q/ESC = quit", (CELL_W * 2 - 160, CELL_H * 2 - 12),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (170, 170, 170), 1, cv2.LINE_AA)
            cv2.imshow(win, canvas)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord('q'), 27):
                result = 'quit'
                break
    finally:
        for cell in cells:
            if cell['cap'] is not None:
                cell['cap'].release()
    return result


# ── main ───────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Check cameras: on/working + live preview")
    ap.add_argument('--grid', action='store_true', help='show all selected cameras in one 2x2 window')
    ap.add_argument('--check', action='store_true', help='probe only, no window (headless)')
    ap.add_argument('--cam', action='append', default=[],
                    help="logical id: yolo or 1/2/3 (repeatable; default = all)")
    ap.add_argument('--index', action='append', type=int, default=[],
                    help='check raw physical index instead of calibrated roles')
    ap.add_argument('--backend', choices=('msmf', 'dshow'), default='msmf',
                    help='capture backend (default msmf = same as app.py)')
    ap.add_argument('--seconds', type=float, default=0,
                    help='auto-advance per camera in live mode (0 = wait for SPACE); '
                         'probe duration in --check mode (default 2)')
    ap.add_argument('--snap', default='', help='save one still per camera into this folder')
    ap.add_argument('--retries', type=int, default=1,
                    help='open attempts per camera (default 1; MSMF can take ~25s per failed open)')
    args = ap.parse_args()

    print("=" * 96)
    print("  CAMERA CHECK — is it on? can it grab frames? what does it see?")
    print("=" * 96)
    app_pids = detect_running_app()
    if app_pids:
        print(f"  🚫 app.py is RUNNING (PID {', '.join(map(str, app_pids))}) — it holds the cameras.")
        print("     Close it first, otherwise busy cameras will report 'cannot open'.\n")
    else:
        print("  ⚠️  close app.py first — it holds the cameras open\n")

    dshow_names, pnp = enumerate_devices()
    # indices in the order of the backend that opens them (MSMF and DirectShow orders can differ, 2026-11-27)
    if load_calibration():
        mapping, devices = get_calibrated_indices(auto_calibrate=False, backend=args.backend)
    else:
        print("  ⚠️  detection/camera_calibration.json not found — mapping falls back to device names.")
        mapping, devices = get_calibrated_indices(auto_calibrate=False, backend=args.backend)
        print("      Run camera_setup.py STEP 2 to verify/save the real mapping.\n")
    print_mapping(mapping, devices, dshow_names, pnp)

    entries = build_entries(args, mapping)
    backend = BACKENDS[args.backend]

    if args.check:
        duration = args.seconds if args.seconds > 0 else 2.0
        print(f"  Headless probe ({args.backend}, {duration:.0f}s per camera):")
        results = [probe(e, backend, duration, args.snap or None, args.retries) for e in entries]
        for res in results:
            print_probe(res)
        working = sum(1 for r in results if r['ok'] and not r['frozen'])
        print(f"\n  working: {working}/{len(results)}")
        return

    if args.grid:
        if len(entries) > 4:
            print(f"  ⚠️  grid shows max 4 cameras — ignoring {len(entries) - 4} extra selection(s)")
            entries = entries[:4]
        print("  Grid view — Q/ESC to quit\n")
        show_grid(entries, backend, args.snap or None, args.retries, args.seconds)
        cv2.destroyAllWindows()
        return

    print(f"  Live view ({args.backend}) — SPACE/ENTER=next, R=reopen, Q=quit")
    if args.seconds > 0:
        print(f"  auto-advance every {args.seconds:.0f}s")
    print()
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        action = show_one(entry, backend, args.seconds, args.snap or None, args.retries)
        if action == 'quit':
            break
        if action == 'reopen':
            continue
        idx += 1
    cv2.destroyAllWindows()
    print("\n  Done.")


if __name__ == '__main__':
    main()
