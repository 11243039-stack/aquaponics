"""Tests for camera_utils.get_calibrated_indices (device path → index), no cameras needed.
2026-11-11: a pnputil reset re-created 攝影機 3's device node on the same USB port and Windows bumped the instance
counter ('6&1ef6c55d&0&0000' → '&1&0000'); the exact match failed and the camera stayed offline.
Run: python -X utf8 test_camera_match.py"""
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from detection import camera_utils as cu  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


G = "#{65e8773d-8f56-11d0-a3b9-00a0c9223196}\\global"


def path(vidpid, inst):
    return f"\\\\?\\usb#{vidpid}&mi_00#{inst}{G}"


A4 = "vid_09da&pid_2695"
LOGI = "vid_046d&pid_0825"
CAL = {"yolo": path(LOGI, "6&1bea6145&0&0000"), "cam1": path(A4, "7&1fabf1a1&0&0000"),
       "cam2": path(A4, "6&1ef6c55d&0&0000"), "cam3": path(A4, "6&6abc77d&1&0000")}
DEVS = []
cu.load_calibration = lambda: dict(CAL)
cu.get_cameras_with_device_path = lambda: [dict(d) for d in DEVS]


def devs(*items):
    DEVS[:] = [{"index": i, "name": "cam", "device_path": p} for i, p in enumerate(items)]


print("== get_calibrated_indices ==")
devs(CAL["yolo"], CAL["cam2"], CAL["cam3"], CAL["cam1"])
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("exact paths → their indices", m == {"yolo": 0, "cam2": 1, "cam3": 2, "cam1": 3}, m)

devs(CAL["yolo"], CAL["cam3"], CAL["cam1"], path(A4, "6&1ef6c55d&1&0000"))
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("same port, instance counter bumped (&0 → &1) → still cam2", m.get("cam2") == 3 and len(m) == 4, m)

devs(CAL["yolo"], CAL["cam3"], CAL["cam1"], path(A4, "6&99999999&0&0000"))
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("another port (other hash) → cam2 stays offline, never guessed", "cam2" not in m and len(m) == 3, m)

devs(CAL["yolo"], CAL["cam3"], CAL["cam1"], path(A4, "6&1ef6c55d&1&0000"), path(A4, "6&1ef6c55d&2&0000"))
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("two candidates for the same key → ambiguous → offline", "cam2" not in m, m)

devs(CAL["yolo"], CAL["cam3"], CAL["cam1"], path(A4, "6&1ef6c55d&1&0002"))
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("other interface (&0002) of the same device → no match", "cam2" not in m, m)

devs(CAL["yolo"], CAL["cam3"], CAL["cam1"], path(LOGI, "6&1ef6c55d&1&0000"))
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("other vid/pid with the same hash → no match", "cam2" not in m, m)

CAL["cam2"] = path(A4, "6&6abc77d&0&0000")      # a (broken) calibration pointing two roles at one port
devs(CAL["yolo"], CAL["cam3"], CAL["cam1"])
m, _ = cu.get_calibrated_indices(auto_calibrate=False)
check("a camera matched exactly by one role is never given to another role", m.get("cam3") == 1 and "cam2" not in m, m)

print("== _path_key ==")
check("key drops only the instance counter",
      cu._path_key(path(A4, "6&1ef6c55d&1&0000")) == cu._path_key(path(A4, "6&1EF6C55D&0&0000")))
check("odd formats fall back to the whole path", cu._path_key("abc") == "abc" and cu._path_key("") == "")

print("== backend='msmf' (2026-11-27: after the 11-18 reboot the MSMF order ≠ DirectShow order) ==")
CAL["cam2"] = path(A4, "6&1ef6c55d&1&0000")
MFG = "#{e5323777-f976-4f5b-9b55-b94699c46e44}\\global"         # MF links use another category GUID


def mf(*paths):
    """Fake Media Foundation list in that order (the key ignores the category GUID)."""
    cu.get_msmf_devices = lambda: [{"index": i, "name": "cam", "key": cu.dev_key(p.replace(G, MFG))}
                                   for i, p in enumerate(paths)]


# the real 11-27 situation: DirectShow yolo 1, cam1 3, cam2 4, cam3 2 — Media Foundation lists them differently
devs(path("vid_09da&pid_2704", "6&e81ca4b&0&0000"), CAL["yolo"], CAL["cam3"], CAL["cam1"], CAL["cam2"])
mf(CAL["cam2"], path("vid_09da&pid_2704", "6&e81ca4b&0&0000"), CAL["yolo"], CAL["cam3"], CAL["cam1"])
d, _ = cu.get_calibrated_indices(auto_calibrate=False)
m, mdev = cu.get_calibrated_indices(auto_calibrate=False, backend="msmf")
check("default (DirectShow) indices unchanged", d == {"yolo": 1, "cam1": 3, "cam2": 4, "cam3": 2}, d)
check("msmf: each role gets the MSMF index of ITS device (11-27 order)",
      m == {"yolo": 2, "cam1": 4, "cam2": 0, "cam3": 3}, m)
check("msmf device list: MSMF index, the DirectShow path and index of the same device",
      [x["dshow_index"] for x in mdev] == [4, 0, 1, 2, 3] and mdev[2]["device_path"] == CAL["yolo"], mdev)

mf(CAL["cam2"], CAL["yolo"], CAL["cam3"])                       # cam1 not in the Media Foundation list
m, _ = cu.get_calibrated_indices(auto_calibrate=False, backend="msmf")
check("a camera Media Foundation does not list → that role OFFLINE, never its DirectShow index",
      "cam1" not in m and m == {"cam2": 0, "yolo": 1, "cam3": 2}, m)

cu.get_msmf_devices = lambda: None                              # Media Foundation cannot be read
m, mdev = cu.get_calibrated_indices(auto_calibrate=False, backend="msmf")
check("Media Foundation list unreadable → every role OFFLINE (no guessing)", m == {} and mdev == [], m)

mf(CAL["yolo"], CAL["cam1"], CAL["cam2"], CAL["cam3"])
devs(CAL["yolo"], CAL["cam1"], CAL["cam2"], CAL["cam3"])
m, _ = cu.get_calibrated_indices(auto_calibrate=False, backend="msmf")
check("same order in both → same indices", m == {"yolo": 0, "cam1": 1, "cam2": 2, "cam3": 3}, m)
check("dev_key: DirectShow path and MF link of one device give the same key",
      cu.dev_key(CAL["yolo"]) == cu.dev_key(CAL["yolo"].replace(G, MFG)))

print(f"\nRESULT: {len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
