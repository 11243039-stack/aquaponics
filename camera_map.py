"""攝影機設定 page (2026-12-04, user asked): pick on the web which physical camera sits at which position.

Every setting (face thresholds, frame rate, its part in ENTER / EXIT) belongs to the POSITION 攝影機 1–5, never to a
physical camera. detection/camera_calibration.json says which camera (USB device path) is at each position. After a
re-cabling the three identical A4tech cameras can come back on each other's port (2026-12-02: 攝影機 2 ↔ 3), and
until now the only fix was to stop app.py and run camera_setup.py. This page shows what each plugged-in camera sees
and lets a logged-in user give each position a camera.

Saving (user's choice "ก"): the file is written, app.py keeps using the old mapping until it is restarted with the
door shut (the door monitor learns its closed-door views at start). capture.freeze_calibration keeps every reconnect
in this run on the old mapping, so a camera that reconnects before the restart cannot grab a camera another position
still holds.

Guards: every position must get a plugged-in camera or keep its own saved one (when that camera is unplugged); no
camera at two positions (same device, also with only the instance counter different); the page must have seen the
file as it is now (version, so two browsers cannot overwrite each other); a timestamped backup first; the file is
written to .tmp + fsync + os.replace and read back — a mismatch restores the backup. Flag: CAMERA_WEB_REMAP.
"""
import hashlib
import json
import os
import shutil
import threading
import time
from datetime import datetime

from detection import camera_utils as cu

ROLES = cu.ROLES                                    # ('yolo', 'cam1', 'cam2', 'cam3', 'cam4')
TILE = {'yolo': 1, 'cam1': 2, 'cam2': 3, 'cam3': 4, 'cam4': 5}
LOGICAL = {'yolo': 'yolo', 'cam1': 1, 'cam2': 2, 'cam3': 3, 'cam4': 4}
# where each position is and what it is for (user, 2026-12-04)
PLACE = {
    'yolo': ("室內・辦公桌下", "看室內的人（確認仍在室內）"),
    'cam1': ("門板內側・朝室內", "拍離開的人的臉"),
    'cam2': ("門板・朝走廊（隔著玻璃）", "拍進來的人的臉"),
    'cam3': ("室內・面向門口", "拍進來的人（正面）"),
    'cam4': ("室內高處・門口角落", "只是走過門口 vs 仍在室內"),
}
_lock = threading.Lock()
_pending = {}            # set after a save in this run: {'ts', 'by', 'changes'} → "restart needed"


def _file():
    return cu.CALIBRATION_FILE


def _read_raw():
    try:
        with open(_file(), 'rb') as f:
            return f.read()
    except OSError:
        return b''


def version(raw=None):
    """Short hash of the file as it is now (b'' = no file)."""
    raw = _read_raw() if raw is None else raw
    return hashlib.sha1(raw).hexdigest()[:12]


