"""🧪 FACE_POOL (2026-12-03, LOG-ONLY): decide on several face reads of one track together, not on one read.

Today every read is judged alone: one blurry or small face → "unknown", one odd frame → a wrong member. Here each
track (one person box followed by a tracker: the live 攝影機 2/3/4/5 loop, the live 攝影機 1 face loop, the shadow
reader) keeps the embeddings of its face reads. After every read the weighted mean of them (a clear, large, frontal
face weighs more) is judged by the SAME rule the system uses for one read (live: face_utils.judge_embedding,
shadow: door_vision.judge). Nothing reads the result: the comparison goes to the logs.

  tuning_log.txt   POOL lines when the pooled answer differs from the one-read answer, POOLEND per track
  detailed_log.txt every FACE_POOL_SUMMARY_SEC: `🧪 POOL live|shadow 攝影機 N last M min: T tracks with ≥ 2 face reads —
                   one read identified a, pooled identified b (pooled only {...}, one read only c, different person d,
                   pooled earlier in e tracks by s s), split f`

Safety: a read whose embedding is far from the track's pool (cosine < FACE_POOL_SPLIT_SIM) is set aside, not averaged;
a second far read right after it that looks like the first (the tracker passed the box to someone else, or two
people crossed) closes the pool and starts a new one from those two, so two people are never averaged and one odd
frame does not break a pool. The same crop read twice (live best-frame buffer) is averaged once.
Every entry point swallows its own errors: a bug here never reaches a detection loop.
"""
import threading
import time

import numpy as np

from . import config as cfg
from . import tuning_log as tl
from .log_utils import dprint, log_error

_lock = threading.Lock()
_pools = {}            # (kind, cam, tid) -> pool dict
_stats = {}            # kind -> cam -> counters
_since = {}            # kind -> start of the current summary period


def mode():
    """"log" or "off" (an enforcing "on" is not built: the log numbers come first)."""
    return "log" if getattr(cfg, "FACE_POOL", "off") == "log" else "off"


def weight(det, fw, yaw, pitch):
    """How much one read counts: detector score × face size (full weight from FACE_POOL_FULL_FACE_PX) × how frontal."""
    size = min(1.0, max(0.2, (fw or 0.0) / cfg.FACE_POOL_FULL_FACE_PX))
    if yaw is None or pitch is None:
        pose = 0.6
    else:
        pose = max(0.2, float(np.cos(np.radians(min(abs(yaw), 89.0))) * np.cos(np.radians(min(abs(pitch), 89.0)))))
    return float(max(0.05, det or 0.0) * size * pose)


def _new(ts):
    return {'embs': [], 'reads': 0, 'first_ts': ts, 'last_ts': ts, 'single': [], 'pooled': [],
            'single_first': None, 'pooled_first': None, 'mean': None}


def _who(x):
    return x if x else "unknown"


def _tile(cam):
    return 1 if cam == 'yolo' else cam + 1


def _finish(kind, cam, tid, p, why="ended"):
    """A track's pool is over → tallies (only tracks with ≥ 2 face reads can differ) + one POOLEND line."""
    if len(p['embs']) + p.get('dropped', 0) < 2:      # one face read: pooled = one read, nothing to compare
        return
    st = _stats.setdefault(kind, {}).setdefault(cam, {
        'tracks': 0, 'single': 0, 'pooled': 0, 'pooled_only': {}, 'single_only': 0, 'differ': 0,
        'earlier': 0, 'gain': 0.0, 'split': 0, 'aside': 0})
    s_names, p_names = set(p['single']), set(p['pooled'])
    st['tracks'] += 1
    st['single'] += bool(s_names)
    st['pooled'] += bool(p_names)
    if p_names and not s_names:
        f = p['pooled_first'][2]
        st['pooled_only'][f] = st['pooled_only'].get(f, 0) + 1
    elif s_names and not p_names:
        st['single_only'] += 1
    differ = len(s_names | p_names) > 1
    st['differ'] += differ
    if s_names and p_names and p['pooled_first'][1] < p['single_first'][1]:
        st['earlier'] += 1
        st['gain'] += p['single_first'][1] - p['pooled_first'][1]
    if why == "split":
        st['split'] += 1
    st['aside'] += p.get('outliers', 0)
    tl.tlog(cam, 'POOLEND',
            f"{kind} tid={tid} {why}: {p['reads']} face reads in {p['last_ts'] - p['first_ts']:.0f}s — one read "
            f"{'/'.join(sorted(s_names)) or 'never'}"
            f"{'' if not p['single_first'] else ' (first at read ' + str(p['single_first'][0]) + ')'}, pooled "
            f"{'/'.join(sorted(p_names)) or 'never'}"
            f"{'' if not p['pooled_first'] else ' (first at read ' + str(p['pooled_first'][0]) + ')'}"
            f"{', ' + str(p['outliers']) + ' odd read(s) set aside' if p.get('outliers') else ''}"
            f"{' (one read named ' + '/'.join(sorted(set(p['aside_named']))) + ')' if p.get('aside_named') else ''}"
            f"{' — DIFFERENT PERSON' if differ else ''}")


def _sweep(now):
    idle = cfg.FACE_POOL_IDLE_SEC
    for key in [k for k, p in _pools.items() if now - p['last_ts'] > idle]:
        _finish(key[0], key[1], key[2], _pools.pop(key))


