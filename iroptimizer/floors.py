"""The floor probe: can graphics settings alone get this PC to the user's minimum FPS?

It runs the lowest graphics against the user's own on the same replay. If even the lowest graphics stay under the
minimum, the limit is the CPU or the sim and no graphics choice will reach it, so the picker shouldn't search. If
they clear it, the gap between the two is the room the picker works in.

Pass/fail uses the second-worst run, not the median: a minimum that holds only on an average run fails on a bad
one. With fewer than 4 runs that is the worst run.
"""
from __future__ import annotations

# Lowest GPU cost, keeping what changes how the sim drives or looks at a basic level: mirrors, HDR, cars drawn,
# field of view and the view toggles are left alone. Each key changes the race and replay copies (iniswitch.expand).
LOWEST = {
    "AntiAliasMethod": "0",
    "ShaderQuality": "0",
    "ShadowMapType": "0",
    "DynamicShadowMaps": "0",
    "StaticShadowRes": "0",
    "DNSMEnable": "0",
    "SSAO": "0",
    "SSRLevel": "0",
    "NumDynamicCubemaps": "0",
    "NumFixedCubemaps": "0",
    "ParticleDetail": "0",
    "ObjectDetail": "0",
    "GrandstandDetail": "0",
    "CrowdDetail": "0",
    "PitObjectDetail": "0",
    "CarDetail": "0",
    "FoliageDetail": "0",
    "WeekendDetail": "0",
    "TwoPassTrees": "0",
    "HeadlightLevel": "0",
    "SkyRefreshRate": "0",
    "Sharpening": "0",
    "HeatHaze": "0",
    "DepthOfField": "0",
}
DEFAULT_FLOOR = 120


def floor_low1(lows: list[float]) -> float | None:
    """The 1% low that has to clear the floor: the second-worst run (the worst with fewer than 4 runs)."""
    v = sorted(x for x in lows if x is not None)
    if not v:
        return None
    return v[1] if len(v) >= 4 else v[0]


def _med(v: list[float] | None) -> float | None:
    v = sorted(x for x in (v or []) if x is not None)
    return v[len(v) // 2] if v else None


def verdict(lows_yours: list[float], lows_lowest: list[float], floor: float = DEFAULT_FLOOR,
            avgs_yours: list[float] | None = None, avgs_lowest: list[float] | None = None) -> dict:
    """Plain verdict: what the floor check means for the user's own graphics settings, and what to do next.

    "Busiest moments" is the 1% low on a bad run (floor_low1). The average is said alongside it, so a dip in a
    packed moment never reads as the most the PC can do.
    """
    yours, lowest = floor_low1(lows_yours), floor_low1(lows_lowest)
    ay, al = _med(avgs_yours), _med(avgs_lowest)
    if yours is None or lowest is None:
        return {"verdict": "unknown", "text": "The floor check didn't get enough valid runs to decide. Run it again."}
    gain = lowest - yours
    small = gain < max(5.0, 0.05 * yours)
    avg_txt = (f" On average you run {ay:.0f} FPS with your settings and {al:.0f} with the lowest."
               if ay and al else "")
    if yours >= floor:
        v = "met"
        text = (f"Your settings hold {floor:.0f} FPS even in the busiest moments (1% low {yours:.0f}).{avg_txt} "
                f"What it means: there's room to spend on looks. Next: run What costs the most frames, then Pick my "
                f"graphics, which raises quality only as far as {floor:.0f} still holds.")
    elif lowest >= floor:
        v = "reachable"
        text = (f"In the busiest moments your settings dip to {yours:.0f} FPS; the lowest graphics hold "
                f"{lowest:.0f}.{avg_txt} What it means: your graphics cost about {gain:.0f} FPS there, so lowering the "
                f"right one or two reaches {floor:.0f}. Next: run What costs the most frames to find which.")
    elif small:
        v = "not_reachable"
        text = (f"Even the lowest graphics dip to {lowest:.0f} FPS in the busiest moments, about the same as your "
                f"settings ({yours:.0f}).{avg_txt} What it means: your graphics settings aren't causing those dips, "
                f"so keep them; lowering them would look worse for no gain. The dips come from the sim working out "
                f"many cars at once, which happens on any PC in iRacing. Your options: keep your settings and "
                f"accept brief dips under {floor:.0f}, try fewer cars drawn (the cost ranking measures it), or lock "
                f"a cap you hold the whole time (Pick my graphics tests one).")
    else:
        v = "not_reachable"
        text = (f"In the busiest moments the lowest graphics lift you from {yours:.0f} to {lowest:.0f} FPS, still "
                f"under {floor:.0f}.{avg_txt} What it means: graphics help in packed moments, but no graphics "
                f"setting alone keeps {floor:.0f} there; the rest is the sim working out many cars. Next: run What "
                f"costs the most frames to see which settings buy the most for the least loss in looks.")
    return {"verdict": v, "text": text, "yours": yours, "lowest": lowest, "floor": floor,
            "avg_yours": ay, "avg_lowest": al, "graphics_gain": gain}


def lows_by_variant(summary: dict) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for r in summary.get("runs") or []:
        w, m = r.get("window") or {}, r.get("metrics") or {}
        if w.get("warmup") or not w.get("valid", True) or m.get("low1_fps") is None:
            continue
        out.setdefault(w.get("variant"), []).append(m["low1_fps"])
    return out


def avgs_by_variant(summary: dict) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for r in summary.get("runs") or []:
        w, m = r.get("window") or {}, r.get("metrics") or {}
        if w.get("warmup") or not w.get("valid", True) or m.get("avg_fps") is None:
            continue
        out.setdefault(w.get("variant"), []).append(m["avg_fps"])
    return out
