"""🧪 Door-camera vision for the door-logic shadow (2026-10-30) — LOG-ONLY.

Feeds access_control/door_logic.py; nothing here changes a live decision.

1. Door monitor (DoorMonitor). 攝影機 2 (logical 1) and 攝影機 3 (logical 2) hang on the door leaf,
   so when the door opens BOTH views swing away from their "door closed" view at the same time.
   Each sample compares a small blurred grey copy of each frame with a learned closed-door reference
   (zero-mean normalised cross-correlation, people's boxes masked out):
     OPEN   = every door camera "mismatch" or covered by a person, at least one clear "mismatch",
              DOOR_OPEN_SAMPLES samples in a row (lab lights switched change only 攝影機 2 a lot)
     CLOSED = one camera "match" again, DOOR_CLOSE_SAMPLES samples in a row
   A camera whose view changed on its own (lights switched, camera nudged) while the other one still
   matches gets its reference re-learned; both views changed while the door counts as shut → both
   re-learned; "open" for DOOR_STUCK_OPEN_SEC with still views = stale references → re-learned and the
   door counts as shut (door_logic too, _forward). Every change saves a snapshot in detection/door_debug/.
   The openings and the monitor's health also go to access_control/door_gate.py, which the LIVE ENTER/EXIT
   rules ask "did the door really open?" (2026-11-06, flags LIVE_EXIT_NEEDS_DOOR / LIVE_ENTER_NEEDS_DOOR).

2. Shadow face reader (_Reader). Its own face reads on cams 1-3 from the frames surv_detect_loop
   already decoded (submit_surv), with
     - a wider crop (top of the person box down to min(box height, 1.2 × box width)); the live crop
       (top 30 % of the box) cuts a close-up face in half — on 2026-10-30 frames it found a face for
       3 of 52 people at 攝影機 2/3, this crop for 36 (18 accepted, all the right person);
     - the CURRENT frame with its own boxes (the live loop crops the best-buffered frame with the
       current boxes, which may not line up);
     - head pose (InsightFace 3D landmarks) and face size, so door_logic can ask for "frontal, clear";
     - its own tracker whose ids never repeat (no cached identity can pass to the next person);
     - its own face model instance (no wait on face_utils.face_lock, so the live reads are not slowed);
     - the live acceptance rule (face_utils.CAM_PROFILE thresholds + inter-class margin), unchanged.
   攝影機 2 marks a read "near the door" (the start of an exit check) only for a close face that looks
   at the camera (user rule 2026-10-31); a close side-on face is logged "close-but-side".

3. People count (SHADOW_COUNT_CAMS, 攝影機 2 and 5). COUNT line with how many people the tracker has in view
   and where (left / centre / right as the camera sees it, box height, face size, name if read).
   The motion gate skips YOLO while nothing moves; such a cycle (note_still) means "same people, same
   place", so tracks seen in the last YOLO run are kept alive instead of expiring after 10 s and coming
   back under a new id 30 s later at the forced run.

4. Guests (2026-11-05). For each 攝影機 2/4 track the reader keeps how close any face read came to a member,
   the mean embedding of its clear stranger faces and a JPEG of the clearest one (_note_guest_face), and
   tells door_logic about every clear stranger face inside (on_stranger_seen). door_logic decides 訪客 /
   陌生人 and the exit time; the hooks set in start() save the photos (detection/guest_captures/,
   GUEST_PHOTO_KEEP_DAYS), send its Telegram (one retry), keep today's list in detection/guests_today.json
   (reloaded at start) and give it the tracks still in view and who the live system has inside.

5. 攝影機 5 (logical 4, 2026-11-14): high in the recess left of the door, looking down over the whole room.
   SHADOW_CAM5_READ → tracked and read like the others (web names, READ / TRACK / COUNT lines); its reads count as
   inside evidence and its clear stranger faces as guests only with access_control SHADOW_CAM5_INSIDE.
"""
import glob
import json
import os
import threading
import time
from collections import deque
from datetime import datetime

import cv2
import numpy as np

from access_control import door_gate
from access_control import door_logic as dl
from access_control import rules
from . import capture
from . import config as cfg
from . import events
from . import face_pool
from . import face_utils as fu
from . import hires
from . import runtime
from .log_utils import dprint, elog, log_error
from . import tuning_log as tl

DEBUG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "door_debug")
GUEST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guest_captures")
GUEST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guests_today.json")
SW, SH = 80, 60          # door-monitor working size
WEB = dl.WEB
_TILE = {'yolo': 1, 1: 2, 2: 3, 3: 4, 4: 5}   # logical id → web tile number


# ══ 1. Door monitor ═════════════════════════════════════════════════════════════

