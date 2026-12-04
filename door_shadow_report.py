"""🧪 Door-shadow report — compare the shadow door logic with the live system (and with the team's record).

Reads log files: detection/door_shadow_log.txt(.YYYY-MM-DD) and system_events.log(.1-.3). No cameras; safe to run
while app.py is running. Since 2026-11-06 the live lines use display names (TT) while the shadow keeps face folders
(std2), so it also reads name → folder from authorized_personnel when MySQL is up (read-only; --no-db skips it,
--alias still works). The "Live door gate" part counts the 🚧 GATE lines (access_control/door_gate.py).

  python -X utf8 door_shadow_report.py                       # today
  python -X utf8 door_shadow_report.py --date 2026-10-31
  python -X utf8 door_shadow_report.py --date 2026-10-31 --truth door_truth.csv --alias jiabao=std002

--truth: the team's own record, one line per real event:  2026-10-31 09:15:20,std002,in
         (in/out; extra columns are ignored; lines starting with # are skipped).
         Each real event is matched to a decision of the same person and kind within --window seconds.
         accuracy = matched / (real events + decisions that match nothing)  → target ≥ 95 %.
"""
import argparse
import csv
import glob
import os
import re
from collections import Counter, defaultdict
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
SHADOW = os.path.join(ROOT, "detection", "door_shadow_log.txt")
EVENTS = os.path.join(ROOT, "system_events.log")
LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| (\w+) \| ([^|]*) \| (.*)$")
LIVE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| 🚪 (ENTER|EXIT)\s+\| ([^|]+) \| (.*)$")
GATE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| 🚧 GATE\s+\| ([^|]+) \| (ENTER|EXIT) \(([^)]*)\)( then)?: (.*)$")
# how a held / would-be-held EXIT or ENTER ended ("… then: …" lines)
GATE_ENDS = (("seen again", "seen again → no EXIT"), ("door #", "door opened later"), ("min unseen", "60 min, no door"),
             ("not checked any more", "monitor went down"), ("superseded", "superseded"),
             ("EXIT by the old rule", "old rule EXITed first → never entered"),
             ("stale EXIT after the hold", "stale EXIT after the hold"), ("stale EXIT", "stale EXIT → never entered"),
             ("ENTER via", "inside camera saw them"), ("entered via", "inside camera saw them"),
             ("no ENTER", "corridor → no ENTER"))


