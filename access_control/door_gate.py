"""Live door gate (2026-11-06): lets the LIVE ENTER/EXIT rules ask "did the door really open?".

Replay 10-31..11-05: of 145 live EXITs only 33 had a door opening within 120 s, and of 106 "cam2 solo" ENTERs
(攝影機 3 alone) only 19 had one within ±60 s. The rest were people sitting unseen for 30 s (EXIT) and people in
the corridor outside (ENTER).

The door monitor in detection/door_vision.py (攝影機 2 and 攝影機 3 hang on the door leaf, so an opening swings both
views away) reports every opening / closing here (on_door) and its health 4 times a second (heartbeat). The live
rules ask:
  exit_check  (G1, flag LIVE_EXIT_NEEDS_DOOR): a door opening that started after the person was known to be inside
              and was still open at, or opened after, their last INSIDE sighting (攝影機 2 / 4 / 1 / 5 — 攝影機 3 looks
              out). "Known inside" (note_inside_from) = the inside-camera sighting the ENTER rested on, else the first
              one after the ENTER. Until an inside camera has seen them, an ENTER from 攝影機 3 alone is G2's question,
              so G1 does not check (2026-11-07: measured from the ENTER time instead, 97 of 104 such ENTERs 10-31..11-05
              — corridor passers-by, no door opening at all — would have been held up to an hour as "inside", and the
              opening a real entrant came in through counted as the one they left by).
  enter_check (G2, flag LIVE_ENTER_NEEDS_DOOR): for an ENTER that rests on 攝影機 3 alone, a door opening that was
              open at, or opened after, that 攝影機 3 read.
Both answer (True | False | None, text). None = not checked: the monitor has not been healthy without a break
since the reference time (references learned, both door cameras delivering frames, heartbeat fresh). A camera
that drops out could hide an opening, so the old rule decides then — the gate never holds anyone on missing data.

Pure logic, no imports from detection/ (unit-tested in test_live_gate.py). The callers in state_machine.py and
state.py wrap every call: a gate error means "go ahead" (old rule), it can never stop a live tick.
"""
import threading
from collections import deque
from datetime import datetime

from . import config as cfg

HEARTBEAT_MAX_AGE = 3.0           # no door-monitor sample for this long = monitor stopped
INSIDE_CAMS = (1, 3, 'yolo', 4)   # 攝影機 2 / 4 / 1 / 5 — 攝影機 3 (logical 2) looks out at the corridor.
                                  # 4 = 攝影機 5 (2026-11-14): it has a sighting only with CAM5_LIVE_SIGHTINGS; kept
                                  # last, so with none every max() over this tuple gives the same result as before

_lock = threading.Lock()
_openings = deque(maxlen=500)     # [n, opened_at, closed_at or None], oldest first (≈ 10 openings a day)
_health = {'hb': 0.0, 'ok_since': None, 'why': 'door monitor not started (DOOR_SHADOW off?)'}


