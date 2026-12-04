# -*- coding: utf-8 -*-
"""tuning_test.py — ทดสอบกล้องแบบรันแยก (ไม่ต้องเปิด app.py)

ใช้ทำอะไร:
  เปิดกล้องทุกตัวที่แคลิเบรตไว้ วัดค่าตรวจจับจริง (กล่อง/conf/ความชัด/ใบหน้า/โซน)
  แล้วเขียนทุกรายละเอียดลง detection/tuning_log.txt แบบอ่านง่าย
  ปิดโปรแกรมเมื่อทดสอบเสร็จ แล้วเปิดไฟล์นั้นดูผลย้อนหลังได้

วิธีใช้ (รันจากโฟลเดอร์โปรเจกต์, ใช้ -X utf8 เพราะข้อความไทย/อิโมจิ):
  python -X utf8 tuning_test.py --list                 # ดูแผนที่กล้องอย่างเดียว ไม่จับกล้อง
  python -X utf8 tuning_test.py --seconds 60           # ทดสอบทุกกล้อง 60 วินาที
  python -X utf8 tuning_test.py --cam yolo --cam 2     # เลือกกล้อง: yolo=ในหน้าเว็บกล้องที่ 1
                                                       #           2 = logical cam2 = หน้าเว็บกล้องที่ 3 (室內)
  ผลลัพธ์บันทึกที่: detection/tuning_log.txt (หมุนวันล่ะไฟล์ เก็บ 3 วัน)

⚠️ ปิด app.py ก่อนรันทุกครั้ง — app.py ครอบกล้องไว้ กล้องจะเปิดได้แค่ตัวใดตัวหนึ่ง
จบด้วย Ctrl+C (หรือพอครบ --seconds)
"""
import argparse
import os
import time

import cv2
import numpy as np

from detection import config as cfg
from detection import tuning_log as tl
from detection.camera_utils import get_calibrated_indices
from detection.face_utils import recognize_face

# เว็บไทล์: yolo = หน้าเว็บกล้องที่ 1 ; cam1/2/3 = หน้าเว็บกล้องที่ 2/3/4 (AGENTS.md §3)
WEB_TILE = {'yolo': 1, 1: 2, 2: 3, 3: 4}
ROLE_NAME = {'yolo': '全景/มุมกว้าง', 1: '入口/ประตูเข้า', 2: '室內/ห้องใน', 3: '出口/ประตูออก'}

FRAME_GAP = {'yolo': 1 / 3, 1: 0.5, 2: 0.5, 3: 0.5}   # วินาทีต่อเฟรมต่อกล้อง (≈การทำงานจริง)
FACE_INTERVAL = 1.0   # แตะใบหน้ากล้องละ 1 วินาที (ราวกับ SURV_FACE_INTERVALS ในระบบหลัก)


def find_model_file():
    for p in ("yolov8n.pt", os.path.join("detection", "yolov8n.pt")):
        if os.path.exists(p):
            return p
    raise SystemExit("❌ ไม่พบไฟล์โมเดล yolov8n.pt (ต้องอยู่ที่โฟลเดอร์โปรเจกต์หรือ detection/)")


def load_zones():
    import json
    zfile = os.path.join(os.path.dirname(os.path.abspath(__file__)), "detection", "zones.json")
    try:
        with open(zfile, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def point_in_poly(cx, cy, poly):
    """ray-casting (เวอร์ชันที่แก้แล้ว เหมือน detector.py)"""
    if not poly or len(poly) < 3:
        return False
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > cy) != (y2 > cy):
            x_i = x1 + (cy - y1) * (x2 - x1) / (y2 - y1 + 1e-8)
            if cx < x_i:
                inside = not inside
    return inside


def crop_head(img, box):
    """ตัดหัวจากกล่อง (เหมือน _crop_face_from_box ใน detector.py)"""
    x1, y1, x2, y2 = map(int, box.xyxy[0])
    box_h = y2 - y1
    head_y2 = min(img.shape[0], y1 + int(box_h * 0.30))
    margin  = max(10, int(box_h * 0.05))
    c = img[max(0, y1 - margin):head_y2, max(0, x1):min(img.shape[1], x2)]
    if c.size == 0:
        return None
    return c


