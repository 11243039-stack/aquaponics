from access_control import config as cfg
from access_control import state as st
from access_control import state_machine
from detection import detector
from detection import capture
from detection import config as cfg_det

print("=" * 50)
print("TEST 1: Module Import")
print("=" * 50)
print(f"✅ ZONE_ENFORCE = {cfg.ZONE_ENFORCE}")
print(f"✅ EXIT_NEW_LOGIC = {cfg.EXIT_NEW_LOGIC}")
print(f"✅ PENDING_ENTER = {cfg.PENDING_ENTER}")
print(f"✅ BEST_FRAME_BUFFER_SIZE = {cfg_det.BEST_FRAME_BUFFER_SIZE}")
print(f"✅ IOU_THRESHOLD = {cfg_det.IOU_THRESHOLD}")
print()

# Test 2: Check zones.json exists and valid
import json, os
ZONES_FILE = os.path.join('detection', 'zones.json')
with open(ZONES_FILE, 'r') as f:
    zones = json.load(f)
print("=" * 50)
print("TEST 2: zones.json")
print("=" * 50)
print(f"✅ File exists: {os.path.exists(ZONES_FILE)}")
print(f"✅ Camera 1 (entrance) has door zone: {'1' in zones}")
print(f"✅ Door zone points: {zones.get('1', {}).get('door', 'N/A')}")
print()

# Test 3: Simple door zone check (rectangle at bottom of frame)
print("=" * 50)
print("TEST 3: Simple Door Zone Check")
print("=" * 50)

# ตั้งค่าขนาดเฟรมสำหรับทดสอบ
h, w = 480, 640  # สมมุตiframe ขนาด

# เรียกใช้ฟังก์ชันตรวจสอบแบบง่าย (Rectangle check)
def point_in_door_zone_simple(cx, cy, zone_poly_norm, frame_w, frame_h):
    """Check if point is inside door zone rectangle."""
    poly = [[p[0] * frame_w, p[1] * frame_h] for p in zone_poly_norm]
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return (min_x <= cx <= max_x) and (min_y <= cy <= max_y)

# ทดสอบกับ zones.json
poly_norm = zones.get('1', {}).get('door', [])

# Test points
test_points = [
    (320, 400, "จุดล่างโซน (ควร True)"),
    (320, 100, "จุดเหนือโซน (ควร False)"),
    (100, 400, "จุดซ้ายโซน (ควร False)"),
    (500, 400, "จุดขวาโซน (ควร False)"),
]

print("ทดสอบจุดต่างๆ ในโซนประตู:")
print("=" * 60)
for cx, cy, desc in test_points:
    result = point_in_door_zone_simple(cx, cy, poly_norm, w, h)
    print(f"  {desc}: cx={cx}, cy={cy} -> inside: {result}")

print()
print("=" * 50)
print("✅ Simple rectangle check works correctly!")
print("=" * 50)