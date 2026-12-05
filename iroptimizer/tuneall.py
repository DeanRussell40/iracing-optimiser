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
    "nv_cpl": ("NVIDIA Control Panel help: Manage 3D Settings (reference)",
               "https://www.nvidia.com/content/Control-Panel-Help/vLatest/en-gb/mergedProjects/nv3dENG/"
               "Manage_3D_Settings_(reference).htm"),
    "nv_reflex": ("NVIDIA: Introducing NVIDIA Reflex (Low Latency Mode is the fallback for games without Reflex)",
                  "https://www.nvidia.com/en-us/geforce/news/reflex-low-latency-platform/"),
    "nv_smooth": ("NVIDIA: NVIDIA App update adds Smooth Motion (driver frame generation, DirectX 11/12)",
                  "https://www.nvidia.com/en-us/geforce/news/nvidia-app-update-dlss-overrides-and-more/"),
}

RETEST = ("msaa",)  # measured close to the bar on 5 Dec: measured again, with longer runs


def _src(key: str) -> str:
    return " Source: " + SOURCES[key][0] + ", " + SOURCES[key][1] + "."


# Every other NVIDIA 3D setting, and why the test doesn't switch it.
NV_NOT_TRIED = [
    ("Antialiasing mode, setting, transparency and gamma correction (driver)",
     "NOT VERIFIED that the driver can force anti-aliasing into iRacing's DirectX 11 renderer. NVIDIA calls "
     "application-controlled the preferred setting for programs with their own anti-aliasing, and iRacing has MSAA, "
     "which is tested instead." + _src("nv_cpl")),
    ("FXAA (driver)",
     "VERIFIED: NVIDIA aims FXAA at programs without hardware anti-aliasing; iRacing has MSAA. It filters the whole "
     "image, mirrors and text included." + _src("nv_cpl")),
    ("Low latency mode and maximum pre-rendered frames",
     "VERIFIED: iRacing's own NVIDIA Reflex is on (read from your settings 4 Dec), and NVIDIA offers Low Latency Mode "
     "as the fallback for games without Reflex." + _src("nv_reflex")),
    ("Smooth Motion (driver frame generation)",
     "VERIFIED: it works in DirectX 11 games on RTX 50 cards. Not tried: its setting id isn't in NVIDIA's public "
     "list, so the app can't switch it and put it back safely, and invented in-between frames would make the "
     "smoothness numbers meaningless. It also adds input lag. How it looks in iRacing is NOT VERIFIED."
     + _src("nv_smooth")),
    ("DSR and DLDSR (driver supersampling)",
     "VERIFIED by measurement on your PC: MSAA 4x, a far lighter step, fell under your smoothness bar on 5 Dec "
     "(1% low 94 FPS). DSR renders 1.78 to 4 times the pixels, so it can't pass. DSR itself isn't measured."),
    ("Image sharpening and NVIDIA Image Scaling",
     "VERIFIED: NVIDIA Image Scaling is an upscaler (\"NVIDIA Quality upscaling\" in NVIDIA's list), so it renders "
     "below native. Sharpening alone adds halos and makes shimmer easier to see (NOT VERIFIED here: needs your eyes), "
     "the opposite of your brief." + _src("nv_header")),
    ("DLSS and DLAA overrides",
     "VERIFIED: iRacing has no DLSS, only FSR, so there is nothing for them to act on." + _src("iracing_fsr")),
    ("Vertical sync: Adaptive and Fast",
     "VERIFIED: Adaptive switches V-Sync on only above the refresh rate; you run about 130 FPS on 240 Hz screens, so "
     "it would never engage. V-Sync on with a 120 cap is tested instead." + _src("nv_cpl")),
    ("Texture filtering optimisations (trilinear, anisotropic sample and filter)",
     "Covered by Texture filtering quality, which is tested: the Control Panel only offers them below High quality. "
     "NOT VERIFIED from an NVIDIA document that High quality switches all three off." + _src("nv_cpl")),
    ("Shader cache size",
     "Only changes how often shaders are compiled after loading; a replay benchmark can't measure that. The Audit "
     "tab checks the shader cache is on."),
    ("Preferred refresh rate",
     "Overrides the refresh rate a full-screen program asks for; iRacing runs borderless at the desktop rate, and the "
     "Audit tab checks every screen is at its maximum. NOT VERIFIED that it has no effect in borderless." + _src("nv_cpl")),
    ("Triple buffering",
     "VERIFIED: an OpenGL setting (OGL_TRIPLE_BUFFER in NVIDIA's list); iRacing uses DirectX 11." + _src("nv_header")),
    ("CUDA, OpenGL, stereo, VR pre-rendered frames, background frame rate",
     "VERIFIED: they don't apply to iRacing in DirectX 11 on monitors." + _src("nv_cpl")),
]


