import threading
import time
from collections import deque
from datetime import datetime

from detection import events
from detection import runtime
from detection.log_utils import dprint, dprint_on_change, elog, log_error
from . import config as cfg
from . import door_gate
from db.repos import log_room_event
from .notifications import _do_notify_enter, _do_notify_exit, _person_event
from . import rules
from . import state as st
from .state import cam_db_id, person_state, person_state_lock, record_entry, record_exit

def _scalar(v):
    """Safely convert numpy scalar/array to Python float."""
    try:
        return float(v)
    except Exception:
        return 0.0

_vote_records = {1: {}, 3: {}}   # {cam_id: {face_folder: [timestamps]}}
_vote_lock = threading.Lock()


def _cast_vote(cam_id, face_folder):
    """
    Add one recognition vote for face_folder at cam_id.
    Returns True when vote count reaches VOTE_REQUIRED within VOTE_WINDOW_SEC.
    Called for cam2 and cam3 (and cam1 only when CAM1_SEEN_AS_DOOR=False).
    With VOTE_REQUIRED=1 every call passes immediately.
    """
    now = time.time()
    with _vote_lock:
        bucket = _vote_records.setdefault(cam_id, {})
        timestamps = [t for t in bucket.get(face_folder, [])
                      if now - t < cfg.VOTE_WINDOW_SEC]
        timestamps.append(now)
        bucket[face_folder] = timestamps
        count = len(timestamps)
    reached = count >= cfg.VOTE_REQUIRED
    if reached:
        # VOTE_REQUIRED=1 → 每個已辨識 frame 都會到這裡；只在狀態變化/每 5 分鐘寫一行
        dprint_on_change(
            f"vote:{cam_id}:{face_folder}", "reached",
            f"🗳️  CAM{cam_id} VOTE THRESHOLD REACHED: {face_folder} ({count}/{cfg.VOTE_REQUIRED}) — proceeding",
            heartbeat=300, ip=True,
        )
        with _vote_lock:
            bucket[face_folder] = []  # reset votes after threshold
    else:
        dprint(f"🗳️  CAM{cam_id} vote: {face_folder} = {count}/{cfg.VOTE_REQUIRED}")
    return reached


def _phase0_compare_log(face_folder, state, now, *, branch, old_decision):
    """Phase 0 (AGENTS.md §11): log-only preview of what Phase 1–3 would decide.

    NEVER changes behavior — decision still follows OLD logic. Uses
    dprint_on_change (writes only when the preview diverges / changes) — note
    plain dprint is NOT gated: it always writes to detailed_log.txt.
    """
    try:
        # What Phase 2 will need but doesn't exist yet:
        has_door_ts = bool(state.get('last_door_seen'))
        # What Phase 1 will need (calibration file may not exist yet):
        import os as _os
        zones_exist = _os.path.exists(
            _os.path.join(_os.path.dirname(__file__), '..', 'detection', 'zones.json'))
        last_seen = state.get('last_seen', {})
        # Ensure scalar comparison (avoid numpy array ambiguity)
        def _to_float(v):
            try:
                return float(v)
            except Exception:
                return 0.0
        last_cam, last_t = max(
            ((c, t) for c, t in last_seen.items() if _to_float(t) > 0),
            key=lambda x: _to_float(x[1]), default=(None, 0))
        if branch == 'ENTER':
            # Phase 3 preview: solo-cam ENTER would become PENDING instead.
            if old_decision == 'ENTER' and not (
                    (now - _to_float(last_seen.get(1, 0)) < cfg.ENTRY_WINDOW_SEC)
                    and (now - _to_float(last_seen.get(2, 0)) < cfg.ENTRY_WINDOW_SEC)):
                new_preview = 'PENDING (solo → would wait 2nd cam)'
            else:
                new_preview = 'ENTER (cross-confirmed, same as old)'
        else:
            # Phase 2 preview: EXIT will require last_door_seen.
            if old_decision in ('EXIT', 'EXIT-TIMEOUT'):
                new_preview = ('EXIT (same as old — door data N/A)'
                               if has_door_ts else 'NO-DATA (needs last_door_seen)')
            elif old_decision == 'PENDING':
                new_preview = ('PENDING (same — door data N/A)'
                               if has_door_ts else 'NO-DATA (needs last_door_seen)')
            else:
                new_preview = 'STAY (same as old)'
        # 舊邏輯 vs 新邏輯「結果相同」就不用寫（佔了 99% 的 log 行數）；
        # 只在兩者有分歧時才留紀錄，這才是 Phase 0 比較的價值。
        if "same" in new_preview:
            return
        dprint_on_change(
            f"phase0:{face_folder}:{branch}",
            new_preview,
            f"⚖️ PHASE0 {face_folder}: branch={branch} old={old_decision} "
            f"new={new_preview} last_cam={last_cam} zones.json={zones_exist} "
            f"flags(ZONE={cfg.ZONE_ENFORCE},EXIT={cfg.EXIT_NEW_LOGIC},PEND={cfg.PENDING_ENTER})",
            heartbeat=15,
        )
    except Exception as e:
        print(f"⚠️ PHASE0 log failed: {e}")


