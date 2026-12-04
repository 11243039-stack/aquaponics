import pythoncom
import ctypes
import json
import os
import threading
from ctypes import POINTER, byref, c_uint32, c_void_p, c_wchar_p, wintypes
from pygrabber.dshow_graph import (
    SystemDeviceEnum, DeviceCategories, IPropertyBag, GUID
)

CALIBRATION_FILE = os.path.join(os.path.dirname(__file__), "camera_calibration.json")
# Roles in camera_calibration.json: yolo = 攝影機 1, cam1..cam4 = 攝影機 2..5 (cam4 since 2026-11-14)
ROLES = ('yolo', 'cam1', 'cam2', 'cam3', 'cam4')


# ── Media Foundation order (2026-11-27) ──────────────────────────────────────────────────────────────────────
# get_cameras_with_device_path() numbers cameras in DirectShow order, but app.py opens them with cv2.CAP_MSMF,
# whose index is the Media Foundation list (MFEnumDeviceSources). The two orders were the same on 11-14, but after
# the 11-18 reboot they were not: every role opened another role's camera for a week (攝影機 2's tile showed
# 攝影機 4's camera, …). Callers that open with MSMF must ask get_calibrated_indices(backend='msmf').

class _MFGUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, s):
        import uuid
        u = uuid.UUID(s)
        g = cls()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        g.Data4[:] = u.bytes[8:]
        return g


_MF_SOURCE_TYPE = _MFGUID.parse("c60ac5fe-252a-478f-a0ef-bc8fa5f7cad3")          # MF_DEVSOURCE_ATTRIBUTE_SOURCE_TYPE
_MF_SOURCE_VIDCAP = _MFGUID.parse("8ac3587a-4ae7-42d8-99e0-0a6013eef90f")        # …_SOURCE_TYPE_VIDCAP_GUID
_MF_VIDCAP_LINK = _MFGUID.parse("58f0aad8-22bf-4f8a-bb3d-d2c4978c6e2f")          # …_VIDCAP_SYMBOLIC_LINK
_MF_FRIENDLY_NAME = _MFGUID.parse("60d0e559-52f8-4fa2-bbce-acdb34a8ec01")        # MF_DEVSOURCE_ATTRIBUTE_FRIENDLY_NAME
_mf_lock = threading.Lock()
_last_order_note = [None]


def dev_key(path):
    """'\\\\?\\usb#vid_09da&pid_2695&mi_00#6&1ef6c55d&1&0000#{category}\\global' → 'vid_09da&pid_2695&mi_00#6&1ef6c55d&1&0000'.
    DirectShow paths and Media Foundation links name the same device with a different category GUID."""
    parts = str(path).lower().split('#')
    return f"{parts[1]}#{parts[2]}" if len(parts) >= 3 else str(path).lower()


def _vcall(obj, index, restype, *argtypes):
    """COM method number `index` of the interface pointer obj."""
    vtbl = ctypes.cast(ctypes.cast(obj, POINTER(c_void_p))[0], POINTER(c_void_p))
    return ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)(vtbl[index])


def get_msmf_devices():
    """Video capture devices in Media Foundation order = the cv2.CAP_MSMF index:
    [{'index', 'name', 'key'}] (key = dev_key of the symbolic link). None if Media Foundation cannot list them.
    Read-only: lists devices, opens no camera."""
    with _mf_lock:
        try:
            pythoncom.CoInitialize()
            ole32, mfplat, mf = ctypes.WinDLL("ole32"), ctypes.WinDLL("mfplat"), ctypes.WinDLL("mf")
            if mfplat.MFStartup(0x00020070, 0) != 0:
                return None
            try:
                attrs = c_void_p()
                if mfplat.MFCreateAttributes(byref(attrs), 1) != 0:
                    return None
                try:
                    # IMFAttributes::SetGUID = vtable 24
                    if _vcall(attrs, 24, ctypes.c_long, POINTER(_MFGUID), POINTER(_MFGUID))(
                            attrs, byref(_MF_SOURCE_TYPE), byref(_MF_SOURCE_VIDCAP)) != 0:
                        return None
                    pp, count = POINTER(c_void_p)(), c_uint32()
                    if mf.MFEnumDeviceSources(attrs, byref(pp), byref(count)) != 0:
                        return None

                    def get_string(act, guid):          # IMFAttributes::GetAllocatedString = vtable 13
                        s, n = c_wchar_p(), c_uint32()
                        if _vcall(act, 13, ctypes.c_long, POINTER(_MFGUID), POINTER(c_wchar_p), POINTER(c_uint32))(
                                act, byref(guid), byref(s), byref(n)) != 0:
                            return None
                        v = s.value
                        ole32.CoTaskMemFree(s)
                        return v

                    out = []
                    try:
                        for i in range(count.value):
                            act = pp[i]
                            out.append({'index': i, 'name': get_string(act, _MF_FRIENDLY_NAME) or f"Camera {i}",
                                        'key': dev_key(get_string(act, _MF_VIDCAP_LINK) or "")})
                            _vcall(act, 2, c_uint32)(act)          # IUnknown::Release
                    finally:
                        if count.value:
                            ole32.CoTaskMemFree(pp)
                    return out
                finally:
                    _vcall(attrs, 2, c_uint32)(attrs)
            finally:
                mfplat.MFShutdown()
        except Exception as e:
            print(f"[camera_utils] ERROR: Media Foundation camera list failed: {e}")
            return None


