"""Keeping the PC at its measured best (v0.42).

After every Make it better run the app saves your settings as they were measured ("your measured best"), with the
NVIDIA driver, iRacing and Windows versions and the smoothness numbers. When the app opens it compares:

* drift: any setting that is no longer what was measured (iRacing reset it, a driver install wiped the profile, a
  tweak tool changed the power plan). The app only tells you, with a Put back button; it never changes anything by
  itself (your choice, 7 Dec).
* updates: a new NVIDIA driver, iRacing build or Windows build since the measurement. Settings can match and the
  numbers still move, so it offers a quick re-measure and compares the 1% low with your best, inside the noise.
* trend: every Measure my PC result over time.
* housekeeping: free space, a pending Windows Update restart, OneDrive syncing Documents\\iRacing, and capture or
  overlay tools that weren't running when the best was measured.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

BEST = "measured_best.json"
QUICK_RUNS = 5            # quick re-measure: 5 runs of 60 s, about 15 minutes with reloads
CAPTURE_TOOLS = {         # screen capture and overlays: each hooks or copies frames (process name: plain name)
    "obs64.exe": "OBS", "d3dgear.exe": "D3DGear", "action.exe": "Mirillis Action", "bdcam.exe": "Bandicam",
    "rtss.exe": "RivaTuner overlay", "medal.exe": "Medal", "outplayed.exe": "Outplayed", "xsplit.core.exe": "XSplit",
    "streamlabs obs.exe": "Streamlabs", "nvidia overlay.exe": "NVIDIA overlay (Instant Replay / Highlights)",
    "gamebar.exe": "Xbox Game Bar", "fpsmonitor.exe": "FPS Monitor",
}


def save_best(out_dir: Path, values: dict, names: dict, versions: dict, low1: float | None, avg: float | None,
              noise_pct: float | None, apply: dict, procs=()) -> dict:
    """values: {key: value as text} for every setting read; names: {key: plain name}; apply: {key: how to put it
    back} (see put_back). Written after each Make it better run and when you accept today's settings."""
    d = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "values": values, "names": names, "versions": versions,
         "low1": low1, "avg": avg, "noise_pct": noise_pct, "apply": apply,
         "capture": sorted({p.lower() for p in procs} & set(CAPTURE_TOOLS))}
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    (Path(out_dir) / BEST).write_text(json.dumps(d, default=str), encoding="utf-8")
    return d


def load_best(out_dir: Path) -> dict | None:
    try:
        d = json.loads((Path(out_dir) / BEST).read_text(encoding="utf-8"))
        return d if isinstance(d.get("values"), dict) else None
    except (OSError, ValueError, AttributeError):
        return None


def drift(best: dict, now: dict) -> list[dict]:
    """Settings that differ from the measured best. A setting that can't be read now (None) isn't drift: it's shown
    as unreadable in My settings instead."""
    out = []
    names = best.get("names") or {}
    for k, was in (best.get("values") or {}).items():
        cur = now.get(k)
        if was is None or cur is None or str(cur) == str(was):
            continue
        out.append({"key": k, "name": names.get(k, k), "was": str(was), "now": str(cur),
                    "can_put_back": k in (best.get("apply") or {})})
    return out


def updates(best: dict, versions: dict) -> list[dict]:
    """What was updated since the measurement: {what, was, now}."""
    plain = {"driver": "NVIDIA driver", "iracing": "iRacing", "windows": "Windows"}
    out = []
    for k, was in (best.get("versions") or {}).items():
        cur = versions.get(k)
        if was and cur and str(was) != str(cur):
            out.append({"what": plain.get(k, k), "was": str(was), "now": str(cur)})
    return out


def compare_quick(best: dict, low1: float | None, noise_pct: float | None = None) -> dict:
    """A quick re-measure against the measured best: same / slower / faster, inside the larger of both noise levels
    (at least 3 %, the app's smallest effect)."""
    b = best.get("low1")
    if b is None or low1 is None:
        return {"verdict": None, "text": "NOT VERIFIED: no numbers to compare."}
    noise = max(3.0, best.get("noise_pct") or 0, noise_pct or 0)
    d = (low1 - b) / b * 100
    v = "same" if abs(d) <= noise else "slower" if d < 0 else "faster"
    txt = {"same": f"As smooth as your measured best: 1% low {low1:.0f} vs {b:.0f} FPS (within ±{noise:.0f}% noise).",
           "slower": f"Less smooth than your measured best: 1% low {low1:.0f} vs {b:.0f} FPS ({d:+.0f}%, noise "
                     f"±{noise:.0f}%).",
           "faster": f"Smoother than your measured best: 1% low {low1:.0f} vs {b:.0f} FPS ({d:+.0f}%)."}[v]
    return {"verdict": v, "text": "VERIFIED (measured on your PC). " + txt, "delta_pct": round(d, 1)}


def new_capture(best: dict, procs) -> list[str]:
    """Capture or overlay tools running now that weren't when the best was measured."""
    had = set(best.get("capture") or [])
    return sorted(CAPTURE_TOOLS[p] for p in {x.lower() for x in procs} & set(CAPTURE_TOOLS) if p not in had)


def trend(history: list[dict], limit: int = 12) -> list[dict]:
    """[{when, low1, avg}] from Measure my PC results (dashboard.load_history), oldest first."""
    out = []
    for b in history[-limit:]:
        try:
            pv = b["per_variant"][b["variants"][0]]
            out.append({"when": b.get("created"), "low1": pv.get("low1_fps"), "avg": pv.get("avg_fps")})
        except (KeyError, IndexError, TypeError):
            continue
    return [x for x in out if x["low1"] is not None]


def report(best: dict | None, now: dict, versions: dict, procs=(), house: list[dict] | None = None,
           history: list[dict] | None = None) -> dict:
    """Everything the Maintenance card shows. Plain words; each line labelled."""
    if not best:
        return {"has_best": False, "drift": [], "updates": [], "capture": [], "house": house or [],
                "trend": trend(history or []),
                "headline": "No measured best yet. Run Make it better once; after that the app watches for changes."}
    dr, up, cap = drift(best, now), updates(best, versions), new_capture(best, procs)
    warn_house = [h for h in house or [] if h.get("level") == "warn"]
    if dr:
        head = (f"{len(dr)} setting{'s' if len(dr) != 1 else ''} changed since your measured best "
                f"({best['t'][:10]}). Put back restores them; nothing changes until you press it.")
    elif up:
        head = ("Settings match your measured best, but " + ", ".join(u["what"] for u in up) +
                " changed since. Measure again (about 15 minutes) to check it's still as smooth.")
    elif cap or warn_house:
        head = "Settings match your measured best. " + ("New capture or overlay tool running: " + ", ".join(cap) + ". "
                                                         if cap else "") + \
               (f"{len(warn_house)} housekeeping item{'s' if len(warn_house) != 1 else ''} below." if warn_house else "")
    else:
        head = f"All good: every setting matches your measured best ({best['t'][:10]}), nothing updated since."
    return {"has_best": True, "when": best["t"], "low1": best.get("low1"), "avg": best.get("avg"), "drift": dr,
            "updates": up, "capture": cap, "house": house or [], "trend": trend(history or []), "headline": head,
            "remeasure": bool(up)}
