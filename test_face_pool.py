"""Tests for 🧪 FACE_POOL (detection/face_pool.py, 2026-12-03, log-only): several face reads of one track judged together.
No cameras, no DB, no Telegram, no log files (every logger is detached; the face model is a fake).
  A. flags
  B. face_utils: emb_out never changes a result; judge_embedding = recognize_face's decision for one read
  C. door_vision.judge = the shadow's old inline acceptance rule
  D. the pool: weights, blurry reads pooled into a match, one odd read set aside, a second person split off,
     the same crop once, idle close + tallies, POOLEND, the hourly summary, never raises, "off"
  E. hooks: live loops (detector._pool_live) and the shadow reader — decisions identical with the pool on / off
  --model: the real face model on detection/captures/*.jpg — judge_embedding = recognize_face on real faces
Run: python -X utf8 test_face_pool.py [--model]"""
import glob
import inspect
import logging
import os
import sys
import types

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from detection import log_utils as lu  # noqa: E402

for _lg in (lu.detailed_logger, lu.event_logger):      # never write test lines into the real log files
    for _h in list(_lg.handlers):
        _lg.removeHandler(_h)
    _lg.addHandler(logging.NullHandler())

from detection import tuning_log as _tl  # noqa: E402

for _h in list(_tl._logger.handlers):               # nor into detection/tuning_log.txt
    _tl._logger.removeHandler(_h)
_tl._logger.addHandler(logging.NullHandler())

from access_control import door_logic as dl  # noqa: E402

for _h in list(dl._logger.handlers):               # nor into detection/door_shadow_log.txt
    dl._logger.removeHandler(_h)
dl._logger.addHandler(logging.NullHandler())
SINK = []
dl.test_sink = SINK

from detection import config as dcfg  # noqa: E402
from detection import door_vision as dv  # noqa: E402
from detection import face_pool as fp  # noqa: E402
from detection import face_utils as fu  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  [{extra}]" if extra and not cond else ""))