def _to_msmf(result, devices):
    """{role: DirectShow index} → {role: MSMF index}, matched by device; a role whose camera Media Foundation does
    not list stays OFFLINE (never guess). Returns (mapping, MSMF device list with the DirectShow path added)."""
    mf = get_msmf_devices()
    if mf is None:
        print("[camera_utils] ERROR: cannot read the Media Foundation camera order -> all roles OFFLINE "
              "(a DirectShow index could open the wrong camera)")
        return {}, []
    by_key = {d['key']: d for d in mf}
    path_of = {dev_key(d['device_path']): d['device_path'] for d in devices if d['device_path']}
    ds_index = {dev_key(d['device_path']): d['index'] for d in devices if d['device_path']}
    out, missing = {}, []
    for role, di in result.items():
        dev = next((d for d in devices if d['index'] == di), None)
        m = by_key.get(dev_key(dev['device_path'])) if dev and dev['device_path'] else None
        if m is None:
            missing.append(role)
        else:
            out[role] = m['index']
    if missing:
        print(f"[camera_utils] WARNING: {missing} not in the Media Foundation camera list -> OFFLINE")
    moved = {r: (result[r], out[r]) for r in out if result[r] != out[r]}
    note = tuple(sorted(moved.items()))
    if moved and note != _last_order_note[0]:
        print("[camera_utils] NOTE: Media Foundation order differs from DirectShow; MSMF indices used: "
              + ", ".join(f"{r} {a}→{b}" for r, (a, b) in sorted(moved.items())))
    _last_order_note[0] = note
    mf_devices = [{'index': d['index'], 'name': d['name'], 'device_path': path_of.get(d['key'], ''),
                   'dshow_index': ds_index.get(d['key'])} for d in mf]
    return out, mf_devices


def get_cameras_with_device_path():
    """Enumerate DirectShow cameras with index, name, and device path."""
    pythoncom.CoInitialize()
    result = []
    
    enum = SystemDeviceEnum()
    filter_enumerator = enum.system_device_enum.CreateClassEnumerator(
        GUID(DeviceCategories.VideoInputDevice), dwFlags=0
    )
    
    idx = 0
    try:
        moniker, count = filter_enumerator.Next(1)
        while count > 0:
            try:
                prop_bag = moniker.BindToStorage(
                    0, 0, IPropertyBag._iid_
                ).QueryInterface(IPropertyBag)
                
                friendly_name = prop_bag.Read("FriendlyName", pErrorLog=None)
                
                device_path = ""
                try:
                    device_path = prop_bag.Read("DevicePath", pErrorLog=None)
                except Exception:
                    pass
                
                result.append({
                    'index': idx,
                    'name': friendly_name,
                    'device_path': device_path,
                })
            except Exception:
                result.append({
                    'index': idx,
                    'name': f"Camera {idx}",
                    'device_path': "",
                })
            
            idx += 1
            moniker, count = filter_enumerator.Next(1)
    except ValueError:
        pass
    
    return result


def save_calibration(role_to_index):
    """
    Save the current camera mapping by device path.
    role_to_index: {'yolo': idx, 'cam1': idx, ...}
    """
    devices = get_cameras_with_device_path()
    index_to_dev = {d['index']: d for d in devices}
    
    calibration = {}
    for role, idx in role_to_index.items():
        dev = index_to_dev.get(idx)
        if dev and dev['device_path']:
            calibration[role] = dev['device_path']
    
    if calibration:
        with open(CALIBRATION_FILE, 'w') as f:
            json.dump(calibration, f, indent=2)
        print(f"[camera_utils] Saved calibration for {len(calibration)} cameras")
    return calibration


def load_calibration():
    """Load saved calibration if it exists."""
    if os.path.exists(CALIBRATION_FILE):
        with open(CALIBRATION_FILE, 'r') as f:
            return json.load(f)
    return {}


def _path_key(path):
    """Device path without the instance counter: '...#6&1ef6c55d&1&0000#{guid}' → 'vid..&mi_00#6&1ef6c55d&0000'.
    Windows bumps that counter when the device node is re-created on the SAME port (pnputil remove / reset,
    2026-11-11: '&0&0000' → '&1&0000'); the hash before it comes from the parent = the USB port."""
    parts = str(path).lower().split('#')
    if len(parts) < 3:
        return str(path).lower()
    inst = parts[2].split('&')
    if len(inst) != 4:
        return str(path).lower()
    return f"{parts[1]}#{inst[0]}&{inst[1]}&{inst[3]}"