# ── Live door gate (2026-11-06, door_gate.py; flags LIVE_EXIT_NEEDS_DOOR / LIVE_ENTER_NEEDS_DOOR) ──
# Each gate record lives in person_state as 'gate_exit' / 'gate_enter':
#   enforced  = the EXIT / ENTER is being held: {'since', 'ref', 'in_from', 'path'} / {'since', 'reason'}
#   'watch'   = log-only: the old rule already decided, the gate would have held it → followed until it is clear
#               what enforcing would have done (seen again, door opened, 60 min, …) → one "then:" line.
# 'gate_in_from' = since when G1 knows the person is inside (_gate_entered, door_gate.note_inside_from).
_INSIDE_CAMS = door_gate.INSIDE_CAMS   # 攝影機 2 / 4 / 1 / 5 — 攝影機 3 (logical 2) looks out at the corridor
_WEB = {1: '攝影機2', 2: '攝影機3', 3: '攝影機4', 'yolo': '攝影機1', 4: '攝影機5'}


def _last_inside(state):
    """(time, camera) of the newest sighting by an inside camera — time 0.0 if none."""
    return max(((_scalar(state['last_seen'].get(c, 0)), c) for c in _INSIDE_CAMS), key=lambda x: x[0])


def _inside_enter_rule(state, now):
    """The ungated ENTER rule (cam1 solo / yolo solo) that would fire now, else None — the same tests as the
    ENTER branch, for following a log-only ENTER of someone the old rule already counts inside."""
    conf = state.get('last_confidence', {})
    if (now - _scalar(state['last_seen'].get(1, 0)) < cfg.ENTRY_WINDOW_SEC
            and _scalar(conf.get(1, 0.0)) >= cfg.CAM2_SOLO_CONFIDENCE
            and not (now - st.cam1_last_unknown_time) < cfg.ENTRY_WINDOW_SEC):
        return "cam1 solo"
    if (now - _scalar(state['last_seen'].get('yolo', 0)) < cfg.ENTRY_WINDOW_SEC
            and _scalar(conf.get('yolo', 0.0)) >= cfg.CAM2_SOLO_CONFIDENCE):
        return "yolo solo"
    return None


def _gate_entered(state, now):
    """Right after an ENTER: G1 knows the person is inside since the inside-camera sighting (攝影機 2 / 4 / 1) the
    ENTER rested on (cam1 solo, yolo solo, cross); an ENTER from 攝影機 3 alone (cam2 solo) has none → 0, filled in
    by the first inside sighting after it (door_gate.note_inside_from). Bookkeeping only. Never raises."""
    try:
        t = _last_inside(state)[0]
        state['gate_in_from'] = t if now - t < cfg.ENTRY_WINDOW_SEC else 0.0
    except Exception as ex:
        state['gate_in_from'] = 0.0
        log_error("gate:entered", f"⚠️ GATE | inside-since failed: {type(ex).__name__}: {ex}")


def _gate_exit(face_folder, state, now, path):
    """G1, right before an EXIT → (go ahead?, lines to write after the 🚪 EXIT line).
    Enforced: no while no door opening explains the disappearance (one HELD line per hold).
    Log-only: always yes; the verdict is written and a "would hold" is followed by _gate_follow.
    Never raises: an error = go ahead (old rule)."""
    try:
        name = state['name']
        if cfg.LIVE_EXIT_NEEDS_DOOR and not door_gate.settle_restored(state, now):
            return False, []                # kept inside across a restart, the door monitor is not ready yet
        last_in = _last_inside(state)[0]
        in_from = door_gate.note_inside_from(state, last_in, _scalar(state.get('entered_at_timestamp') or 0))
        ref = max(last_in, in_from)
        verdict, why = door_gate.exit_check(now, last_in, in_from)
        g = state.get('gate_exit')
        if verdict is False and cfg.LIVE_EXIT_NEEDS_DOOR:
            if g is None:
                state['gate_exit'] = {'since': now, 'ref': ref, 'in_from': in_from, 'path': path}
                tail = ("" if cfg.LIVE_TIMEOUT_NEEDS_DOOR
                        else f" (or {cfg.LIVE_GATE_NO_DOOR_STALE_SEC // 60} min unseen)")
                elog(f"🚧 GATE  | {name} | EXIT ({path}): HELD — {why}; waits for a door opening{tail}")
            return False, []
        state.pop('gate_exit', None)
        held = f" (held {now - g['since']:.0f}s)" if g is not None and not g.get('watch') else ""
        tag = "would hold" if verdict is False else "ok" if verdict else "not checked"
        lines = [f"🚧 GATE  | {name} | EXIT ({path}): {tag} — {why}{held}"]
        if g is not None and g.get('watch'):     # re-entered by the old rule, nothing else decided the last one
            lines.append(f"🚧 GATE  | {name} | EXIT ({g['path']}) then: superseded by a new EXIT "
                         f"{now - g['since']:.0f}s later")
        if verdict is False:
            state['gate_exit'] = {'since': now, 'ref': ref, 'in_from': in_from, 'path': path, 'watch': True}
        e = state.get('gate_enter')
        if e is not None and e.get('watch'):
            state.pop('gate_enter')
            lines.append(f"🚧 GATE  | {name} | ENTER ({e['reason']}) then: EXIT by the old rule "
                         f"{now - e['since']:.0f}s later, before a door opening or an inside-camera ENTER "
                         f"→ if enforced: never entered, no ENTER/EXIT pair")
        return True, lines
    except Exception as ex:
        log_error("gate:exit", f"⚠️ GATE | exit check failed: {type(ex).__name__}: {ex}")
        return True, []