def _summary(now):
    lines = []
    for kind in list(_stats) + [k for k in _since if k not in _stats]:
        since = _since.setdefault(kind, now)
        if now - since < cfg.FACE_POOL_SUMMARY_SEC:
            continue
        mins = (now - since) / 60
        for cam, v in sorted(_stats.get(kind, {}).items(), key=lambda kv: str(kv[0])):
            lines.append(f"🧪 POOL {kind} 攝影機 {_tile(cam)} last {mins:.0f} min: {v['tracks']} tracks with ≥2 face "
                         f"reads — one read identified {v['single']}, pooled identified {v['pooled']} (pooled only "
                         f"{v['pooled_only'] or 0}, one read only {v['single_only']}, different person {v['differ']}, "
                         f"pooled earlier in {v['earlier']} tracks"
                         f"{' by ' + format(v['gain'] / v['earlier'], '.1f') + 's' if v['earlier'] else ''}), "
                         f"split {v['split']}, odd reads set aside {v.get('aside', 0)} — FACE_POOL={mode()}")
        _stats.pop(kind, None)
        _since[kind] = now
    return lines


def add(kind, cam, tid, info, single, ts, judge):
    """One face read of track tid. info = {'emb', 'fw', 'fh', 'det', 'yaw', 'pitch'} (emb normalised; a read with no
    usable face has no emb → only counted). single = face folder the one-read rule accepted, else None.
    judge(mean_emb, fw, fh) → (folder or None, conf, why). Returns (pooled folder or None, conf, n) once the track has
    ≥ 2 embeddings, else None. Never raises."""
    if mode() == "off" or tid is None:
        return None
    try:
        lines, out = [], None
        with _lock:
            _since.setdefault(kind, ts)
            _sweep(ts)
            key = (kind, cam, tid)
            p = _pools.get(key)
            if p is None:
                p = _pools[key] = _new(ts)
            emb = info.get('emb') if info else None
            if emb is not None and p['embs'] and float(np.dot(emb, p['embs'][-1][0])) > 0.999:
                emb = None      # the same crop read again (live: best-frame buffer) → counted, not averaged twice
            if emb is not None and p['mean'] is not None and float(np.dot(emb, p['mean'])) < cfg.FACE_POOL_SPLIT_SIM:
                sim = float(np.dot(emb, p['mean']))
                aside = p.get('aside')
                if aside is not None and float(np.dot(emb, aside[0])) >= cfg.FACE_POOL_SPLIT_SIM:
                    # two far reads in a row that agree with each other: someone else has this track now
                    tl.tlog(cam, 'POOL', f"{kind} tid={tid} split: 2 faces far from the track's other reads "
                                         f"(cos {sim:.2f} < {cfg.FACE_POOL_SPLIT_SIM}) and alike → new pool "
                                         f"(someone else?)")
                    _finish(kind, cam, tid, p, "split")
                    p = _pools[key] = _new(aside[2])
                    p['reads'] = 1
                    p['embs'].append(aside[:5])
                    if aside[5]:
                        p['single'].append(aside[5])
                        p['single_first'] = (1, aside[2], aside[5])
                else:
                    # one far read: kept aside, not averaged (one odd / blurry frame must not break the pool)
                    # its one-read answer stays with it (a new pool on a split, else only noted in POOLEND)
                    p['aside'] = (emb, weight(info.get('det'), info.get('fw'), info.get('yaw'), info.get('pitch')),
                                  ts, info.get('fw') or 0.0, info.get('fh') or 0.0, single)
                    p['outliers'] = p.get('outliers', 0) + 1
                    if single:
                        p.setdefault('aside_named', []).append(single)
                    p['reads'] += 1
                    p['last_ts'] = ts
                    return None
            elif emb is not None:
                p.pop('aside', None)
            p['reads'] += 1
            p['last_ts'] = ts
            if single:
                p['single'].append(single)
                if p['single_first'] is None:
                    p['single_first'] = (p['reads'], ts, single)
            if emb is not None:
                w = weight(info.get('det'), info.get('fw'), info.get('yaw'), info.get('pitch'))
                p['embs'].append((emb, w, ts, info.get('fw') or 0.0, info.get('fh') or 0.0))
                if len(p['embs']) > cfg.FACE_POOL_MAX:
                    p['embs'].pop(0)
                    p['dropped'] = p.get('dropped', 0) + 1
                m = sum(e[1] * e[0] for e in p['embs'])
                p['mean'] = (m / np.linalg.norm(m)).astype(np.float32)
            if len(p['embs']) >= 2 and emb is not None:
                fw = max(x[3] for x in p['embs'])
                fh = max(x[4] for x in p['embs'])
                folder, conf, why = judge(p['mean'], fw, fh)
                out = (folder, conf, len(p['embs']))
                if folder:
                    p['pooled'].append(folder)
                    if p['pooled_first'] is None:
                        p['pooled_first'] = (p['reads'], ts, folder)
                if (folder or None) != (single or None):
                    tl.tlog(cam, 'POOL', f"{kind} tid={tid} read {p['reads']}: one read → {_who(single)} | pooled "
                                         f"({len(p['embs'])} faces) → {_who(folder)} {conf:.2f} ({why})")
            lines = _summary(ts)
        for line in lines:
            dprint(line)
        return out
    except Exception as e:
        log_error(f"pool:{kind}", f"⚠️ POOL | {kind} cam {cam} failed (log-only): {type(e).__name__}: {e}")
        return None


def flush(now=None):
    """Close every pool (tests; not needed in the running system — idle pools close on the next read)."""
    now = time.time() if now is None else now
    with _lock:
        for key in list(_pools):
            _finish(key[0], key[1], key[2], _pools.pop(key))


def _reset_for_tests():
    with _lock:
        _pools.clear()
        _stats.clear()
        _since.clear()
