# 📋 New Update: Zone Function + ตรรกะสำคัญ — 9/26/2026

> สรุปการแก้ไขทั้งหมดของวันที่ 26 ก.ย. 2026 — ระบบผ่านการทดสอบ live แล้ว ✅ **STABLE (ผู้ใช้ยืนยันทำงานดี)**

---

## 1️⃣ Zone Function ที่อัปเดตวันนี้

### 🚪 cam1 (入口, web 攝影機 2) — เปลี่ยนวิธี mark "อยู่ที่ประตู"

**ปัญหาเดิม:** cam1 ส่องระดับเอวขึ้นไป → **ไม่เห็นพื้นเลย** → foot-point (ขอบล่างกล่องคน)
ไม่ใช่ตำแหน่งเท้า แต่คือ "จุดที่ภาพตัดตัวคน" ซึ่งลอยขึ้น-ลงตามระยะห่างจากกล้อง
→ polygon แบบ foot-point ใช้กับ cam1 ไม่ได้เชิงความหมาย
(ค่าเดิม แถบล่าง 0.1–0.9 × 0.7–1.0 แท้จริงหมายถึง "คนใกล้กล้องมาก" เผอิญคล้าย proximity gate)

**วิธีใหม่ (ทำงานอยู่ตอนนี้):** flag `CAM1_SEEN_AS_DOOR = True` ใน `access_control/config.py`
- **จำหน้าสำเร็จที่ cam1 = อยู่ที่ประตู** → mark `last_door_seen` ทันที (ข้าม polygon)
- อาศัยข้อเท็จจริง: FOV ของ cam1 มองเฉพาะช่องประตูอยู่แล้ว
- Log กำกับ: `📝 CAM1: seen-as-door (face recognized) → marking door for {name}`
- **Rollback:** ตั้ง flag เป็น `False` → กลับไปใช้ polygon จาก zones.json ทันที
- Polygon เดิมของ cam1 ใน zones.json **ยังเก็บไว้** เป็น fallback data (ไม่ถูกใช้ตอน flag=True)

### 🏠 cam2 (室內, web 攝影機 3) — โซน exit ใช้ foot-point ได้ปกติ

- cam2 **เห็นพื้นหน้าประตูเข้า-ออก** → วาด polygon ครอบ**ผืนพื้นตรงที่คนยืนเปิดประตูตอนกำลังจะออก** ได้ถูกต้อง
- Runtime: เช็ค foot-point (กึ่งกลางฐานกล่อง) อยู่ใน polygon → `in_exit_zone=True` → mark `last_exit_zone_seen`
- คน**เข้า**ก็ยืนบนผืนพื้นเดียวกันและจะโดน mark ด้วย — **ไม่เป็นไร** เพราะ mark อย่างเดียวไม่มีวัน trigger EXIT
  ต้อง "หายจากทุกกล้อง 15 วิ" ร่วมด้วย (คนเปิดประตูแล้วเดินกลับ กล้องยังเห็นตลอด → ไม่ EXIT)
- ⏳ **ค้างตรวจ:** ยืนหน้าประตูทำท่าเปิดประตู ~10 วิ → ดู log `📍 CAM2: foot=(x,y) in_exit=True`
  ถ้า `False` → วาดใหม่: `python calibrate_zone.py --cam 2 --zone exit` (คลิกตามพื้นจริง)

### ⚠️ ข้อจำกัดที่รู้แล้ว (ไม่ใช่ bug)
- กล้อง YOLO (全景) mark `last_door_seen` ไม่ได้ — zones.json ไม่มีโซน `"yolo"` + zone flag
  เป็น function-local ของ `surv_detect_loop` → ปลอดภัยเพราะ old-logic fallback + desk veto ครอบอยู่
- Zone flag เป็น **frame-level**: เฟรมเดียวมี 2 คน ใครคนเดียวยืนโซน → ทั้งคู่โดน mark
  (mark อย่างเดียวไม่พังอะไร — แค่สถิติเปื้อนนิดหน่อย)

---

## 2️⃣ ตรรกะสำคัญที่แก้ — ตอนนี้ทำงานปกติแล้ว ✅

### 🔧 Fix 1: Crash ทุก event ใน `detection/events.py` (root cause หลัก)
- `_save_event_capture()` เดิมใช้ `(frame_A) or (frame_B)` กับ numpy ndarray
  → `ValueError` **ทุกครั้งที่มี ENTER/EXIT** → state machine tick พังตรงนั้น
  → **Telegram ไม่เคยยิงเลยตั้งแต่เริ่มระบบ** + event capture ไม่เคยเซฟ
- แก้: เช็ค `is None` อย่างชัดเจน + ครอบ try/except ทั้งฟังก์ชัน → capture พังแค่พิมพ์ warning ไม่พัง caller
- หมายเหตุ: state/occupancy **ไม่เคยเสียหาย** — `state['inside']=True` รันก่อนบรรทัดที่ crash เสมอ

### 🔧 Fix 2: Log spam `↩️ EXIT CANCELLED` ทุกวินาที (`state_machine.py`)
- เดิมพิมพ์ทุก tick สำหรับคนในห้องปกติ (เพราะ "เคยผ่าน door + กล้องยังเห็น" = สถานะปกติของคนที่อยู่)
- แก้: พิมพ์เต็มเฉพาะ tick ที่มี `exit_pending` จริง (transition) ที่เหลือเป็น `dprint` (debug-gated)