def unit(v):
    v = np.asarray(v, np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


rng = np.random.default_rng(7)
E1, E2, E3 = (unit(rng.normal(size=512)) for _ in range(3))


def near(base, sim, seed):
    """A unit vector with cosine ≈ sim to base (random direction otherwise)."""
    r = np.random.default_rng(seed).normal(size=512).astype(np.float32)
    r -= np.dot(r, base) * base
    r = unit(r)
    return unit(sim * base + np.sqrt(max(0.0, 1 - sim * sim)) * r)


# ═══ A ═══════════════════════════════════════════════════════════════════════════
print("== A. flags ==")
check("FACE_POOL = \"log\" (log-only), mode() = log", dcfg.FACE_POOL == "log" and fp.mode() == "log")
check("split threshold 0.30, idle 20 s, newest 10, summary hourly",
      dcfg.FACE_POOL_SPLIT_SIM == 0.30 and dcfg.FACE_POOL_IDLE_SEC == 20 and dcfg.FACE_POOL_MAX == 10
      and dcfg.FACE_POOL_SUMMARY_SEC == 3600)

# ═══ B. face_utils ═══════════════════════════════════════════════════════════════
print("== B. face_utils: emb_out + judge_embedding ==")
real = {k: getattr(fu, k) for k in ("_get_app", "_ensure_db")}
fu._ensure_db = lambda: None


def face(det=0.9, size=120, emb=E1, pose=(5.0, -10.0, 0.0)):
    return types.SimpleNamespace(det_score=det, bbox=np.array([0, 0, size, size], np.float32), embedding=emb,
                                 pose=np.array(pose, np.float32) if pose is not None else None)


FACES = []
fu._get_app = lambda: types.SimpleNamespace(get=lambda img: list(FACES))
with fu._db_lock:
    saved_db = dict(fu._db)
    fu._db.clear()
    # std2 has two photos, std002 one; E3 = nobody
    fu._db.update({"std2": [E1, near(E1, 0.8, 11)], "std002": [E2]})
img = np.zeros((120, 120, 3), np.uint8)
mid12 = unit(E1 + E2)                     # between two members → ambiguous
cases = {
    "match (far from 2nd)": [face()],
    "far (stranger)": [face(emb=E3)],
    "just inside 攝影機 3 threshold": [face(emb=near(E1, 0.53, 3))],
    "just outside": [face(emb=near(E1, 0.50, 4))],
    "ambiguous between two members": [face(emb=mid12)],
    "small face (penalty, cam None)": [face(size=40, emb=near(E1, 0.56, 5))],
    "no pose": [face(pose=None)],
}
same, filled = True, True
bad = []
for label, faces in cases.items():
    for cam in (0, 1, 2, 3, None):
        for per_person in (False, True):
            fu.MARGIN_PER_PERSON_ENFORCE = per_person
            FACES[:] = faces
            plain = fu.recognize_face(img, [], cam_id=cam, quiet=True)
            eo = {}
            withe = fu.recognize_face(img, [], cam_id=cam, quiet=True, emb_out=eo)
            if plain != withe:
                same = False
                bad.append((label, cam, "result changed"))
            if not eo or abs(np.linalg.norm(eo['emb']) - 1) > 1e-5:
                filled = False
                bad.append((label, cam, "emb_out empty"))
                continue
            got = fu.judge_embedding(eo['emb'], cam, eo['fw'], eo['fh'])[0]
            want = plain.get("face_folder") if plain.get("status") != "unknown" else None
            if got != want:
                bad.append((label, cam, per_person, got, want))
fu.MARGIN_PER_PERSON_ENFORCE = False
check("emb_out never changes recognize_face's result (7 cases × 5 cameras × 2 margin modes)", same, bad[:3])
check("emb_out filled with a unit embedding when a face passed the gates", filled, bad[:3])
check("judge_embedding gives recognize_face's decision for one read, every case", not bad, bad[:5])
FACES[:] = [face(pose=(12.0, -30.0, 2.0), det=0.77, size=64)]
eo = {}
fu.recognize_face(img, [], cam_id=2, quiet=True, emb_out=eo)
check("emb_out: fw / fh / det / pitch / yaw from the face", eo['fw'] == 64 and eo['fh'] == 64
      and abs(eo['det'] - 0.77) < 1e-6 and eo['pitch'] == 12.0 and eo['yaw'] == -30.0, eo)
FACES[:] = [face(pose=None)]
eo = {}
fu.recognize_face(img, [], cam_id=2, quiet=True, emb_out=eo)
check("emb_out: no pose → yaw / pitch None", eo['yaw'] is None and eo['pitch'] is None)
for label, faces in {"no face": [], "low quality": [face(det=0.1)], "too small": [face(size=8)]}.items():
    FACES[:] = faces
    eo = {}
    fu.recognize_face(img, [], cam_id=2, quiet=True, emb_out=eo)
    check(f"emb_out stays empty: {label}", eo == {})
for k, v in real.items():
    setattr(fu, k, v)

# ═══ C. door_vision.judge ═══════════════════════════════════════════════════════════
print("== C. door_vision.judge = the old inline rule ==")


def old_rule(E, labels, emb, cam):
    prof = fu.CAM_PROFILE.get(cam, {})
    r = {'best': None, 'best_d': None, 'second': None, 'second_d': None, 'accepted': False, 'reason': None}
    d = 1.0 - E @ emb
    order = np.argsort(d)
    r['best'], r['best_d'] = labels[order[0]], float(d[order[0]])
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


labels = ["std2", "std2", "std002", "Std001"]
E = np.stack([E1, near(E1, 0.8, 11), E2, E3])
diff = []
probes = [E1, E2, E3, mid12, unit(E1 + E3), near(E1, 0.55, 1), near(E2, 0.47, 2), near(E3, 0.6, 8)] + \
         [unit(rng.normal(size=512) + 3 * E[i % 4]) for i in range(40)]
for i, p in enumerate(probes):
    for cam in (0, 1, 2, 3, 4):
        if dv.judge(E, labels, p, cam) != old_rule(E, labels, p, cam):
            diff.append((i, cam))
check(f"same answer on {len(probes)} embeddings × 5 cameras", not diff, diff[:5])
check("one-photo database (no second) → accepted when close", dv.judge(E[:1], labels[:1], E1, 2)['accepted'])
src = inspect.getsource(dv._Reader.read)
check("_Reader.read uses judge (one rule for read and pool)", "r.update(judge(E, self.labels, emb, cam))" in src)

# ═══ D. the pool ═════════════════════════════════════════════════════════════════
print("== D. the pool ==")
TL, DP, ERR = [], [], []
real_p = (fp.tl.tlog, fp.dprint, fp.log_error)
fp.tl.tlog = lambda cam, ev, msg: TL.append((cam, ev, msg))
fp.dprint = DP.append
fp.log_error = lambda key, msg, interval=60: ERR.append((key, msg))
with fu._db_lock:
    fu._db.clear()
    fu._db.update({"std2": [E1], "std002": [E2]})
J = lambda e, fw, fh: fu.judge_embedding(e, 2, fw, fh)     # noqa: E731  攝影機 3 rule: d ≤ 0.48


def info(e, fw=60.0, det=0.8, yaw=0.0, pitch=0.0):
    return {'emb': e, 'fw': fw, 'fh': fw * 1.2, 'det': det, 'yaw': yaw, 'pitch': pitch}


def single_of(e):
    f, _, _ = J(e, 60, 72)
    return f


check("weight: large frontal clear face > small face > side-on > no pose rule kept",
      fp.weight(0.8, 80, 0, 0) > fp.weight(0.8, 20, 0, 0) and fp.weight(0.8, 80, 0, 0) > fp.weight(0.8, 80, 60, 0)
      and abs(fp.weight(0.8, 80, None, None) - 0.8 * 0.6) < 1e-6 and fp.weight(0, 0, 89, 89) > 0)

# blurry reads of std2 from one walk-by: they share that moment's light / angle (SESSION, cos 0.6 to the enrolled
# face) plus their own per-frame noise → each alone cos ≈ 0.45 (d 0.55 > 0.48 → unknown); the mean loses the
# per-frame noise, keeps the session → closer to std2
fp._reset_for_tests()
TL.clear()
SESSION = near(E1, 0.6, 99)
blur = [near(SESSION, 0.75, 100 + i) for i in range(5)]
alone = [single_of(b) for b in blur]
outs = [fp.add('live', 2, 7, info(b), single_of(b), 1000.0 + i, J) for i, b in enumerate(blur)]
check("5 blurry std2 reads: each alone → unknown", alone == [None] * 5, alone)
check("first read → no pooled answer yet (one face)", outs[0] is None)
pooled = [o[0] if o else None for o in outs]
check("pooled → std2 from a few reads on", pooled[-1] == "std2" and outs[-1][2] == 5, outs)
first = next(i for i, x in enumerate(pooled) if x)
check(f"a POOL line for each read where pooled ≠ one read (from read {first + 1})",
      sum(1 for c, e, m in TL if e == 'POOL' and "one read → unknown | pooled" in m and "→ std2" in m) == 5 - first, TL)
fp.flush()
end = [m for c, e, m in TL if e == 'POOLEND']
check("POOLEND: one read never, pooled std2", len(end) == 1 and "one read never" in end[0] and "pooled std2" in end[0]
      and "DIFFERENT" not in end[0], end)
st = fp._stats['live'][2]
check("tallies: 1 track, one read 0, pooled 1, pooled only {std2: 1}, different 0",
      st['tracks'] == 1 and st['single'] == 0 and st['pooled'] == 1 and st['pooled_only'] == {"std2": 1}
      and st['differ'] == 0, st)

# reads that do not look alike at all (cos ≈ 0.2 to each other) are set aside, not averaged
fp._reset_for_tests()
outs = [fp.add('live', 2, 8, info(near(E1, 0.45, 150 + i)), None, 1000.0 + i, J) for i in range(4)]
p8 = fp._pools[('live', 2, 8)]
check("reads unlike each other (cos ≈ 0.2): set aside, never averaged, no name",
      all(o is None for o in outs) and len(p8['embs']) == 1 and p8['outliers'] == 3, (outs, p8.get('outliers')))
fp.flush()

# a stranger: many reads far from everyone → pooled stays unknown (averaging does not invent a member)
fp._reset_for_tests()
TL.clear()
outs = [fp.add('shadow', 3, 1, info(near(E3, 0.7, 200 + i)), None, 1000.0 + i, J) for i in range(8)]
check("8 reads of a stranger → pooled never names a member", all(o is None or o[0] is None for o in outs), outs)
check("…and no POOL line (pooled = one read)", not [1 for _, e, _ in TL if e == 'POOL'], TL)

# std2 clear reads, then ONE odd read of someone else → set aside, the pool keeps going
fp._reset_for_tests()
TL.clear()
for i in range(3):
    fp.add('live', 1, 3, info(near(E1, 0.8, 300 + i)), "std2", 1000.0 + i, J)
o = fp.add('live', 1, 3, info(E2), "std002", 1003.0, J)
p = fp._pools[('live', 1, 3)]
check("one far read: set aside, not averaged, no split", o is None and len(p['embs']) == 3 and 'aside' in p
      and p['outliers'] == 1 and not [1 for _, e, m in TL if "split" in m], (o, len(p['embs'])))
o = fp.add('live', 1, 3, info(near(E1, 0.8, 310)), "std2", 1004.0, J)
check("…the next read is std2 again → averaged, the odd one forgotten", o and o[0] == "std2" and o[2] == 4
      and 'aside' not in fp._pools[('live', 1, 3)])
# two far reads in a row that agree → the track now belongs to someone else: split
fp.add('live', 1, 3, info(near(E2, 0.85, 400)), "std002", 1005.0, J)
o = fp.add('live', 1, 3, info(near(E2, 0.85, 401)), "std002", 1006.0, J)
p = fp._pools[('live', 1, 3)]
check("two far reads alike → split, new pool of those 2 → std002", o and o[0] == "std002" and o[2] == 2
      and len(p['embs']) == 2 and p['reads'] == 2, o)
check("split logged (POOL split + POOLEND … split): old pool std2, the odd read that rejoined is only noted",
      any("split: 2 faces far" in m for _, e, m in TL)
      and any(e == 'POOLEND' and " split:" in m and "one read std2 " in m and "pooled std2" in m
              and "(one read named std002)" in m and "DIFFERENT" not in m for _, e, m in TL), TL)
check("the new pool carries the set-aside read's one-read answer", fp._pools[('live', 1, 3)]['single'][0] == "std002")
check("split counted once, never averaged across people", fp._stats['live'][1]['split'] == 1
      and fp._stats['live'][1]['differ'] == 0)

# the same crop read twice (live best-frame buffer) is averaged once
fp._reset_for_tests()
e = near(E1, 0.8, 500)
fp.add('live', 3, 9, info(e), "std2", 1000.0, J)
o = fp.add('live', 3, 9, info(e.copy()), "std2", 1001.0, J)
p = fp._pools[('live', 3, 9)]
check("same crop again → counted (2 reads), averaged once (1 face)", o is None and p['reads'] == 2 and len(p['embs']) == 1)

# reads with no usable face → counted only; a pool with < 2 faces is no comparison
fp._reset_for_tests()
fp.add('live', 3, 10, {}, None, 1000.0, J)
fp.add('live', 3, 10, info(E1), "std2", 1001.0, J)
fp.flush()
check("no-face read counted, 1 face → no tally", fp._pools == {} and not fp._stats.get('live'))

# newest FACE_POOL_MAX faces only
fp._reset_for_tests()
for i in range(14):
    fp.add('live', 3, 11, info(near(E1, 0.85, 600 + i)), "std2", 1000.0 + i, J)
check("only the newest 10 faces are averaged", len(fp._pools[('live', 3, 11)]['embs']) == 10
      and fp._pools[('live', 3, 11)]['dropped'] == 4)

# idle close: a read of another track 25 s later closes this one
fp._reset_for_tests()
TL.clear()
fp.add('live', 2, 1, info(near(E1, 0.8, 700)), "std2", 1000.0, J)
fp.add('live', 2, 1, info(near(E1, 0.8, 701)), "std2", 1001.0, J)
fp.add('live', 2, 2, info(E2), "std002", 1030.0, J)
check("idle > 20 s → closed on the next read anywhere (POOLEND, tally)", ('live', 2, 1) not in fp._pools
      and any(e == 'POOLEND' and "tid=1 ended" in m for _, e, m in TL) and fp._stats['live'][2]['tracks'] == 1)

# one read named X, pooled named Y → "different person" (what must stay ≈ 0)
fp._reset_for_tests()
TL.clear()
J_odd = lambda e, fw, fh: ("std002", 0.6, "test")       # noqa: E731
fp.add('live', 2, 5, info(near(E1, 0.8, 800)), "std2", 1000.0, J_odd)
fp.add('live', 2, 5, info(near(E1, 0.8, 801)), "std2", 1001.0, J_odd)
fp.flush()
check("one read std2 vs pooled std002 → DIFFERENT PERSON in POOLEND and the tally",
      any(e == 'POOLEND' and "DIFFERENT PERSON" in m for _, e, m in TL) and fp._stats['live'][2]['differ'] == 1)

# pooled earlier: one read names X only at read 4, pooled at read 2
fp._reset_for_tests()
seq = [(near(SESSION, 0.75, 900), None), (near(SESSION, 0.75, 901), None), (near(SESSION, 0.75, 902), None),
       (E1, "std2")]
for i, (e, s) in enumerate(seq):
    fp.add('live', 2, 6, info(e), s, 1000.0 + 2 * i, J)
fp.flush()
st = fp._stats['live'][2]
check("pooled named std2 before the one-read rule did → 'pooled earlier', gain in seconds",
      st['earlier'] == 1 and st['gain'] > 0, st)

# hourly summary through dprint, then the tallies start over
DP.clear()
fp._since['live'] = 1000.0 - dcfg.FACE_POOL_SUMMARY_SEC - 1
fp.add('live', 2, 50, info(E1), "std2", 1100.0, J)
check("summary line after FACE_POOL_SUMMARY_SEC: 🧪 POOL live 攝影機 3 …",
      len(DP) == 1 and DP[0].startswith("🧪 POOL live 攝影機 3 last") and "tracks with ≥2 face reads" in DP[0]
      and "pooled earlier in 1 tracks by" in DP[0] and "odd reads set aside 0" in DP[0]
      and "FACE_POOL=log" in DP[0], DP)
check("…stats reset after the summary", 'live' not in fp._stats)
DP.clear()
fp.add('live', 2, 51, info(E1), "std2", 1200.0, J)
check("no second summary within the hour", not DP)
fp._reset_for_tests()
fp._stats['live'] = {'yolo': {'tracks': 1, 'single': 1, 'pooled': 1, 'pooled_only': {}, 'single_only': 0,
                              'differ': 0, 'earlier': 0, 'gain': 0.0, 'split': 0, 'aside': 0}}
fp._since['live'] = 0.0
DP.clear()
fp.add('live', 'yolo', 1, info(E1), "std2", 5000.0, J)
check("攝影機 1 (yolo) summary says 攝影機 1", DP and DP[0].startswith("🧪 POOL live 攝影機 1 last"), DP)

# never raises; "off" does nothing
fp._reset_for_tests()
ERR.clear()
fp.add('live', 2, 1, info(E1), "std2", 1000.0, J)
r = fp.add('live', 2, 1, info(near(E1, 0.9, 1)), "std2", 1001.0, lambda *a: 1 / 0)
check("a failing judge → None, one log_error, no exception", r is None and len(ERR) == 1 and ERR[0][0] == "pool:live")
r = fp.add('live', 2, 2, {'emb': "not an array"}, None, 1002.0, J)
check("garbage input → None, no exception", r is None)
dcfg.FACE_POOL = "off"
fp._reset_for_tests()
r = fp.add('live', 2, 1, info(E1), "std2", 1000.0, J)
check("FACE_POOL = off → nothing stored, nothing returned", r is None and fp._pools == {} and fp.mode() == "off")
dcfg.FACE_POOL = "log"
check("tid None → ignored", fp.add('live', 2, None, info(E1), "std2", 1000.0, J) is None)
fp.tl.tlog, fp.dprint, fp.log_error = real_p
fp._reset_for_tests()

# ═══ E. hooks ═════════════════════════════════════════════════════════════════════
print("== E. hooks ==")
CALLS = []
real_add = fp.add
try:
    from detection import detector as det
except Exception as e:                                   # ultralytics missing etc.
    print(f"  (detector part skipped: {type(e).__name__}: {e})")
    det = None
if det:
    src_s = inspect.getsource(det.surv_detect_loop)
    src_y = inspect.getsource(det.face_recognition_loop)
    check("surv loop: live read passes emb_out, then _pool_live; nothing assigned from it",
          "result = recognize_face(face_img, _rules(), cam_id=cam_id, emb_out=eo)\n" in src_s
          and "\n                _pool_live(cam_id, tid, eo, result, now)" in src_s and "= _pool_live" not in src_s)
    check("攝影機 1 face loop: the same with 'yolo'",
          "result = recognize_face(face_img, _rules(), cam_id=0, emb_out=eo)\n" in src_y
          and "\n                    _pool_live('yolo', tid, eo, result, now)" in src_y and "= _pool_live" not in src_y)
    check("buffer retries are not pooled (same crops read again)", src_s.count("_pool_live(") == 1
          and src_y.count("_pool_live(") == 1)
    fp.add = lambda *a: CALLS.append(a)
    tt = {"name": "TT", "face_folder": "std2", "status": "authorized", "confidence": 0.6}
    unk = {"name": None, "status": "unknown", "confidence": 0.0, "candidate": "std2"}
    det._pool_live(2, 7, info(E1), tt, 1000.0)
    det._pool_live('yolo', 3, {}, unk, 1001.0)
    check("_pool_live: identified → face folder as the one-read answer; unknown → None; kind live",
          [(c[0], c[1], c[2], c[4]) for c in CALLS] == [('live', 2, 7, "std2"), ('live', 'yolo', 3, None)], CALLS)
    with fu._db_lock:
        fu._db.clear()
        fu._db.update({"std2": [E1], "std002": [E2]})
    check("_pool_live: judge uses the camera's own rule (攝影機 1 = cam_id 0)",
          CALLS[0][6](E1, 60, 60)[0] == "std2" and CALLS[1][6](E1, 60, 60)[0] == "std2")
    fp.add = lambda *a: 1 / 0
    ERR2 = []
    _le = det.log_error
    det.log_error = lambda key, msg, interval=60: ERR2.append(key)
    det._pool_live(2, 7, info(E1), tt, 1000.0)
    det.log_error = _le
    check("_pool_live never raises (face_pool failing → log_error)", ERR2 == ["pool:live"])
    fp.add = real_add

# shadow reader: the same decisions with the pool on and off
rd = dv._Reader()
rd.app = object()
_ready = dv.fu._db_ready
dv.fu._db_ready = True
img0 = np.zeros((480, 640, 3), np.uint8)
B1 = (300, 100, 360, 300)
seq = [(0.40, False, near(E1, 0.5, 1)), (0.42, False, near(E1, 0.5, 2)), (0.40, False, None),
       (0.62, True, near(E1, 0.7, 3)), (0.45, False, near(E1, 0.5, 4))]


def run(mode):
    dcfg.FACE_POOL = mode
    dl._reset_for_tests()
    SINK.clear()
    fp._reset_for_tests()
    rd.count_state.clear()               # COUNT lines depend on what the reader counted before
    for cam in (1, 2, 3):
        rd.trackers[cam] = dv.Tracker()
    for i, (sim, acc, e) in enumerate(seq):
        rd.read = lambda c, im, box, s=sim, a=acc, e=e: {
            'face': True, 'fw': 70.0, 'fh': 84.0, 'accepted': a, 'best': 'std2', 'best_d': 1 - s, 'second': None,
            'second_d': None, 'yaw': 5.0, 'pitch': 0.0, 'det': 0.8, 'reason': None if a else 'far', 'emb': e}
        for cam in (1, 2, 3):
            rd.process(cam, 3000.0 + i, img0, [B1])
    out = [s[:3] for s in SINK], {c: [(t['ident'], list(t['reads'])) for t in rd.trackers[c].tracks.values()]
                                  for c in (1, 2, 3)}
    return out


CALLS.clear()
fp.add = lambda *a, **k: CALLS.append(a) or real_add(*a, **k)
with_pool = run("log")
n_calls = len(CALLS)
CALLS.clear()
without = run("off")
fp.add = real_add
dcfg.FACE_POOL = "log"
check("shadow: decisions, READ lines and track identities identical with FACE_POOL log / off",
      with_pool == without and with_pool[0], (len(with_pool[0]), len(without[0])))
check("shadow: every read with a face reaches the pool (5 reads × 3 cameras), none when off",
      n_calls == 15 and not CALLS, n_calls)
rd.E, rd.labels = np.stack([E1, E2]), ["std2", "std002"]
GOT = []
fp.add = lambda *a: GOT.append(a)
t = {'tid': 4}
rd._pool(2, 10.0, t, {'emb': E1, 'accepted': False, 'best': 'std2', 'fw': 60.0, 'fh': 70.0})
rd._pool(2, 11.0, t, {'emb': E1, 'accepted': True, 'best': 'std2', 'fw': 60.0, 'fh': 70.0})
fp.add = real_add
check("shadow _pool: ('shadow', cam, tid, …, None if not accepted else best)",
      [(g[0], g[1], g[2], g[4]) for g in GOT] == [('shadow', 2, 4, None), ('shadow', 2, 4, 'std2')], GOT)
check("shadow _pool: its judge = door_vision.judge on the reader's database",
      GOT[0][6](E1, 60, 70)[0] == "std2" and GOT[0][6](E3, 60, 70)[0] is None)
rd.E = None
fp.add = lambda *a: GOT.append(a)
rd._pool(2, 12.0, t, {'emb': E1, 'accepted': False, 'best': None, 'fw': 60.0, 'fh': 70.0})
fp.add = real_add
check("shadow _pool: no database yet → judge says nobody", GOT[-1][6](E1, 60, 70)[0] is None)
dv.fu._db_ready = _ready
with fu._db_lock:
    fu._db.clear()
    fu._db.update(saved_db)
fp._reset_for_tests()

# ═══ --model ═══════════════════════════════════════════════════════════════════════
if "--model" in sys.argv:
    print("== --model: real face model ==")
    import cv2
    files = sorted(glob.glob(os.path.join("detection", "captures", "*.jpg")), key=os.path.getmtime)[-60:]
    n, bad, faces_n = 0, [], 0
    for f in files:
        im = cv2.imread(f)
        if im is None:
            continue
        for cam in (0, 1, 2, 3):
            eo = {}
            r = fu.recognize_face(im, [], cam_id=cam, quiet=True, emb_out=eo)
            n += 1
            if not eo:
                continue
            faces_n += 1
            want = r.get("face_folder") if r.get("status") != "unknown" else None
            got = fu.judge_embedding(eo['emb'], cam, eo['fw'], eo['fh'])[0]
            if got != want:
                bad.append((os.path.basename(f), cam, got, want))
    check(f"real faces: judge_embedding = recognize_face ({faces_n} faces of {n} reads)", faces_n > 0 and not bad,
          bad[:5])

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print("FAILED:", *FAIL, sep="\n  ")
sys.exit(1 if FAIL else 0)
