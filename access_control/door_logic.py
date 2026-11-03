"""🧪 Door-logic shadow decider (2026-10-30) — LOG-ONLY.

The ENTER/EXIT rules agreed with the user for the door layout (AGENTS.md §11 "Door shadow"):
  攝影機 3 = logical 2, on the door leaf, looks OUT at the corridor  → first read of people coming in
  攝影機 2 = logical 1, on the door leaf, looks IN at the lab         → faces of people going out
  攝影機 4 = logical 3, inside, faces the door                         → confirms + counts
  攝影機 1 = 'yolo', desk overview                                     → still inside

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
  EXIT T    no inside sighting of X for SHADOW_TIMEOUT_MIN minutes
  EXIT N    SHADOW_NIGHT_CLOSE (03:00) closes everyone still inside (silent)
  攝影機 3 alone or 攝影機 2 alone never ENTERs anyone (a 攝影機 2 CORRECT is silent, never an ENTER).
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

All entry points swallow their own exceptions: a bug here must never reach a detection loop.
"""
import logging
import os
import threading
import time
from collections import deque
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler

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

WEB = {'yolo': '攝影機1', 1: '攝影機2', 2: '攝影機3', 3: '攝影機4'}
CAM_OUT, CAM_IN_DOOR, CAM_ROOM, CAM_DESK = 2, 1, 3, 'yolo'   # logical ids by role
INSIDE_CAMS = (CAM_IN_DOOR, CAM_ROOM, CAM_DESK)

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

# Optional sink for tests (list of (kind, who, detail)); None in production.
test_sink = None


def _fmt(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "-"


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
            'last_read': {},          # cam -> (ts, conf) of the last accepted read
            'cand': None,             # EXIT D candidate
            'pending': None,          # ENTER waiting for a sign of being inside
            'near_door': None,        # (ts, conf) of the last near-door 攝影機 2 read
            'evidence': 0,            # inside sightings since the last ENTER/CORRECT
            'correct_src': None,      # (cam, track) of the 攝影機 2 read behind a CORRECT (see _saw_inside)
            'side_hint': None,        # (cam, track) last logged as a side-on 攝影機 2 read (no CORRECT)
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
    if cam in (CAM_IN_DOOR, CAM_ROOM):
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


def _exit(folder, p, rule, now, detail, notify):
    stay = now - p['entered_at'] if p['entered_at'] else 0
    p.update(inside=False, entered_at=0.0, cand=None, near_door=None)
    log("EXIT", folder, f"rule {rule}: {detail} (stayed {stay / 60:.0f} min) | notify {notify}", now)
    _note_decision(f"EXIT {folder} ({rule})", now)


def _saw_inside(folder, p, cam, ts, how, src=None):
    """An inside-proving sighting of X: refresh EXIT T, confirm a pending ENTER, cancel an EXIT D.
    src = (cam, track): the 攝影機 2 track that made a CORRECT keeps naming X every frame, which proves
    nothing new if that one match was wrong → it does not count as evidence."""
    if p['inside'] and (p.get('correct_src') is None or src != p['correct_src']):
        p['evidence'] += 1
    p['last_any'] = max(p['last_any'], ts)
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
    p = _person(folder, name)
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
            log("HINT", folder, "攝影機3 (outside) read while inside and the door is shut — missed EXIT?", ts)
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
        if p['inside'] and now - max(p['last_any'], p['entered_at']) >= cfg.SHADOW_TIMEOUT_MIN * 60:
            phantom = p['rule'] == "CORRECT" and p['evidence'] == 0
            _exit(folder, p, "T", now, f"no inside sighting since {_fmt(max(p['last_any'], p['entered_at']))}",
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
    before_out, before_in = [], []
    for cam, s in list(_tracks_ended):
        if cam == CAM_ROOM and s['last_ts'] >= lo and s['first_ts'] <= hi:
            {'in': ins, 'out': outs}.get(s['direction'], others).append(s)
        elif cam == CAM_OUT and opened - cfg.SHADOW_ENTER_SEQ_SEC <= s['last_ts'] <= opened + 3:
            before_out.append(s)
        elif cam == CAM_IN_DOOR and s.get('near') and \
                opened - cfg.SHADOW_EXIT_DOOR_WINDOW_SEC <= s['last_ts'] <= opened + 3:
            before_in.append(s)
    exits = sum(1 for d in ep['decisions'] if d.startswith("EXIT"))
    out, why = _outside_at_shut(0.0 if still_open else ep['closed_at'])
    log("EPISODE", f"#{n}",
        f"open {_fmt(opened)} → {'still open' if still_open else 'shut ' + _fmt(closed)} "
        f"({closed - opened:.0f}s) | outside at door (攝影機3): {_who(before_out)} | "
        f"near door inside (攝影機2): {_who(before_in)} | 攝影機4 in: {len(ins)} [{_who(ins)}] | "
        f"攝影機4 out: {len(outs)} [{_who(outs)}] (EXIT decided {exits}) | 攝影機4 other: {len(others)} | "
        f"攝影機3 after shut: {out} ({why}) | "
        f"decisions: {'; '.join(ep['decisions']) if ep['decisions'] else '-'}", now)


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