def _gate_enter(face_folder, state, now, reason, gated):
    """G2, right before an ENTER → (go ahead?, lines to write after the 🚪 ENTER line).
    gated = the ENTER rests on 攝影機 3 alone (cam2 solo / cam1+cam2 cross). Never raises: an error = go ahead."""
    try:
        name = state['name']
        e = state.get('gate_enter')
        if not gated:
            if e is None:
                return True, []
            state.pop('gate_enter')     # an enforced hold (a log-only one only exists while counted inside)
            return True, [f"🚧 GATE  | {name} | ENTER ({e['reason']}) then: entered via {reason} "
                          f"(inside camera, not gated) {now - e['since']:.0f}s later"]
        verdict, why = door_gate.enter_check(now, _scalar(state['last_seen'].get(2, 0)))
        if verdict is False and cfg.LIVE_ENTER_NEEDS_DOOR:
            if e is None:
                state['gate_enter'] = {'since': now, 'reason': reason}
                elog(f"🚧 GATE  | {name} | ENTER ({reason}): HELD — {why}; waits for a door opening")
            return False, []
        state.pop('gate_enter', None)
        held = f" (held {now - e['since']:.0f}s)" if e is not None else ""
        if verdict is False:
            state['gate_enter'] = {'since': now, 'reason': reason, 'watch': True}
        tag = "would hold" if verdict is False else "ok" if verdict else "not checked"
        return True, [f"🚧 GATE  | {name} | ENTER ({reason}): {tag} — {why}{held}"]
    except Exception as ex:
        log_error("gate:enter", f"⚠️ GATE | enter check failed: {type(ex).__name__}: {ex}")
        return True, []


def _gate_follow(face_folder, state, now):
    """Each tick, before the ENTER/EXIT rules: how did a held (or log-only would-be-held) EXIT / ENTER end?
    One "then:" line each — the numbers that decide whether to enforce. Never raises."""
    try:
        name = state['name']
        if state.get('restored_at'):
            door_gate.settle_restored(state, now)
        if state['inside']:     # the first inside sighting after an ENTER from 攝影機 3 alone (G1's "known inside")
            door_gate.note_inside_from(state, _last_inside(state)[0],
                                       _scalar(state.get('entered_at_timestamp') or 0))
        g = state.get('gate_exit')
        if g is not None:
            watch, end = g.get('watch'), None
            pre = "if enforced: " if watch else ""
            if not watch and not state['inside']:
                state.pop('gate_exit')          # left another way (stale cleanup, room reset): they log it
            else:
                seen, cam = _last_inside(state)
                if seen > g['ref'] + cfg.LIVE_GATE_TOL_SEC:
                    end = f"seen again by {_WEB[cam]} {seen - g['since']:+.0f}s → {pre}no EXIT, still inside"
                    if not watch:               # evidently inside → the absence path starts over
                        state['exit_pending'] = False
                        state['exit_started_at'] = 0
                elif watch:
                    v, why = door_gate.exit_check(now, g['ref'], g['in_from'])
                    if v:
                        end = f"{why} → {pre}EXIT {now - g['since']:.0f}s after the old rule's"
                    elif v is None:
                        end = f"not checked any more ({why}) → {pre}old rule"
                    elif now - g['ref'] >= cfg.LIVE_GATE_NO_DOOR_STALE_SEC:
                        end = (f"{cfg.LIVE_GATE_NO_DOOR_STALE_SEC // 60} min unseen, no door opening "
                               f"→ {pre}silent stale EXIT")
                if end:
                    state.pop('gate_exit')
                    elog(f"🚧 GATE  | {name} | EXIT ({g['path']}) then: {end}")
        e = state.get('gate_enter')
        if e is not None:
            watch, end = e.get('watch'), None
            pre = "if enforced: " if watch else ""
            if bool(watch) != bool(state['inside']):
                state.pop('gate_enter')         # ended by the ENTER (hold) / EXIT (watch) code, which logs it
            else:
                read = _scalar(state['last_seen'].get(2, 0))
                if watch:
                    v, why = door_gate.enter_check(now, read)
                    rule = _inside_enter_rule(state, now)
                    if v and now - read < cfg.ENTRY_WINDOW_SEC:
                        end = f"{why} → {pre}ENTER {now - e['since']:.0f}s after the old rule's"
                    elif v is None:
                        end = f"not checked any more ({why}) → {pre}old rule"
                    elif rule:
                        end = f"{pre}ENTER via {rule} (inside camera) {now - e['since']:.0f}s after the old rule's"
                if end is None and now - read >= cfg.LIVE_GATE_FOLLOW_SEC:
                    end = (f"攝影機3 has not seen them for {cfg.LIVE_GATE_FOLLOW_SEC}s and no door opened "
                           f"→ {pre}no ENTER")
                if end:
                    state.pop('gate_enter')
                    elog(f"🚧 GATE  | {name} | ENTER ({e['reason']}) then: {end}")
    except Exception as ex:
        log_error("gate:follow", f"⚠️ GATE | follow failed: {type(ex).__name__}: {ex}")