def _ts(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def read_shadow(date):
    rows = []
    for path in sorted(glob.glob(SHADOW + "*")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    m = LINE.match(ln.rstrip("\n"))
                    if m and m.group(1).startswith(date):
                        rows.append((_ts(m.group(1)), m.group(2), m.group(3).strip(), m.group(4)))
        except OSError:
            pass
    return sorted(rows)


def read_live(date):
    rows = []
    for path in sorted(glob.glob(EVENTS + "*")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    m = LIVE.match(ln.rstrip("\n"))
                    if m and m.group(1).startswith(date):
                        rows.append((_ts(m.group(1)), m.group(2), m.group(3).strip(), m.group(4).strip()))
        except OSError:
            pass
    return sorted(set(rows))


def read_gate(date):
    """🚧 GATE lines → [(ts, who, event, path, is_then, text)]."""
    rows = []
    for path in sorted(glob.glob(EVENTS + "*")):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    m = GATE.match(ln.rstrip("\n"))
                    if m and m.group(1).startswith(date):
                        rows.append((_ts(m.group(1)), m.group(2).strip(), m.group(3), m.group(4), bool(m.group(5)),
                                     m.group(6)))
        except OSError:
            pass
    return sorted(set(rows))


def db_aliases():
    """display name → face folder from authorized_personnel ({} when the DB is not reachable)."""
    try:
        import sys
        sys.path.insert(0, ROOT)
        from db.connection import get_db_connection
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT name, face_folder FROM authorized_personnel")
                return {r["name"].strip().lower(): r["face_folder"] for r in cur.fetchall() if r.get("name")}
        finally:
            conn.close()
    except Exception:
        return {}


def gate_report(gate):
    print("\n── Live door gate (🚧 GATE lines — LIVE_EXIT_NEEDS_DOOR / LIVE_ENTER_NEEDS_DOOR)")
    for ev in ("EXIT", "ENTER"):
        verdicts = [g for g in gate if g[2] == ev and not g[4]]
        if not verdicts:
            print(f"  {ev:5}: no lines")
            continue
        tags = Counter(g[5].split(" — ")[0] for g in verdicts)
        paths = Counter(g[3] for g in verdicts if g[5].startswith(("would hold", "HELD")))
        print(f"  {ev:5}: {len(verdicts)} verdicts — " + ", ".join(f"{t} {n}" for t, n in tags.most_common())
              + (f"  (held / would hold by path: {dict(paths)})" if paths else ""))
        ends = Counter(next((label for key, label in GATE_ENDS if key in g[5]), "other")
                       for g in gate if g[2] == ev and g[4])
        if ends:
            print("         how they ended: " + ", ".join(f"{label} {n}" for label, n in ends.most_common()))
        late = sorted(int(m.group(1)) for g in gate if g[2] == ev and g[4]
                      for m in [re.search(r"(?:EXIT|ENTER) (\d+)s after the old rule's", g[5])] if m)
        if late:
            print(f"         {ev} later than the old rule: median {late[len(late) // 2]}s, max {late[-1]}s")


def rule_of(detail):
    m = re.match(r"rule (\w+)", detail)
    return m.group(1) if m else "?"


def read_truth(path, aliases, date):
    out = []
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.reader(f):
            if not row or row[0].strip().startswith("#") or len(row) < 3:
                continue
            try:
                ts = _ts(row[0].strip() if len(row[0].strip()) > 16 else row[0].strip() + ":00")
            except ValueError:
                continue
            if date and not row[0].startswith(date):
                continue
            who = aliases.get(row[1].strip().lower(), row[1].strip())
            kind = {"in": "ENTER", "out": "EXIT", "enter": "ENTER", "exit": "EXIT"}.get(row[2].strip().lower())
            if kind:
                out.append((ts, kind, who))
    return out


def score(truth, decisions, window):
    """decisions: [(ts, kind, who)] → (matched, missed list, extra list)."""
    used = set()
    matched, missed = 0, []
    for ts, kind, who in truth:
        best = None
        for i, (d_ts, d_kind, d_who) in enumerate(decisions):
            if i in used or d_kind != kind or d_who.lower() != who.lower():
                continue
            gap = abs((d_ts - ts).total_seconds())
            if gap <= window and (best is None or gap < best[0]):
                best = (gap, i)
        if best:
            used.add(best[1])
            matched += 1
        else:
            missed.append((ts, kind, who))
    extra = [d for i, d in enumerate(decisions) if i not in used]
    return matched, missed, extra


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--truth")
    ap.add_argument("--window", type=int, default=120)
    ap.add_argument("--alias", action="append", default=[], help="name=folder, e.g. jiabao=std002")
    ap.add_argument("--person")
    ap.add_argument("--no-db", action="store_true", help="do not read display names from MySQL")
    a = ap.parse_args()
    aliases = {} if a.no_db else db_aliases()
    aliases.update({k.strip().lower(): v.strip() for k, v in (x.split("=", 1) for x in a.alias if "=" in x)})

    def norm(who):
        return aliases.get(who.lower(), who)

    sh = read_shadow(a.date)
    lv = [(ts, k, norm(who), d) for ts, k, who, d in read_live(a.date)]
    gate = [(ts, norm(who), ev, path, then, text) for ts, who, ev, path, then, text in read_gate(a.date)]
    if a.person:
        p = norm(a.person).lower()
        sh = [r for r in sh if r[2].lower() == p
              or r[1] in ("DOOR", "EPISODE", "DOORREF", "DOORSCORE", "STATE", "COUNT",
                          "GUEST", "GUESTOUT", "GUESTBACK", "GUESTHINT")]
        lv = [r for r in lv if r[2].lower() == p]
        gate = [g for g in gate if g[1].lower() == p]
    print(f"══ Door shadow report {a.date} ══  (shadow lines {len(sh)}, live ENTER/EXIT {len(lv)})\n")

    kinds = Counter(r[1] for r in sh)
    doors = [r for r in sh if r[1] == "DOOR" and r[3].startswith("open")]
    closes = [r for r in sh if r[1] == "DOOR" and r[3].startswith("close")]
    durs = [float(m.group(1)) for r in closes for m in [re.search(r"close after ([\d.]+)s", r[3])] if m]
    print("── Door monitor")
    print(f"  openings {len(doors)}, closings {len(closes)}"
          + (f", open time median {sorted(durs)[len(durs) // 2]:.1f}s max {max(durs):.1f}s" if durs else ""))
    ref = Counter(r[3].split(":")[0] for r in sh if r[1] == "DOORREF")
    print(f"  reference events: {dict(ref) if ref else '-'}  (relearn = one view changed alone; stuck = open > 10 min)")

    print("\n── Shadow decisions (would happen if enforced)")
    for k in ("ENTER", "CORRECT", "EXIT"):
        c = Counter(rule_of(r[3]) for r in sh if r[1] == k)
        silent = sum(1 for r in sh if r[1] == k and "| notify no" in r[3])
        print(f"  {k:8} {sum(c.values()):3}  " + ", ".join(f"rule {x}: {n}" for x, n in sorted(c.items()))
              + (f"  (silent, no notification: {silent})" if silent else ""))
    print(f"  ENTER waits (PENDING) {kinds['PENDING']}, never confirmed (NOENTER = talked at the open door / "
          f"looked in) {kinds['NOENTER']}")
    print(f"  EXIT candidates {kinds['CAND']}, cancelled {kinds['CANCEL']}, hints {kinds['HINT']}, errors {kinds['ERROR']}")
    hints = Counter(re.sub(r"\d\d:\d\d(:\d\d)?|\d+\.\d+|\d+px|[+-]\d+|#\d+|\(.*?\)", "", r[3])[:70]
                    for r in sh if r[1] == "HINT")
    for h, n in hints.most_common(6):
        print(f"    hint ×{n}: {h.strip()}")

    print("\n── Live decisions (system_events.log)")
    for k in ("ENTER", "EXIT"):
        c = Counter(r[3].split(":")[0] for r in lv if r[1] == k)
        print(f"  {k:8} {sum(c.values()):3}  " + ", ".join(f"{x}: {n}" for x, n in c.most_common()))
    if gate:
        gate_report(gate)

    reads = Counter((r[2], r[3].split(" ")[0]) for r in sh if r[1] == "READ")
    if reads:
        print("\n── Shadow accepted face reads (person, camera)")
        for (who, cam), n in sorted(reads.items()):
            near = sum(1 for r in sh if r[1] == "READ" and r[2] == who and r[3].startswith(cam) and " near" in r[3])
            side = sum(1 for r in sh if r[1] == "READ" and r[2] == who and r[3].startswith(cam) and "side — ignored" in r[3])
            close_side = sum(1 for r in sh if r[1] == "READ" and r[2] == who and r[3].startswith(cam)
                             and "close-but-side" in r[3])
            print(f"  {who:10} {cam:6} {n:4}" + (f"  (near door {near})" if near else "")
                  + (f"  (close but side-on, no exit check {close_side})" if close_side else "")
                  + (f"  (side-on, ignored {side})" if side else ""))

    counts = defaultdict(list)          # camera -> [(ts, n)]
    for ts, k, cam, d in sh:
        m = re.match(r"(\d+) (?:person|people) in view", d) if k == "COUNT" else None
        if m:
            counts[cam].append((ts, int(m.group(1))))
    if counts:
        print("\n── People in view (COUNT lines, log-only)")
        for cam, rows in sorted(counts.items()):
            busy = sum(min((b[0] - a[0]).total_seconds(), 3600) for a, b in zip(rows, rows[1:]) if a[1] > 0)
            top = max(rows, key=lambda x: x[1])
            changes = sum(1 for a, b in zip(rows, rows[1:]) if a[1] != b[1])
            print(f"  {cam}: max {top[1]} at {top[0]:%H:%M:%S}, {changes} changes, someone in view ≈ {busy / 60:.0f} min")

    eps = [r for r in sh if r[1] == "EPISODE"]
    if eps:
        print(f"\n── Door episodes ({len(eps)})")
        for r in eps[-25:]:
            d = r[3]
            m_in = re.search(r"攝影機4 in: (\d+) \[([^\]]*)\]", d)
            m_out = re.search(r"攝影機4 out: (\d+) \[([^\]]*)\]", d)
            m_dec = re.search(r"decisions: (.*)$", d)
            print(f"  {r[2]:>5} {d.split('|')[0].strip():32} in {m_in.group(1) if m_in else '?'} "
                  f"[{m_in.group(2) if m_in else ''}] out {m_out.group(1) if m_out else '?'} | "
                  f"{m_dec.group(1) if m_dec else '-'}")

    guests = [r for r in sh if r[1] in ("GUEST", "GUESTOUT", "GUESTBACK", "GUESTHINT")]
    if guests:
        new = sum(len(re.findall(r"person-\d+ new", r[3])) for r in guests if r[1] == "GUEST")
        alerts = sum(1 for r in guests if r[1] == "GUEST" and "| notify yes (陌生人)" in r[3])
        print(f"\n── Guests (訪客 / 陌生人): {sum(1 for r in guests if r[1] == 'GUEST')} openings with a stranger, "
              f"{new} new face group(s), 陌生人 Telegrams {alerts}")
        for r in guests[-20:]:
            print(f"  {r[0]:%H:%M:%S} {r[1]:9} {r[2]:>9} {r[3][:160]}")

    print("\n── Timeline per person (L = live, S = shadow)")
    per = defaultdict(list)
    for ts, k, who, d in lv:
        per[who].append((ts, f"L {k:7} {d[:60]}"))
    for ts, k, who, d in sh:
        if k in ("ENTER", "EXIT", "CORRECT", "NOENTER"):
            per[who].append((ts, f"S {k:7} {d[:90]}"))
    for who in sorted(per):
        print(f"  {who}")
        for ts, txt in sorted(per[who]):
            print(f"    {ts:%H:%M:%S}  {txt}")

    if a.truth:
        truth = read_truth(a.truth, aliases, a.date)
        print(f"\n── Against the team's record ({len(truth)} real events, window ±{a.window}s)")
        s_dec = [(ts, "ENTER" if k == "ENTER" else "EXIT", who) for ts, k, who, d in sh if k in ("ENTER", "EXIT")]
        l_dec = [(ts, k, who) for ts, k, who, d in lv if "startup" not in d]
        for label, dec in (("shadow", s_dec), ("live", l_dec)):
            m, missed, extra = score(truth, dec, a.window)
            denom = len(truth) + len(extra)
            acc = 100.0 * m / denom if denom else 0.0
            print(f"  {label:6}: matched {m}/{len(truth)}, wrong/extra decisions {len(extra)} → accuracy {acc:.0f}%"
                  f"{'  ✅ ≥95%' if acc >= 95 else ''}")
            for ts, k, who in missed[:10]:
                print(f"      missed: {ts:%H:%M:%S} {who} {k}")
            for ts, k, who in extra[:10]:
                print(f"      extra : {ts:%H:%M:%S} {who} {k}")


if __name__ == "__main__":
    main()
