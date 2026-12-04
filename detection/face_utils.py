import os
import glob
import shutil
import threading
import time
import numpy as np
import cv2
from datetime import datetime
from access_control import config as acc_cfg
from .log_utils import dprint, dprint_on_change, iprint, log_error
from . import tuning_log as tl   # 🎛 log ปรับจูน (log-only — ปิดได้ด้วย cfg.TUNING_LOG)

face_lock = threading.Lock()
FACES_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "faces_db")

# ── Recognition thresholds ────────────────────────────────────────────────────
SIMILARITY_THRESHOLD  = 0.40   # cosine distance: lower = stricter (same person)
MIN_FACE_QUALITY      = 0.50   # InsightFace det_score: reject blurry/partial faces
MIN_FACE_SIZE_PX      = 30     # hard cutoff: face smaller than this → reject immediately
SOFT_SIZE_THRESHOLD   = 50     # face between 30-50 px → apply size penalty to threshold
HIGH_CONF_THRESHOLD   = 0.25   # distance below this → skip margin check (confident match)
MIN_INTERCLASS_MARGIN = 0.15   # 2nd-best must be this much worse → reject ambiguous (stricter)
MARGIN_PER_PERSON_ENFORCE = False  # False = log-only per-person margin; True = use per-person 2nd for ambiguity

# Per-camera recognition profiles — tune thresholds per camera position
# cam_id: 0=YOLO cam, 1=cam1, 2=cam2 (primary), 3=cam3 (no face rec normally)
CAM_PROFILE = {
    0: {"min_size": 22, "sim_thresh": 0.50, "quality": 0.40, "size_penalty_coeff": 0.0},   # 攭影機1 — กลางห้อง, faces start small
    1: {"min_size": 18, "sim_thresh": 0.45, "quality": 0.50, "size_penalty_coeff": 0.0},   # 攭影機2 — ประตูเข้า, stricter for UNKNOWN detection
    2: {"min_size": 15, "sim_thresh": 0.48, "quality": 0.42, "size_penalty_coeff": 0.0},   # 攭影機3 — มุมห้อง (ลด min_size จาก 22 เป็น 15 เพื่อรองรับใบหน้าขนาดเล็กจากกล้องขนาดเล็ก)
    3: {"min_size": 22, "sim_thresh": 0.50, "quality": 0.45, "size_penalty_coeff": 0.0},   # 攭影機4 — หันเข้าห้องจับหน้าตอนออก
    4: {"min_size": 22, "sim_thresh": 0.50, "quality": 0.45, "size_penalty_coeff": 0.0},   # 攝影機5 — มุมสูงมองลงทั้งห้อง (2026-11-14: same as 攝影機4 until its logs say otherwise)
}

_app = None
_app_lock = threading.Lock()
_db = {}        # {folder_name: [L2-normalized embedding, ...]}
_db_lock = threading.Lock()
_db_ready = False
_db_building = False
_db_build_lock = threading.Lock()


def _time_to_str(val):
    if val is None:
        return "00:00"
    if isinstance(val, str):
        return str(val)[:5]
    total = int(getattr(val, "total_seconds", lambda: 0)())
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}"


def _unknown(candidate=None, candidate_conf=0.0, ambiguous_with=None):
    out = {"name": None, "status": "unknown", "confidence": 0.0}
    if candidate:
        out["candidate"] = candidate
        out["candidate_confidence"] = candidate_conf
    if ambiguous_with:
        out["ambiguous_with"] = ambiguous_with
    return out