def _leave_start(state, now):
    """🧪 LEAVE (LIVE_ENTER_LEAVING_LOG, log-only): right after a 'cam1 solo' ENTER — was it someone walking out?
    → lines to write after the 🚪 ENTER line. Never raises, never changes a decision."""
    try:
        if not cfg.LIVE_ENTER_LEAVING_LOG:
            return []
        v, why, n = door_gate.leaving_check(now, _last_inside(state)[0], now)
        state['gate_leave'] = {'since': now, 'v0': v, 'n': n}
        tag = "would hold" if v is False else "ok" if v else "not checked"
        return [f"🧪 LEAVE | {state['name']} | ENTER (cam1 solo): {tag} — {why}"]
    except Exception as ex:
        log_error("gate:leave", f"⚠️ LEAVE | check failed: {type(ex).__name__}: {ex}")
        return []


def _leave_follow(state, now):
    """Each tick: how did a followed 'cam1 solo' ENTER end? One "then:" line when something says so, or after
    LIVE_GATE_FOLLOW_SEC. Log-only. Never raises."""
    try:
        g = state.get('gate_leave')
        if g is None:
            return
        name, age, end = state['name'], now - g['since'], None
        if not state['inside']:
            v, why, n = door_gate.leaving_check(now, _last_inside(state)[0], g['since'])
            door = f", door #{n} in between" if n is not None else ", no door opening seen"
            end = (f"EXIT by the old rule {age:.0f}s after the ENTER{door}"
                   + (" → someone walking out: an ENTER/EXIT pair the check would have stopped"
                      if g['v0'] is False else " → an ENTER/EXIT pair"))
        else:
            v, why, n = door_gate.leaving_check(now, _last_inside(state)[0], g['since'])
            if v is None and g['v0'] is not None:
                end = f"not checked any more ({why})"
            elif g['v0'] is False and v:
                end = f"{why} → the ENTER was right (if enforced: ENTER {age:.0f}s late)"
            elif age >= cfg.LIVE_GATE_FOLLOW_SEC:
                if v is False and g['v0'] is False:
                    end = (f"no inside sighting for {cfg.LIVE_GATE_FOLLOW_SEC}s after the door shut ({why}) "
                           f"→ if enforced: no ENTER (walked out)")
                elif v is False:
                    end = (f"{why} — a door opening after the ENTER and not seen inside since "
                           f"→ walking out? (the check at the ENTER could not know)")
                else:
                    state.pop('gate_leave')     # nothing new: no line
                    return
        if end:
            state.pop('gate_leave')
            elog(f"🧪 LEAVE | {name} | ENTER (cam1 solo) then: {end}")
    except Exception as ex:
        state.pop('gate_leave', None)
        log_error("gate:leave", f"⚠️ LEAVE | follow failed: {type(ex).__name__}: {ex}")


def _execute_exit(face_folder, state, now, path, reason, last_cam, note=None):
    """One EXIT — the steps each EXIT path used to repeat inline (2026-11-06: moved here unchanged, so the
    G1 gate sits in one place). Returns False, doing nothing, while the gate holds it."""
    go, gate_lines = _gate_exit(face_folder, state, now, path)
    if not go:
        return False
    dur  = (datetime.now() - state['entered_at']).total_seconds() \
           if state['entered_at'] else 0
    name = state['name']
    state['inside']          = False
    state['entered_at']      = None
    state['entered_at_timestamp'] = None
    state['exit_pending']    = False
    state['exit_started_at'] = 0
    events._save_event_capture("EXIT", face_folder)
    with events.event_capture_lock:
        events.latest_event_type   = "EXIT"
        events.latest_event_person = name
    record_exit(name)
    if note:
        print(note)
    elog(f"🚪 EXIT  | {name} | {reason}")
    for line in gate_lines:
        elog(line)
    cam5 = st.cam5_would_line(face_folder, name, now, f"EXIT ({path})")   # 🧪 log-only, None = nothing to say
    if cam5:
        elog(cam5)
    threading.Thread(target=_do_notify_exit,
                     args=(name, face_folder, dur, cam_db_id(last_cam)),
                     daemon=True).start()
    return True


def _log_silent_enter(name, face_folder, cam_id):
    """DB row of a silent ENTER (session open again, for history and the restart restore) — no Telegram; the per-person
    notify state learns the latest state is ENTER (like a work-hours ENTER before 12-03)."""
    try:
        _person_event(face_folder, name, "ENTER", None)
    except Exception as ex:
        log_error("notify:silent", f"⚠️ NOTIFY | silent ENTER bookkeeping failed: {type(ex).__name__}: {ex}")
    log_room_event("ENTER", name, face_folder, cam_id)


