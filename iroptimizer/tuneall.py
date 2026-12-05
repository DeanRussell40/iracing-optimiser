"""Make it better, all layers: one unattended test that tries raising picture quality and every system option that
can be switched safely, keeps only what measures as good or better, and puts the rest back.

Rules (Dean, 4 Dec 2026): he has no stutter or shimmer today and wants none; spend headroom on picture quality,
anti-shimmer first; never trade smoothness away; nothing is guessed. Every line of the result says VERIFIED (measured
here, or a cited source states it) or NOT VERIFIED (and what would settle it).

Kinds of candidate:
- "quality": raises picture quality. Kept when the A/B verdict isn't worse (abtest: 1% low, p99 frame time,
  stutters, beyond the noise) and its 1% low stays at or above the smoothness bar.
- "system": no visible change, only possible smoothness. Kept only when the verdict is better.
- "sync": one of several ways to present frames; at most the best one is kept, and only when better.
- G-SYNC is measured but never kept by the app: brightness flicker on VA panels can't be seen in frame times, and NVIDIA
  doesn't support G-SYNC across separate screens without Surround (iRacing support, see SOURCES). It is reported only.

Then every kept change is measured together against the original settings. If the set isn't at least as smooth,
nothing is kept.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import nvdrs

SOURCES = {
    "iracing_triples": ("iRacing support: Setting up three monitors",
                        "https://support.iracing.com/support/solutions/articles/31000171395-setting-up-three-monitors"),
    "iracing_stutter": ("iRacing support: Stutters and how to prevent them",
                        "https://support.iracing.com/support/solutions/articles/31000141916-dealing-with-freezing-and-or-stuttering-issues"),
    "bb_gsync": ("Blur Busters G-SYNC 101: optimal settings",
                 "https://blurbusters.com/gsync/gsync101-input-lag-tests-and-settings/14/"),
    "nv_header": ("NVIDIA NvApiDriverSettings.h (setting ids and values)",
                  "https://github.com/NVIDIA/nvapi/blob/main/NvApiDriverSettings.h"),
    "l1t_50series": ("Level1Techs forum: G-SYNC in windowed mode with 3+ monitors on RTX 50 (user report)",
                     "https://forum.level1techs.com/t/nvidia-gsync-broken-on-50-series-gpus-with-more-than-2-monitors/234189"),
    "iracing_fsr": ("iRacing support: Understanding Resolution Scaling (FSR renders below native)",
                    "https://support.iracing.com/support/solutions/articles/31000167510-understanding-resolution-scaling"),
    "dn_g6": ("DisplayNinja: Odyssey G6 G65B review", "https://www.displayninja.com/samsung-s32bg65-review/"),
}

SMOOTH_SHARE = 0.8         # smoothness bar: 1% low at least 80 % of the preferred frame rate (120 -> 96)
CARS_UP_TO = 28            # the field in the test replay
CAP_EVEN = 120             # half of 240 Hz: every frame shown for exactly two refreshes when it holds
GSYNC_CAP_BELOW = 3        # Blur Busters: cap at least 3 FPS under the refresh rate with G-SYNC + V-Sync


@dataclass
class Candidate:
    id: str
    layer: str                 # iRacing | NVIDIA | Windows
    kind: str                  # quality | system | sync | gsync
    label: str
    why: str
    ini: dict = field(default_factory=dict)           # iRacing renderer ini changes
    nv: dict = field(default_factory=dict)            # {(scope, setting id): value}
    power_plan: str | None = None                     # GUID to switch to
    sources: tuple = ()


def _int(flat: dict, key: str):
    try:
        return int(float(flat.get(key.lower())))
    except (TypeError, ValueError):
        return None


def candidates(flat: dict, nv_now: dict | None, nv_problem: str | None, other_plan: tuple[str, str] | None,
               refresh: int | None = 240) -> tuple[list[Candidate], list[dict]]:
    """(candidates, skipped). flat: race graphics {lowercase key: value}. nv_now: {setting id: value in effect for
    iRacing} or None. other_plan: (guid, name) of the power plan to compare with, or None."""
    out: list[Candidate] = []
    skipped: list[dict] = []
    # --- iRacing: raise only, anti-shimmer first
    aa, samples = _int(flat, "AntiAliasMethod"), _int(flat, "MSAASamples")
    if aa == 1 and samples is not None and samples < 8:
        out.append(Candidate("msaa", "iRacing", "quality", f"MSAA {samples}x to {samples * 2}x",
                             "The main fix for jagged, crawling edges (shimmer).", ini={"MSAASamples": str(samples * 2)}))
    elif aa == 0:
        out.append(Candidate("msaa", "iRacing", "quality", "MSAA on (4x)",
                             "The main fix for jagged, crawling edges (shimmer).",
                             ini={"AntiAliasMethod": "1", "MSAASamples": "4"}))
    elif aa == 1:
        skipped.append({"item": "MSAA", "why": f"Already at {samples}x, the highest the app tries."})
    # Render scale: iRacing's only scaling is AMD FSR, which renders below native and upscales ("lower quality than
    # without the feature", iRacing support). Native is therefore the top; there is no supersampling in the sim.
    rs = _int(flat, "ResolutionScaling")
    if rs is not None and rs > 0:
        out.append(Candidate("fsr", "iRacing", "quality", "Render scale: native (FSR off)",
                             "Full resolution instead of FSR upscaling: the sharpest, steadiest picture.",
                             ini={"ResolutionScaling": "0"}, sources=("iracing_fsr",)))
    else:
        skipped.append({"item": "Render scale",
                        "why": "VERIFIED: already at native resolution, the highest iRacing offers. Its only scaling, "
                               "FSR, renders below native (iRacing support). Driver supersampling (DSR) can't apply to "
                               "one window across 3 separate screens, so it isn't tried. Source: "
                               + SOURCES["iracing_fsr"][1]})
    sq = _int(flat, "ShaderQuality")
    if sq is not None and sq < 3:
        out.append(Candidate("shaders", "iRacing", "quality", f"Shader quality {sq} to {sq + 1}",
                             "Better lighting and materials.", ini={"ShaderQuality": str(sq + 1)}))
    smt = _int(flat, "ShadowMapType")
    if smt is not None and smt < 3:
        out.append(Candidate("shadows", "iRacing", "quality", "Full shadows (track, cars and objects)",
                             "Shadows on track objects as well.", ini={"ShadowMapType": "3"}))
    mc = _int(flat, "MaxCarsToDraw")
    if mc is not None and mc < CARS_UP_TO:
        out.append(Candidate("cars", "iRacing", "quality", f"Cars drawn {mc} to {CARS_UP_TO}",
                             "Every car in the field drawn, none popping in.", ini={"MaxCarsToDraw": str(CARS_UP_TO)}))
    # --- NVIDIA driver (iRacing's profile)
    if nv_problem:
        skipped.append({"item": "NVIDIA driver settings", "why": nv_problem})
    else:
        nv_now = nv_now or {}
        if nv_now.get(nvdrs.QUALITY_ENHANCEMENTS) != nvdrs.TEXQ_HIGH or nv_now.get(nvdrs.NO_NEG_LODBIAS) != 1:
            out.append(Candidate("texq", "NVIDIA", "quality", "Texture filtering: high quality, negative LOD clamped",
                                 "Steadier textures on kerbs, fences and road lines (anti-shimmer).",
                                 nv={("app", nvdrs.QUALITY_ENHANCEMENTS): nvdrs.TEXQ_HIGH,
                                     ("app", nvdrs.NO_NEG_LODBIAS): 1}, sources=("nv_header",)))
        aniso = _int(flat, "MaxAniso")
        if aniso is not None and aniso < 16:
            out.append(Candidate("af", "NVIDIA", "quality", f"Anisotropic filtering {aniso}x to 16x (driver)",
                                 "Sharper road texture at shallow angles.",
                                 nv={("app", nvdrs.ANISO_MODE_SELECTOR): 1, ("app", nvdrs.ANISO_MODE_LEVEL): 16},
                                 sources=("nv_header",)))
        if nv_now.get(nvdrs.PREFERRED_PSTATE) != 1:
            out.append(Candidate("pstate", "NVIDIA", "system", "Power management: prefer maximum performance",
                                 "Keeps the GPU clocks up between frames.",
                                 nv={("app", nvdrs.PREFERRED_PSTATE): 1}, sources=("nv_header",)))
    # --- frame pacing (one at most)
    if _int(flat, "LimitFrameRate") == 1:
        skipped.append({"item": "Frame cap", "why": f"Already capped at {_int(flat, 'DesiredFPSLimit')} FPS."})
    else:
        out.append(Candidate("cap120", "iRacing", "sync", f"Frame cap {CAP_EVEN} FPS",
                             "Half of 240 Hz: even frame pacing when the PC holds it. Lower average FPS.",
                             ini={"LimitFrameRate": "1", "DesiredFPSLimit": str(CAP_EVEN)}, sources=("iracing_stutter",)))
    if not nv_problem and refresh:
        cap = int(refresh) - GSYNC_CAP_BELOW
        out.append(Candidate("gsync", "NVIDIA", "gsync", f"G-SYNC on (windowed), V-Sync on, cap {cap} FPS",
                             "Variable refresh: no tearing and even motion when the frame rate moves.",
                             ini={"LimitFrameRate": "1", "DesiredFPSLimit": str(cap)},
                             nv={("global", nvdrs.VRR_MODE): 2, ("app", nvdrs.VRR_APP_OVERRIDE): 0,
                                 ("app", nvdrs.VSYNCMODE): nvdrs.VSYNC_FORCE_ON},
                             sources=("bb_gsync", "iracing_triples", "l1t_50series", "dn_g6")))
    # --- Windows
    if other_plan:
        out.append(Candidate("powerplan", "Windows", "system", f"Power plan: {other_plan[1]}",
                             "CPU boost behaviour.", power_plan=other_plan[0], sources=("iracing_stutter",)))
    return out, skipped


# ----------------------------------------------------------------------------- judging

def _m(c: dict, key: str, side: str):
    return ((c.get("metrics") or {}).get(key) or {}).get(side)


def judge(comparisons: list[dict], cands: list[Candidate], bar: float, present_modes: dict | None = None,
          failed: set | None = None) -> list[dict]:
    """One row per candidate: keep, verdict, numbers, line. comparisons from analyze_bundle (variant name =
    candidate label)."""
    by = {c.get("variant"): c for c in comparisons}
    rows = []
    for cd in cands:
        c = by.get(cd.label) or {}
        v = c.get("verdict")
        low_a, low_b = _m(c, "low1_fps", "a"), _m(c, "low1_fps", "b")
        p99_a, p99_b = _m(c, "frametime_p99_ms", "a"), _m(c, "frametime_p99_ms", "b")
        row = {"id": cd.id, "label": cd.label, "layer": cd.layer, "kind": cd.kind, "verdict": v,
               "low1": [low_a, low_b], "p99": [p99_a, p99_b], "keep": False, "verified": "VERIFIED",
               "sources": [SOURCES[s] for s in cd.sources]}
        nums = (f"1% low {low_a:.0f} to {low_b:.0f} FPS, slowest 1% of frames {p99_a:.1f} to {p99_b:.1f} ms"
                if None not in (low_a, low_b, p99_a, p99_b) else "not enough valid runs")
        if cd.id in (failed or ()):
            row["verified"] = "NOT VERIFIED"
            row["line"] = (f"{cd.label}: couldn't be switched on this PC, so it wasn't measured and nothing changed. "
                           "The test log has the reason.")
        elif v is None or None in (low_a, low_b):
            row["verified"] = "NOT VERIFIED"
            row["line"] = f"{cd.label}: not measured ({nums}). Left as it was. Run the test again to settle it."
        elif cd.kind == "quality":
            ok = v in ("same", "better") and low_b >= bar
            row["keep"] = ok
            row["verified"] = "VERIFIED (smoothness, measured) / NOT VERIFIED (how it looks: check by eye)"
            row["line"] = (f"{cd.label}: kept. As smooth as before or better ({nums}). {cd.why}"
                           if ok else
                           f"{cd.label}: not kept. " + ("It measured less smooth" if v in ("worse", "mixed") else
                                                       f"Its 1% low falls under the {bar:.0f} FPS bar") + f" ({nums}).")
        elif cd.kind == "gsync":
            pm = (present_modes or {}).get(cd.label) or {}
            flips = pm.get("kind") == "independent"
            row["line"] = (f"{cd.label}: measured {v} ({nums}). Frames went out as "
                           f"{pm.get('dominant') or 'an unknown present mode'}"
                           + (", which G-SYNC needs" if flips else ", so G-SYNC could not have been active") +
                           ". Not kept by the app: brightness flicker on these VA screens can't be measured, and NVIDIA "
                           "doesn't support G-SYNC across separate screens without Surround.")
            row["verified"] = "VERIFIED (numbers) / NOT VERIFIED (flicker: needs your eyes)"
            row["present_mode"] = pm.get("dominant")
        else:
            row["keep"] = v == "better"
            row["line"] = (f"{cd.label}: kept, it measured smoother ({nums})." if row["keep"] else
                           f"{cd.label}: not kept, no measurable gain ({nums}). Left as it was.")
        rows.append(row)
    # at most one way of pacing frames: the smoothest of the kept ones
    syncs = [r for r in rows if r["kind"] == "sync" and r["keep"]]
    if len(syncs) > 1:
        best = min(syncs, key=lambda r: r["p99"][1] or 1e9)
        for r in syncs:
            if r is not best:
                r["keep"] = False
                r["line"] += f" Dropped for {best['label']}, which measured smoother."
    return rows


def combined(cands: list[Candidate], rows: list[dict]) -> Candidate | None:
    keep = {r["id"] for r in rows if r["keep"]}
    sel = [c for c in cands if c.id in keep]
    if not sel:
        return None
    out = Candidate("combined", "All", "combined", "All kept changes together", "")
    for c in sel:
        out.ini.update(c.ini)
        out.nv.update(c.nv)
        out.power_plan = c.power_plan or out.power_plan
    return out


def combined_ok(comparison: dict, bar: float) -> bool:
    v = comparison.get("verdict")
    low_b = _m(comparison, "low1_fps", "b")
    return v in ("same", "better") and low_b is not None and low_b >= bar