def _fmt(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "-"


def on_door(is_open, ts, n=None):
    """Door monitor: the door opened / closed (also 'stuck' → closed). n = door_logic's episode number, so the
    gate lines and door_shadow_log.txt name the same opening."""
    with _lock:
        last = _openings[-1] if _openings else None
        if is_open:
            if last is None or last[2] is not None:
                _openings.append([n if n is not None else (last[0] + 1 if last else 1), ts, None])
        elif last is not None and last[2] is None:
            last[2] = ts


def heartbeat(ts, ok, why=""):
    """Door monitor sample. ok = references learned and every door camera delivering frames."""
    with _lock:
        if ok:
            if _health['ok_since'] is None or ts - _health['hb'] > HEARTBEAT_MAX_AGE:
                _health['ok_since'] = ts
        else:
            _health['ok_since'] = None
        _health['why'] = why
        _health['hb'] = ts


def _watching_since(now):
    """(start of the current unbroken healthy run or None, why not)."""
    hb = _health['hb']
    if not hb:
        return None, _health['why']
    if now - hb > HEARTBEAT_MAX_AGE:
        return None, f"no door-monitor sample for {now - hb:.0f}s"
    if _health['ok_since'] is None:
        return None, _health['why'] or "door monitor not healthy"
    return _health['ok_since'], ""


def _span(o, c):
    return f"{_fmt(o)}–{_fmt(c) if c else 'still open'}"


def note_inside_from(state, last_inside, entered_at):
    """person_state's 'gate_in_from': since when the gate knows the person is inside. The state machine sets it at the
    ENTER (the inside-camera sighting the ENTER rested on, 0 if it rested on 攝影機 3 alone); here a 0 is filled in by
    the first inside sighting after the ENTER (called every tick while inside, and before every check). → it, 0 = not
    yet."""
    v = state.get('gate_in_from') or 0.0
    if not v and last_inside > (entered_at or 0.0):
        v = state['gate_in_from'] = last_inside
    return v


def exit_check(now, last_inside, inside_from):
    """G1. last_inside = newest INSIDE sighting, inside_from = since when they are known inside (note_inside_from;
    0 = no inside sighting since an ENTER from 攝影機 3 alone → not checked, that is G2's question).
    True = a door opening explains the disappearance; False = none since then (the gate would hold the EXIT)."""
    if not inside_from:
        return None, "no inside-camera sighting since the ENTER (攝影機3 alone — G2's question)"
    ref = max(last_inside or 0.0, inside_from)
    tol = cfg.LIVE_GATE_TOL_SEC
    with _lock:
        since, why = _watching_since(now)
        if since is None:
            return None, f"door monitor not ready ({why})"
        if since > ref - tol:
            return None, f"door monitor watching only since {_fmt(since)}, after the last inside sighting {_fmt(ref)}"
        for n, o, c in reversed(_openings):
            if c is not None and c < ref - tol:
                break
            if o > inside_from:             # not one they were still outside of (the one they came in through)
                return True, f"door #{n} {_span(o, c)} ({o - ref:+.0f}s from the last inside sighting {_fmt(ref)})"
        return False, f"no door opening since the last inside sighting {_fmt(ref)}"


def enter_check(now, cam3_read):
    """G2. cam3_read = time of the 攝影機 3 sighting the ENTER rests on.
    True = the door was open at, or opened after, that read; False = not (yet) → the gate would hold the ENTER."""
    if not cam3_read:
        return None, "no 攝影機3 read to measure from"
    ref = cam3_read - cfg.LIVE_GATE_TOL_SEC
    with _lock:
        since, why = _watching_since(now)
        if since is None:
            return None, f"door monitor not ready ({why})"
        if since > ref:
            return None, f"door monitor watching only since {_fmt(since)}, after the 攝影機3 read {_fmt(cam3_read)}"
        for n, o, c in reversed(_openings):
            if c is not None and c < ref:
                break
            return True, f"door #{n} {_span(o, c)} ({o - cam3_read:+.0f}s from the 攝影機3 read {_fmt(cam3_read)})"
        return False, f"no door opening since the 攝影機3 read {_fmt(cam3_read)}"


def leaving_check(now, last_inside, ref):
    """🧪 LEAVE (2026-12-03, log-only, LIVE_ENTER_LEAVING_LOG): a 'cam1 solo' ENTER rests on a 攝影機 2 face, and 攝影機 2
    looks INTO the room — it also sees the faces of people walking OUT. On the 12-03 /test runs (trial 35) a 'cam1 solo'
    ENTER came 4 s after the person had left through door #36.
    ref = time of the ENTER. Looks at the door openings from ENTRY_WINDOW_SEC before it until now:
      True  = none, or the person was seen by an inside camera after the last of them shut → the ENTER stands
      False = a door opening, and no inside sighting since it shut (or it is still open) → walking out?
      None  = not checked (door monitor not ready).
    → (verdict, text, door number or None)."""
    tol = cfg.LIVE_GATE_TOL_SEC
    lo = ref - cfg.ENTRY_WINDOW_SEC - tol
    with _lock:
        since, why = _watching_since(now)
        if since is None:
            return None, f"door monitor not ready ({why})", None
        if since > lo:
            return None, f"door monitor watching only since {_fmt(since)}", None
        for n, o, c in reversed(_openings):
            if o < lo:
                break
            if o > now:
                continue
            if c is None:
                return False, f"door #{n} opened {_fmt(o)} ({o - ref:+.0f}s from the ENTER), still open", n
            if last_inside > c + cfg.SHADOW_SETTLE_SEC:
                return True, (f"seen inside {_fmt(last_inside)} after door #{n} {_span(o, c)} shut "
                              f"({o - ref:+.0f}s from the ENTER)"), n
            return False, (f"door #{n} {_span(o, c)} ({o - ref:+.0f}s from the ENTER), last inside sighting "
                           f"{_fmt(last_inside)} not after it shut — walking out?"), n
        return True, "no door opening around the ENTER", None


def recent_opening(now, window):
    """(2026-12-04, LIVE_SILENT_REENTER) Was the door open at some moment in the last `window` s?
    True = yes (someone may just have come in); False = no (whoever is seen now was already inside);
    None = not checked (monitor not healthy for that whole time). → (verdict, text)."""
    lo = now - window
    with _lock:
        since, why = _watching_since(now)
        if since is None:
            return None, f"door monitor not ready ({why})"
        if since > lo:
            return None, f"door monitor watching only since {_fmt(since)}"
        for n, o, c in reversed(_openings):
            if c is not None and c < lo:
                break
            return True, f"door #{n} {_span(o, c)}"
        return False, f"no door opening in the last {window:.0f}s"


def settle_restored(state, now):
    """(2026-12-04, LIVE_RESTORE_AFTER_RESTART) A person kept inside across an app.py restart has 'restored_at'. G1
    measures from the moment the door monitor became healthy after the restart (openings before it are unknown):
    'gate_in_from' = then. → False while the monitor is not ready yet and the restart is < LIVE_RESTORE_GATE_WAIT_SEC
    ago (hold any EXIT), True otherwise (after the wait without a monitor: from the restart = old rule)."""
    r = state.get('restored_at')
    if not r:
        return True
    with _lock:
        since, _ = _watching_since(now)
    if since is not None:
        state['gate_in_from'] = max(r, since + cfg.LIVE_GATE_TOL_SEC + 1.0)
        state.pop('restored_at', None)
        return True
    if now - r < cfg.LIVE_RESTORE_GATE_WAIT_SEC:
        return False
    state['gate_in_from'] = r
    state.pop('restored_at', None)
    return True


def status(now):
    """For logs / tests: health and the last opening."""
    with _lock:
        since, why = _watching_since(now)
        last = list(_openings[-1]) if _openings else None
        return {'ok': since is not None, 'since': since, 'why': why, 'openings': len(_openings), 'last': last}


def _reset_for_tests():
    with _lock:
        _openings.clear()
        _health.update(hb=0.0, ok_since=None, why='door monitor not started (DOOR_SHADOW off?)')