def _do_enter(face_folder, state, now, reason, enter_cam, gate_lines=(), leave=False, check_silent=True):
    """One ENTER (the steps of the old ENTER branch, moved here unchanged 2026-12-04). LIVE_SILENT_REENTER: with no door
    opening in the last LIVE_SILENT_REENTER_DOOR_SEC the person was already inside (lost by the system) → inside again,
    DB row, no Telegram, no event photo. leave = 🧪 LEAVE follow-up (cam1 solo)."""
    silent = None
    if check_silent and cfg.LIVE_SILENT_REENTER:
        try:
            v, why = door_gate.recent_opening(now, cfg.LIVE_SILENT_REENTER_DOOR_SEC)
            silent = why if v is False else None
        except Exception as ex:
            log_error("gate:silent", f"⚠️ GATE | recent-opening check failed: {type(ex).__name__}: {ex}")
    state['inside']       = True
    state['entered_at']   = datetime.now()
    state['entered_at_timestamp'] = time.time()
    state['exit_pending'] = False
    _gate_entered(state, now)       # G1: since when they are known inside
    name = state['name']
    if silent:
        elog(f"🚪 ENTER | {name} | silent: {reason} — {silent} (already inside, seen late) · no Telegram")
        for line in gate_lines:
            elog(line)
        record_entry(name)
        threading.Thread(target=_log_silent_enter, args=(name, face_folder, cam_db_id(enter_cam)),
                         daemon=True).start()
        return
    elog(f"🚪 ENTER | {name} | {reason}")
    for line in gate_lines:
        elog(line)
    if leave:                       # 🧪 LEAVE: someone walking out? (log-only)
        for line in _leave_start(state, now):
            elog(line)
    record_entry(name)
    events._save_event_capture("ENTER", face_folder)
    with events.event_capture_lock:
        events.latest_event_type   = "ENTER"
        events.latest_event_person = name
    threading.Thread(target=_do_notify_enter,
                     args=(name, face_folder, cam_db_id(enter_cam)),
                     daemon=True).start()


# ── door shadow ENTER A / B → live ENTER (LIVE_SHADOW_ENTER, 2026-12-04) ──
# door_logic calls note_shadow_enter under ITS lock (door_logic.enter_fn) → only queue here; the next tick ENTERs.
_shadow_q = deque(maxlen=200)
SHADOW_ENTER_MAX_AGE = 120      # a queued shadow ENTER older than this is dropped (state machine stalled)


def note_shadow_enter(folder, rule, ts, detail=""):
    _shadow_q.append((folder, rule, ts, detail))


def _shadow_enters(now):
    """Inside person_state_lock, once a tick. Never raises."""
    while _shadow_q:
        try:
            folder, rule, ts, detail = _shadow_q.popleft()
            if not cfg.LIVE_SHADOW_ENTER or now - ts > SHADOW_ENTER_MAX_AGE:
                continue
            state = person_state.get(folder)
            if state is None:
                name = rules.display_name(folder) if cfg.SHOW_DISPLAY_NAMES else folder
                state = person_state[folder] = st.new_person_state(name)
            if state['inside']:
                dprint(f"🚪 (shadow ENTER {rule}) {state['name']}: already inside — nothing to do")
                continue
            # the shadow's 攝影機 4 read is an inside sighting (G1 measures from it; the opening they came in by
            # started before it, so it is never taken as their exit)
            state['last_seen'][3] = max(_scalar(state['last_seen'].get(3, 0)), ts)
            lines = []
            e = state.pop('gate_enter', None)
            if e is not None and not e.get('watch'):
                lines.append(f"🚧 GATE  | {state['name']} | ENTER ({e['reason']}) then: entered via door rule {rule} "
                             f"{now - e['since']:.0f}s later")
            _do_enter(folder, state, now, f"door rule {rule}", 3, lines, check_silent=False)
            state['gate_in_from'] = max(_scalar(state.get('gate_in_from') or 0), ts)
        except Exception as ex:
            log_error("state:shadow_enter", f"⚠️ STATE | shadow ENTER failed: {type(ex).__name__}: {ex}")