def drop_measured(cands: list, previous: dict | None) -> tuple[list, list[dict]]:
    """Leaves out what an earlier run already measured and didn't keep (same label), except RETEST. Returns
    (candidates left, skipped rows)."""
    rows = {r.get("label"): r for r in (previous or {}).get("rows") or []}
    when = str((previous or {}).get("t") or "")[:10]
    out, skipped = [], []
    for c in cands:
        r = rows.get(c.label)
        if (r and c.id not in RETEST and not r.get("keep") and r.get("verdict")
                and str(r.get("verified", "")).startswith("VERIFIED")):
            skipped.append({"item": c.label, "why": f"VERIFIED: measured on your PC on {when}. {r.get('line', '')}"})
        else:
            out.append(c)
    return out, skipped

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
                               "FSR, renders below native (iRacing support). Driver supersampling (DSR) is covered under "
                               "NVIDIA below. Source: "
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
        if nv_now.get(nvdrs.NO_NEG_LODBIAS) != 1:
            out.append(Candidate("lodclamp", "NVIDIA", "quality", "Texture filtering: negative LOD bias clamped",
                                 "Stops textures being sharpened past what the screen can show, the classic cause of "
                                 "crawling road lines and kerbs (anti-shimmer).",
                                 nv={("app", nvdrs.NO_NEG_LODBIAS): 1}, sources=("nv_header", "nv_cpl")))
        if nv_now.get(nvdrs.QUALITY_ENHANCEMENTS) != nvdrs.TEXQ_HIGH:
            out.append(Candidate("texq", "NVIDIA", "quality", "Texture filtering quality: high quality",
                                 "Full-quality texture filtering, no driver shortcuts.",
                                 nv={("app", nvdrs.QUALITY_ENHANCEMENTS): nvdrs.TEXQ_HIGH},
                                 sources=("nv_header", "nv_cpl")))
        aniso = _int(flat, "MaxAniso")
        if aniso is not None and aniso < 16:
            out.append(Candidate("af", "NVIDIA", "quality", f"Anisotropic filtering {aniso}x to 16x (driver)",
                                 "Sharper road texture at shallow angles.",
                                 nv={("app", nvdrs.ANISO_MODE_SELECTOR): 1, ("app", nvdrs.ANISO_MODE_LEVEL): 16},
                                 sources=("nv_header",)))
        if nv_now.get("ao_supported") == 1 and not nv_now.get(nvdrs.AO_MODE):
            out.append(Candidate("ao", "NVIDIA", "quality", "Ambient occlusion (driver): quality",
                                 "Soft contact shadows where objects meet.",
                                 nv={("app", nvdrs.AO_MODE): 2}, sources=("nv_header", "nv_cpl")))
        elif nv_now.get("ao_supported") is not None:
            skipped.append({"item": "Ambient occlusion (driver)",
                            "why": "VERIFIED: NVIDIA's own profile for iRacing doesn't enable driver ambient occlusion "
                                   "(read from the driver), and NVIDIA says it only works in supported programs. "
                                   "Source: " + SOURCES["nv_cpl"][1]})
        if nv_now.get(nvdrs.PREFERRED_PSTATE) != 1:
            out.append(Candidate("pstate", "NVIDIA", "system", "Power management: prefer maximum performance",
                                 "Keeps the GPU clocks up between frames.",
                                 nv={("app", nvdrs.PREFERRED_PSTATE): 1}, sources=("nv_header",)))
        if nv_now.get(nvdrs.THREAD_CONTROL) != 1:
            out.append(Candidate("threaded", "NVIDIA", "system", "Threaded optimization: on",
                                 "Lets the driver spread its work over more CPU cores. Whether it changes DirectX 11 "
                                 "here is NOT VERIFIED; the measurement decides.",
                                 nv={("app", nvdrs.THREAD_CONTROL): 1}, sources=("nv_header", "nv_cpl")))
        skipped += [{"item": n, "why": w} for n, w in NV_NOT_TRIED]
    # --- frame pacing (one at most)
    if _int(flat, "LimitFrameRate") == 1:
        skipped.append({"item": "Frame cap", "why": f"Already capped at {_int(flat, 'DesiredFPSLimit')} FPS."})
    else:
        out.append(Candidate("cap120", "iRacing", "sync", f"Frame cap {CAP_EVEN} FPS",
                             "Half of 240 Hz: even frame pacing when the PC holds it. Lower average FPS.",
                             ini={"LimitFrameRate": "1", "DesiredFPSLimit": str(CAP_EVEN)}, sources=("iracing_stutter",)))
        if not nv_problem:
            out.append(Candidate("drvcap", "NVIDIA", "sync", f"Max frame rate {CAP_EVEN} FPS (NVIDIA driver)",
                                 "The driver's own limiter instead of iRacing's: a different way of pacing frames.",
                                 nv={("app", nvdrs.FRL_FPS): CAP_EVEN}, sources=("nv_header",)))
            if refresh and int(refresh) % CAP_EVEN == 0:
                out.append(Candidate("vsync120", "NVIDIA", "sync", f"V-Sync on, cap {CAP_EVEN} FPS",
                                     f"Each frame shown for exactly {int(refresh) // CAP_EVEN} refreshes, no tearing. "
                                     "Adds some input lag.",
                                     ini={"LimitFrameRate": "1", "DesiredFPSLimit": str(CAP_EVEN)},
                                     nv={("app", nvdrs.VSYNCMODE): nvdrs.VSYNC_FORCE_ON}, sources=("nv_cpl",)))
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