def _small(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    g = cv2.resize(g, (SW, SH), interpolation=cv2.INTER_AREA).astype(np.float32)
    return cv2.GaussianBlur(g, (3, 3), 0)


def _ncc(a, b, mask=None):
    """Zero-mean normalised cross-correlation on the unmasked pixels → (score or None, visible fraction).
    None = cannot judge (too little background visible, or a flat image such as a covered lens)."""
    if mask is None:
        x, y, vis = a.ravel(), b.ravel(), 1.0
    else:
        m = mask > 0
        vis = float(m.mean())
        if vis < cfg.DOOR_MIN_VISIBLE:
            return None, vis
        x, y = a[m], b[m]
    x = x - x.mean()
    y = y - y.mean()
    sx, sy = float((x * x).sum()), float((y * y).sum())
    if sx < 1e-3 * x.size or sy < 1e-3 * y.size:
        return None, vis
    return float((x * y).sum() / np.sqrt(sx * sy)), vis


def box_mask(boxes, w, h, grow=0.10):
    """SH×SW uint8: 1 = background, 0 = inside a (slightly grown) person box."""
    m = np.ones((SH, SW), np.uint8)
    for x1, y1, x2, y2 in boxes:
        gx, gy = (x2 - x1) * grow, (y2 - y1) * grow
        c1 = int(max(0, (x1 - gx) / w * SW))
        c2 = int(min(SW, np.ceil((x2 + gx) / w * SW)))
        r1 = int(max(0, (y1 - gy) / h * SH))
        r2 = int(min(SH, np.ceil((y2 + gy) / h * SH)))
        m[r1:r2, c1:c2] = 0
    return m


class DoorMonitor:
    """Pure state machine over (frame, mask) samples — no threads, no globals (unit-testable)."""

    def __init__(self, cams=(1, 2)):
        self.cams = tuple(cams)
        self.ref = {c: None for c in self.cams}
        self.prev = {c: None for c in self.cams}
        self.stable_since = {c: None for c in self.cams}
        self.match_since = {c: None for c in self.cams}
        self.off_since = {c: None for c in self.cams}
        self.status = {c: 'nodata' for c in self.cams}
        self.score = {c: None for c in self.cams}
        self.visible = {c: 1.0 for c in self.cams}
        self.state = 'unknown'          # 'unknown' until every live camera has a reference
        self.since = 0.0
        self.n_open = 0
        self.n_close = 0
        self.history = deque(maxlen=12)  # last ~3 s of (ts, {cam: score}) for the event lines

    def _stable_for(self, c, now):
        return now - self.stable_since[c] if self.stable_since[c] is not None else 0.0

    def step(self, now, frames, masks):
        """frames {cam: BGR frame or None}, masks {cam: box_mask or None}.
        Returns a list of (kind, cams, info): kind in learn / ready / open / close / relearn / stuck."""
        ev = []
        for c in self.cams:
            f = frames.get(c)
            if f is None:
                self.status[c], self.score[c] = 'nodata', None
                self.prev[c] = self.stable_since[c] = self.match_since[c] = self.off_since[c] = None
                continue
            s = _small(f)
            m = masks.get(c)
            people_free = m is None or float(m.mean()) >= 0.9
            stab = _ncc(s, self.prev[c])[0] if self.prev[c] is not None else None
            self.prev[c] = s
            if stab is not None and stab >= 0.95 and people_free:
                self.stable_since[c] = self.stable_since[c] or now
            else:
                self.stable_since[c] = None
            if self.ref[c] is None:
                self.status[c], self.score[c] = 'noref', None
                if self._stable_for(c, now) >= 3.0:
                    self.ref[c] = s.copy()
                    ev.append(('learn', (c,), "first reference (view still for 3 s, nobody in it)"))
                continue
            sc, vis = _ncc(s, self.ref[c], m)
            self.score[c], self.visible[c] = sc, vis
            if sc is None:
                st = 'occluded'
            elif sc >= cfg.DOOR_NCC_MATCH:
                st = 'match'
            elif sc <= cfg.DOOR_NCC_MISMATCH:
                st = 'mismatch'
            else:
                st = 'between'
            self.status[c] = st
            if st == 'match':
                self.match_since[c] = self.match_since[c] or now
                self.off_since[c] = None
            else:
                self.match_since[c] = None
                self.off_since[c] = self.off_since[c] or now
            # follow slow light changes while the door is closed and the view clearly matches
            # (background pixels only, time constant ≈ 25 s at 4 Hz — a person standing still is never learned)
            if self.state == 'closed' and st == 'match' and sc >= 0.85 and self._stable_for(c, now) >= 1.0:
                bg = (m > 0) if m is not None else np.ones_like(s, bool)
                self.ref[c][bg] = 0.99 * self.ref[c][bg] + 0.01 * s[bg]
        self.history.append((now, {c: self.score[c] for c in self.cams}))

        live = [c for c in self.cams if self.status[c] != 'nodata']
        if self.state == 'unknown':
            if live and all(self.ref[c] is not None for c in live):
                self.state, self.since = 'closed', now
                ev.append(('ready', tuple(live), "references learned → door assumed CLOSED"))
            return ev
        if not live:
            return ev

        # one camera's view changed on its own while another still matches → re-learn it
        for c in live:
            if self.status[c] == 'match' or self.off_since[c] is None:
                continue
            ok_other = any(o != c and self.match_since[o] is not None
                           and now - self.match_since[o] >= cfg.DOOR_RELEARN_SEC for o in live)
            if ok_other and now - self.off_since[c] >= cfg.DOOR_RELEARN_SEC and self._stable_for(c, now) >= 5.0:
                old = self.score[c]
                self.ref[c] = self.prev[c].copy()
                self.off_since[c], self.status[c] = None, 'match'
                ev.append(('relearn', (c,), f"view changed by itself (score {old if old is None else round(old, 2)}) "
                                            f"while {[o for o in live if o != c]} matched — light change?"))
        # both views changed and stay changed while the door counts as shut (lab lights switched: 攝影機 2 goes
        # dark, 攝影機 3 loses the glass reflections) → re-learn both
        if (self.state == 'closed' and len(live) >= 2
                and all(self.status[c] != 'match' and self.off_since[c] is not None
                        and now - self.off_since[c] >= cfg.DOOR_RELEARN_BOTH_SEC
                        and self._stable_for(c, now) >= 10.0 for c in live)):
            old = {WEB.get(c, c): (None if self.score[c] is None else round(self.score[c], 2)) for c in live}
            for c in live:
                self.ref[c] = self.prev[c].copy()
                self.off_since[c], self.status[c] = None, 'match'
            ev.append(('relearn', tuple(live), f"both views changed while the door stayed shut {old} — lights?"))

        # OPEN needs EVERY door camera swung away (mismatch; a camera covered by a person counts as "can't
        # tell"), at least one clearly. Switching the lab lights changes 攝影機 2 a lot but 攝影機 3 only a
        # little (2026-10-30 22:08: 0.16 / 0.70) — the old "any mismatch, none match" rule took that for a door.
        mis = [c for c in live if self.status[c] == 'mismatch']
        unsure = [c for c in live if self.status[c] in ('occluded', 'noref')]
        any_match = any(self.status[c] == 'match' for c in live)
        if self.state == 'closed':
            opening = bool(mis) and len(mis) + len(unsure) == len(live)
            self.n_open = self.n_open + 1 if opening else 0
            need = cfg.DOOR_OPEN_SAMPLES if len(live) >= 2 else cfg.DOOR_OPEN_SAMPLES + 2
            if self.n_open >= need:
                self.state, self.since, self.n_open = 'open', now, 0
                ev.append(('open', tuple(live), self.describe()))
        elif self.state == 'open':
            # CLOSED as soon as one view is back (the other may still be dark / covered by the person)
            self.n_close = self.n_close + 1 if any_match else 0
            if self.n_close >= cfg.DOOR_CLOSE_SAMPLES:
                self.state, self.since, self.n_close = 'closed', now, 0
                ev.append(('close', tuple(live), self.describe()))
            elif now - self.since >= cfg.DOOR_STUCK_OPEN_SEC and all(self._stable_for(c, now) >= 10 for c in live):
                for c in live:
                    self.ref[c] = self.prev[c].copy()
                self.state, self.since = 'closed', now
                ev.append(('stuck', tuple(live), f"'open' for {cfg.DOOR_STUCK_OPEN_SEC}s with still views → "
                                                 f"references re-learned, door assumed CLOSED"))
        return ev

    def describe(self):
        parts = []
        for c in self.cams:
            sc = self.score[c]
            seen = [h[1].get(c) for h in self.history if h[1].get(c) is not None]
            rng = f" (3s {min(seen):.2f}..{max(seen):.2f})" if seen else ""
            parts.append(f"{WEB.get(c, c)} {self.status[c]} {'-' if sc is None else f'{sc:.2f}'}"
                         f" vis {self.visible[c]:.2f}{rng}")
        return "; ".join(parts)


# ══ 2. Shadow face reader + tracker ═════════════════════════════════════════════

def _iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def wide_crop(img, box):
    """Upper-body crop: top of the box down to min(box height, 1.2 × box width), 10 % side margin.
    Returns (crop, x offset, y offset)."""
    H, W = img.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    cx1, cx2 = int(max(0, x1 - 0.10 * bw)), int(min(W, x2 + 0.10 * bw))
    cy1, cy2 = int(max(0, y1 - 0.05 * bh)), int(min(H, y1 + min(bh, 1.2 * bw)))
    return img[cy1:cy2, cx1:cx2], cx1, cy1


class Tracker:
    """IoU + centre-distance matching like detector._match_boxes, but ids never repeat and a track
    ends only after TRACK_MAX_MISSES detection runs without it (or 10 s without any update)."""

    def __init__(self):
        self.tracks = {}
        self.next_tid = 1

    def update(self, ts, boxes, W, H):
        pairs = []
        for tid, t in self.tracks.items():
            tc = ((t['box'][0] + t['box'][2]) / 2, (t['box'][1] + t['box'][3]) / 2)
            for i, b in enumerate(boxes):
                iou = _iou(t['box'], b)
                if iou >= cfg.IOU_THRESHOLD:
                    pairs.append((0, -iou, tid, i))
                else:
                    d = ((tc[0] - (b[0] + b[2]) / 2) ** 2 + (tc[1] - (b[1] + b[3]) / 2) ** 2) ** 0.5
                    if d <= cfg.CENTER_DIST_LIMIT * W:
                        pairs.append((1, d, tid, i))
        pairs.sort()
        used_t, assigned = set(), {}
        for _, _, tid, i in pairs:
            if tid in used_t or i in assigned:
                continue
            used_t.add(tid)
            assigned[i] = tid
        ended = []
        for tid in list(self.tracks):
            if tid not in used_t:
                t = self.tracks[tid]
                t['misses'] += 1
                if t['misses'] > cfg.TRACK_MAX_MISSES:
                    ended.append(self.tracks.pop(tid))
        current = []
        for i, b in enumerate(boxes):
            area = (b[2] - b[0]) * (b[3] - b[1]) / float(W * H)
            if i in assigned:
                t = self.tracks[assigned[i]]
                t.update(box=b, last_ts=ts, misses=0, last_area=area)
                t['obs'] += 1
                t['max_area'] = max(t['max_area'], area)
            else:
                t = self.tracks[self.next_tid] = {
                    'tid': self.next_tid, 'box': b, 'first_ts': ts, 'last_ts': ts, 'misses': 0, 'obs': 1,
                    'first_area': area, 'last_area': area, 'max_area': area,
                    'last_read_ts': 0.0, 'presence_ts': 0.0, 'reads': [], 'faces': 0,
                    'idents': {}, 'ident': None, 'near': False, 'read_area': area, 'noface_run': 0,
                    'last_fw': None,
                    # GUEST (攝影機 4): closest any read came to a member, sum of clear stranger faces, photo
                    'g_max_sim': 0.0, 'g_closest': None, 'g_sum': None, 'g_n': 0, 'g_fw': 0.0, 'g_photo': None,
                }
                self.next_tid += 1
            current.append(t)
        return current, ended

    def still(self, ts):
        """Motion-skipped cycle (no YOLO run, frame unchanged): the people seen in the last run are still
        there. A track YOLO already missed is not refreshed, so it still ends by misses or expiry."""
        for t in self.tracks.values():
            if t['misses'] == 0:
                t['last_ts'] = ts

    def expire(self, now, max_age=10.0):
        gone = [tid for tid, t in self.tracks.items() if now - t['last_ts'] > max_age]
        return [self.tracks.pop(tid) for tid in gone]


def _read_interval(cam, t):
    """Seconds between face reads of one track. Known + steady → slow (the ~100 ms embedding is the
    expensive part); a known person walking toward 攝影機 2 (box grew ≥ 15 %) stays fast, because that
    is when the near-door read for EXIT D has to happen; a run of back-of-head reads backs off."""
    if t['ident'] and t['idents'].get(t['ident'], 0) >= 2:
        if cam == dl.CAM_IN_DOOR and t['last_area'] >= 1.15 * t.get('read_area', t['last_area']):
            return cfg.SHADOW_READ_INTERVAL
        return cfg.SHADOW_READ_INTERVAL_KNOWN
    if t.get('noface_run', 0) >= 5:
        return cfg.SHADOW_READ_INTERVAL_NOFACE
    return cfg.SHADOW_READ_INTERVAL


def _where(t, W, H):
    """'t12 std002 centre h0.85 face 60px' — position as the camera sees it, for COUNT lines."""
    cx = (t['box'][0] + t['box'][2]) / 2 / W
    side = "left" if cx < 1 / 3 else "right" if cx > 2 / 3 else "centre"
    h = (t['box'][3] - t['box'][1]) / H
    face = f"face {t['last_fw']:.0f}px" if t.get('last_fw') else "no face yet"
    return (f"t{t['tid']} {t.get('ident') or '?'} {side} h{h:.2f} {face}"
            f"{' near-door' if t.get('near') else ''}{' (missed)' if t['misses'] else ''}")


def summary(t):
    ratio =t['last_area'] / t['first_area'] if t['first_area'] > 0 else 1.0
    if t['obs'] < 2:
        direction = 'short'
    elif ratio >= 1.25:
        direction = 'in'      # box grew = walked toward the camera (攝影機 4: came into the room)
    elif ratio <= 0.80:
        direction = 'out'     # box shrank = walked away (攝影機 4: toward the door)
    else:
        direction = 'still'
    guest = None
    if t.get('g_n'):
        guest = {'n': t['g_n'], 'emb': t['g_sum'] / np.linalg.norm(t['g_sum']), 'max_sim': t['g_max_sim'],
                 'closest': t['g_closest'], 'fw': t['g_fw'], 'photo': t['g_photo']}
    return {k: t[k] for k in ('tid', 'first_ts', 'last_ts', 'obs', 'first_area', 'last_area', 'max_area',
                              'reads', 'faces', 'ident', 'near')} | {'direction': direction, 'guest': guest}


def _note_guest_face(cam, ts, t, r, img, photo_box=None):
    """Guests (攝影機 2/4, door_logic decides): how close any read of this track came to a member, and the sum of
    its clear stranger faces (frontal, ≥ SHADOW_GUEST_MIN_FACE) + a photo of the clearest one. Side-on faces are
    left out: on 11-05 captures a profile scored 0.16 against everyone. A clear stranger face also tells
    door_logic a guest is still inside (on_stranger_seen)."""
    sim = 1.0 - r['best_d']
    if sim > t['g_max_sim']:
        t['g_max_sim'], t['g_closest'] = sim, r['best']
    if (r['accepted'] or r['fw'] < dl.cfg.SHADOW_GUEST_MIN_FACE
            or not dl._frontal(r['yaw'], r['pitch'], dl.cfg.SHADOW_FRONTAL_MAX_YAW, dl.cfg.SHADOW_FRONTAL_MAX_PITCH)):
        return
    t['g_sum'] = r['emb'].copy() if t['g_sum'] is None else t['g_sum'] + r['emb']
    t['g_n'] += 1
    if r['fw'] > t['g_fw']:
        ok, buf = cv2.imencode(".jpg", wide_crop(img, photo_box or t['box'])[0], [cv2.IMWRITE_JPEG_QUALITY, 85])
        if ok:
            t['g_fw'], t['g_photo'] = r['fw'], buf.tobytes()
    if t['g_max_sim'] < dl.cfg.SHADOW_GUEST_MAX_SIM:
        dl.on_stranger_seen(cam, ts, r['emb'], t['g_photo'], t['g_fw'])


def judge(E, labels, emb, cam):
    """The shadow's acceptance rule (face_utils.recognize_face's threshold of cam's CAM_PROFILE + the margin check,
    no small-face penalty) for one normalised embedding → dict best / best_d / second / second_d / accepted /
    reason. Used by _Reader.read and by 🧪 FACE_POOL for the mean of a track's reads (2026-12-03)."""
    prof = fu.CAM_PROFILE.get(cam, {})
    d = 1.0 - E @ emb
    order = np.argsort(d)
    r = {'best': labels[order[0]], 'best_d': float(d[order[0]]), 'second': None, 'second_d': None,
         'accepted': False, 'reason': None}
    if len(order) > 1:
        r['second'], r['second_d'] = labels[order[1]], float(d[order[1]])
    if r['best_d'] > prof.get('sim_thresh', fu.SIMILARITY_THRESHOLD):
        r['reason'] = 'far'
    elif r['best_d'] < fu.HIGH_CONF_THRESHOLD or r['best'] == r['second'] or r['second_d'] is None:
        r['accepted'] = True
    elif r['second_d'] - r['best_d'] < fu.MIN_INTERCLASS_MARGIN:
        r['reason'] = 'ambig'
    else:
        r['accepted'] = True
    return r


class _Reader:
    def __init__(self):
        self.app = None
        self.db_key = None
        self.E = None
        self.labels = []
        self.trackers = {c: Tracker() for c in cfg.SURV_IDS}
        self.frame_wh = {}          # cam -> (W, H) of the last frame (COUNT positions)
        self.count_state = {}       # cam -> COUNT debounce state (see _count)

    def load(self):
        from insightface.app import FaceAnalysis
        app = FaceAnalysis(name="buffalo_l", allowed_modules=["detection", "landmark_3d_68", "recognition"],
                           providers=["CPUExecutionProvider"])
        try:   # FaceAnalysis drops session options → re-open the same model files with a thread cap
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.intra_op_num_threads = cfg.SHADOW_ORT_THREADS
            so.inter_op_num_threads = 1
            for m in app.models.values():
                if getattr(m, 'session', None) is not None and getattr(m, 'model_file', None):
                    m.session = ort.InferenceSession(m.model_file, sess_options=so,
                                                     providers=["CPUExecutionProvider"])
        except Exception as e:
            dl.log("INFO", "-", f"shadow reader: thread cap not applied ({type(e).__name__}: {e})")
        app.prepare(ctx_id=-1, det_size=(320, 320))
        self.app = app

    def _matrix(self):
        with fu._db_lock:
            db = fu._db
        key = (id(db), len(db), sum(len(v) for v in db.values()))
        if key != self.db_key:
            labels, vecs = [], []
            for folder, embs in db.items():
                for e in embs:
                    labels.append(folder)
                    vecs.append(e)
            self.E = np.stack(vecs).astype(np.float32) if vecs else None
            self.labels = labels
            self.db_key = key
        return self.E

    def read(self, cam, img, box, hi=None):
        """One face read for one person box → dict (face=False when no usable face; every key always present).
        hi (HIRES_CAPTURE): the full-resolution frame of img → the crop is cut from it (box mapped by hires.to_hi);
        the size gate (CAM_PROFILE min_size) sees the real pixels, but fw/fh are returned in 640×480-equivalent px
        so every door_logic size rule (near door 55 px, guest 40 px, ENTER B 28 px …) keeps its meaning."""
        none = {'face': False, 'accepted': False, 'reason': 'noface', 'fw': 0.0, 'fh': 0.0, 'det': 0.0,
                'yaw': None, 'pitch': None, 'best': None, 'best_d': None, 'second': None, 'second_d': None,
                'emb': None}
        sc = 1.0
        if hi is not None:
            img, box, sc = hi, hires.to_hi(cam, box), hires.scale(cam)
        crop, ox, _ = wide_crop(img, box)
        if crop.size == 0 or crop.shape[0] < 16 or crop.shape[1] < 16:
            return none
        crop = fu._normalize_lighting(crop)
        # detection first; pose + embedding (the slow ~100 ms part) only for the one face that can count
        bboxes, kpss = self.app.det_model.detect(crop, max_num=0, metric='default')
        x1, _, x2, _ = box
        keep = [i for i in range(bboxes.shape[0])
                if x1 - 5 <= (bboxes[i, 0] + bboxes[i, 2]) / 2 + ox <= x2 + 5]
        if not keep:
            return none
        i = max(keep, key=lambda j: (bboxes[j, 2] - bboxes[j, 0]) * (bboxes[j, 3] - bboxes[j, 1]))
        fw, fh = float(bboxes[i, 2] - bboxes[i, 0]), float(bboxes[i, 3] - bboxes[i, 1])
        r = dict(none, face=True, reason=None, fw=fw / sc, fh=fh / sc, det=float(bboxes[i, 4]))
        # live acceptance rule (face_utils.recognize_face), same thresholds per camera
        prof = fu.CAM_PROFILE.get(cam, {})
        min_size = prof.get('min_size', fu.MIN_FACE_SIZE_PX)
        if r['det'] < prof.get('quality', fu.MIN_FACE_QUALITY):
            r['reason'] = 'lowq'
            return r
        if fw < min_size or fh < min_size:
            r['reason'] = 'small'
            return r
        from insightface.app.common import Face
        f = Face(bbox=bboxes[i, 0:4], kps=kpss[i] if kpss is not None else None, det_score=bboxes[i, 4])
        for task in ('landmark_3d_68', 'recognition'):
            if task in self.app.models:
                self.app.models[task].get(crop, f)
        pose = f.get('pose')
        if pose is not None:
            r['pitch'], r['yaw'] = float(pose[0]), float(pose[1])
        E = self._matrix()
        if E is None or f.get('embedding') is None:
            r['reason'] = 'nodb'
            return r
        emb = f.embedding.astype(np.float32)
        emb /= np.linalg.norm(emb)
        r['emb'] = emb
        r.update(judge(E, self.labels, emb, cam))
        return r

    def _pool(self, cam, ts, t, r):
        """🧪 FACE_POOL: this read into the track's pool; the pooled answer goes to the logs only."""
        if face_pool.mode() == "off":
            return
        E, labels = self.E, self.labels

        def _judge(mean, fw, fh):
            if E is None:
                return None, 0.0, "nodb"
            j = judge(E, labels, mean, cam)
            return (j['best'] if j['accepted'] else None), round(1 - j['best_d'], 2),                 (f"d {j['best_d']:.3f}" if j['accepted'] else f"{j['reason']} {j['best']} d {j['best_d']:.3f}")

        face_pool.add('shadow', cam, t['tid'], r, r['best'] if r['accepted'] else None, ts, _judge)

    def process(self, cam, ts, img, boxes, hi=None):
        H, W = img.shape[:2]
        current, ended = self.trackers[cam].update(ts, boxes, W, H)
        for t in ended:
            dl.on_track_end(cam, summary(t))
        self.frame_wh[cam] = (W, H)
        if self.app is not None and fu._db_ready:
            self._read_faces(cam, ts, img, current, hi)
        self._count(cam, ts)
        if cam == dl.CAM_OUT:     # EXIT D 攝影機 3 check: who is right outside when the door shuts
            dl.on_outside_frame(ts, [(t['tid'], t['ident']) for t in current])
        # web view (capture.SURV_DRAW_BOXES): the name of each box in this run, one atomic swap
        capture.surv_box_names[cam] = [(tuple(t['box']), t['ident']) for t in current]

    def _read_one(self, cam, img, box, hi):
        """HIRES_CAPTURE: "on" → read the high-res crop; "log" → read the 640×480 crop (decides, as before) and
        also the high-res crop (logged + tallied only); "off" / no high-res frame → the old read."""
        m = hires.mode() if hi is not None else "off"
        if m == "on":
            return self.read(cam, img, box, hi=hi)
        r = self.read(cam, img, box)
        if m == "log":
            try:
                rh = self.read(cam, img, box, hi=hi)
                who = lambda x: x['best'] if x['accepted'] else None
                txt = lambda x: (f"{x['best']} {1 - x['best_d']:.2f}" if x['accepted'] else
                                 f"{x['reason']}{'(' + str(x['best']) + ' ' + format(1 - x['best_d'], '.2f') + ')' if x['best'] else ''}") \
                    + (f" {x['fw']:.0f}px" if x['face'] else "")
                tl.tlog(cam, 'HIRES', f"shadow 640 → {txt(r)} | HD → {txt(rh)} (face px in 640 scale)")
                hires.tally('shadow', cam, who(r), who(rh))
            except Exception as e:
                log_error("hires:shadow", f"⚠️ HIRES | shadow compare failed (log-only): {type(e).__name__}: {e}")
        return r

    def _read_faces(self, cam, ts, img, current, hi=None):
        H = img.shape[0]
        due = [t for t in current
               if (t['box'][3] - t['box'][1]) / H >= cfg.SHADOW_MIN_BOX_H
               and ts - t['last_read_ts'] >= _read_interval(cam, t)]
        due.sort(key=lambda t: -t['last_area'])
        read_now = set()
        for t in due[:cfg.SHADOW_MAX_READS_PER_FRAME]:
            t['last_read_ts'] = ts
            t['read_area'] = t['last_area']
            read_now.add(t['tid'])
            r = self.read(cam, img, t['box']) if hi is None else self._read_one(cam, img, t['box'], hi)
            if r['face']:
                self._pool(cam, ts, t, r)        # 🧪 FACE_POOL (log-only)
            box_h = (t['box'][3] - t['box'][1]) / H
            # face size, not box height: a box ≥ 80 % tall is 32 % of all 攝影機 2 boxes (people across the
            # room, cut by the frame bottom) → box height says nothing about being at the door (2026-10-30);
            # plus frontal (user rule 2026-10-31): only a close face looking at 攝影機 2 starts an exit check
            close = cam == dl.CAM_IN_DOOR and r['face'] and r['fw'] >= cfg.SHADOW_NEAR_FACE_W
            near = close and dl.cam2_frontal(r['yaw'], r['pitch'])
            if not r['face']:
                t['reads'].append("noface")
                t['noface_run'] += 1
                continue
            t['noface_run'] = 0
            t['faces'] += 1
            t['last_fw'] = r['fw']
            if r.get('emb') is not None and (cam in (dl.CAM_ROOM, dl.CAM_IN_DOOR)
                                             or (cam == dl.CAM_TOP and dl.cfg.SHADOW_CAM5_INSIDE)):
                if hi is not None and hires.mode() == "on":   # guest photo from the high-res frame
                    _note_guest_face(cam, ts, t, r, hi, hires.to_hi(cam, t['box']))
                else:
                    _note_guest_face(cam, ts, t, r, img)
            t['near'] = t['near'] or near
            side_close = " close-side" if close and not near else ""
            if r['accepted']:
                if cam == dl.CAM_OUT and not dl.cam3_frontal(r['yaw'], r['pitch']):
                    # side-on at 攝影機 3: not an identity for this track (door_logic logs + ignores the read)
                    pose = f" y{r['yaw']:+.0f} p{r['pitch']:+.0f}" if r['yaw'] is not None else " no-pose"
                    t['reads'].append(f"side({r['best']} {1 - r['best_d']:.2f}) {r['fw']:.0f}px{pose}")
                else:
                    t['idents'][r['best']] = t['idents'].get(r['best'], 0) + 1
                    t['ident'] = max(t['idents'], key=t['idents'].get)
                    t['reads'].append(f"{r['best']} {1 - r['best_d']:.2f}{side_close}")
                dl.on_read(cam, ts, r['best'], r['best'], True, conf=1 - r['best_d'], face_w=r['fw'],
                           yaw=r['yaw'], pitch=r['pitch'], near=near, track=t['tid'],
                           detail=f"det {r['det']:.2f} d {r['best_d']:.3f}/{r['second_d'] if r['second_d'] is None else round(r['second_d'], 3)} "
                                  f"box_h {box_h:.2f}"
                                  f"{' close-but-side (no exit check)' if side_close else ''}",
                           area=t['last_area'], track_first_ts=t['first_ts'])
            else:
                cand = f"({r['best']} {1 - r['best_d']:.2f})" if r['best'] else ""
                pose = f" y{r['yaw']:+.0f}" if r['yaw'] is not None else ""
                t['reads'].append(f"{r['reason']}{cand} {r['fw']:.0f}px{pose}{side_close}")
        for t in current:
            if len(t['reads']) > 50:          # a person sitting in view for an hour = thousands of reads
                del t['reads'][:-50]
            # inside cameras: every track every frame → door_logic confirms a pending ENTER (walked in /
            # still in view once the door is shut), cancels EXIT D and keeps EXIT T away for identified tracks
            if cam in (dl.CAM_IN_DOOR, dl.CAM_ROOM) or (cam == dl.CAM_TOP and dl.cfg.SHADOW_CAM5_INSIDE):
                dl.on_track_seen(cam, ts, t['tid'], t['last_area'], t['ident'])

    def still(self, cam, ts):
        """Motion-skipped cycle at cam (see Tracker.still)."""
        self.trackers[cam].still(ts)
        self._count(cam, ts)

    def expire(self, now):
        for cam, tr in self.trackers.items():
            for t in tr.expire(now):
                dl.on_track_end(cam, summary(t))
            self._count(cam, now)

    def _count(self, cam, ts):
        """COUNT line for a counting camera: the number of tracks alive (a track YOLO missed for up to
        TRACK_MAX_MISSES runs still counts, so one missed detection does not drop a person), written once
        it has held SHADOW_COUNT_STABLE_SEC, and again every SHADOW_COUNT_HEARTBEAT_SEC while > 0."""
        if cam not in cfg.SHADOW_COUNT_CAMS or (cam == dl.CAM_TOP and not cfg.SHADOW_CAM5_READ):
            return
        tracks = sorted(self.trackers[cam].tracks.values(), key=lambda t: t['tid'])
        n = len(tracks)
        s = self.count_state.setdefault(cam, {'logged': None, 'cand': None, 'since': 0.0, 'last_log': 0.0})
        if n == s['logged']:
            s['cand'] = None
            if not n or ts - s['last_log'] < cfg.SHADOW_COUNT_HEARTBEAT_SEC:
                return
        else:
            if n != s['cand']:
                s['cand'], s['since'] = n, ts
            if ts - s['since'] < cfg.SHADOW_COUNT_STABLE_SEC:
                return
        W, H = self.frame_wh.get(cam, (640, 480))
        where = " · ".join(_where(t, W, H) for t in tracks)
        if not capture.surv_online.get(cam):
            where = (where + " · " if where else "") + "camera offline"
        prev = s['logged']
        s.update(logged=n, cand=None, last_log=ts)
        dl.on_count(cam, ts, n, prev, where)


# ══ 3. Threads and hooks ════════════════════════════════════════════════════════

_pending = {}                 # cam -> (ts, img, boxes, hi) — newest frame wins (hi: HIRES_CAPTURE frame or None)
_still = {}                   # cam -> ts of the newest motion-skipped cycle (no YOLO run)
_last_boxes = {}              # cam -> (ts, boxes, W, H) — door-monitor masks
_pending_lock = threading.Lock()
_pending_evt = threading.Event()
_started = [False]
_reader = _Reader()
_monitor = DoorMonitor(cfg.DOOR_CAMS)
_yolo_presence = {}           # folder -> last presence note


def submit_surv(cam_id, ts, img, yolo_boxes, hi=None):
    """surv_detect_loop hook — after every YOLO run (also with 0 boxes). Never raises.
    hi = the full-resolution frame of img (HIRES_CAPTURE log/on) or None."""
    if not cfg.DOOR_SHADOW or not _started[0] or (cam_id == dl.CAM_TOP and not cfg.SHADOW_CAM5_READ):
        return
    try:
        boxes = [tuple(float(v) for v in b.xyxy[0]) for b in yolo_boxes]
        with _pending_lock:
            _pending[cam_id] = (ts, img, boxes, hi)
            _last_boxes[cam_id] = (ts, boxes, img.shape[1], img.shape[0])
        _pending_evt.set()
    except Exception as e:
        log_error("door_shadow:submit", f"⚠️ DOOR SHADOW | submit failed: {type(e).__name__}: {e}")


def note_still(cam_id, ts):
    """surv_detect_loop hook — a motion-skipped cycle (frame unchanged, no YOLO run). Never raises.
    Only queued here; the reader thread applies it (all tracker changes happen on that one thread)."""
    if not cfg.DOOR_SHADOW or not _started[0] or (cam_id == dl.CAM_TOP and not cfg.SHADOW_CAM5_READ):
        return
    try:
        with _pending_lock:
            _still[cam_id] = ts
    except Exception as e:
        log_error("door_shadow:still", f"⚠️ DOOR SHADOW | still note failed: {type(e).__name__}: {e}")


def note_yolo_read(folder, name, conf):
    """face_recognition_loop hook — a FRESH 攝影機 1 recognition (not a cached track identity). Never raises."""
    try:
        if cfg.DOOR_SHADOW and _started[0]:
            dl.on_read('yolo', time.time(), folder, name, True, conf=float(conf or 0.0))
    except Exception as e:
        log_error("door_shadow:yolo", f"⚠️ DOOR SHADOW | yolo read hook: {type(e).__name__}: {e}")


def note_yolo_presence(folder, name):
    """yolo_capture_loop hook — an identified 攝影機 1 track that is in the current frame. Never raises."""
    try:
        if not (cfg.DOOR_SHADOW and _started[0]):
            return
        now = time.time()
        if now - _yolo_presence.get(folder, 0) >= cfg.SHADOW_PRESENCE_EVERY:
            _yolo_presence[folder] = now
            dl.on_presence('yolo', now, folder, name)
    except Exception as e:
        log_error("door_shadow:yolo", f"⚠️ DOOR SHADOW | yolo presence hook: {type(e).__name__}: {e}")


def _reader_loop():
    try:
        t0 = time.time()
        _reader.load()
        dl.log("INFO", "-", f"shadow reader: face model loaded in {time.time() - t0:.1f}s "
                            f"(threads {cfg.SHADOW_ORT_THREADS})")
    except Exception as e:
        dl.log("ERROR", "-", f"shadow reader: face model failed to load ({type(e).__name__}: {e}) "
                             f"— tracking only, no face reads")
        log_error("door_shadow:load", f"⚠️ DOOR SHADOW | face model failed: {type(e).__name__}: {e}", interval=0)
    last_expire = time.time()
    while runtime.running:
        _pending_evt.wait(timeout=1.0)
        _pending_evt.clear()
        with _pending_lock:
            items = list(_pending.items())
            _pending.clear()
            stills = dict(_still)
            _still.clear()
        for cam, (ts, img, boxes, hi) in items:
            try:
                if hi is None:
                    _reader.process(cam, ts, img, boxes)
                else:
                    _reader.process(cam, ts, img, boxes, hi)
            except Exception as e:
                log_error(f"door_shadow:read{cam}", f"⚠️ DOOR SHADOW | reader cam{cam}: {type(e).__name__}: {e}")
        ran = {cam: ts for cam, (ts, _, _, _) in items}
        for cam, ts in stills.items():
            if ts > ran.get(cam, 0.0):    # a still cycle older than this batch's YOLO run says nothing new
                try:
                    _reader.still(cam, ts)
                except Exception as e:
                    log_error(f"door_shadow:still{cam}", f"⚠️ DOOR SHADOW | still cam{cam}: {type(e).__name__}: {e}")
        now = time.time()
        if now - last_expire >= 2.0:
            last_expire = now
            try:
                _reader.expire(now)
            except Exception as e:
                log_error("door_shadow:expire", f"⚠️ DOOR SHADOW | expire: {type(e).__name__}: {e}")


def _save_debug(kind, now, frames):
    try:
        os.makedirs(DEBUG_DIR, exist_ok=True)
        tiles = []
        for c in _monitor.cams:
            f = frames.get(c)
            t = cv2.resize(f, (320, 240)) if f is not None else np.zeros((240, 320, 3), np.uint8)
            ref = _monitor.ref.get(c)
            r = (cv2.cvtColor(cv2.resize(ref.astype(np.uint8), (320, 240), interpolation=cv2.INTER_NEAREST),
                              cv2.COLOR_GRAY2BGR) if ref is not None else np.zeros((240, 320, 3), np.uint8))
            sc = _monitor.score.get(c)
            # cv2.putText cannot draw CJK (攝影機 → "???") → ASCII web tile number
            label = f"web cam {_TILE.get(c, c)} {_monitor.status.get(c)} {'-' if sc is None else f'{sc:.2f}'}"
            cv2.putText(t, label, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
            cv2.putText(r, "reference", (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
            tiles.append(np.hstack([t, r]))
        name = f"{datetime.fromtimestamp(now).strftime('%Y%m%d_%H%M%S')}_{kind}.jpg"
        path = os.path.join(DEBUG_DIR, name)
        cv2.imwrite(path, np.vstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 70])
        return name
    except Exception as e:
        log_error("door_shadow:debug", f"⚠️ DOOR SHADOW | snapshot failed: {type(e).__name__}: {e}")
        return "-"


def _save_guest_photo(name, jpg):
    """door_logic.photo_saver: GUEST photo → detection/guest_captures/<name>; returns the path for the log."""
    try:
        os.makedirs(GUEST_DIR, exist_ok=True)
        with open(os.path.join(GUEST_DIR, name), "wb") as f:
            f.write(jpg)
        return f"detection/guest_captures/{name}"
    except Exception as e:
        log_error("door_shadow:guest", f"⚠️ DOOR SHADOW | guest photo failed: {type(e).__name__}: {e}")
        return "-"


def _save_guests(data):
    """door_logic.guest_store: today's guests → detection/guests_today.json (written whole, then swapped in)."""
    tmp = GUEST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, GUEST_FILE)


def _load_guests():
    try:
        if os.path.isfile(GUEST_FILE):
            with open(GUEST_FILE, encoding="utf-8") as f:
                dl.load_guests(json.load(f))
    except Exception as e:
        log_error("door_shadow:guests", f"⚠️ DOOR SHADOW | guests file unreadable: {type(e).__name__}: {e}")


def _notify_guest(text, photo):
    """door_logic.notify_fn: Telegram (one retry — a ReadTimeout once lost a message, 10-31)."""
    from access_control.notifications import send_telegram_notification
    path = os.path.join(GUEST_DIR, os.path.basename(photo)) if photo else None
    send_telegram_notification(text, path if path and os.path.isfile(path) else None, retries=1)
    elog(f"👤 GUEST | Telegram: {text.splitlines()[0]}")


def _live_tracks(cam):
    """door_logic.live_tracks_fn: summaries of the reader's tracks still in view at cam."""
    return [summary(t) for t in list(_reader.trackers[cam].tracks.values())]


def _live_inside():
    """door_logic.live_inside_fn: who the LIVE system has inside (a member there makes a stranger a 訪客)."""
    from access_control import state as st
    with st.person_state_lock:
        return [ff for ff, m in st.person_state.items() if m.get("inside")]


def _purge_debug():
    for folder, days in ((DEBUG_DIR, cfg.DOOR_DEBUG_KEEP_DAYS), (GUEST_DIR, cfg.GUEST_PHOTO_KEEP_DAYS)):
        cutoff = time.time() - days * 86400
        for p in glob.glob(os.path.join(folder, "*.jpg")):
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except OSError:
                pass


def _forward(kind, cams, info, now, snap):
    """Door-monitor event → door_logic and the live door gate (access_control/door_gate.py). 'stuck' ends the
    opening too: the monitor now counts the door as shut, so door_logic must as well (until 2026-10-31 it kept
    the door 'open' until the next real opening — 10-30 22:57 → 10-31 06:37 — and meanwhile no 攝影機 2/4
    sighting counted as inside)."""
    if kind in ('open', 'close'):
        dl.on_door(kind == 'open', now, f"| {info} | {snap}")
        door_gate.on_door(kind == 'open', now, dl.snapshot()['episode'])
        return
    dl.log("DOORREF", "+".join(WEB.get(c, str(c)) for c in cams), f"{kind}: {info} | {snap}", now)
    if kind == 'stuck':
        dl.on_door(False, now, f"| assumed closed: open {cfg.DOOR_STUCK_OPEN_SEC}s with still views, "
                               f"references re-learned | {snap}")
        door_gate.on_door(False, now)


def _gate_heartbeat(now):
    """Door-monitor health → door_gate: the live gate trusts "no opening" only while references are learned and
    BOTH door cameras deliver frames (one camera out could hide an opening → the old rule decides)."""
    if _monitor.state not in ('open', 'closed'):
        door_gate.heartbeat(now, False, "door references not learned yet")
        return
    missing = [c for c in _monitor.cams if _monitor.status[c] == 'nodata']
    door_gate.heartbeat(now, not missing,
                        "no frames from " + ", ".join(WEB.get(c, str(c)) for c in missing) if missing else "")


def _door_loop():
    period = 1.0 / cfg.DOOR_SAMPLE_HZ
    last_tick = last_purge = last_score = 0.0
    seen = {}            # cam -> (id(frame), time it last changed) — frozen frame = no data
    while runtime.running:
        t0 = time.time()
        try:
            frames, masks = {}, {}
            with events.event_capture_lock:
                raw = {c: events.latest_raw_frames.get(c) for c in _monitor.cams}
            for c, f in raw.items():
                if f is None or not capture.surv_online.get(c):
                    frames[c] = None
                    continue
                fid = id(f)
                if seen.get(c, (None, 0))[0] != fid:
                    seen[c] = (fid, t0)
                frames[c] = f if t0 - seen[c][1] <= 2.0 else None
                lb = _last_boxes.get(c)
                masks[c] = box_mask(lb[1], lb[2], lb[3]) if lb else None
            for kind, cams, info in _monitor.step(t0, frames, masks):
                _forward(kind, cams, info, t0, _save_debug(kind, t0, frames))
            _gate_heartbeat(t0)
            if t0 - last_score >= 300:
                last_score = t0
                dl.log("DOORSCORE", "-", f"state {_monitor.state} | {_monitor.describe()}", t0)
        except Exception as e:
            log_error("door_shadow:door", f"⚠️ DOOR SHADOW | door monitor: {type(e).__name__}: {e}")
        if t0 - last_tick >= 1.0:
            last_tick = t0
            dl.tick(t0)
        if t0 - last_purge >= 3600:
            last_purge = t0
            _purge_debug()
        time.sleep(max(0.0, period - (time.time() - t0)))


def start():
    """Start the shadow threads (app.init_system). Idempotent; does nothing when DOOR_SHADOW is False.
    Never raises: it runs inside init_system's try, and a shadow problem must not stop the real system."""
    try:
        if not cfg.DOOR_SHADOW or _started[0]:
            return False
        _started[0] = True
        dl.photo_saver, dl.notify_fn, dl.guest_store = _save_guest_photo, _notify_guest, _save_guests
        dl.live_tracks_fn, dl.live_inside_fn = _live_tracks, _live_inside
        dl.display_name_fn = rules.display_name if dl.cfg.SHOW_DISPLAY_NAMES else None
        _load_guests()
        threading.Thread(target=_reader_loop, name="door_shadow_reader", daemon=True).start()
        threading.Thread(target=_door_loop, name="door_shadow_door", daemon=True).start()
        dl.log("INFO", "-", f"door shadow started (log-only) — door cams {[WEB[c] for c in cfg.DOOR_CAMS]}, "
                            f"match ≥{cfg.DOOR_NCC_MATCH} mismatch ≤{cfg.DOOR_NCC_MISMATCH}, "
                            f"read every {cfg.SHADOW_READ_INTERVAL}s, near door = face ≥{cfg.SHADOW_NEAR_FACE_W}px "
                            f"+ frontal ≤{dl.cfg.SHADOW_CAM2_MAX_YAW}°, 攝影機3 frontal ≤{dl.cfg.SHADOW_CAM3_MAX_YAW}°, "
                            f"count {[WEB[c] for c in cfg.SHADOW_COUNT_CAMS]}, 攝影機5 "
                            f"{'read' if cfg.SHADOW_CAM5_READ else 'off'}"
                            f"{' + inside evidence' if dl.cfg.SHADOW_CAM5_INSIDE else ' (log-only)'}")
        try:        # 2026-12-04: ENTER A / B also ENTER the live system (LIVE_SHADOW_ENTER); restart restore
            from access_control import state as live_state, state_machine as live_sm
            dl.enter_fn = live_sm.note_shadow_enter
            if live_state.restored_folders:
                dl.restore_inside(list(live_state.restored_folders))
        except Exception as e:
            log_error("door_shadow:live_hooks", f"⚠️ DOOR SHADOW | live hooks failed: {type(e).__name__}: {e}",
                      interval=0)
        dprint("🧪 DOOR SHADOW: started (log-only) → detection/door_shadow_log.txt")
        return True
    except Exception as e:
        log_error("door_shadow:start", f"⚠️ DOOR SHADOW | start failed: {type(e).__name__}: {e}", interval=0)
        return False