def unified_state_machine():
    """
    Background thread: sole decision-maker for ENTER/EXIT events (1 s tick).
    ENTER: cam1 solo / cam2 solo / yolo solo / cam1+cam2 cross.
    EXIT : EXIT_NEW_LOGIC door / exit-zone paths first, then the old absence
           path (PRESENCE → exit_pending → EXIT_CONFIRM) as fallback.
    Door gate (2026-11-06): every EXIT asks G1 and every ENTER resting on 攝影機 3 alone asks G2 whether the
    door really opened (LIVE_EXIT_NEEDS_DOOR / LIVE_ENTER_NEEDS_DOOR; False = log-only "🚧 GATE" lines).
    """
    while runtime.running:
        try:
            now = time.time()
            with person_state_lock:
                _shadow_enters(now)
                for face_folder, state in list(person_state.items()):
                    _gate_follow(face_folder, state, now)
                    _leave_follow(state, now)       # 🧪 LEAVE, log-only
                    cam1      = now - _scalar(state['last_seen'].get(1,      0)) < cfg.ENTRY_WINDOW_SEC
                    cam2      = now - _scalar(state['last_seen'].get(2,      0)) < cfg.ENTRY_WINDOW_SEC
                    cam3      = now - _scalar(state['last_seen'].get(3,      0)) < cfg.EXIT_WINDOW_SEC

                    # ── ENTER: Cam1 alone, Cam2+Cam1 cross-confirm, Cam2 solo, or YOLO solo ──
                    if not state['inside']:
                        cam1_conf  = _scalar(state.get('last_confidence', {}).get(1, 0.0))
                        cam2_conf  = _scalar(state.get('last_confidence', {}).get(2, 0.0))
                        yolo_seen  = now - _scalar(state['last_seen'].get('yolo', 0)) < cfg.ENTRY_WINDOW_SEC
                        yolo_conf  = _scalar(state.get('last_confidence', {}).get('yolo', 0.0))
                        cam2_unknown_block = (now - st.cam1_last_unknown_time) < cfg.ENTRY_WINDOW_SEC
                        cam1_solo  = cam1 and cam1_conf >= cfg.CAM2_SOLO_CONFIDENCE and not cam2_unknown_block
                        cam2_solo  = cfg.LIVE_CAM2_SOLO_ENTER and cam2 and cam2_conf >= cfg.CAM2_SOLO_CONFIDENCE
                        yolo_solo  = yolo_seen and yolo_conf >= cfg.CAM2_SOLO_CONFIDENCE
                        cross_conf = cam1 and cam2
                        # 只在「狀態真的變了」時寫 log：沒人在視野時
                        # cam/conf 全 0，舊寫法每秒都重複同樣一行 → 2.6M 行
                        state_sig = (state['inside'], cam1, cam2, yolo_seen, cam3,
                                     cam1_solo, cam2_solo, yolo_solo, cross_conf,
                                     cam2_unknown_block,
                                     round(cam1_conf, 1), round(cam2_conf, 1),
                                     round(yolo_conf, 1))
                        dprint_on_change(
                            f"state:{face_folder}", state_sig,
                            f"🏠 STATE {face_folder}: inside={state['inside']} cam1={cam1}({cam1_conf:.2f}) cam2={cam2}({cam2_conf:.2f}) yolo={yolo_seen}({yolo_conf:.2f}) cam3={cam3} → cam1_solo={cam1_solo}(block={cam2_unknown_block}) cam2_solo={cam2_solo} yolo_solo={yolo_solo} cross={cross_conf}",
                            heartbeat=300,
                        )
                        # B4 log-only: would the persistent-unknown rule block cam1_solo differently?
                        _blk_any  = (now - st.cam1_last_any_unknown_time) < cfg.ENTRY_WINDOW_SEC
                        _blk_pers = (now - st.cam1_last_persistent_unknown_time) < cfg.ENTRY_WINDOW_SEC
                        if cam1 and cam1_conf >= cfg.CAM2_SOLO_CONFIDENCE and _blk_any != _blk_pers:
                            dprint_on_change(
                                f"b4:{face_folder}", (_blk_any, _blk_pers),
                                f"🧪 B4 {face_folder}: cam1_solo blocked={_blk_any} (any unidentified track) "
                                f"vs blocked={_blk_pers} (only tracks unidentified >= UNKNOWN_DEFER_SEC) "
                                f"— in use: {'persistent' if cfg.CAM1_BLOCK_PERSISTENT_UNKNOWN_ONLY else 'any'}",
                                heartbeat=60,
                            )
                        _phase0_compare_log(face_folder, state, now, branch='ENTER',
                                            old_decision='ENTER' if (cam1_solo or cam2_solo or cross_conf or yolo_solo) else 'STAY')
                        if cam1_solo or cam2_solo or cross_conf or yolo_solo:
                            reason = ("cam1 solo" if cam1_solo else
                                      "cam2 solo" if cam2_solo else
                                      "yolo solo" if yolo_solo else
                                      "cam1+cam2 cross")
                            # G2: an ENTER that rests on 攝影機 3 (looks out) alone needs a door opening
                            go, gate_lines = _gate_enter(face_folder, state, now, reason,
                                                         gated=not (cam1_solo or yolo_solo))
                            if not go:
                                continue
                            # DB cam_id = 觸發 ENTER 的鏡頭（舊寫法一律寫 1）
                            enter_cam = (1 if cam1_solo else
                                         2 if cam2_solo else
                                         'yolo' if yolo_solo else
                                         1)
                            _do_enter(face_folder, state, now, reason, enter_cam, gate_lines, leave=cam1_solo)

                    # ── EXIT: Last-door-seen + disappearance + other-cam veto (Phase 2) ──
                    else:
                        # State machine tick: check EXIT logic per config flags
                        if cfg.EXIT_NEW_LOGIC:
                            # Phase 2 rule: EXIT only if person was seen in door zone
                            # then no cam2/cam3/yolo sees them for confirm window
                            # (CAM1 = entrance, seeing someone there is normal for both enter/exit)
                            last_door_seen = _scalar(state.get('last_door_seen', 0))
                            door_cooled = (now - last_door_seen) > cfg.EXIT_CONFIRM_DELAY_SEC if last_door_seen else False
                            
                            # Exit zone logic (CAM3): if seen in exit zone then disappears → EXIT
                            last_exit_zone_seen = _scalar(state.get('last_exit_zone_seen', 0))
                            exit_zone_cooled = (now - last_exit_zone_seen) > cfg.EXIT_CONFIRM_DELAY_SEC if last_exit_zone_seen else False
                            
                            # Check cameras for presence (EXCLUDING CAM1 - entrance)
                            # CAM1 sees people at door during BOTH enter and exit → not a veto
                            yolo_still_sees = now - _scalar(state['last_seen'].get('yolo', 0)) < cfg.PRESENCE_WINDOW_SEC
                            cam2_still_sees = now - _scalar(state['last_seen'].get(2, 0)) < cfg.PRESENCE_WINDOW_SEC
                            cam3_still_sees = now - _scalar(state['last_seen'].get(3, 0)) < cfg.PRESENCE_WINDOW_SEC
                            # 攝影機 5 (logical 4, inside): has a last_seen only with CAM5_LIVE_SIGHTINGS
                            cam5_still_sees = now - _scalar(state['last_seen'].get(4, 0)) < cfg.PRESENCE_WINDOW_SEC
                            still_sees = cam2_still_sees or cam3_still_sees or yolo_still_sees or cam5_still_sees
                            
                            # If person was seen in door AND no indoor/exit cams see them after delay → EXIT
                            # YOLO-desk veto (กติกาเดียวกับ old logic): กล้องสุดท้ายที่เห็นคือ YOLO (全景/โต๊ะ)
                            # → นั่งทำงานใต้กล้อง 全景 (มุมอับของกล้องอื่น) → ห้าม auto-EXIT
                            _last_cam_new, _ = max(
                                ((c, t) for c, t in state['last_seen'].items() if _scalar(t) > 0),
                                key=lambda x: _scalar(x[1]), default=(None, 0))
                            desk_veto = _last_cam_new == 'yolo'
                            # MIN_STAY guard: เพิ่งเข้า (< MIN_STAY_SEC) → ห้าม EXIT ทุกเส้นทาง
                            # (ป้องกัน "เข้าห้องแล้วโดน EXIT ตามหลัง" ตอนเดินผ่าน door/exit zone)
                            _entered_ts_new = _scalar(state.get('entered_at_timestamp', 0))
                            min_stay_ok = (now - _entered_ts_new) >= cfg.MIN_STAY_SEC if _entered_ts_new else True
                            if last_door_seen and door_cooled and not still_sees and not desk_veto and min_stay_ok:
                                _execute_exit(face_folder, state, now, "door path",
                                              "seen in door, then disappeared (indoor/exit cams clear)",
                                              _last_cam_new)
                            # If person was seen in door but still seen by indoor/exit cams → cancel EXIT
                            elif last_door_seen and door_cooled and still_sees:
                                src = "CAM2" if cam2_still_sees else ("CAM3" if cam3_still_sees else ("YOLO" if yolo_still_sees else "CAM5(攝影機5)"))
                                # คนที่อยู่ในห้องปกติจะตรงเงื่อนไขนี้ทุก tick — พิมพ์เต็มเฉพาะ tick ที่
                                # มี exit_pending จริง (transition) ส่วนที่เหลือเขียนเฉพาะตอน src เปลี่ยน
                                # (dprint เขียนลงไฟล์เสมอ → เดิมได้ 1 บรรทัด/วินาที/คน)
                                if state['exit_pending']:
                                    state['exit_pending']    = False
                                    state['exit_started_at'] = 0
                                    print(f"↩️ EXIT CANCELLED: {state['name']} — {src} still visible (door logic)")
                                else:
                                    dprint_on_change(
                                        f"door_cancel:{face_folder}", src,
                                        f"↩️ (door logic) {state['name']}: no EXIT — {src} still visible",
                                        heartbeat=300,
                                    )
                            # If person was seen in exit zone AND no cams see them after delay → EXIT
                            elif last_exit_zone_seen and exit_zone_cooled and not still_sees and not desk_veto and min_stay_ok:
                                _execute_exit(face_folder, state, now, "exit-zone path",
                                              "seen in exit zone, then disappeared (indoor/exit cams clear)",
                                              _last_cam_new)
                            # If person was seen in exit zone but still seen by indoor/exit cams → cancel EXIT
                            elif last_exit_zone_seen and exit_zone_cooled and still_sees:
                                src = "CAM2" if cam2_still_sees else ("CAM3" if cam3_still_sees else ("YOLO" if yolo_still_sees else "CAM5(攝影機5)"))
                                if state['exit_pending']:
                                    state['exit_pending']    = False
                                    state['exit_started_at'] = 0
                                    print(f"↩️ EXIT CANCELLED: {state['name']} — {src} still visible (exit zone logic)")
                                else:
                                    dprint_on_change(
                                        f"zone_cancel:{face_folder}", src,
                                        f"↩️ (exit zone logic) {state['name']}: no EXIT — {src} still visible",
                                        heartbeat=300,
                                    )
                            # If person never seen in door or exit zone → use old absence path as fallback
                            else:
                                # Fall through to old logic below
                                pass
                        # Old absence-based EXIT path (fallback so nobody gets stuck INSIDE)
                        last_seen_cams = state.get('last_seen', {})
                        last_active_cam, last_active_time = max(
                            ((c, t) for c, t in last_seen_cams.items() if _scalar(t) > 0),
                            key=lambda x: _scalar(x[1]),
                            default=(None, 0),
                        )
                        at_desk   = last_active_cam == 'yolo'
                        gone_secs = now - _scalar(last_active_time) if last_active_time else float('inf')
                        absent    = gone_secs > cfg.PRESENCE_WINDOW_SEC

                        _phase0_compare_log(face_folder, state, now, branch='EXIT',
                                            old_decision=('PENDING' if state.get('exit_pending') else
                                                          ('TRIGGER' if (absent and not at_desk) else 'STAY')))
                        # 室內者的週期性快照（狀態沒變 → 最多每 5 分鐘一行），
                        # 取代舊 PHASE0 每秒一行的雜訊，用來追蹤「為什麼沒 EXIT」
                        _door_age = now - _scalar(state.get('last_door_seen', 0)) \
                            if _scalar(state.get('last_door_seen', 0)) else -1
                        _zone_age = now - _scalar(state.get('last_exit_zone_seen', 0)) \
                            if _scalar(state.get('last_exit_zone_seen', 0)) else -1
                        _door_active = 0 <= _door_age < cfg.PRESENCE_WINDOW_SEC
                        _door_cool   = _door_age >= cfg.EXIT_CONFIRM_DELAY_SEC
                        _zone_active = 0 <= _zone_age < cfg.PRESENCE_WINDOW_SEC
                        _zone_cool   = _zone_age >= cfg.EXIT_CONFIRM_DELAY_SEC
                        dprint_on_change(
                            f"state_exit:{face_folder}",
                            (last_active_cam, bool(state.get('exit_pending')), at_desk, absent,
                             _door_active, _door_cool, _zone_active, _zone_cool),
                            f"🏠 STATE {face_folder}: inside=True last_cam={last_active_cam} "
                            f"gone={gone_secs:.0f}s door_age={_door_age:.0f}s "
                            f"exitzone_age={_zone_age:.0f}s pending={state.get('exit_pending')} "
                            f"at_desk={at_desk}",
                            heartbeat=300,
                        )
                        if not cfg.LIVE_ABSENCE_EXIT:
                            if state['exit_pending']:       # set by nothing else today; never left pending
                                state['exit_pending']    = False
                                state['exit_started_at'] = 0
                            if absent and not at_desk:
                                dprint_on_change(f"absence_off:{face_folder}", round(_scalar(last_active_time)),
                                                 f"🧪 ABSENCE {state['name']}: unseen {gone_secs:.0f}s by every camera "
                                                 f"— the old absence path would start an EXIT (LIVE_ABSENCE_EXIT off)",
                                                 heartbeat=3600)
                        elif absent and not at_desk and not state['exit_pending']:
                            state['exit_pending']    = True
                            state['exit_started_at'] = now
                            print(f"🚶 EXIT PENDING: {state['name']} — ไม่เห็น {gone_secs:.0f}s (ทุกกล้อง)")
                        elif at_desk and not state['exit_pending']:
                            pass  # นั่งทำงานที่โต๊ะ → ไม่ trigger exit

                        # Stage 2: After delay, check if any cam still sees them
                        if state['exit_pending']:
                            waited      = now - _scalar(state['exit_started_at'])
                            entered_ago = now - _scalar(state.get('entered_at_timestamp', 0))

                            # Check cameras for presence (EXCLUDING CAM1 - entrance)
                            yolo_still_sees = now - _scalar(state['last_seen'].get('yolo', 0)) < cfg.PRESENCE_WINDOW_SEC
                            cam2_still_sees = now - _scalar(state['last_seen'].get(2, 0)) < cfg.PRESENCE_WINDOW_SEC
                            cam3_still_sees = now - _scalar(state['last_seen'].get(3, 0)) < cfg.PRESENCE_WINDOW_SEC
                            # 攝影機 5 (logical 4, inside): has a last_seen only with CAM5_LIVE_SIGHTINGS
                            cam5_still_sees = now - _scalar(state['last_seen'].get(4, 0)) < cfg.PRESENCE_WINDOW_SEC
                            still_sees = cam2_still_sees or cam3_still_sees or yolo_still_sees or cam5_still_sees

                            # Grace period: if just entered (< 30s), never allow EXIT
                            # regardless of whether cameras see the person (covers blind spots)
                            just_entered = entered_ago < cfg.MIN_STAY_SEC
                            if just_entered:
                                state['exit_pending']    = False
                                state['exit_started_at'] = 0
                                print(f"↩️ EXIT IGNORED (grace): {state['name']} entered {entered_ago:.0f}s ago")
                                continue

                            if waited > cfg.EXIT_MAX_WAIT_SEC:
                                if still_sees:
                                    # กล้องยังเห็นคนอยู่ → ไม่ใช่ exit จริง ยกเลิก
                                    state['exit_pending']    = False
                                    state['exit_started_at'] = 0
                                    src = "CAM2" if cam2_still_sees else ("CAM3" if cam3_still_sees else ("YOLO" if yolo_still_sees else "CAM5(攝影機5)"))
                                    print(f"↩️ EXIT TIMEOUT CANCELLED: {state['name']} — {src} still visible")
                                else:
                                    # Timeout fallback — waited too long, force EXIT
                                    _execute_exit(face_folder, state, now, "absence timeout",
                                                  f"timeout: waited > {cfg.EXIT_MAX_WAIT_SEC}s", last_active_cam,
                                                  note=f"⏱️ EXIT TIMEOUT: {state['name']} (waited {cfg.EXIT_MAX_WAIT_SEC}s)")
                            elif waited >= cfg.EXIT_CONFIRM_DELAY_SEC:
                                if not still_sees:
                                    # no camera sees them → person has left the room
                                    _execute_exit(face_folder, state, now, "absence",
                                                  "所有鏡頭都看不見", last_active_cam)
                                else:
                                    # still sees → cancel EXIT (exclude CAM1)
                                    src = "CAM2" if cam2_still_sees else ("CAM3" if cam3_still_sees else ("YOLO" if yolo_still_sees else "CAM5(攝影機5)"))
                                    state['exit_pending']    = False
                                    state['exit_started_at'] = 0
                                    print(f"↩️ EXIT CANCELLED: {state['name']} — {src} still visible")

            st.save_runtime_state(now)      # who is inside → room_state.json (restart restore), every 15 s
        except Exception as e:
            print(f"❌ STATE MACHINE: error - {e}")
            # 舊寫法只 print 到 console → log 檔看不到 tick 是否出錯
            log_error("state_machine", f"❌ STATE MACHINE | {type(e).__name__}: {e}")
        time.sleep(1)