def load():
    """{role: device path} from the file; {} when missing or unreadable."""
    try:
        d = json.loads(_read_raw().decode('utf-8') or '{}')
        return {r: p for r, p in d.items() if r in ROLES and isinstance(p, str) and p} if isinstance(d, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def short_id(path):
    """'\\\\?\\usb#vid_09da&pid_2695&mi_00#6&1ef6c55d&1&0000#{…}\\global' → '09DA:2695 · 6&1ef6c55d'
    (vid:pid + the port hash; the hash follows the USB port, not the camera)."""
    parts = str(path or '').split('#')
    if len(parts) < 3:
        return str(path or '')[-24:]
    ids = dict(p.split('_', 1) for p in parts[1].lower().split('&') if '_' in p)
    inst = parts[2].split('&')
    port = '&'.join(inst[:2]) if len(inst) >= 2 else parts[2]
    return f"{ids.get('vid', '?').upper()}:{ids.get('pid', '?').upper()} · {port}"


def _same_device(a, b):
    return bool(a) and bool(b) and (a == b or cu._path_key(a) == cu._path_key(b))


def settings_of(role):
    """The fixed settings of a position, for display (read-only)."""
    from detection import config as dcfg
    from detection import face_utils as fu
    prof = fu.CAM_PROFILE.get(0 if role == 'yolo' else LOGICAL[role], {})
    lg = LOGICAL[role]
    size = getattr(dcfg, 'HIRES_SIZE', {}).get(lg) if getattr(dcfg, 'HIRES_CAPTURE', 'off') != 'off' else None
    return {
        'fps': 10 if role == 'yolo' else 5,
        'size': f"{size[0]}×{size[1]}" if size else "640×480",
        'min_face': prof.get('min_size'),
        'thresh': prof.get('sim_thresh'),
        'quality': prof.get('quality'),
        'min_crop': getattr(dcfg, 'MIN_FACE_CROP_WIDTH', {}).get(lg) if role != 'yolo' else None,
    }


def snapshot(devices, mf_devices, held, online):
    """What the page shows.
    devices    = camera_utils.get_cameras_with_device_path()  (DirectShow: the paths the file stores)
    mf_devices = camera_utils.get_msmf_devices() or None       (app.py opens these indices)
    held       = {role: device path that role's frames come from now}  (capture.ROLE_PATHS)
    online     = {role: bool}"""
    raw = _read_raw()
    saved = load()
    mf_by_key = {d['key']: d['index'] for d in (mf_devices or [])}
    devs, letter = [], 0
    for d in devices:
        p = d.get('device_path') or ''
        if not p:
            continue
        holder = next((r for r in ROLES if _same_device(held.get(r), p) and online.get(r)), None)
        devs.append({'key': chr(ord('A') + letter), 'path': p, 'id': short_id(p), 'name': d.get('name') or '?',
                     'msmf_index': mf_by_key.get(cu.dev_key(p)), 'dshow_index': d.get('index'), 'shown_by': holder})
        letter += 1
    roles = []
    for r in ROLES:
        sp = saved.get(r)
        present = next((x['path'] for x in devs if _same_device(x['path'], sp)), None) if sp else None
        roles.append({'role': r, 'tile': TILE[r], 'place': PLACE[r][0], 'job': PLACE[r][1],
                      'saved': sp, 'saved_id': short_id(sp) if sp else None, 'saved_present': present,
                      'online': bool(online.get(r)), 'settings': settings_of(r)})
    return {'roles': roles, 'devices': devs, 'version': version(raw), 'file_exists': bool(raw),
            'pending': dict(_pending) or None}


def validate(mapping, devices_now, saved):
    """mapping {role: path} → (clean mapping, [(role, old, new)] changes). Raises ValueError (message for the page)."""
    if not isinstance(mapping, dict):
        raise ValueError("格式錯誤")
    present = [d.get('device_path') for d in devices_now if d.get('device_path')]
    out = {}
    for r in ROLES:
        p = mapping.get(r)
        if not isinstance(p, str) or not p:
            raise ValueError(f"攝影機 {TILE[r]} 還沒選鏡頭")
        if p not in present and p != saved.get(r):
            raise ValueError(f"攝影機 {TILE[r]}：選的鏡頭現在沒有接上，請重新整理")
        out[r] = p
    extra = [k for k in mapping if k not in ROLES]
    if extra:
        raise ValueError("格式錯誤")
    for i, a in enumerate(ROLES):
        for b in ROLES[i + 1:]:
            if _same_device(out[a], out[b]):
                raise ValueError(f"攝影機 {TILE[a]} 和 攝影機 {TILE[b]} 選了同一個鏡頭")
    changes = [(r, saved.get(r), out[r]) for r in ROLES if saved.get(r) != out[r]]
    return out, changes


def describe(changes):
    return " · ".join(f"攝影機 {TILE[r]}: {short_id(o) if o else '-'} → {short_id(n)}" for r, o, n in changes)


def save(mapping, base_version, who, devices_now, before_write=None):
    """Validate and write. Returns (changes, backup path or None). Raises ValueError (bad input), LookupError (the
    file changed since the page loaded it), OSError (write failed; the old file is back)."""
    with _lock:
        raw = _read_raw()
        if base_version != version(raw):
            raise LookupError("設定檔已被其他人或程式改過，請重新整理再選一次")
        saved = load()
        clean, changes = validate(mapping, devices_now, saved)
        if not changes:
            return [], None
        if before_write:
            before_write(saved)
        path = _file()
        backup = None
        if raw:
            backup = f"{path}.bak-{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            shutil.copy2(path, backup)
        tmp = path + ".tmp"
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({r: clean[r] for r in ROLES}, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            if load() != clean:
                raise OSError("read-back differs from what was written")
        except OSError:
            if backup:
                shutil.copy2(backup, path)
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        _pending.update({'ts': time.time(), 'by': who, 'changes': [
            {'tile': TILE[r], 'old': short_id(o) if o else None, 'new': short_id(n)} for r, o, n in changes]})
        return changes, backup


def _reset_for_tests():
    _pending.clear()
