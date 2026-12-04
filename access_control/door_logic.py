"""🧪 Door-logic shadow decider (2026-10-30) — LOG-ONLY.

The ENTER/EXIT rules agreed with the user for the door layout (AGENTS.md §11 "Door shadow"):
  攝影機 3 = logical 2, on the door leaf, looks OUT at the corridor  → first read of people coming in
  攝影機 2 = logical 1, on the door leaf, looks IN at the lab         → faces of people going out
  攝影機 4 = logical 3, inside, faces the door                         → confirms + counts
  攝影機 1 = 'yolo', desk overview                                     → still inside
  攝影機 5 = logical 4, high in the recess left of the door, whole room → still inside (2026-11-14;
             tracked and read always, used only with SHADOW_CAM5_INSIDE — else READ lines say "log-only")

It never touches person_state / room_occupants / the DB / Telegram. Every decision goes to
detection/door_shadow_log.txt so it can be compared with the live decisions (system_events.log)
and with the team's own record before anything is enforced (door_shadow_report.py).

Core principle — THE CLOSED DOOR SEPARATES INSIDE FROM OUTSIDE. Once the door has been shut for
SHADOW_SETTLE_SEC, 攝影機 2 and 攝影機 4 can only see people inside; 攝影機 1 (desk) is always inside.
While the door is open 攝影機 4 can look through the doorway at someone standing outside, and the
two door-leaf cameras are turned away, so sightings during an opening prove nothing by themselves.

Rules (numbers in access_control/config.py, SHADOW_*):
  ENTER A   攝影機 3 read of X, then 攝影機 4 read of X within SHADOW_ENTER_SEQ_SEC
  ENTER B   攝影機 4 frontal, clear read of X during a door opening (open … closed + grace), by a
            攝影機 4 track that started during that opening (not someone already standing in view)
            → if the door is already shut: ENTER at once (X is inside).
            → if the door is still open: PENDING, confirmed by a sign that X is inside —
              the same 攝影機 4 track grew (walked in), or any inside sighting of X after the door
              closed; no such sign SHADOW_PENDING_AFTER_CLOSE_SEC after it closed → NOENTER
              (talked at the open door / looked in and left).
  CORRECT   攝影機 1 read of X while X is outside → X inside, silently (would not notify).
            Also a 攝影機 2 read with the door shut (user OK 2026-10-31): 攝影機 2 hangs on the inside of
            the door leaf, so with the door shut it sees only the room. That track's own later sightings
            are not "evidence", so a wrong match is closed silently by EXIT T. Only a frontal face
            (|yaw|, |pitch| ≤ SHADOW_CAM2_MAX_*, 2026-11-01); a side-on one is logged once per track as HINT.
  EXIT D    攝影機 2 read of X near the door (face ≥ SHADOW_NEAR_FACE_W px AND looking at the camera,
            |yaw|, |pitch| ≤ SHADOW_CAM2_MAX_* — user rule 2026-10-31), the door opens within
            SHADOW_EXIT_DOOR_WINDOW_SEC, and no inside sighting of X in SHADOW_EXIT_CONFIRM_SEC after
            the door closed (攝影機 1 also counts while it is still open). Sightings during the opening
            do not cancel (X may turn round in the doorway).
            攝影機 3 check (2026-11-03): someone who just went out is right outside when the door shuts,
            so 攝影機 3 sees a person from SHADOW_CAM3_OUT_PRE_SEC before to SHADOW_CAM3_OUT_POST_SEC after
            the shut; after an ENTER the corridor is empty. The EXIT line says yes / no / not checked (no
            攝影機 3 frame after the shut, or the door still open). SHADOW_EXIT_NEEDS_CAM3 = True turns a
            "no" into CANCEL (X stays inside; EXIT T if really gone); False = log only.
  EXIT O    (2026-12-03, SHADOW_EXIT_CAM3_READ) a frontal 攝影機 3 read of X — X is outside now — while the door is
            shut, X is inside for the shadow, and a door opening started after X's last inside-proving sighting
            (X went out through it without the near-door 攝影機 2 read EXIT D needs). No such opening → HINT only.
            RESET (not an EXIT): 重置 on the web (room_reset, SHADOW_FOLLOW_ROOM_RESET).
  EXIT T    no inside sighting of X for SHADOW_TIMEOUT_MIN minutes
  EXIT N    SHADOW_NIGHT_CLOSE (03:00) closes everyone still inside (silent)
  攝影機 3 alone or 攝影機 2 alone never ENTERs anyone (a 攝影機 2 CORRECT is silent, never an ENTER).
  攝影機 5 (SHADOW_CAM5_INSIDE): an inside camera like 攝影機 2 — with the door shut its sightings are inside
  evidence (EXIT T, pending ENTER, EXIT D cancel), a frontal read of someone outside is a silent CORRECT
  (|yaw|, |pitch| ≤ SHADOW_CAM5_MAX_*), its clear stranger faces count for guests; never an ENTER of its own.
  攝影機 3 counts a read only when the person looks at it (|yaw|, |pitch| ≤ SHADOW_CAM3_MAX_*, user rule
  2026-10-31): a side-on read is logged as READ … "side — ignored" and used for nothing.
  攝影機 2: anyone who is not close AND frontal is only tracked and counted — their reads are inside
  evidence (cancel an EXIT D, keep EXIT T away), never the start of an exit.
COUNT lines (door_vision, SHADOW_COUNT_CAMS): how many people a camera has in view and where, written
when the number changes (stable for SHADOW_COUNT_STABLE_SEC) and as a heartbeat. Log-only, no rule uses it.
Every ENTER/EXIT/CORRECT line says whether it would send a notification (notify yes/no).
Each door opening also gets an EPISODE line: who was outside at the door (攝影機 3), who was near
it inside (攝影機 2), how many people 攝影機 4 saw coming in / going out (member, unknown face, no
face) — groundwork for the "person" (companion) feature.
Guests (2026-11-05, SHADOW_GUEST_*) — the one part of the shadow that acts: Telegram + the web 今日訪客 list.
It never touches person_state / room_occupants / the DB. Right after an EPISODE line, the 攝影機 4 "in" tracks
whose clear faces were never close to any member are people ("person-N", numbered per day, same face = same
person, also across openings). Each entry is a visit: 訪客 when a member came in with them or is inside,
陌生人 otherwise (Telegram at once; 訪客 only outside SHADOW_GUEST_QUIET_HOURS), with a photo. Exit time:
a door opening with someone outside afterwards and a stranger leaving (near 攝影機 2 or walking out at
攝影機 4); else no stranger face inside for SHADOW_TIMEOUT_MIN (estimate); else the night close.
Lines: GUEST, GUESTOUT, GUESTBACK (seen inside again after an 'out'), GUESTHINT.

All entry points swallow their own exceptions: a bug here must never reach a detection loop.
"""
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler

import numpy as np

from . import config as cfg

LOG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "detection", "door_shadow_log.txt")

_logger = logging.getLogger("aquaponics_door_shadow")
_logger.setLevel(logging.DEBUG)
_logger.propagate = False
if not _logger.handlers:
    _fh = TimedRotatingFileHandler(LOG_FILE, encoding="utf-8", when="midnight",
                                   backupCount=cfg.SHADOW_LOG_KEEP_DAYS, utc=False)
    _fh.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_fh)

WEB = {'yolo': '攝影機1', 1: '攝影機2', 2: '攝影機3', 3: '攝影機4', 4: '攝影機5'}
CAM_OUT, CAM_IN_DOOR, CAM_ROOM, CAM_DESK = 2, 1, 3, 'yolo'   # logical ids by role
CAM_TOP = 4                                                  # 攝影機 5: high corner, whole room (SHADOW_CAM5_INSIDE)
INSIDE_CAMS = (CAM_IN_DOOR, CAM_ROOM, CAM_DESK, CAM_TOP)

_lock = threading.RLock()
_people = {}           # face_folder -> person dict (see _person)
_door = {'open': False, 'opened_at': 0.0, 'closed_at': 0.0, 'episode': 0}
_episodes = {}         # n -> episode dict
_tracks_ended = deque(maxlen=400)   # (cam, summary) of finished vision tracks, for EPISODE lines
_counts = {}           # cam -> people in view (COUNT lines, for the STATE line only)
_cam3_frames = deque(maxlen=200)    # ts of every 攝影機 3 frame the reader processed (EXIT D 攝影機 3 check)
_cam3_seen = deque(maxlen=600)      # (ts, tid, ident) of each person in those frames
_night_done = [None]   # date string of the last night close
_last_state_log = [0.0]
# Guests (see the guests section): 'people' = face groups (id, emb sum, faces, first_ts, photo, notified_at),
# 'visits' = one row per entry for the web list (in / out time, 訪客 or 陌生人, who with, photo).
_guests = {'day': None, 'people': [], 'visits': [], 'dirty': False, 'stored': 0.0, 'hint': 0.0}