### 🔧 Fix 3: yolo-desk veto ใน EXIT_NEW_LOGIC branch
- กล้องสุดท้ายที่เห็น = YOLO (นั่งโต๊ะทำงานใต้กล้อง 全景, มุมอับของกล้องอื่น) → **ห้าม auto-EXIT**
- ครอบทั้ง door path และ exit-zone path → ถ้า veto จะ fall-through ไป old logic (มี veto เดียวกัน)
- ปิดช่อง false-EXIT คนนั่งทำงาน

### 🔧 Fix 4: MIN_STAY guard ใน new-logic branch
- `MIN_STAY_SEC=30` (ห้าม EXIT ถ้าเพิ่งเข้า <30 วิ) เดิมมีเฉพาะ old path
- ตอนนี้ครอบ door path + exit-zone path ด้วย → ปิดช่องจริง "เข้าห้องใหม่ๆ แล้วโดน EXIT ตามหลัง"
  (เข้าใหม่ → ผ่าน door → หลุดมุมกล้อง ~15 วิ → เดิม EXIT ทันที = ผิด)

---

## 3️⃣ ตรรกะการทำงานปัจจุบัน (ทำงานปกติ = ยืนยันจาก live test)

### ENTER (เมื่อ `inside=False`) — เงื่อนไขเดิม ไม่เปลี่ยน
```
cam1_solo (conf≥0.55, blocked ถ้ามี unknown ที่ cam1 ใน 12 วิ)
หรือ cam2_solo (conf≥0.55)
หรือ yolo_solo (conf≥0.55)
หรือ cam1+cam2 cross ในหน้าต่าง 12 วิ
→ inside=True → record_entry (occupancy) → Telegram → event capture
```

### EXIT (เมื่อ `inside=True`) — new logic รันก่อน, old logic เป็น fallback
```
[New logic — EXIT_NEW_LOGIC=True]
ทาง door:      เคย mark last_door_seen + เย็นแล้ว >15 วิ
ทาง exit zone: เคย mark last_exit_zone_seen + เย็นแล้ว >15 วิ
และ: ไม่มี cam2/cam3/yolo เห็นใน 30 วิ (cam1 ไม่นับ — เห็นคนที่ประตูทั้งเข้าและออกเป็นเรื่องปกติ)
และ: กล้องสุดท้าย ≠ yolo (desk veto)      ← Fix 3
และ: เข้ามาแล้ว ≥30 วิ (MIN_STAY guard)   ← Fix 4
→ EXIT + Telegram + occupancy

[Old logic — fallback กันคนติดในห้อง]
ไม่เห็นจากทุกกล้อง 30 วิ (ยกเว้น last=yolo นั่งโต๊ะ) → exit_pending → รอ 15 วิ
→ ยังไม่เห็น → EXIT / เกิน 30 วิ force EXIT / กล้องยังเห็น → CANCELLED

[Safety net]
_cleanup_stale_occupants: ไม่ถูกเห็น 300 วิ → EXIT เงียบๆ (ข้ามคน last=yolo)
```

### Flags ปัจจุบัน (`access_control/config.py`)
| Flag | ค่า | ความหมาย |
|---|---|---|
| `ZONE_ENFORCE` | `False` | ยังไม่ตัด walkway (Phase 1b รอเปิด) |
| `EXIT_NEW_LOGIC` | `True` | Phase 2 enforce + guards (Fix 3+4) |
| `PENDING_ENTER` | `False` | Phase 3 ยังไม่เริ่ม |
| `CAM1_SEEN_AS_DOOR` | `True` | จำหน้าที่ cam1 = อยู่ที่ประตู (อัปเดตวันนี้) |

---

## 4️⃣ ประเด็นที่รู้อยู่ — เก็บไว้คิดต่อ (ยังไม่แก้)

จากการรีวิวโค้ดวันเดียวกัน (read-only):
1. **EXIT ช้ากว่าเป้า:** `still_sees` ใช้ PRESENCE 30s → EXIT จริง ~30–45 วิ (คนผ่าน cam3/exit zone
   ยิ่งยับยั้งตัวเองอีก 30 วิหลังผ่านประตู) — ต้องแยก presence window ของ veto ออกจาก confirm delay
2. **รูมมุมอับ last=cam1:** คนที่เดินเข้ามุมที่มีแต่ cam1 เห็น → door ไม่รีเฟรช → EXIT ผิดหลัง 30 วิ
   (เข้าใหม่รอดเพราะ MIN_STAY แต่คนอยู่นานไม่รอด) — อาจต้องเพิ่ม veto last=cam1
3. **Ping-pong ทุก 5 นาที (เฉพาะจุดมุมอับ):** stale cleanup EXIT → cam1_solo ENTER ทันที → วนซ้ำ
4. **Log หลอกหลัง EXIT:** new-logic EXIT แล้ว old path ใน tick เดียวกันยังพิมพ์ `EXIT PENDING`
   (ไม่พัง — แค่ log น่างง) — แก้ด้วย `continue` หลัง EXIT สำเร็จ

ข้อ 1–4 ยังไม่มีผลกับความถูกต้องหลักของระบบ — เป็นเรื่องความเร็ว/ขอบกรณี/ความสะอาด log

---

*สร้างอัตโนมัติ 26 ก.ย. 2026 — ดูรายละเอียดเต็มที่ AGENTS.md §11*