def sharpness_of(img):
    return min(cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var() / 300.0, 1.0)


def main():
    ap = argparse.ArgumentParser(description="ทดสอบกล้องแยก — เขียนค่าตรวจจับทุกตัวลง tuning_log.txt")
    ap.add_argument("--cam", action="append", default=[],
                    help="logical id: yolo หรือ 1/2/3 (ใส่ซ้ำได้ ไม่ใส่ = เอาทุกกล้อง)")
    ap.add_argument("--seconds", type=float, default=60, help="ทดสอบกี่วินาที (default 60; Ctrl+C เพื่อจบก่อน)")
    ap.add_argument("--list", action="store_true", help="แสดงแผนที่กล้องแล้วจบ ไม่เปิดกล้อง")
    ap.add_argument("--show", type=int, default=0, help="จบแล้วพิมพ์ N บรรทัดสุดท้ายของ log ขึ้นหน้าจอให้ตรวจทันที")
    args = ap.parse_args()

    mapping, devices = get_calibrated_indices(auto_calibrate=False, backend='msmf')   # opened with CAP_MSMF below

    # ── --list: พิมพ์แผนที่แล้วจบ ──
    if args.list:
        print("═" * 70)
        print("  แผนที่กล้องปัจจุบัน (จาก camera_calibration.json)")
        print("  หน้าเว็บกล้องที่ N = logical id โยก 1 หลัก:")
        for lg in ('yolo', 1, 2, 3):
            idx = mapping.get(lg if lg == 'yolo' else f'cam{lg}')
            dv = next((d for d in devices if d['index'] == idx), None)
            name = dv.get('name', '—') if dv else '—'
            print(f"    กล้องเว็บ {WEB_TILE[lg]} = logical '{lg}' ({ROLE_NAME[lg]})"
                  f" → อินเด็กซ์ {idx if idx is not None else 'ออฟไลน์'} | {name}")
        print("═" * 70)
        return

    tl.ECHO_CONSOLE = True      # ดูได้ว่ากำลังบันทึกอะไร ไม่ต้องเปิดไฟล์ตลอด

    logicals = tuple(args.cam) if args.cam else ('yolo', 1, 2, 3)
    try:
        logicals = tuple('yolo' if c == 'yolo' else int(c) for c in logicals)
        for lg in logicals:
            if lg not in WEB_TILE:
                raise SystemExit(f"❌ logical id ไม่ถูก: {lg} (ใช้ yolo หรือ 1/2/3)")
    except ValueError:
        raise SystemExit("❌ --cam ต้องเป็น 'yolo' หรือตัวเลข 1/2/3")

    print("⚠️  ถ้า app.py กำลังรัน ต้องหยุด (Ctrl+C) ก่อน — กล้องเปิดพร้อมกันไม่ได้")
    time.sleep(2)

    tl.write_header(check_daily=False)
    tl.tlog('yolo', 'TEST', f"เริ่มรันแยก tuning_test.py กล้องที่เลือก = {list(logicals)} ระยะ {args.seconds}s")
    print("🎛  เริ่มบันทึกค่าลง detection/tuning_log.txt … (Ctrl+C เพื่อเสร็จเร็ว)")

    model = __import__("ultralytics", fromlist=["YOLO"]).YOLO(find_model_file())
    zones = load_zones()
    caps = {}
    stats = {}

    # ── เปิดกล้องตามแคลิเบรต (MSMF — backend เดียวกับ app.py) ──
    try:
        for lg in logicals:
            stats[lg] = {'frames': 0, 'person_frames': 0, 'boxes': 0, 'faces': 0,
                         'identified': 0, 'sharp': [], 'conf': [], 'skipped': False}
            idx = mapping.get(lg if lg == 'yolo' else f'cam{lg}')
            if idx is None:
                tl.tlog(lg, 'INFO', "กล้องออฟไลน์ — แคลิเบรตไม่เจออุปกรณ์นี้ (เสียบไม่ครบ/ตัวห้องถูกถอด)")
                stats[lg]['skipped'] = True
                continue
            cap = cv2.VideoCapture(idx, cv2.CAP_MSMF)
            if not cap.isOpened():
                tl.tlog(lg, 'INFO', f"เปิดกล้องไม่ได้ (อินเด็กซ์ {idx} MSMF) — อาจถูก app.py ครอบอยู่")
                stats[lg]['skipped'] = True
                continue
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            for _ in range(8):     # frame ร้อน
                cap.read()
            caps[lg] = cap
            tl.tlog(lg, 'INFO', f"เปิดกล้องสำเร็จ อินเด็กซ์ {idx} ขนาด {int(cap.get(3))}x{int(cap.get(4))}")
    except KeyboardInterrupt:
        return 0

    last_face_time = {lg: 0.0 for lg in logicals}
    t_end = time.time() + args.seconds

    try:
        while time.time() < t_end:
            for lg, cap in caps.items():
                t0 = time.time()
                stats[lg]['frames'] += 1
                ok, img = cap.read()
                if not ok:
                    tl.tlog_change(f"tun:{lg}:noread", 0, lg, 'INFO',
                                   "อ่านเฟรมไม่ได้ (กล้องหลุด/USB เป็นปัญหา)", heartbeat=15)
                    continue

                # ── YOLO ตรวจทุกเฟรม (ทดสอบ จึงไม่ใช้ motion gate) ──
                results = model(img, classes=[0], verbose=False)
                boxes = [b for b in results[0].boxes if float(b.conf[0]) >= cfg.MIN_CONFIDENCE]

                if not boxes:
                    tl.tlog_change(f"tun:{lg}:idle", 0, lg, 'IDLE',
                                   "ไม่มีกล่องคนในเฟรมนี้", heartbeat=10)
                    time.sleep(max(0, FRAME_GAP[lg] - (time.time() - t0)))
                    continue

                stats[lg]['person_frames'] += 1
                stats[lg]['boxes'] += len(boxes)
                sharp = sharpness_of(img)
                fps_feel = time.time() - t0

                # ── DET: ภาพรวมกล่องทั้งหมดในเฟรมนี้ ──
                parts = []
                for i, b in enumerate(boxes):
                    x1, y1, x2, y2 = map(float, b.xyxy[0])
                    conf = float(b.conf[0])
                    stats[lg]['conf'].append(conf)
                    parts.append(f"คน#{i + 1} พิกัด {x1:.0f},{y1:.0f}–{x2:.0f},{y2:.0f}"
                                 f" ({x2 - x1:.0f}×{y2 - y1:.0f}px) conf={conf:.2f}")
                tl.tlog(lg, 'DET',
                        f"พบคน {len(boxes)} คน — {'; '.join(parts)} | ความชัด={sharp:.2f}"
                        f" (ยิ่งใกล้ 1.0 ยิ่งคม) รอบนี้ใช้เวลา {fps_feel:.2f}s")

                # ── ZONE: จุดเท้าของกล่องแรก (เหมือนระบบหลัก: เฟรมนั้นใช้กล่องแรก) ──
                b0 = boxes[0]
                x1, y1, x2, y2 = map(float, b0.xyxy[0])
                foot_x, foot_y = (x1 + x2) / 2, y2
                h, w = img.shape[:2]
                zc = zones.get(str(lg), {}) if isinstance(zones, dict) else {}
                door_px = [[p[0] * w, p[1] * h] for p in zc.get('door', [])]
                exit_px = [[p[0] * w, p[1] * h] for p in zc.get('exit', [])]
                in_door = point_in_poly(foot_x, foot_y, door_px)
                in_exit = point_in_poly(foot_x, foot_y, exit_px)
                extra = " (cam1 มองไม่เห็นพื้น → ระบบหลักใช้ CAM1_SEEN_AS_DOOR ไม่อ่านโซน)" if lg == 1 else ""
                tl.tlog(lg, 'ZONE',
                        f"จุดเท้า=({foot_x:.0f},{foot_y:.0f})px เฟรม={w}×{h} | เขตประตู={'อยู่ใน' if in_door else 'อยู่นอก'}"
                        f" | เขตออก={'อยู่ใน' if in_exit else 'อยู่นอก'} | มีโซน: door={'มี' if door_px else 'ไม่มี'}"
                        f" exit={'มี' if exit_px else 'ไม่มี'}{extra}")

                # ── ใบหน้า: เฟรมละลิมต์เวลา แต่ไล่ทุกกล่องในรอบนั้น ──
                if time.time() - last_face_time[lg] >= FACE_INTERVAL:
                    last_face_time[lg] = time.time()
                    for i, b in enumerate(boxes):
                        crop = crop_head(img, b)
                        if crop is None:
                            tl.tlog(lg, 'FACETRY', f"คน#{i + 1}: crop ล้มเหลว (กล่องว่างเปล่า?)")
                            continue
                        stats[lg]['faces'] += 1
                        stats[lg]['sharp'].append(sharpness_of(crop))
                        cam_profile = 0 if lg == 'yolo' else lg
                        tl.tlog(lg, 'FACETRY',
                                f"คน#{i + 1}: crop {crop.shape[1]}×{crop.shape[0]}px"
                                f" ชัด={stats[lg]['sharp'][-1]:.2f} → ส่งให้ face-rec")
                        res = recognize_face(crop, None, cam_id=cam_profile)
                        if res and res.get('name') and res.get('status') != 'unknown':
                            stats[lg]['identified'] += 1
                            tl.tlog(lg, 'FACERES',
                                    f"คน#{i + 1}: จำได้ = {res['name']} ({res['status']}) conf={res.get('confidence', 0):.2f}")
                        else:
                            tl.tlog(lg, 'FACERES',
                                    f"คน#{i + 1}: จำไม่ได้ status=unknown"
                                    f" cand={res.get('candidate')}({res.get('candidate_confidence')})"
                                    f" กับ{res.get('ambiguous_with') if res else ''}")

                time.sleep(max(0, FRAME_GAP[lg] - (time.time() - t0)))
    except KeyboardInterrupt:
        tl.tlog('yolo', 'TEST', "ผู้ใช้กด Ctrl+C — จบเซสชัน")
    finally:
        # ── สรุปผลต่อกล้อง ──
        tl.tlog('yolo', 'TEST', "── สรุปเซสชัน ──")
        for lg, s in stats.items():
            sh = s['sharp']
            cf = s['conf']
            msg = (f"สรุป: เฟรมที่ประมวล={s['frames']} | เฟรมที่มีคน={s['person_frames']} "
                   f"| กล่องรวม={s['boxes']} | อ่านหน้า={s['faces']} จำได้={s['identified']}")
            if sh:
                msg += f" | ชัดเฉลี่ย crop={sum(sh) / len(sh):.2f} (n={len(sh)})"
            if cf:
                msg += f" | conf เฉลี่ย={sum(cf) / len(cf):.2f}"
            if s['skipped']:
                msg += " | กล้องออฟไลน์/เปิดล้มเหลว"
            tl.tlog(lg, 'INFO', msg)
            print(msg)
        for cap in caps.values():
            cap.release()
        tl.tlog('yolo', 'TEST', f"เซสชันจบ — อ่านผลทั้งหมดที่: detection/tuning_log.txt")
        print()
        print(f"✅ จบเซสชัน — เปิดไฟล์นี้อ่านผล: {tl.FILE}")
        if args.show > 0:
            try:
                with open(tl.FILE, "r", encoding="utf-8") as f:
                    tail = f.readlines()[-args.show:]
                print("─" * 70)
                print("".join(tail), end="")
            except Exception as e:
                print(f"(อ่าน log ไม่ได้: {e})")


if __name__ == "__main__":
    main()