# Optional sink for tests (list of (kind, who, detail)); None in production.
test_sink = None
# Guest hooks, set by door_vision.start() (None = feature off for that part; tests set stubs):
photo_saver = None      # fn(filename, jpeg bytes) → saved path or "-"
notify_fn = None        # fn(text, photo path or None) → Telegram (SHADOW_GUEST_NOTIFY)
live_tracks_fn = None   # fn(cam) → summaries of that camera's tracks still alive
live_inside_fn = None   # fn() → face folders the LIVE system has inside (person_state)
guest_store = None      # fn(dict) → persist today's guests (door_vision: detection/guests_today.json)
display_name_fn = None  # fn(face folder) → name for people (std2 → TT) in the guest Telegram / web list; None = folder
enter_fn = None         # fn(face folder, rule, ts, detail) after an ENTER A / B (2026-12-04: the live system ENTERs too,
                        # LIVE_SHADOW_ENTER); called under _lock → it must only queue


def _fmt(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "-"


def _dn(folder):
    """Name for people (Telegram, web); log lines keep the face folder."""
    try:
        return display_name_fn(folder) if display_name_fn is not None else folder
    except Exception:
        return folder


def log(kind, who, detail, ts=None):
    """One line: <date time> | KIND | who | detail  (KIND is a fixed word, easy to grep/parse)."""
    stamp = datetime.fromtimestamp(ts if ts else time.time()).strftime("%Y-%m-%d %H:%M:%S")
    _logger.debug(f"{stamp} | {kind} | {who} | {detail}")
    if test_sink is not None:
        test_sink.append((kind, who, detail))


def _person(folder, name=None):
    p = _people.get(folder)
    if p is None:
        p = _people[folder] = {
            'name': name or folder, 'inside': False, 'entered_at': 0.0, 'rule': None,
            'last_any': 0.0,          # last INSIDE sighting (EXIT T)
            'last_in': 0.0,           # last inside-PROVING sighting (door shut; EXIT O) — last_any also counts 攝影機 2/4 reads
                                      #   while the door is open, which prove nothing about which side they are on
            'last_read': {},          # cam -> (ts, conf) of the last accepted read
            'cand': None,             # EXIT D candidate
            'pending': None,          # ENTER waiting for a sign of being inside
            'near_door': None,        # (ts, conf) of the last near-door 攝影機 2 read
            'evidence': 0,            # inside sightings since the last ENTER/CORRECT
            'correct_src': None,      # (cam, track) of the 攝影機 2 read behind a CORRECT (see _saw_inside)
            'side_hint': None,        # (cam, track) last logged as a side-on 攝影機 2 read (no CORRECT)
            'any_read': {},           # cam -> ts of the last accepted read, any pose (guests: who came along)
            'exited_at': 0.0,         # last shadow EXIT (guests: a member who left is no longer "inside")
        }
    elif name:
        p['name'] = name
    return p


def _episode_active(now):
    """Door open now, or closed less than SHADOW_EPISODE_GRACE_SEC ago."""
    if _door['open']:
        return True
    return _door['closed_at'] > 0 and now - _door['closed_at'] <= cfg.SHADOW_EPISODE_GRACE_SEC


def _inside_ev(cam, ts):
    """Does a sighting by cam at ts prove the person is INSIDE? (see the core principle above)"""
    if cam == CAM_DESK:
        return True
    if cam in (CAM_IN_DOOR, CAM_ROOM) or (cam == CAM_TOP and cfg.SHADOW_CAM5_INSIDE):
        return (not _door['open']) and ts >= _door['closed_at'] + cfg.SHADOW_SETTLE_SEC
    return False


def _frontal(yaw, pitch, max_yaw, max_pitch):
    """Face looking at the camera? No pose = can't tell = no."""
    return yaw is not None and pitch is not None and abs(yaw) <= max_yaw and abs(pitch) <= max_pitch


def cam3_frontal(yaw, pitch):
    """攝影機 3 read usable? Only a face looking at the camera counts."""
    return _frontal(yaw, pitch, cfg.SHADOW_CAM3_MAX_YAW, cfg.SHADOW_CAM3_MAX_PITCH)


def cam2_frontal(yaw, pitch):
    """攝影機 2 close read may start an exit check only if the face looks at the camera."""
    return _frontal(yaw, pitch, cfg.SHADOW_CAM2_MAX_YAW, cfg.SHADOW_CAM2_MAX_PITCH)


def _note_decision(text, now):
    ep = _episodes.get(_door['episode'])
    if ep is not None and (_door['open'] or now - _door['closed_at'] <= cfg.SHADOW_EPISODE_SUMMARY_SEC):
        ep['decisions'].append(text)


def _enter(folder, p, rule, now, detail, src=None):
    """rule A/B = a real ENTER (would notify); CORRECT = silent state fix. src = (cam, track) of a
    攝影機 2 read that made the CORRECT: that track's own later sightings are not "evidence" (EXIT T)."""
    p.update(inside=True, entered_at=now, rule=rule, cand=None, pending=None, evidence=0,
             correct_src=src if rule == "CORRECT" else None)
    kind = "CORRECT" if rule == "CORRECT" else "ENTER"
    notify = "no (silent fix)" if rule == "CORRECT" else "yes"
    log(kind, folder, f"rule {rule}: {detail} | notify {notify}", now)
    _note_decision(f"{kind} {folder} ({rule})", now)
    if rule in ("A", "B") and enter_fn is not None:
        try:
            enter_fn(folder, rule, now, detail)
        except Exception as e:
            _log_error(f"enter_fn: {type(e).__name__}: {e}")


def _exit(folder, p, rule, now, detail, notify):
    stay = now - p['entered_at'] if p['entered_at'] else 0
    p.update(inside=False, entered_at=0.0, cand=None, near_door=None, exited_at=now)
    log("EXIT", folder, f"rule {rule}: {detail} (stayed {stay / 60:.0f} min) | notify {notify}", now)
    _note_decision(f"EXIT {folder} ({rule})", now)


def _saw_inside(folder, p, cam, ts, how, src=None):
    """An inside-proving sighting of X: refresh EXIT T, confirm a pending ENTER, cancel an EXIT D.
    src = (cam, track): the 攝影機 2 track that made a CORRECT keeps naming X every frame, which proves
    nothing new if that one match was wrong → it does not count as evidence."""
    if p['inside'] and (p.get('correct_src') is None or src != p['correct_src']):
        p['evidence'] += 1
    p['last_any'] = max(p['last_any'], ts)
    p['last_in'] = max(p['last_in'], ts)
    pd = p['pending']
    if pd and not p['inside']:
        _enter(folder, p, pd['rule'], ts, f"{pd['why']} · read {_fmt(pd['read_ts'])}, confirmed {_fmt(ts)}: {how}")
        return
    cand = p['cand']
    if cand and p['inside']:
        after_close = _door['closed_at'] >= cand['door_ts'] and not _door['open']
        if (cam == CAM_DESK and ts > cand['door_ts'] + cfg.SHADOW_ORDER_TOLERANCE_SEC) or after_close:
            p['cand'] = None
            log("CANCEL", folder, f"EXIT candidate (door #{cand['episode']}) cancelled — {how} at {_fmt(ts)}", ts)


# ── inputs ─────────────────────────────────────────────────────────────────────

def on_read(cam, ts, folder, name, accepted, conf=0.0, face_w=0, yaw=None, pitch=None,
            near=False, track=None, detail="", area=None, track_first_ts=None):
    """One accepted face read by the shadow reader (cams 1-3) or a fresh 攝影機 1 recognition ('yolo').
    area / track_first_ts describe the reader's own track (攝影機 4 ENTER needs them)."""
    try:
        with _lock:
            if accepted and folder:
                _on_read(cam, ts, folder, name, conf, face_w, yaw, pitch, near, track, detail,
                         area, track_first_ts)
    except Exception as e:   # never let the shadow break a detection loop
        _log_error(f"on_read: {type(e).__name__}: {e}")


def _on_read(cam, ts, folder, name, conf, face_w, yaw, pitch, near, track, detail, area, track_first_ts):
    pose = f" yaw {yaw:+.0f} pitch {pitch:+.0f}" if yaw is not None and pitch is not None else ""
    where = f"{WEB.get(cam, cam)}" + (f" t{track}" if track is not None else "")
    if cam == CAM_TOP and not cfg.SHADOW_CAM5_INSIDE:
        # 攝影機 5 log-only: the READ line only — no person entry, no state change of any kind
        p0 = _people.get(folder)
        log("READ", folder, f"{where} conf {conf:.2f} face {face_w:.0f}px{pose}{(' ' + detail) if detail else ''}"
                            f" | inside={p0['inside'] if p0 else False}{' door-open' if _door['open'] else ''}"
                            f" | log-only (SHADOW_CAM5_INSIDE=False)", ts)
        return
    p = _person(folder, name)
    p['any_read'][cam] = max(p['any_read'].get(cam, 0.0), ts)
    side = cam == CAM_OUT and not cam3_frontal(yaw, pitch)
    log("READ", folder, f"{where} conf {conf:.2f} face {face_w:.0f}px{pose}{' near' if near else ''}"
                        f"{(' ' + detail) if detail else ''} | inside={p['inside']}"
                        f"{' door-open' if _door['open'] else ''}"
                        f"{' | side — ignored (攝影機3 counts frontal faces only)' if side else ''}", ts)
    if side:
        return
    prev_cam3 = p['last_read'].get(CAM_OUT)
    prev_cam4 = p['last_read'].get(CAM_ROOM)
    p['last_read'][cam] = (ts, conf)
    if cam == CAM_IN_DOOR and near and p['inside']:
        p['near_door'] = (ts, conf)
        if _door['open'] and ts - _door['opened_at'] <= cfg.SHADOW_ORDER_TOLERANCE_SEC and not p['cand']:
            _make_candidate(folder, p, ts, conf, ts)      # read arrived just after the door moved

    if _inside_ev(cam, ts):
        _saw_inside(folder, p, cam, ts, f"{WEB[cam]} read", src=(cam, track))
        if not p['inside']:                              # still outside after _saw_inside → no pending
            if cam == CAM_DESK:
                _enter(folder, p, "CORRECT", ts, f"攝影機1 read ({conf:.2f}) while outside")
            elif cam == CAM_ROOM:
                _try_enter(folder, p, ts, conf, face_w, yaw, pitch, pose, track, area, track_first_ts,
                           prev_cam3, door_shut=True)
            elif cam == CAM_TOP:
                # 攝影機 5 sees only the room (inside, door shut) → X is inside; silent like 攝影機 2, and only for a
                # face looking at it: it looks down, so steep / side-on faces match the wrong member too easily
                if not _frontal(yaw, pitch, cfg.SHADOW_CAM5_MAX_YAW, cfg.SHADOW_CAM5_MAX_PITCH):
                    if p['side_hint'] != (cam, track):       # once per track, not every read
                        p['side_hint'] = (cam, track)
                        log("HINT", folder, f"{where} side-on / steep read ({conf:.2f}{pose}) while outside — "
                                            f"no CORRECT (攝影機5 corrects on frontal faces only)", ts)
                    return
                _enter(folder, p, "CORRECT", ts, f"攝影機5 read ({conf:.2f}) while outside, door shut",
                       src=(cam, track) if track is not None else None)
            else:
                # 攝影機 2 hangs on the inside of the door leaf: with the door shut it sees only the room
                # (core principle) → X is inside; silent, like 攝影機 1 (user OK 2026-10-31). Needed after a
                # restart: on 10-31 16:52 the shadow missed the user's exit because it never knew they were in.
                # Frontal faces only (SHADOW_CAM2_MAX_*): on 11-01 12:43:28 a side-on read (yaw −56, 51 px)
                # made a CORRECT, and side faces match the wrong member too easily.
                if not cam2_frontal(yaw, pitch):
                    if p['side_hint'] != (cam, track):       # once per track, not every read
                        p['side_hint'] = (cam, track)
                        log("HINT", folder, f"{where} side-on read ({conf:.2f}{pose}) while outside — "
                                            f"no CORRECT (攝影機2 corrects on frontal faces only)", ts)
                    return
                _enter(folder, p, "CORRECT", ts, f"攝影機2 read ({conf:.2f}) while outside, door shut",
                       src=(cam, track) if track is not None else None)
                if near:                                 # this read may already be the near-door one
                    p['near_door'] = (ts, conf)
        return

    # not inside-proving: 攝影機 3 (outside), or 攝影機 2 / 4 while the door is open
    if cam in INSIDE_CAMS:
        p['last_any'] = max(p['last_any'], ts) if p['inside'] else p['last_any']
    if p['inside']:
        if cam == CAM_OUT and not _door['open']:
            _cam3_read_inside(folder, p, ts, conf, face_w, pose, track)
        return
    if cam == CAM_ROOM:
        _try_enter(folder, p, ts, conf, face_w, yaw, pitch, pose, track, area, track_first_ts,
                   prev_cam3, door_shut=False)
    elif cam == CAM_OUT and not p['pending']:
        # 攝影機 4 read a moment before this 攝影機 3 read (different threads) still makes rule A
        if prev_cam4 and 0 <= ts - prev_cam4[0] <= cfg.SHADOW_ORDER_TOLERANCE_SEC:
            p['pending'] = {'rule': "A", 'read_ts': prev_cam4[0], 'tid': None, 'area': None,
                            'why': f"攝影機3 {_fmt(ts)} ({conf:.2f}) ~ 攝影機4 {_fmt(prev_cam4[0])} "
                                   f"({prev_cam4[1]:.2f}) (order tolerance)"}
            log("PENDING", folder, f"rule A (order tolerance) — waiting for a sign they are inside", ts)


def _cam3_read_inside(folder, p, ts, conf, face_w, pose, track):
    """A frontal 攝影機 3 read (it looks OUT at the corridor) of someone the shadow has inside, door shut.
    EXIT O (SHADOW_EXIT_CAM3_READ, 2026-12-03): they are outside now, so they left through a door opening that
    started after their last inside-proving sighting (no frontal near-door 攝影機 2 read → no EXIT D; before this they
    stayed "inside" until EXIT T, 60 min). Needs that opening: without one since they were last seen inside, the read is
    a wrong match (or they used the classroom door) → HINT only. The frame must be from after the monitor's "shut"
    (a frame taken while the leaf was still turning is read later by the reader thread)."""
    since = max(p['last_in'], p['entered_at'])
    opened, n = _door['opened_at'], _door['episode']
    head = (f"攝影機3{f' t{track}' if track is not None else ''} read {conf:.2f} face {face_w:.0f}px{pose} "
            f"at {_fmt(ts)}, door shut")
    if n > 0 and opened > since and ts >= _door['closed_at']:
        why = (f"{head} · last seen inside {_fmt(since)}, door #{n} opened {_fmt(opened)} → shut "
               f"{_fmt(_door['closed_at'])} after it → went out through it")
        if cfg.SHADOW_EXIT_CAM3_READ:
            _exit(folder, p, "O", ts, why, "yes")
            return
        log("HINT", folder, f"攝影機3 (outside) read while inside and the door is shut — missed EXIT? | "
                            f"would EXIT O (SHADOW_EXIT_CAM3_READ off): {why}", ts)
        return
    reason = (f"no door opening since they were last seen inside {_fmt(since)} (wrong match / classroom door?)"
              if not (n > 0 and opened > since) else f"frame from before the door counted as shut {_fmt(_door['closed_at'])}")
    log("HINT", folder, f"攝影機3 (outside) read while inside and the door is shut — missed EXIT? | no EXIT O: {reason}",
        ts)


def _try_enter(folder, p, ts, conf, face_w, yaw, pitch, pose, track, area, track_first_ts, prev_cam3, door_shut):
    """攝影機 4 read of someone outside → rule A / B → ENTER now (door shut) or PENDING (door open)."""
    rule = why = None
    if prev_cam3 and -cfg.SHADOW_ORDER_TOLERANCE_SEC <= ts - prev_cam3[0] <= cfg.SHADOW_ENTER_SEQ_SEC:
        rule, why = "A", f"攝影機3 {_fmt(prev_cam3[0])} ({prev_cam3[1]:.2f}) → 攝影機4 {_fmt(ts)} ({conf:.2f})"
    else:
        frontal = (yaw is not None and pitch is not None and abs(yaw) <= cfg.SHADOW_FRONTAL_MAX_YAW
                   and abs(pitch) <= cfg.SHADOW_FRONTAL_MAX_PITCH and face_w >= cfg.SHADOW_FRONTAL_MIN_FACE)
        new_track = (track_first_ts is None or (_door['episode'] > 0
                     and track_first_ts >= _door['opened_at'] - cfg.SHADOW_ORDER_TOLERANCE_SEC))
        if _episode_active(ts) and frontal and new_track:
            rule, why = "B", f"攝影機4 {_fmt(ts)} ({conf:.2f}, face {face_w:.0f}px{pose}) door #{_door['episode']}"
        elif _episode_active(ts):
            reason = "not frontal/clear" if not frontal else "was already in 攝影機4 view before the door opened"
            log("HINT", folder, f"攝影機4 read during door #{_door['episode']}: {reason} "
                                f"(face {face_w:.0f}px{pose}) — no ENTER B", ts)
        else:
            log("HINT", folder, "攝影機4 read, no door opening and no 攝影機3 read before — no ENTER "
                                "(inside but never ENTERed? door opening missed?)", ts)
    if not rule:
        return
    if door_shut:
        _enter(folder, p, rule, ts, f"{why} · door already shut → inside")
    elif not p['pending']:
        p['pending'] = {'rule': rule, 'read_ts': ts, 'tid': track, 'area': area, 'why': why}
        log("PENDING", folder, f"rule {rule}: {why} — door open, waiting for a sign they are inside", ts)


def on_track_seen(cam, ts, tid, area, ident):
    """Every shadow-reader frame, for each current track of 攝影機 2 / 攝影機 4 (inside cameras):
    confirms a pending ENTER when its 攝影機 4 track walked in (box grew) or is still in view once
    the door is shut; an identified track seen inside also cancels EXIT D / refreshes EXIT T."""
    try:
        with _lock:
            for folder, p in _people.items():
                pd = p['pending']
                if pd and not p['inside'] and cam == CAM_ROOM and pd['tid'] == tid:
                    if pd['area'] and area >= pd['area'] * cfg.SHADOW_ENTER_CONFIRM_GROWTH:
                        _enter(folder, p, pd['rule'], ts, f"{pd['why']} · read {_fmt(pd['read_ts'])}, confirmed "
                                                          f"{_fmt(ts)}: walked in (box ×{area / pd['area']:.2f})")
                        continue
                    if _inside_ev(cam, ts):
                        _saw_inside(folder, p, cam, ts, "still in 攝影機4 view after the door shut", src=(cam, tid))
                        continue
            if ident and ident in _people and _inside_ev(cam, ts):
                _saw_inside(ident, _people[ident], cam, ts, f"{WEB[cam]} track t{tid}", src=(cam, tid))
    except Exception as e:
        _log_error(f"on_track_seen: {type(e).__name__}: {e}")


def on_presence(cam, ts, folder, name=None):
    """攝影機 1: an identified track still in the current frame (no new read)."""
    try:
        with _lock:
            p = _people.get(folder)
            if p is not None and _inside_ev(cam, ts):
                _saw_inside(folder, p, cam, ts, f"{WEB.get(cam, cam)} still tracks them", src=(cam, None))
    except Exception as e:
        _log_error(f"on_presence: {type(e).__name__}: {e}")


def _make_candidate(folder, p, near_ts, conf, door_ts):
    p['cand'] = {'episode': _door['episode'], 'near_ts': near_ts, 'door_ts': door_ts}
    log("CAND", folder, f"EXIT candidate: 攝影機2 near-door read {_fmt(near_ts)} ({conf:.2f}) → "
                        f"door #{_door['episode']} opened {_fmt(door_ts)}", door_ts)


def on_door(is_open, ts, info=""):
    """Door monitor state change."""
    try:
        with _lock:
            if is_open and not _door['open']:
                _door['open'] = True
                _door['opened_at'] = ts
                _door['episode'] += 1
                n = _door['episode']
                _episodes[n] = {'opened_at': ts, 'closed_at': 0.0, 'decisions': [], 'done': False}
                for old in [k for k in _episodes if k < n - 50]:
                    del _episodes[old]
                log("DOOR", f"#{n}", f"open {info}", ts)
                for folder, p in _people.items():
                    nd = p['near_door']
                    if (p['inside'] and nd and 0 <= ts - nd[0] <= cfg.SHADOW_EXIT_DOOR_WINDOW_SEC
                            and not p['cand']):
                        _make_candidate(folder, p, nd[0], nd[1], ts)
            elif not is_open and _door['open']:
                _door['open'] = False
                _door['closed_at'] = ts
                n = _door['episode']
                if n in _episodes:
                    _episodes[n]['closed_at'] = ts
                log("DOOR", f"#{n}", f"close after {ts - _door['opened_at']:.1f}s {info}", ts)
    except Exception as e:
        _log_error(f"on_door: {type(e).__name__}: {e}")


def on_track_end(cam, summary):
    """A shadow-reader track finished (cams 1-3). summary: dict from door_vision.summary()."""
    try:
        with _lock:
            _tracks_ended.append((cam, summary))
        if summary.get('obs', 0) >= 2 or summary.get('faces'):
            reads = ", ".join(summary.get('reads', [])[-6:]) or "-"
            log("TRACK", f"{WEB.get(cam, cam)} t{summary['tid']}",
                f"{_fmt(summary['first_ts'])}→{_fmt(summary['last_ts'])} obs {summary['obs']} "
                f"dir {summary['direction']} area {summary['first_area']:.3f}→{summary['last_area']:.3f} "
                f"(max {summary['max_area']:.3f}) ident {summary.get('ident') or '-'} "
                f"faces {summary.get('faces', 0)}{' near' if summary.get('near') else ''} | reads: {reads}",
                summary['last_ts'])
    except Exception as e:
        _log_error(f"on_track_end: {type(e).__name__}: {e}")


def on_outside_frame(ts, tracks):
    """Every shadow-reader frame of 攝影機 3, also with nobody in view: tracks = [(tid, ident), ...] in
    this frame. Only for the EXIT D 攝影機 3 check (who is right outside when the door shuts)."""
    try:
        with _lock:
            _cam3_frames.append(ts)
            for tid, ident in tracks:
                _cam3_seen.append((ts, tid, ident))
    except Exception as e:
        _log_error(f"on_outside_frame: {type(e).__name__}: {e}")


def _outside_at_shut(shut):
    """EXIT D 攝影機 3 check: was a person right outside when the door shut (at `shut`, 0 = not shut)?
    → ("yes" | "no" | "unknown", reason). No 攝影機 3 frame after the shut = camera off → "unknown"."""
    if not shut:
        return "unknown", "door still open"
    lo, hi = shut - cfg.SHADOW_CAM3_OUT_PRE_SEC, shut + cfg.SHADOW_CAM3_OUT_POST_SEC
    hits = [s for s in _cam3_seen if lo <= s[0] <= hi]
    if hits:
        who = {f"t{tid}{' ' + ident if ident else ''}" for _, tid, ident in hits}
        return "yes", (f"someone outside ({', '.join(sorted(who))}, seen {hits[0][0] - shut:+.1f}.."
                       f"{hits[-1][0] - shut:+.1f}s around the shut)")
    n = sum(1 for ts in _cam3_frames if shut <= ts <= hi)
    if n:
        return "no", f"nobody outside ({n} 攝影機3 frame{'s' if n > 1 else ''} after the shut)"
    return "unknown", "no 攝影機3 frame after the shut"


def on_count(cam, ts, n, prev, where):
    """People in view of a counting camera (door_vision, SHADOW_COUNT_CAMS) changed, or a heartbeat.
    Log-only: kept for the STATE line, no rule reads it."""
    try:
        with _lock:
            _counts[cam] = n
        change = "same" if prev == n else ("first count" if prev is None else f"was {prev}")
        log("COUNT", WEB.get(cam, cam), f"{n} {'person' if n == 1 else 'people'} in view ({change})"
                                        f"{' | ' + where if where else ''}", ts)
    except Exception as e:
        _log_error(f"on_count: {type(e).__name__}: {e}")


# ── timer ──────────────────────────────────────────────────────────────────────

def tick(now=None):
    """Time-based rules; called about once a second by door_vision's door thread."""
    now = time.time() if now is None else now
    try:
        with _lock:
            _tick(now)
    except Exception as e:
        _log_error(f"tick: {type(e).__name__}: {e}")


def _tick(now):
    for folder, p in list(_people.items()):
        # PENDING ENTER that never showed a sign of being inside
        pd = p['pending']
        if pd and not p['inside']:
            shut_after = not _door['open'] and _door['closed_at'] >= pd['read_ts'] - cfg.SHADOW_ORDER_TOLERANCE_SEC
            if ((shut_after and now >= _door['closed_at'] + cfg.SHADOW_PENDING_AFTER_CLOSE_SEC)
                    or now - pd['read_ts'] >= cfg.SHADOW_PENDING_MAX_SEC):
                p['pending'] = None
                log("NOENTER", folder, f"rule {pd['rule']} read {_fmt(pd['read_ts'])} never confirmed — no sign "
                                       f"of them inside after the door shut (talked at the open door / looked in?)",
                    now)
                _note_decision(f"NOENTER {folder}", now)
        # EXIT D
        cand = p['cand']
        if p['inside'] and cand:
            shut = 0.0
            if _door['episode'] == cand['episode'] and _door['open']:
                ref = cand['door_ts'] + cfg.SHADOW_DOOR_OPEN_MAX_SEC      # door propped open: stop waiting
            else:
                shut = _episodes.get(cand['episode'], {}).get('closed_at', 0.0)
                ref = shut or cand['door_ts']
            if now >= ref + cfg.SHADOW_EXIT_CONFIRM_SEC:
                head = (f"攝影機2 near-door {_fmt(cand['near_ts'])} → door #{cand['episode']} "
                        f"{_fmt(cand['door_ts'])} → not seen inside for {cfg.SHADOW_EXIT_CONFIRM_SEC}s after it shut")
                out, why = _outside_at_shut(shut)
                if out == "no" and cfg.SHADOW_EXIT_NEEDS_CAM3:
                    p['cand'] = None
                    log("CANCEL", folder, f"EXIT candidate (door #{cand['episode']}) dropped — {head}, but 攝影機3 "
                                          f"check no: {why} → stays inside (EXIT T if really gone)", now)
                    _note_decision(f"NOEXIT {folder} (D: nobody outside)", now)
                else:
                    tag = {"yes": "yes", "no": "no — would block (SHADOW_EXIT_NEEDS_CAM3 off)",
                           "unknown": "not checked"}[out]
                    _exit(folder, p, "D", now, f"{head} · 攝影機3 check {tag}: {why}", "yes")
        # EXIT T
        t_ref = max(p['last_any'], p['entered_at'])
        if p['inside'] and now - t_ref >= cfg.SHADOW_TIMEOUT_MIN * 60:
            if cfg.SHADOW_T_NEEDS_DOOR and not (_door['episode'] > 0 and _door['opened_at'] > t_ref):
                if p.get('t_hold') != t_ref:       # one line per last sighting
                    p['t_hold'] = t_ref
                    log("HINT", folder, f"EXIT T held: {cfg.SHADOW_TIMEOUT_MIN} min unseen but no door opening since "
                                        f"{_fmt(t_ref)} → stays inside (SHADOW_T_NEEDS_DOOR)", now)
            else:
                phantom = p['rule'] == "CORRECT" and p['evidence'] == 0
                _exit(folder, p, "T", now, f"no inside sighting since {_fmt(t_ref)}",
                      "no (never seen again after the one read that put them inside — maybe a wrong match)"
                      if phantom else "yes")
    # EXIT N (once per night, silent)
    dt = datetime.fromtimestamp(now)
    today = dt.strftime("%Y-%m-%d")
    if dt.strftime("%H:%M") >= cfg.SHADOW_NIGHT_CLOSE and _night_done[0] != today and dt.hour < 12:
        _night_done[0] = today
        for folder, p in list(_people.items()):
            if p['inside']:
                _exit(folder, p, "N", now, f"night close {cfg.SHADOW_NIGHT_CLOSE}", "no (night close)")
        for v in _guests['visits']:
            if not v['out_ts']:
                _guest_out(v, v['last_seen'], "N", True, f"night close {cfg.SHADOW_NIGHT_CLOSE} (out time = last seen)",
                           now)
    # EPISODE summaries
    for n, ep in list(_episodes.items()):
        if ep['done']:
            continue
        if not ep['closed_at']:
            if now - ep['opened_at'] > cfg.SHADOW_DOOR_OPEN_MAX_SEC * 4:
                _summarize(n, ep, now, still_open=True)
            continue
        if now - ep['closed_at'] >= cfg.SHADOW_EPISODE_SUMMARY_SEC:
            _summarize(n, ep, now)
    if cfg.SHADOW_GUEST_LOG:
        _guests_tick(now)
    # STATE heartbeat
    if now - _last_state_log[0] >= cfg.SHADOW_STATE_LOG_SEC:
        _last_state_log[0] = now
        inside = sorted(f for f, p in _people.items() if p['inside'])
        in_view = ", ".join(f"{WEB.get(c, c)} {k}" for c, k in sorted(_counts.items(), key=lambda x: str(x[0])))
        log("STATE", "-", f"inside (shadow): {', '.join(inside) if inside else 'nobody'} | "
                          f"door {'OPEN' if _door['open'] else 'shut'} | episodes {_door['episode']}"
                          f"{' | in view: ' + in_view if in_view else ''}", now)


def _who(summaries):
    """'std002, unknown face ×2, no face ×1' for a list of track summaries."""
    names, unk, noface = [], 0, 0
    for s in summaries:
        if s.get('ident'):
            names.append(s['ident'])
        elif s.get('faces'):
            unk += 1
        else:
            noface += 1
    parts = sorted(set(names))
    if unk:
        parts.append(f"unknown face ×{unk}")
    if noface:
        parts.append(f"no face ×{noface}")
    return ", ".join(parts) if parts else "-"


def _summarize(n, ep, now, still_open=False):
    ep['done'] = True
    opened, closed = ep['opened_at'], ep['closed_at'] or now
    lo, hi = opened - 2, closed + cfg.SHADOW_EPISODE_GRACE_SEC
    ins, outs, others = [], [], []
    before_out, before_in, after_in = [], [], []
    tracks, live = list(_tracks_ended), set()
    if live_tracks_fn is not None:     # 攝影機 4 tracks still in view: only those that started at this opening
        try:
            done = {s['tid'] for c, s in tracks if c == CAM_ROOM}
            add = [s for s in live_tracks_fn(CAM_ROOM) if s['tid'] not in done and s['first_ts'] >= lo]
            tracks += [(CAM_ROOM, s) for s in add]
            live = {s['tid'] for s in add}
        except Exception as e:
            _log_error(f"live_tracks_fn: {type(e).__name__}: {e}")
    for cam, s in tracks:
        if cam == CAM_ROOM and s['last_ts'] >= lo and s['first_ts'] <= hi:
            d = 'still' if s['direction'] == 'out' and s['tid'] in live else s['direction']   # still in view: not gone
            {'in': ins, 'out': outs}.get(d, others).append(s)
        elif cam == CAM_OUT and opened - cfg.SHADOW_ENTER_SEQ_SEC <= s['last_ts'] <= opened + 3:
            before_out.append(s)
        elif cam == CAM_IN_DOOR and s.get('near') and \
                opened - cfg.SHADOW_EXIT_DOOR_WINDOW_SEC <= s['last_ts'] <= opened + 3:
            before_in.append(s)
        if cam == CAM_IN_DOOR and not s.get('ident') and lo <= s['first_ts'] <= hi and s['last_ts'] >= closed:
            after_in.append(s)      # started at this opening, still seen after the shut = came in (guests)
    exits = sum(1 for d in ep['decisions'] if d.startswith("EXIT"))
    out, why = _outside_at_shut(0.0 if still_open else ep['closed_at'])
    log("EPISODE", f"#{n}",
        f"open {_fmt(opened)} → {'still open' if still_open else 'shut ' + _fmt(closed)} "
        f"({closed - opened:.0f}s) | outside at door (攝影機3): {_who(before_out)} | "
        f"near door inside (攝影機2): {_who(before_in)} | 攝影機4 in: {len(ins)} [{_who(ins)}] | "
        f"攝影機4 out: {len(outs)} [{_who(outs)}] (EXIT decided {exits}) | 攝影機4 other: {len(others)} | "
        f"攝影機3 after shut: {out} ({why}) | "
        f"decisions: {'; '.join(ep['decisions']) if ep['decisions'] else '-'}", now)
    if cfg.SHADOW_GUEST_LOG:
        try:
            _guests_at_door(n, ep, now, ins, outs, before_in, out, after_in)
        except Exception as e:
            _log_error(f"guests: {type(e).__name__}: {e}")


# ── guests (2026-11-05) ────────────────────────────────────────────────────────
# User rules 2026-11-05: someone whose face is nobody in faces_db is a 訪客 (guest) when a member came in
# with them or a member is already inside, otherwise a 陌生人 (stranger) → Telegram at once. A 訪客 is
# notified only outside SHADOW_GUEST_QUIET_HOURS. The web lists today's visits with entry and exit time.
# Exit: at a door opening with someone outside afterwards (攝影機 3 check) and a stranger near 攝影機 2 or
# an unidentified 攝影機 4 track walking out; else no stranger face inside for SHADOW_TIMEOUT_MIN
# (time = last seen, marked as an estimate); else the night close.

def _max_at_once(tracks):
    """Most tracks alive at the same moment = the fewest different people they can be (a person whose
    track broke shows up as tracks one after another, never at the same time)."""
    ev = sorted([(s['first_ts'], 1) for s in tracks] + [(s['last_ts'], -1) for s in tracks],
                key=lambda e: (e[0], -e[1]))
    n = best = 0
    for _, d in ev:
        n += d
        best = max(best, n)
    return best


def _stranger_face(s):
    g = s.get('guest')
    return not s.get('ident') and g is not None and g['max_sim'] < cfg.SHADOW_GUEST_MAX_SIM


def _guest_day(now):
    """Numbering starts again each day; a visit still open from yesterday is kept (night close ends it)."""
    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    if _guests['day'] == day:
        return
    still = [v for v in _guests['visits'] if not v['out_ts']]
    _guests.update(day=day, visits=still, dirty=_guests['dirty'] or _guests['day'] is not None)
    if not still:
        _guests['people'] = []


def _match_person(emb):
    """Today's face group this face belongs to (similarity ≥ SHADOW_GUEST_SAME_SIM) → (person, sim)."""
    best, best_sim = None, -1.0
    for p in _guests['people']:
        sim = float(np.dot(p['emb'] / np.linalg.norm(p['emb']), emb))
        if sim > best_sim:
            best, best_sim = p, sim
    return (best, best_sim) if best_sim >= cfg.SHADOW_GUEST_SAME_SIM else (None, best_sim)


def _open_visit(pid):
    return next((v for v in _guests['visits'] if v['person'] == pid and not v['out_ts']), None)


def _guest_out(v, ts, how, est, detail, now):
    v.update(out_ts=ts, out_how=how, out_est=est, out_at=now)   # out_at = when decided (T/N: ts is an hour earlier)
    _guests['dirty'] = True
    log("GUESTOUT", f"person-{v['person']}", f"{v['label']} out {'≈' if est else ''}{_fmt(ts)} — rule {how}: "
                                             f"{detail} (in {_fmt(v['in_ts'])}, stayed {(ts - v['in_ts']) / 60:.0f} min)",
        now)


def _members_now(ep, ins, now):
    """(came in with, already inside) member folders for a door opening."""
    since = ep['opened_at'] - cfg.SHADOW_ENTER_SEQ_SEC
    came = {s['ident'] for s in ins if s.get('ident')}
    came |= {d.split()[1] for d in ep['decisions'] if d.startswith("ENTER ")}
    came |= {f for f, p in _people.items()
             if max(p['any_read'].get(CAM_OUT, 0.0), p['any_read'].get(CAM_ROOM, 0.0)) >= since}
    return sorted(came), sorted(_members_inside(now) - came)


def _members_inside(now):
    """Members counted as inside: shadow inside, seen inside / read at 攝影機 1/2 within
    SHADOW_GUEST_MEMBER_RECENT_MIN and not since a shadow EXIT, or inside in the live system."""
    recent = now - cfg.SHADOW_GUEST_MEMBER_RECENT_MIN * 60
    inside = set()
    for f, p in _people.items():
        seen = max(p['last_any'], p['any_read'].get(CAM_DESK, 0.0), p['any_read'].get(CAM_IN_DOOR, 0.0))
        if p['inside'] or (seen >= recent and seen > p['exited_at']):
            inside.add(f)
    if live_inside_fn is not None:
        try:
            inside |= set(live_inside_fn())
        except Exception as e:
            _log_error(f"live_inside_fn: {type(e).__name__}: {e}")
    return inside


def _guests_at_door(n, ep, now, ins, outs, near_in, outside, after_in=()):
    """Door opening n is over (EPISODE line written): who left, then who came in."""
    _guest_day(now)
    _guests_left(n, ep, now, outs, near_in, outside)
    _guests_came(n, ep, now, ins, after_in)
    _store_guests(now, force=True)


def _guests_left(n, ep, now, outs, near_in, outside):
    inside = [v for v in _guests['visits'] if not v['out_ts']]
    if not inside:
        return
    member_exits = [d.split()[1] for d in ep['decisions'] if d.startswith("EXIT ")]
    unident_out = [s for s in outs if not s.get('ident')]
    near = [s for s in near_in if _stranger_face(s)]
    leaving = max(len(unident_out) - len(member_exits), len(near))
    if leaving <= 0:
        return
    if outside != "yes":     # "no" = corridor empty; "unknown" = 攝影機 3 off or the door still open → can't tell
        log("GUESTHINT", f"#{n}", f"{leaving} possible guest exit(s) ({len(unident_out)} unidentified 攝影機4 out, "
                                  f"{len(near)} stranger near 攝影機2) but 攝影機3 after the shut: {outside} → still "
                                  f"inside (60-min rule if gone)", now)
        return
    chosen = []
    for s in near + [s for s in unident_out if s.get('guest')]:      # 1. their face matches a guest inside
        p, _ = _match_person(s['guest']['emb'])
        v = _open_visit(p['id']) if p else None
        if v and v not in chosen:
            chosen.append(v)
    by_age = sorted(inside, key=lambda v: v['last_seen'])
    chosen += [v for v in by_age if set(v['with']) & set(member_exits) and v not in chosen]   # 2. left with them
    chosen += [v for v in by_age if v not in chosen]                                         # 3. longest unseen
    for v in chosen[:leaving]:
        _guest_out(v, ep['opened_at'], "door", False,
                   f"door #{n} {_fmt(ep['opened_at'])}: {len(unident_out)} unidentified 攝影機4 out, {len(near)} "
                   f"stranger near 攝影機2, member exits {', '.join(member_exits) or '-'}, 攝影機3 after shut {outside}",
                   now)


def _guests_came(n, ep, now, ins, after_in=()):
    strangers, unsure, noface = [], [], 0
    for s in ins:
        if s.get('ident'):
            continue
        if not s.get('guest'):
            noface += 1
        elif _stranger_face(s):
            strangers.append(s)
        else:
            unsure.append(s['guest'])
    # 2026-11-13: someone who came in alone was missed — 攝影機 4 had only small / side-on faces, 攝影機 2 a clear
    # 205 px one right after the shut. A 攝影機 2 track that started at this opening and was still there after
    # the shut (door shut = inside) adds its clear stranger face — only when 攝影機 4 had none, so one person
    # seen on both cameras is not split into two face groups.
    cam2 = [s for s in after_in if _stranger_face(s)] if cfg.SHADOW_GUEST_CAM2_AFTER_SHUT and not strangers else []
    strangers += cam2
    if not strangers and not unsure:
        return
    came, inside = _members_now(ep, ins, now)
    label = "guest" if came or inside else "stranger"
    why = (f"came in with {', '.join(came)}" if came else f"{', '.join(inside)} inside" if inside
           else "no member came in with them or was inside")
    people = _guests['people']
    new, again = [], {}
    for s in sorted(strangers, key=lambda s: -s['guest']['n']):
        g = s['guest']
        p, sim = _match_person(g['emb'])
        if p is not None:
            p['emb'] = p['emb'] + g['emb'] * g['n']
            p['faces'] += g['n']
            if g['fw'] > p['fw'] and g.get('photo'):
                p['fw'], p['photo_bytes'] = g['fw'], g['photo']
            if p['episode'] == n:
                p['tracks'] += 1
            elif p['id'] not in again:
                again[p['id']] = (p, sim)
        else:
            p = {'id': len(people) + 1, 'emb': g['emb'] * g['n'], 'faces': g['n'], 'tracks': 1, 'episode': n,
                 'first_ts': s['first_ts'], 'fw': g['fw'], 'photo_bytes': g.get('photo'), 'photo': "-",
                 'closest': (g['max_sim'], g['closest'] or '-'), 'notified_at': 0.0}
            people.append(p)
            new.append(p)
    visits, parts = [], []
    for p in new + [p for p, _ in again.values()]:
        v = _open_visit(p['id'])
        if v is not None:                       # walked past 攝影機 4 again while still counted inside
            p['photo_bytes'] = None
            v['last_seen'] = now
            parts.append(f"person-{p['id']} again, still inside since {_fmt(v['in_ts'])} "
                         f"(same face {again[p['id']][1]:.2f})")
            continue
        if p['photo_bytes'] and photo_saver is not None:
            stamp = datetime.fromtimestamp(ep['opened_at']).strftime("%Y%m%d_%H%M%S")
            p['photo'] = photo_saver(f"{stamp}_person-{p['id']}.jpg", p['photo_bytes'])
        p['photo_bytes'] = None
        v = {'n': len(_guests['visits']) + 1, 'person': p['id'], 'label': label, 'why': why,
             'with': came or inside, 'in_ts': ep['opened_at'], 'out_ts': 0.0, 'out_how': None, 'out_est': False,
             'out_at': 0.0, 'last_seen': now, 'photo': p['photo'], 'episode': n}
        _guests['visits'].append(v)
        _guests['dirty'] = True
        visits.append((p, v))
        word = "訪客 (guest)" if label == "guest" else "陌生人 (stranger)"
        if p['id'] not in again:
            parts.append(f"person-{p['id']} new → {word} ({p['tracks']} track{'s' if p['tracks'] > 1 else ''}, "
                         f"{p['faces']} clear face{'s' if p['faces'] > 1 else ''}, best {p['fw']:.0f}px, closest "
                         f"member {p['closest'][1]} {p['closest'][0]:.2f}, photo {p['photo']})")
        else:
            parts.append(f"person-{p['id']} back → {word} (first seen {_fmt(p['first_ts'])}, same face "
                         f"{again[p['id']][1]:.2f}, photo {p['photo']})")
    if unsure:
        g = max(unsure, key=lambda g: g['max_sim'])
        parts.append(f"unsure ×{len(unsure)} (a face came close to a member: {g['closest']} {g['max_sim']:.2f})")
    if noface:
        parts.append(f"no clear face ×{noface}")
    head = ""
    if strangers:
        least, most = _max_at_once(strangers), len(new) + len(again)
        via = " at 攝影機2 after the shut" if cam2 else ""
        head = (f"{least} {'person' if least == 1 else 'people'}" if least >= most else f"{least}–{most} people") + \
               f" ({len(strangers)} stranger track{'s' if len(strangers) > 1 else ''}{via}, at most {least} at once) — "
    notify = _guest_notify(visits, label, why, ep['opened_at'], now)
    log("GUEST", f"#{n}", f"{why}: {head}{' · '.join(parts)} | notify {notify}", now)


def _guest_notify(visits, label, why, ts, now):
    """One message per door opening for its new visits; each face group at most once per cooldown."""
    if not visits:
        return "no (nobody new)"
    lo, hi = cfg.SHADOW_GUEST_QUIET_HOURS
    hm = datetime.fromtimestamp(ts).strftime("%H:%M")
    if label == "guest" and lo <= hm < hi:
        return f"no (訪客, {lo}–{hi})"
    due = [(p, v) for p, v in visits if now - p['notified_at'] >= cfg.SHADOW_GUEST_NOTIFY_COOLDOWN_SEC]
    if not due:
        return f"no (told within {cfg.SHADOW_GUEST_NOTIFY_COOLDOWN_SEC // 60} min)"
    reason = "陌生人" if label == "stranger" else f"訪客 outside {lo}–{hi}"
    if not cfg.SHADOW_GUEST_NOTIFY or notify_fn is None:
        return f"would (off: {reason})"
    for p, _ in due:
        p['notified_at'] = now
    k = len(due)
    when = datetime.fromtimestamp(ts).strftime("%H:%M:%S")
    if label == "stranger" and why.startswith("seen inside"):
        text = f"⚠️ 發現陌生人在實驗室內！\n🕐 {when}\n室內沒有成員（未看到進門）"
    elif label == "stranger":
        text = (f"⚠️ 發現陌生人進入實驗室！{f'（{k} 人）' if k > 1 else ''}\n🕐 {when}\n"
                f"沒有成員同行，室內也沒有成員")
    else:
        names = "、".join(_dn(f) for f in visits[0][1]['with'])
        who = f"與 {names}" if why.startswith("came in with") else f"{names} 在室內"
        text = f"👤 訪客進入實驗室{f'（{k} 人）' if k > 1 else ''}\n🕐 {when}\n👥 {who}"
    photo = next((v['photo'] for _, v in due if v['photo'] not in (None, "-")), None)
    try:
        notify_fn(text, photo)
    except Exception as e:
        _log_error(f"notify_fn: {type(e).__name__}: {e}")
        return f"failed ({type(e).__name__})"
    return f"yes ({reason})"


def on_stranger_seen(cam, ts, emb, photo=None, fw=0.0):
    """door_vision: a clear frontal face at 攝影機 2/4 that is nobody in faces_db. Inside (door shut) it keeps
    the matching guest — or, if the face matches nobody, every guest inside — from the 60-min exit; a guest
    whose exit was decided ≤ SHADOW_TIMEOUT_MIN ago and whose face matches is put back inside.
    Until the last door opening is summarized, only a guest already inside is refreshed: the face may be
    someone who just came in, and _guests_came decides about them (review 2026-11-05: before this, a
    returning stranger re-opened their old visit here → no new row, no Telegram; a new one re-opened the
    guest who left last; every arrival logged a GUESTHINT)."""
    try:
        with _lock:
            if not cfg.SHADOW_GUEST_LOG or not _inside_ev(cam, ts):
                return
            inside = [v for v in _guests['visits'] if not v['out_ts']]
            p, sim = _match_person(emb)
            if p is not None:
                v = _open_visit(p['id'])
                if v is not None:
                    v['last_seen'] = max(v['last_seen'], ts)
                    return
            if any(not ep['done'] for ep in _episodes.values()):
                return
            if p is not None:
                last = next((v for v in reversed(_guests['visits']) if v['person'] == p['id']), None)
                if last and ts - max(last['out_ts'], last.get('out_at', 0.0)) <= cfg.SHADOW_TIMEOUT_MIN * 60:
                    log("GUESTBACK", f"person-{p['id']}", f"seen inside at {WEB.get(cam, cam)} (same face {sim:.2f}) "
                                                          f"after 'out' {_fmt(last['out_ts'])} ({last['out_how']}) → "
                                                          f"still inside", ts)
                    last.update(out_ts=0.0, out_how=None, out_est=False, last_seen=ts)
                    _guests['dirty'] = True
                    return
            for v in inside:
                v['last_seen'] = max(v['last_seen'], ts)
            recent_out = [v for v in _guests['visits'] if v['out_how'] == "door"
                          and 0 <= ts - v['out_ts'] <= cfg.SHADOW_TIMEOUT_MIN * 60]
            if p is None and not inside and recent_out:   # small faces often match nobody: the guest who 'left' last
                v = recent_out[-1]
                log("GUESTBACK", f"person-{v['person']}", f"a stranger face inside at {WEB.get(cam, cam)} (matches "
                                                          f"no face group, best {sim:.2f}) after 'out' {_fmt(v['out_ts'])} "
                                                          f"(door) → that guest is still inside", ts)
                v.update(out_ts=0.0, out_how=None, out_est=False, last_seen=ts)
                _guests['dirty'] = True
                return
            if not inside and ts - _guests['hint'] >= 600:
                _guests['hint'] = ts
                if cfg.SHADOW_GUEST_LATE_STRANGER and not _members_inside(ts):
                    _late_stranger(cam, ts, emb, p, photo, fw)
                    return
                log("GUESTHINT", "-", f"stranger face inside at {WEB.get(cam, cam)} but no guest recorded (came in "
                                      f"unseen — classroom door? — or the entry was missed)", ts)
    except Exception as e:
        _log_error(f"on_stranger_seen: {type(e).__name__}: {e}")


def _late_stranger(cam, ts, emb, p, photo, fw):
    """A clear stranger face inside (door shut), nobody recorded at the door and no member inside → 陌生人 visit +
    Telegram now (2026-11-13: the entry itself can be missed — small / side-on faces at the opening, or the
    classroom door). Replay 10-30..11-13: the 4 earlier such sightings all had a member inside → 0 alerts."""
    _guest_day(ts)
    people = _guests['people']
    if p is None:
        p = {'id': len(people) + 1, 'emb': emb.copy(), 'faces': 1, 'tracks': 1, 'episode': -1, 'first_ts': ts,
             'fw': fw, 'photo_bytes': photo, 'photo': "-", 'closest': (0.0, '-'), 'notified_at': 0.0}
        people.append(p)
    elif photo and fw > p['fw']:
        p['fw'], p['photo_bytes'] = fw, photo
    if p['photo_bytes'] and photo_saver is not None:
        stamp = datetime.fromtimestamp(ts).strftime("%Y%m%d_%H%M%S")
        p['photo'] = photo_saver(f"{stamp}_person-{p['id']}.jpg", p['photo_bytes'])
    p['photo_bytes'] = None
    why = "seen inside, no member inside (entry not seen)"
    v = {'n': len(_guests['visits']) + 1, 'person': p['id'], 'label': "stranger", 'why': why, 'with': [],
         'in_ts': ts, 'out_ts': 0.0, 'out_how': None, 'out_est': False, 'out_at': 0.0, 'last_seen': ts,
         'photo': p['photo'], 'episode': -1}
    _guests['visits'].append(v)
    _guests['dirty'] = True
    notify = _guest_notify([(p, v)], "stranger", why, ts, ts)
    log("GUEST", "late", f"{why}: person-{p['id']} → 陌生人 (stranger) at {WEB.get(cam, cam)} ({fw:.0f}px, photo "
                         f"{p['photo']}) | notify {notify}", ts)
    _store_guests(ts, force=True)


def _guests_tick(now):
    """EXIT T for guests (from _tick); the night close is in _tick's EXIT N. Also starts the new day here, not
    only at a door opening (else the web showed yesterday's list until the first opening of the day)."""
    _guest_day(now)
    for v in _guests['visits']:
        if not v['out_ts'] and now - v['last_seen'] >= cfg.SHADOW_TIMEOUT_MIN * 60:
            _guest_out(v, v['last_seen'], "T", True,
                       f"no stranger face inside for {cfg.SHADOW_TIMEOUT_MIN} min (out time = last seen)", now)
    _store_guests(now)


def _store_guests(now, force=False):
    """Persist today's guests (guest_store hook): at once after a change, otherwise every 60 s while someone
    is inside (their last_seen moves)."""
    if guest_store is None:
        return
    if not (force or _guests['dirty']):
        if now - _guests['stored'] < 60 or not any(not v['out_ts'] for v in _guests['visits']):
            return
    _guests.update(dirty=False, stored=now)
    try:
        guest_store({
            'day': _guests['day'],
            'people': [{k: (p[k].tolist() if k == 'emb' else p[k]) for k in
                        ('id', 'emb', 'faces', 'tracks', 'episode', 'first_ts', 'fw', 'photo', 'closest',
                         'notified_at')} for p in _guests['people']],
            'visits': [dict(v) for v in _guests['visits']],
        })
    except Exception as e:
        _log_error(f"guest_store: {type(e).__name__}: {e}")


def load_guests(data, now=None):
    """door_vision.start(): today's guests from the last run (a restart must not forget them)."""
    now = time.time() if now is None else now
    try:
        with _lock:
            day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            # an earlier day's visit comes back only if it is still open and was seen within the T timeout (a restart
            # just after midnight). After a longer stop it would only be closed by T with yesterday's times and show
            # up in today's list (2026-11-11: 11-10 20:11 visit restored at 19:54 the next day).
            fresh = cfg.SHADOW_TIMEOUT_MIN * 60
            visits = [v for v in data.get('visits', []) if data.get('day') == day
                      or (not v.get('out_ts') and now - v.get('last_seen', v.get('in_ts', 0.0)) < fresh)]
            if not visits:
                return 0
            people = [dict(p, emb=np.array(p['emb'], dtype=np.float32), photo_bytes=None, episode=-1,
                           closest=tuple(p.get('closest') or (0.0, '-'))) for p in data.get('people', [])]
            _guests.update(day=data.get('day'), people=people, visits=visits, dirty=False, stored=now)
            log("INFO", "-", f"guests restored: {len(visits)} visit(s) today, "
                             f"{sum(1 for v in visits if not v['out_ts'])} still inside", now)
            return len(visits)
    except Exception as e:
        _log_error(f"load_guests: {type(e).__name__}: {e}")
        return 0


def guests_today():
    """Today's visits for the web (app.py /api/guests/today), newest first."""
    with _lock:
        return [{'person': v['person'], 'label': v['label'], 'why': v['why'], 'with': [_dn(f) for f in v['with']],
                 'with_folders': list(v['with']),     # web: match a guest to the member's chip by face folder
                 'in_ts': v['in_ts'], 'out_ts': v['out_ts'] or None,   # web: how long they stayed (epoch seconds)
                 'in': _fmt(v['in_ts']), 'out': _fmt(v['out_ts']) if v['out_ts'] else None,
                 'out_est': v['out_est'], 'out_how': v['out_how'], 'inside': not v['out_ts'],
                 'photo': os.path.basename(v['photo']) if v['photo'] not in (None, "-") else None}
                for v in reversed(_guests['visits'])]


def guests_manual_out(by=None, now=None):
    """今日訪客 重置 on the web (2026-12-03, user asked): every visit still inside is marked out NOW (rule manual).
    Nothing is deleted: the day's list keeps every visit with its in / out time. A guest whose face is seen inside
    again afterwards is reopened by the usual GUESTBACK rule (they were still there). Returns how many were closed."""
    now = time.time() if now is None else now
    with _lock:
        _guest_day(now)
        inside = [v for v in _guests['visits'] if not v['out_ts']]
        for v in inside:
            _guest_out(v, now, "manual", False, f"重置 on the web by {by or '?'}", now)
        if inside:
            _store_guests(now, force=True)
    return len(inside)


def room_reset(by=None, now=None):
    """重置 on the web (/api/room/reset, SHADOW_FOLLOW_ROOM_RESET, 2026-12-03): the shadow forgets who is inside,
    like the live system. Not an EXIT: a RESET line, no EXIT line, no notify — the /test scorer and the report
    count only EXIT lines. Someone who is really still inside comes back silently with the next CORRECT
    (攝影機 1 read, or a frontal 攝影機 2 / 5 read with the door shut). Guests are separate (今日訪客 重置).
    Returns the face folders that were inside."""
    now = time.time() if now is None else now
    try:
        with _lock:
            closed = sorted(f for f, p in _people.items() if p['inside'] or p['pending'])
            for f in closed:
                p = _people[f]
                was = "inside" if p['inside'] else "pending ENTER"
                p.update(inside=False, entered_at=0.0, rule=None, cand=None, pending=None, near_door=None,
                         evidence=0, correct_src=None, side_hint=None, exited_at=now)
                log("RESET", f, f"{was} → outside: 重置 on the web by {by or '?'} (not an EXIT, no notify)", now)
            if not closed:
                log("RESET", "-", f"重置 on the web by {by or '?'}: nobody inside (shadow)", now)
            return closed
    except Exception as e:
        _log_error(f"room_reset: {type(e).__name__}: {e}")
        return []


def restore_inside(folders, now=None):
    """(2026-12-04, LIVE_RESTORE_AFTER_RESTART) The live system kept these people inside across an app.py restart → so
    does the shadow: a RESTORE line each (not an ENTER, no notify); EXIT T counts from now. → folders restored."""
    now = time.time() if now is None else now
    done = []
    try:
        with _lock:
            for f in folders:
                p = _person(f)
                if p['inside']:
                    continue
                p.update(inside=True, entered_at=now, rule="RESTORE", cand=None, pending=None, evidence=1,
                         correct_src=None, last_any=max(p['last_any'], now))
                log("RESTORE", f, "still inside after the app.py restart (the live system kept them) — "
                                  "not an ENTER, no notify", now)
                done.append(f)
    except Exception as e:
        _log_error(f"restore_inside: {type(e).__name__}: {e}")
    return done


# ── misc ───────────────────────────────────────────────────────────────────────

_err_last = [0.0]


def _log_error(msg):
    now = time.time()
    if now - _err_last[0] >= 60:
        _err_last[0] = now
        try:
            log("ERROR", "-", msg)
        except Exception:
            pass


def snapshot():
    """Current shadow state (for tests / a future web view)."""
    with _lock:
        return {
            'inside': sorted(f for f, p in _people.items() if p['inside']),
            'pending': sorted(f for f, p in _people.items() if p['pending']),
            'door_open': _door['open'],
            'episode': _door['episode'],
        }


def _reset_for_tests():
    with _lock:
        _people.clear()
        _episodes.clear()
        _tracks_ended.clear()
        _counts.clear()
        _cam3_frames.clear()
        _cam3_seen.clear()
        _door.update({'open': False, 'opened_at': 0.0, 'closed_at': 0.0, 'episode': 0})
        _night_done[0] = None
        _last_state_log[0] = 0.0
        _guests.update(day=None, people=[], visits=[], dirty=False, stored=0.0, hint=0.0)
