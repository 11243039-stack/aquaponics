"""Zone calibration tool for CAM3 (exit camera).
Usage:
    python calibrate_zone.py           # calibrate cam 3 from live feed
    python calibrate_zone.py --cam 3 --image detection/captures/exit_cam3_xxx.jpg
    python calibrate_zone.py --cam 1   # calibrate another camera

Controls in the OpenCV window:
    Left click  = add point
    Right click / z = undo last point
    c = clear all points
    s = save to detection/zones.json
    q = quit without saving
"""
import argparse
import glob
import json
import os
import sys

import cv2

ZONES_FILE = os.path.join("detection", "zones.json")


def get_cam_index(cam_id):
    try:
        from detection.camera_utils import get_calibrated_indices
        mapping, _ = get_calibrated_indices()
        # mapping keys: yolo/cam1/cam2/cam3 ; surv cam N -> camN
        return mapping.get(f"cam{cam_id}")
    except Exception as e:
        print(f"[warn] calibration lookup failed: {e}")
        return {1: 1, 2: 2, 3: 3}.get(cam_id, 3)


def grab_live_frame(phys_idx):
    # Use DSHOW for live grab so index matches calibration (which uses DSHOW)
    cap = cv2.VideoCapture(phys_idx, cv2.CAP_DSHOW)
    if not cap.isOpened():
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    # warmup
    for _ in range(5):
        cap.read()
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def latest_fallback_image(cam_id):
    cands = sorted(glob.glob(f"detection/captures/*cam{cam_id}*.jpg"))
    if cands:
        img = cv2.imread(cands[-1])
        if img is not None:
            print(f"[info] using fallback image: {cands[-1]}")
            return img
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cam", type=int, default=3)
    ap.add_argument("--image", type=str, default="")
    ap.add_argument("--zone", type=str, default="door",
                    help="zone name to save (door / walkway / ...)")
    args = ap.parse_args()

    if args.image:
        base = cv2.imread(args.image)
        if base is None:
            print(f"[error] cannot read {args.image}")
            sys.exit(1)
        print(f"[info] loaded {args.image}")
    else:
        phys = get_cam_index(args.cam)
        print(f"[info] cam{args.cam} -> physical index {phys}, grabbing live frame...")
        base = grab_live_frame(phys) if phys is not None else None
        if base is None:
            print("[warn] live grab failed, trying latest capture...")
            base = latest_fallback_image(args.cam)
        if base is None:
            print("[error] no frame available. Pass --image explicitly.")
            sys.exit(1)

    h, w = base.shape[:2]
    pts = []  # pixel coords

    win = f"CALIBRATE cam{args.cam} zone={args.zone} | click=add s=save q=quit z=undo c=clear"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, 960, 720)

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            pts.append((x, y))
        elif event == cv2.EVENT_RBUTTONDOWN and pts:
            pts.pop()

    cv2.setMouseCallback(win, on_mouse)

    while True:
        img = base.copy()
        # draw existing points + polygon
        for i, (x, y) in enumerate(pts):
            cv2.circle(img, (x, y), 5, (0, 0, 255), -1)
            cv2.putText(img, str(i), (x + 8, y - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        if len(pts) >= 2:
            for i in range(len(pts) - 1):
                cv2.line(img, pts[i], pts[i + 1], (0, 255, 0), 2)
        if len(pts) >= 3:
            cv2.line(img, pts[-1], pts[0], (0, 255, 0), 1)
            overlay = img.copy()
            cv2.fillPoly(overlay, [__import__("numpy").array(pts)], (0, 255, 0, 60))
            cv2.addWeighted(overlay, 0.25, img, 0.75, 0, img)

        cv2.putText(img, f"points={len(pts)} (need >=3)  s=save q=quit",
                    (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        cv2.imshow(win, img)
        key = cv2.waitKey(30) & 0xFF
        if key == ord("q"):
            print("[info] quit without saving")
            break
        elif key == ord("z") and pts:
            pts.pop()
        elif key == ord("c"):
            pts.clear()
        elif key == ord("s"):
            if len(pts) < 3:
                print("[warn] need at least 3 points")
                continue
            norm = [[round(x / w, 4), round(y / h, 4)] for x, y in pts]
            zones = {}
            if os.path.exists(ZONES_FILE):
                try:
                    with open(ZONES_FILE, "r") as f:
                        zones = json.load(f)
                except Exception:
                    zones = {}
            key_cam = str(args.cam)
            zones.setdefault(key_cam, {})[args.zone] = norm
            with open(ZONES_FILE, "w") as f:
                json.dump(zones, f, indent=2)
            print(f"[ok] saved cam{args.cam}.{args.zone} = {norm} -> {ZONES_FILE}")
            break

    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