def _normalize_lighting(img):
    """CLAHE on L channel — equalises uneven lighting before embedding extraction."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    lab = cv2.merge((clahe.apply(l), a, b))
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def _get_app():
    """Lazy-load InsightFace FaceAnalysis (downloads ~300 MB buffalo_l on first run)."""
    global _app
    if _app is None:
        with _app_lock:
            if _app is None:
                from insightface.app import FaceAnalysis
                app = FaceAnalysis(name="buffalo_l", providers=["CPUExecutionProvider"])
                app.prepare(ctx_id=-1, det_size=(320, 320))  # input 640×480 → (320,320) is enough, ~40% faster
                _app = app
    return _app


def _build_db():
    """Read every photo in faces_db, extract ArcFace embeddings, cache in memory."""
    global _db, _db_ready
    import cv2
    t0 = time.time()

    new_db = {}
    if not os.path.exists(FACES_DB):
        print(f"⚠️ FACE DB: {FACES_DB} not found")
        return

    print(f"🔄 FACE DB: rebuilding embedding cache from {FACES_DB} ...")
    app = _get_app()

    for folder in os.listdir(FACES_DB):
        folder_path = os.path.join(FACES_DB, folder)
        if not os.path.isdir(folder_path) or folder.startswith("."):
            continue

        embeddings = []
        for img_path in (
            glob.glob(os.path.join(folder_path, "*.jpg"))
            + glob.glob(os.path.join(folder_path, "*.jpeg"))
            + glob.glob(os.path.join(folder_path, "*.png"))
        ):
            img = cv2.imread(img_path)
            if img is None:
                continue
            img = _normalize_lighting(img)   # same CLAHE as live recognition
            with face_lock:
                faces = app.get(img)
            if not faces:
                print(f"⚠️ FACE DB: no face in {img_path}")
                continue
            # Largest detected face is the subject
            face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
            emb = face.embedding.copy().astype(np.float32)
            emb /= np.linalg.norm(emb)
            embeddings.append(emb)

        if embeddings:
            # Average all photo embeddings → one stable canonical vector per person
            mean_emb = np.mean(embeddings, axis=0).astype(np.float32)
            mean_emb /= np.linalg.norm(mean_emb)
            # Keep individual embeddings alongside mean for better coverage
            new_db[folder] = embeddings + [mean_emb]
            print(f"✅ FACE DB: '{folder}' → {len(embeddings)} photos + 1 mean embedding")
        else:
            print(f"⚠️ FACE DB: '{folder}' has no usable photos")

    with _db_lock:
        _db = new_db
        _db_ready = True
    print(f"✅ FACE DB: ready — {len(new_db)} person(s), {sum(len(v) for v in new_db.values())} embeddings, took {time.time()-t0:.2f}s")


def _ensure_db():
    global _db_building, _db_ready
    if _db_ready:
        return
    with _db_build_lock:
        if _db_ready:
            return
        if _db_building:
            return
        _db_building = True
    print(f"⏳ FACE DB: cache miss — triggering rebuild")
    _build_db()
    with _db_build_lock:
        _db_building = False


def _named_result(best_folder, confidence, access_rules, cam_id, quiet=False):
    """An accepted match → {"name", "face_folder", "status", "confidence"}.
    name = authorized_personnel.name when access_rules has the folder (else the folder). Since 2026-11-06 the result
    also carries face_folder, so callers no longer map the name back (two people with one display name would
    collide). The access window / is_active only make it "unauthorized" with ENFORCE_ACCESS_WINDOWS; until then a
    🧪 line says who would be (the detector passed [] by mistake before, so nobody ever was)."""
    rule = next((r for r in access_rules if r.get("face_folder") == best_folder), None) if access_rules else None
    if rule is None:
        # 🎛 TUNING: ผลสุดท้าย (path ปกติ)
        if not quiet:
            tl.tlog(cam_id, 'RESULT', f"{best_folder} authorized conf={confidence}")
        return {"name": best_folder, "face_folder": best_folder, "status": "authorized", "confidence": confidence}
    display_name = rule.get("name", best_folder)
    start = _time_to_str(rule.get("access_start", "00:00"))
    end   = _time_to_str(rule.get("access_end",   "23:59"))
    if not rule.get("is_active", True):
        why = "inactive"
    else:
        now_str = datetime.now().strftime("%H:%M")
        why = None if start <= now_str <= end else f"outside window {start}-{end}"
    status = "unauthorized" if why and acc_cfg.ENFORCE_ACCESS_WINDOWS else "authorized"
    if why and status == "authorized" and not quiet:
        dprint_on_change(f"access_window:{best_folder}", why,
                         f"🧪 ACCESS {display_name}: {why} — would be unauthorized "
                         f"(ENFORCE_ACCESS_WINDOWS=False → authorized)", heartbeat=3600)
    if not quiet:
        tl.tlog(cam_id, 'RESULT', f"{display_name} {status} conf={confidence} "
                                  + (f"({why})" if why else f"(window {start}-{end})"))
    return {"name": display_name, "face_folder": best_folder, "status": status, "confidence": confidence}


def recognize_face(img_array, access_rules=None, cam_id=None, quiet=False, emb_out=None):
    """
    Identify the person in img_array (BGR numpy array) using ArcFace embeddings.
    Uses per-camera profile (CAM_PROFILE) if cam_id is provided.
    Returns: {name, status, confidence}
      status: 'authorized' | 'unauthorized' | 'unknown'
    quiet=True writes no tuning / debug lines (detector's 🧪 CROP comparison runs a second read per attempt);
    the result is the same.
    emb_out (2026-12-03, 🧪 FACE_POOL): a dict the caller passes in; once a face passed the quality and size gates
    it is filled with emb (normalised), fw, fh, det, yaw, pitch. The result is never changed by it.
    """
    def _log(fn, *a, **k):
        if not quiet:
            fn(*a, **k)

    tag = f"[cam{cam_id}]" if cam_id is not None else "[cam?]"
    t0 = time.time()
    try:
        _ensure_db()
        app = _get_app()

        # Select per-camera thresholds, fall back to defaults
        profile = CAM_PROFILE.get(cam_id, {})
        min_quality   = profile.get("quality",   MIN_FACE_QUALITY)
        min_size      = profile.get("min_size",  MIN_FACE_SIZE_PX)
        sim_thresh    = profile.get("sim_thresh", SIMILARITY_THRESHOLD)
        size_penalty_coeff = profile.get("size_penalty_coeff", 0.08)

        # Layer 1: lighting normalisation before detection
        preprocessed = _normalize_lighting(img_array)

        with face_lock:
            faces = app.get(preprocessed)

        if not faces:
            _log(dprint_on_change,
                f"face_gate:{cam_id}", "no-face",
                f"⚠️ FACE{tag}: no face detected", heartbeat=60,
            )
            # 🎛 TUNING: ไม่เจอหน้าเลย — มุม/แสง
            _log(tl.tlog_change, f"tun:face{cam_id}:noface", 0, cam_id, 'FACE',
                           f"no-face detected (angle/lighting? took {time.time() - t0:.2f}s)", heartbeat=30)

            return _unknown()

        face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))

        # Layer 2: face quality gate (per-camera threshold)
        if face.det_score < min_quality:
            _log(dprint_on_change,
                f"face_gate:{cam_id}", ("low-quality", round(face.det_score, 1)),
                f"⚠️ FACE{tag}: low quality det_score={face.det_score:.2f} < {min_quality}",
                heartbeat=60,
            )
            # 🎛 TUNING: หน้าพร่าน/เบลอ — ไฟ/ความชัดของกล้อง
            _log(tl.tlog_change, f"tun:face{cam_id}:lowq", (round(face.det_score, 2), min_quality), cam_id, 'FACE',
                           f"low-quality det_score={face.det_score:.3f} < {min_quality} (blur/angle)", heartbeat=15)
            return _unknown()

        # Layer 3: face size gate (soft penalty zone, per-camera min_size)
        fw = face.bbox[2] - face.bbox[0]
        fh = face.bbox[3] - face.bbox[1]
        if fw < min_size or fh < min_size:
            _log(dprint_on_change,
                f"face_gate:{cam_id}", ("too-small", round(fw / 10), round(fh / 10)),
                f"⚠️ FACE{tag}: too small ({fw:.0f}×{fh:.0f}px < {min_size}px)",
                heartbeat=60,
            )
            # 🎛 TUNING: หน้าเล็กเกิน — คนอยู่ไกล/กล้องมุมกว้างไป
            _log(tl.tlog_change, f"tun:face{cam_id}:small", (round(fw), round(fh)), cam_id, 'FACE',
                           f"face too small {fw:.0f}x{fh:.0f}px < {min_size}px (stay closer / adjust angle)", heartbeat=15)
            return _unknown()
        size_penalty = 0.0
        if fw < SOFT_SIZE_THRESHOLD or fh < SOFT_SIZE_THRESHOLD:
            ratio = min(fw, fh) / SOFT_SIZE_THRESHOLD
            size_penalty = (1.0 - ratio) * size_penalty_coeff
            _log(dprint, f"📐 FACE{tag}: small face penalty={size_penalty:.3f} ({fw:.0f}×{fh:.0f}px, coeff={size_penalty_coeff})")
            # 🎛 TUNING: ค่า penalty จากขนาดหน้า + threshold ที่ใช้ตัดสิน
            _log(tl.tlog, cam_id, 'FACE',
                    f"small-face penalty={size_penalty:.3f} ({fw:.0f}x{fh:.0f}px coeff={size_penalty_coeff}) "
                    f"thresh={sim_thresh}→{sim_thresh + size_penalty:.3f}")
        effective_threshold = sim_thresh + size_penalty

        emb = face.embedding.copy().astype(np.float32)
        emb /= np.linalg.norm(emb)
        if emb_out is not None:
            pose = getattr(face, "pose", None)
            emb_out.update(emb=emb.copy(), fw=float(fw), fh=float(fh), det=float(face.det_score),
                           pitch=float(pose[0]) if pose is not None else None,
                           yaw=float(pose[1]) if pose is not None else None)

        best_folder   = None
        second_folder = None
        best_dist     = float("inf")
        second_dist   = float("inf")

        with _db_lock:
            db_snapshot = {k: list(v) for k, v in _db.items()}

        db_size = sum(len(v) for v in db_snapshot.values())
        person_best = {}
        for folder_name, embeddings in db_snapshot.items():
            for db_emb in embeddings:
                dist = 1.0 - float(np.dot(emb, db_emb))
                if dist < person_best.get(folder_name, float("inf")):
                    person_best[folder_name] = dist
                if dist < best_dist:
                    second_dist   = best_dist
                    second_folder = best_folder
                    best_dist     = dist
                    best_folder   = folder_name
                elif dist < second_dist:
                    second_dist   = dist
                    second_folder = folder_name

        pp_ranked = sorted(person_best.items(), key=lambda kv: kv[1])
        pp_best_folder, pp_best_dist = pp_ranked[0] if pp_ranked else (None, float("inf"))
        pp_second_folder, pp_second_dist = pp_ranked[1] if len(pp_ranked) > 1 else (None, float("inf"))
        pp_margin = pp_second_dist - pp_best_dist

        duration = time.time() - t0
        _log(dprint, f"🔬 FACE{tag}: best={best_dist:.3f}({best_folder}) 2nd={second_dist:.3f}({second_folder}) | db={db_size} embs | thresh={effective_threshold:.3f} | took={duration:.3f}s")
        # 🎛 TUNING: ระยะห่างฝั่งดีสุด/รอง + ระยะตัดสิน (ตัวชี้ความแม่นของล็อกกล้อง)
        _log(tl.tlog, cam_id, 'FACE',
                f"match best={best_dist:.3f}({best_folder}) 2nd={second_dist:.3f}({second_folder}) "
                f"db={db_size} thresh={effective_threshold:.3f} took={duration:.3f}s")

        if best_dist > effective_threshold or best_folder is None:
            # 🎛 TUNING: ถูกปฏิเสธเพราะระยะห่างเกิน — ดูว่าใกล้ได้ถึงไหน
            _log(tl.tlog, cam_id, 'REJECT',
                    f"best={best_dist:.3f}({best_folder}) > thresh={effective_threshold:.3f} → unknown")
            return _unknown(candidate=best_folder, candidate_conf=round(1.0 - best_dist, 2))

        _log(tl.tlog, cam_id, 'MARGIN',
                f"per-person best={pp_best_dist:.3f}({pp_best_folder}) 2nd={pp_second_dist:.3f}({pp_second_folder}) "
                f"margin={pp_margin:.3f} min={MIN_INTERCLASS_MARGIN} enforce={MARGIN_PER_PERSON_ENFORCE}")

        # Layer 4: inter-class margin
        # Skip if: very confident, OR both closest are embeddings of the same person
        if MARGIN_PER_PERSON_ENFORCE:
            if best_dist < HIGH_CONF_THRESHOLD or pp_second_folder is None:
                _log(print, f"✅ FACE{tag}: match dist={best_dist:.3f}, skip margin check (per-person: {'high-conf' if best_dist < HIGH_CONF_THRESHOLD else 'single-person-db'})")
            elif pp_margin < MIN_INTERCLASS_MARGIN:
                _log(print, f"⚠️ FACE{tag}: ambiguous per-person (margin={pp_margin:.3f} < {MIN_INTERCLASS_MARGIN})")
                _log(tl.tlog, cam_id, 'AMBIG',
                        f"best={best_dist:.3f}({best_folder}) 2nd={pp_second_dist:.3f}({pp_second_folder}) "
                        f"margin={pp_margin:.3f} < {MIN_INTERCLASS_MARGIN} → unknown (per-person)")
                return _unknown(candidate=best_folder, candidate_conf=round(1.0 - best_dist, 2),
                                ambiguous_with=pp_second_folder)
        elif best_dist < HIGH_CONF_THRESHOLD or best_folder == second_folder:
            _log(print, f"✅ FACE{tag}: match dist={best_dist:.3f}, skip margin check (reason={'high-conf' if best_dist < HIGH_CONF_THRESHOLD else 'same-person'})")
        else:
            if second_dist < float("inf"):
                margin = second_dist - best_dist
                if margin < MIN_INTERCLASS_MARGIN:
                    _log(print, f"⚠️ FACE{tag}: ambiguous (margin={margin:.3f} < {MIN_INTERCLASS_MARGIN})")
                    # 🎛 TUNING: สองคนใกล้กันเกิน — ต้องเพิ่มรูปใน faces_db สำหรับคนนั้น
                    _log(tl.tlog, cam_id, 'AMBIG',
                            f"best={best_dist:.3f}({best_folder}) 2nd={second_dist:.3f}({second_folder}) "
                            f"margin={margin:.3f} < {MIN_INTERCLASS_MARGIN} → unknown")
                    return _unknown(candidate=best_folder, candidate_conf=round(1.0 - best_dist, 2),
                                    ambiguous_with=second_folder)

        return _named_result(best_folder, round(1.0 - best_dist, 2), access_rules, cam_id, quiet=quiet)

    except Exception as e:
        duration = time.time() - t0
        print(f"❌ FACE{tag}: ERROR after {duration:.3f}s — {e}")
        log_error(f"face:{cam_id}", f"❌ FACE{tag} | {type(e).__name__}: {e}")
        return _unknown()


def judge_embedding(emb, cam_id, fw, fh):
    """🧪 FACE_POOL: the acceptance rule of recognize_face (threshold + small-face penalty of cam_id's CAM_PROFILE,
    margin check) applied to an embedding that is already there — e.g. the mean of several reads of one track.
    No log lines, no access rules. → (face folder or None, confidence 1 − distance, why). Kept in step with
    recognize_face by test_face_pool.py (one read: same decision)."""
    profile = CAM_PROFILE.get(cam_id, {})
    sim_thresh = profile.get("sim_thresh", SIMILARITY_THRESHOLD)
    coeff = profile.get("size_penalty_coeff", 0.08)
    penalty = 0.0
    if fw < SOFT_SIZE_THRESHOLD or fh < SOFT_SIZE_THRESHOLD:
        penalty = (1.0 - min(fw, fh) / SOFT_SIZE_THRESHOLD) * coeff
    thresh = sim_thresh + penalty
    with _db_lock:
        db = {k: list(v) for k, v in _db.items()}
    best_f = second_f = None
    best_d = second_d = float("inf")
    person = {}
    for folder, embs in db.items():
        for e in embs:
            d = 1.0 - float(np.dot(emb, e))
            if d < person.get(folder, float("inf")):
                person[folder] = d
            if d < best_d:
                second_d, second_f, best_d, best_f = best_d, best_f, d, folder
            elif d < second_d:
                second_d, second_f = d, folder
    conf = round(1.0 - best_d, 2) if best_f is not None else 0.0
    if best_f is None or best_d > thresh:
        return None, conf, f"far {best_d:.3f} > {thresh:.3f}"
    ranked = sorted(person.items(), key=lambda kv: kv[1])
    if MARGIN_PER_PERSON_ENFORCE:
        if best_d >= HIGH_CONF_THRESHOLD and len(ranked) > 1 and ranked[1][1] - ranked[0][1] < MIN_INTERCLASS_MARGIN:
            return None, conf, f"ambiguous with {ranked[1][0]}"
    elif not (best_d < HIGH_CONF_THRESHOLD or best_f == second_f):
        if second_d < float("inf") and second_d - best_d < MIN_INTERCLASS_MARGIN:
            return None, conf, f"ambiguous with {second_f}"
    return best_f, conf, f"d {best_d:.3f} ≤ {thresh:.3f}"


def clear_face_cache():
    """Invalidate the in-memory embedding cache so it rebuilds on next call."""
    global _db_ready
    with _db_lock:
        _db.clear()
    _db_ready = False
    print("🗑️ FACE DB: embedding cache cleared — will rebuild on next recognition")


_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | \
                  {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def is_reserved_name(name):
    """Windows device names (NUL, CON, COM1 …) cannot be used as a folder name."""
    return str(name).split(".")[0].strip().upper() in _RESERVED_NAMES


def _face_dir(face_folder):
    """Return the absolute path of faces_db/<face_folder>, or None if unsafe.

    face_folder 來自 DB / 使用者輸入：必須是單一層資料夾名稱，且實際路徑必須是
    FACES_DB 的直接子目錄。擋掉 ''、'.'、'..'、'a/b'、絕對路徑、symlink 跳出、
    Windows 裝置名（NUL/CON/COM1…）等，避免 rmtree / 讀檔 / 刪檔 跑到 faces_db 外面
    （例如 '..' → 整個專案目錄）。
    """
    if not isinstance(face_folder, str) or not face_folder:
        return None
    if face_folder in (".", "..") or os.path.basename(face_folder) != face_folder:
        return None
    if is_reserved_name(face_folder):
        return None
    root = os.path.realpath(FACES_DB)
    path = os.path.realpath(os.path.join(root, face_folder))
    if os.path.normcase(os.path.dirname(path)) != os.path.normcase(root):
        return None
    # 名稱解析後必須跟原字串一致（只容許大小寫差異）→ 擋掉 8.3 短檔名 / ADS / junction 別名。
    # 唯一例外：Windows 一律去掉結尾的 '.'/' '，舊版資料（舊 regex 沒擋 '.'，例如 'John_Jr.'）
    # 的資料夾其實就是 'John_Jr' → 照舊版行為接受，否則這些人的照片看不到、也刪不掉。
    # 新增人員不會再產生這種名稱（app.py 只留 [\w-] 並檢查磁碟上已存在的資料夾）。
    if os.path.normcase(path) != os.path.normcase(os.path.join(root, face_folder)):
        stripped = face_folder.rstrip(". ")
        if not stripped or os.path.normcase(path) != os.path.normcase(os.path.join(root, stripped)):
            return None
    return path


def face_photo_path(face_folder, filename):
    """Return the path of an existing photo inside faces_db/<face_folder>/, or None."""
    dest_dir = _face_dir(face_folder)
    safe = os.path.basename(filename or "")
    if not dest_dir or not safe or safe in (".", ".."):
        return None
    path = os.path.join(dest_dir, safe)
    return path if os.path.isfile(path) else None


def save_face_image(face_folder, file_storage):
    """
    Save one uploaded photo to faces_db/<face_folder>/photo<N>.jpg,
    auto-numbered so existing photos are never overwritten.
    """
    dest_dir = _face_dir(face_folder)
    if dest_dir is None:
        raise ValueError(f"invalid face_folder: {face_folder!r}")
    print(f"📁 SAVE FACE: dest_dir = {dest_dir}")
    os.makedirs(dest_dir, exist_ok=True)
    i = 1
    while os.path.exists(os.path.join(dest_dir, f"photo{i}.jpg")):
        i += 1
    dest_path = os.path.join(dest_dir, f"photo{i}.jpg")
    print(f"💾 SAVE FACE: saving → {dest_path}")
    file_storage.save(dest_path)
    print(f"✅ SAVE FACE: saved OK → {dest_path}")
    clear_face_cache()
    return dest_path


def list_face_photos(face_folder):
    """Return sorted list of image filenames in faces_db/<face_folder>/."""
    dest_dir = _face_dir(face_folder)
    if not dest_dir or not os.path.isdir(dest_dir):
        return []
    return sorted([
        f for f in os.listdir(dest_dir)
        if f.lower().endswith((".jpg", ".jpeg", ".png"))
    ])


def get_first_photo_path(face_folder):
    """Return the path to the first available photo, or None."""
    photos = list_face_photos(face_folder)
    return os.path.join(_face_dir(face_folder), photos[0]) if photos else None


def delete_face_photo(face_folder, filename):
    """Delete one specific photo and invalidate cache. Returns True on success."""
    photo_path = face_photo_path(face_folder, filename)
    if photo_path:
        os.remove(photo_path)
        clear_face_cache()
        return True
    return False


def delete_face_folder(face_folder):
    """Remove a person's entire face folder and clear the cache."""
    folder_path = _face_dir(face_folder)
    if folder_path is None:
        print(f"⚠️ DELETE FACE: refused unsafe face_folder {face_folder!r}")
        log_error("face_delete", f"⚠️ DELETE FACE | refused unsafe face_folder {face_folder!r}", interval=0)
        return
    if os.path.isdir(folder_path):
        shutil.rmtree(folder_path)
    clear_face_cache()


def analyze_face_for_guide(img_array):
    """
    Detect face position/size and return guidance for the capture preview.
    Returns dict with bbox, guidance text, and a ready flag.
    """
    try:
        app = _get_app()
        preprocessed = _normalize_lighting(img_array)
        with face_lock:
            faces = app.get(preprocessed)

        h, w = img_array.shape[:2]
        if not faces:
            return {"detected": False, "guidance": "未檢測到人臉，請靠近鏡頭", "ready": False, "bbox": None}

        face = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
        x1, y1, x2, y2 = map(int, face.bbox)
        fw = x2 - x1
        fh = y2 - y1
        cx = (x1 + x2) // 2
        cy = (y1 + y2) // 2
        face_size = min(fw, fh)
        quality = face.det_score

        target_min = 45
        target_max = 80
        margin_x = w * 0.15
        margin_y = h * 0.10

        if face_size < target_min:
            guidance = "請靠近鏡頭"
            ready = False
        elif face_size > target_max:
            guidance = "請遠離鏡頭"
            ready = False
        elif cx < margin_x:
            guidance = "請向右移動"
            ready = False
        elif cx > w - margin_x:
            guidance = "請向左移動"
            ready = False
        elif cy < margin_y:
            guidance = "請向下移動"
            ready = False
        elif cy > h - margin_y:
            guidance = "請向上移動"
            ready = False
        else:
            guidance = "位置合適 ✓"
            ready = True

        pose = {}
        if hasattr(face, 'pose') and face.pose is not None:
            try:
                pa = np.array(face.pose).flatten()
                if len(pa) >= 2:
                    pose = {'pitch': round(float(pa[0]), 1), 'yaw': round(float(pa[1]), 1)}
            except Exception:
                pass

        return {
            "detected": True,
            "guidance": guidance,
            "ready": ready,
            "bbox": (x1, y1, x2, y2),
            "center": (cx, cy),
            "size": (fw, fh),
            "quality": float(quality),
            "pose": pose,
        }
    except Exception as e:
        return {"detected": False, "guidance": f"分析錯誤: {e}", "ready": False, "bbox": None}
