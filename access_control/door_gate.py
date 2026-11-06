"""Live door gate (2026-11-06): lets the LIVE ENTER/EXIT rules ask "did the door really open?".

Replay 10-31..11-05: of 145 live EXITs only 33 had a door opening within 120 s, and of 106 "cam2 solo" ENTERs
(攝影機 3 alone) only 19 had one within ±60 s. The rest were people sitting unseen for 30 s (EXIT) and people in
the corridor outside (ENTER).

The door monitor in detection/door_vision.py (攝影機 2 and 攝影機 3 hang on the door leaf, so an opening swings both
views away) reports every opening / closing here (on_door) and its health 4 times a second (heartbeat). The live
rules ask:
  exit_check  (G1, flag LIVE_EXIT_NEEDS_DOOR): a door opening that started after the person's ENTER and was still
              open at, or opened after, their last INSIDE sighting (攝影機 2 / 4 / 1 — 攝影機 3 looks out).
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


def exit_check(now, last_inside, entered_at):
    """G1. last_inside = newest INSIDE sighting (0 = none), entered_at = the ENTER time (0 = unknown).
    True = a door opening explains the disappearance; False = none since then (the gate would hold the EXIT)."""
    ref = max(last_inside or 0.0, entered_at or 0.0)
    if not ref:
        return None, "no inside sighting or ENTER time to measure from"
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
            if o > (entered_at or 0.0):     # not the opening they came in through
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