def get_calibrated_indices(auto_calibrate=True, backend='dshow', calibration=None):
    """
    Get camera indices using calibration (device path matching).

    backend: 'dshow' (default) = DirectShow indices, for code that opens with cv2.CAP_DSHOW;
             'msmf' = the cv2.CAP_MSMF indices (app.py's capture), translated by device (2026-11-27). The two
             orders can differ (they did after the 11-18 reboot), so never open MSMF with a DirectShow index.

    The calibration file is the ONLY source of truth when it exists.
    A role whose calibrated camera is not currently plugged in is simply
    omitted (caller sees None) — we never guess an index, because a wrong
    guess can point two roles at the same physical camera and feed the
    access-control logic with the wrong room view.

    Name-based bootstrap runs ONLY when no calibration file exists
    (fresh install). If auto_calibrate is True, that bootstrap mapping
    is saved as the starting calibration.

    Returns: ({'yolo': idx?, 'cam1': idx?, 'cam2': idx?, 'cam3': idx?, 'cam4': idx?},
              devices)
    A role that is not in the calibration file (e.g. cam4 before it was calibrated) is simply absent.

    calibration: {role: device path} to use instead of the file (2026-12-04: capture.freeze_calibration — after a
                 save on the 攝影機設定 page this run keeps the mapping it started with until app.py is restarted).
    """
    devices = get_cameras_with_device_path()
    calibration = load_calibration() if calibration is None else dict(calibration)
    result = {}

    if calibration:
        # Match each role by device path (source of truth)
        for role, saved_path in calibration.items():
            found = [d for d in devices if d['device_path'] == saved_path]
            if found:
                result[role] = found[0]['index']
        # Same USB port, re-created device node (only the instance counter differs) → still that camera.
        # Only a unique match, and never a camera another role already matched exactly.
        used = set(result.values())
        for role, saved_path in calibration.items():
            if role in result:
                continue
            key = _path_key(saved_path)
            found = [d for d in devices if d['device_path'] and d['index'] not in used
                     and _path_key(d['device_path']) == key]
            if len(found) == 1:
                result[role] = found[0]['index']
                used.add(found[0]['index'])
                print(f"[camera_utils] NOTE: {role} matched with a new instance counter (same USB port) "
                      f"-> index {found[0]['index']}; re-save with camera_setup.py when convenient")

        missing = [r for r in ROLES if r not in result]
        if missing:
            print(f"[camera_utils] WARNING: calibrated camera(s) not found for {missing} "
                  f"(unplugged or re-enumerated) -> those roles stay OFFLINE until reconnected")
    else:
        # Fresh install: bootstrap by device name, then save below.
        print("[camera_utils] WARNING: no camera_calibration.json — guessing roles by "
              "device name. Run camera_setup.py to verify/save the real mapping.")
        logitech = [d for d in devices if 'logi' in d['name'].lower() or 'c270' in d['name'].lower()]
        a4tech = [d for d in devices if 'a4tech' in d['name'].lower()]
        a4tech.sort(key=lambda d: d['index'])
        logitech.sort(key=lambda d: d['index'])

        # yolo = Logitech, cam1/2/3 = A4tech (matches this machine's calibration file)
        if logitech:
            result['yolo'] = logitech[0]['index']
        for i, role in enumerate(['cam1', 'cam2', 'cam3']):
            if i < len(a4tech):
                result[role] = a4tech[i]['index']

    # Auto-save calibration on first run
    if not calibration and auto_calibrate and len(result) == 4:
        save_calibration(result)
        print(f"[camera_utils] Auto-saved calibration (first run)")

    if backend == 'msmf':
        return _to_msmf(result, devices)
    return result, devices


def calibrate_from_current(role_to_index):
    """One-time calibration: saves device paths for current role→index mapping."""
    calibration = save_calibration(role_to_index)
    return calibration


if __name__ == '__main__':
    import sys
    print("=" * 60)
    print("  Camera Calibration Tool")
    print("=" * 60)
    
    devices = get_cameras_with_device_path()
    print(f"\nDetected {len(devices)} cameras:")
    for d in devices:
        print(f"  [{d['index']}] {d['name']}")
        if d['device_path']:
            print(f"       DevicePath: {d['device_path'][:70]}...")
    
    print("\n" + "-" * 60)
    mapping, _ = get_calibrated_indices(auto_calibrate=False)
    print("  Current role → index (live):")
    for role in ROLES:
        idx = mapping.get(role)
        name = next((d['name'] for d in devices if d['index'] == idx), 'n/a') if idx is not None else 'n/a'
        print(f"    {role} → index {idx} ({name})")
    print()

    answer = input("  Save this as calibration? (y/N): ").strip().lower()
    if answer == 'y':
        if len(mapping) < len(ROLES):
            print("  ⚠️ Not all roles resolved — not saving (incomplete mapping).")
        else:
            calibrate_from_current(mapping)
            print("  ✅ Calibration saved!")
    
    print("\n" + "-" * 60)
    mapping, _ = get_calibrated_indices()
    print("  Active mapping (after calibration):")
    for role, idx in sorted(mapping.items()):
        name = next((d['name'] for d in devices if d['index'] == idx), '?')
        print(f"    {role} → index {idx} ({name})")
    print("=" * 60)

if __name__ != '__main__':
    # When imported, get_calibrated_indices is the main entry point
    pass
