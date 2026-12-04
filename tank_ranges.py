"""⚙ 魚缸 standard ranges (水溫 / pH / 溶氧), shared by every browser — 2026-11-17, user: saved values must never reset.

Before, each browser kept its own copy in localStorage: another PC, a phone, a private window or cleared browser data
showed different (or default) ranges, and the alerts computed in that page used them. Now the ranges live in
tank_ranges.json next to app.py (gitignored). The file is written whole to a .tmp file and swapped in with os.replace,
so a power cut leaves either the old or the new file, never a half-written one; a missing or unreadable file reads as
"nothing saved yet" and the pages fall back to their defaults.

File: {"tanks": {"1": {"ph": [6.5, 7.5], "temp": [22.0, 27.0], "do": [6.0, 8.0],
                       "updated_at": "2026-11-17 20:10:05", "updated_by": "jiabao"}, ...}}
"""
import json
import math
import os
import threading
from datetime import datetime

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tank_ranges.json")
TANKS = (1, 2, 3)
# allowed values per metric = the limits of the ⚙ dialog (0–50 °C, pH 0–14, 0–20 mg/L)
LIMITS = {"temp": (0.0, 50.0), "ph": (0.0, 14.0), "do": (0.0, 20.0)}
NAMES = {"temp": "水溫", "ph": "pH", "do": "溶氧"}
DEFAULTS = {"ph": [6.5, 7.5], "temp": [22.0, 27.0], "do": [6.0, 8.0]}
_lock = threading.Lock()


def clean(r):
    """Validated copy of one tank's ranges: all three metrics as [min, max], finite numbers (no booleans) inside
    LIMITS, rounded to 0.1, min ≤ max (swapped, as the dialog does). Raises ValueError otherwise."""
    if not isinstance(r, dict):
        raise ValueError("ranges must be an object")
    out = {}
    for m, (lo, hi) in LIMITS.items():
        pair = r.get(m)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"{m}: needs [min, max]")
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in pair):
            raise ValueError(f"{m}: values must be numbers")
        a, b = (round(float(x), 1) for x in pair)
        if not all(math.isfinite(x) for x in (a, b)):
            raise ValueError(f"{m}: values must be finite")
        if a > b:
            a, b = b, a
        if a < lo or b > hi:
            raise ValueError(f"{m}: allowed {lo:g}–{hi:g}")
        out[m] = [a, b]
    return out


def _read():
    try:
        with open(PATH, encoding="utf-8") as f:
            raw = json.load(f)
        tanks = raw.get("tanks") if isinstance(raw, dict) else None
        return tanks if isinstance(tanks, dict) else {}
    except (OSError, ValueError):
        return {}


def load():
    """{tank: {"ph", "temp", "do", "updated_at", "updated_by"}} for the tanks saved so far (bad entries are skipped)."""
    out = {}
    for k, v in _read().items():
        try:
            t = int(k)
            if t in TANKS:
                out[t] = {**clean(v), "updated_at": str(v.get("updated_at", "")), "updated_by": str(v.get("updated_by", ""))}
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _write(tanks):
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"tanks": tanks}, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, PATH)


def save(tank, ranges, who, only_if_missing=False):
    """Store one tank's ranges → (saved, old entry or None, entry now in the file).
    only_if_missing: the one-time copy of a browser's old localStorage values — written only while the server has
    nothing for that tank, so a stale browser can never overwrite what someone saved later."""
    if tank not in TANKS:
        raise ValueError("unknown tank")
    new = clean(ranges)
    with _lock:
        current = load()
        old = current.get(tank)
        if only_if_missing and old is not None:
            return False, old, old
        entry = {**new, "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "updated_by": str(who or "")}
        tanks = {str(t): v for t, v in current.items()}
        tanks[str(tank)] = entry
        _write(tanks)
        return True, old, entry


def describe(old, new):
    """'水溫 22–27 → 22–27.5 · pH 6.5–7.5 · 溶氧 6–8 → 0–8' for the log line."""
    f = lambda p: f"{p[0]:g}–{p[1]:g}"
    parts = []
    for m in ("temp", "ph", "do"):
        if old and old.get(m) != new[m]:
            parts.append(f"{NAMES[m]} {f(old[m])} → {f(new[m])}")
        else:
            parts.append(f"{NAMES[m]} {f(new[m])}")
    return " · ".join(parts)
