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
    "npi_aa": ("NVIDIA Profile Inspector guide: anti-aliasing settings and values (most DX11 games ignore forced AA)",
               "https://nividiaprofileinspector.org/nvidia-profile-inspector-antialiasing/"),
    "ir_reflex": ("iRacing's own rendererDX11.ini comment: NvReflexMode 0=off, 1=on, 2=on+boost (copy on GitHub)",
                  "https://github.com/2m/iracing-config/blob/master/rendererDX11.ini"),
    "ir_reflex_notes": ("iRacing 2022 Season 1 Patch 2 release notes (Reflex and boost mode)",
                        "https://support.iracing.com/support/solutions/articles/31000163283-2022-season-1-patch-2-release-notes-2022-01-25-03-"),
    "g3d_llm": ("NVIDIA Profile Inspector setting list: Ultra Low Latency - Enabled 0x10835000, with Maximum pre-rendered "
                "frames 1",
                "https://github.com/Orbmu2k/nvidiaProfileInspector/blob/master/nvidiaProfileInspector/CustomSettingNames.xml"),
    "ms_parking": ("Microsoft: processor power management options (core parking minimum cores)",
                   "https://learn.microsoft.com/en-us/windows-hardware/customize/power-settings/options-for-perf-state-engine-coreparkingmincores"),
    "npi_rebar": ("NVIDIA Profile Inspector guide: forcing Resizable BAR per game (rBAR Feature and Options)",
                  "https://nividiaprofileinspector.org/nvidia-profile-inspector-rebar/"),
    "ir_ini": ("iRacing's own comments in rendererDX11.ini, read from your file (value ranges)", ""),
    "comm_7800x3d": ("Community guide (7800X3D + triples), low trust",
                     "https://rcsracing93.github.io/iracing-stutter-fix/guide.html"),
    "nv_mfaa": ("NVIDIA: MFAA delivers better performance and superior image quality",
                "https://www.nvidia.com/en-us/geforce/news/multi-frame-sampled-anti-aliasing-delivers-better-performance-and-superior-image-quality"),
    "ifeo_priority": ("Microsoft Q&A (user answer, not Microsoft documentation): permanent priority with "
                      "Image File Execution Options PerfOptions, CpuPriorityClass 3 = High",
                      "https://learn.microsoft.com/en-us/answers/questions/4362251/how-to-permanently-set-priority-processes-using-re"),
}

GPU_EFFECT_PCT = 3.0  # a driver image setting that changes GPU time per frame by less than this did nothing measurable

RETEST = ("msaa",)  # measured close to the bar on 5 Dec: measured again, with longer runs


def _src(key: str) -> str:
    return " Source: " + SOURCES[key][0] + (", " + SOURCES[key][1] if SOURCES[key][1] else "") + "."


# iRacing quality groups, raised to the top of the range iRacing's own comment gives in your file. Dean's order.
QUALITY_GROUPS = [
    ("shadowdetail", "Shadow detail and dynamic shadows: max", "More shadows on cars and objects.",
     ("ShadowDetail", "DynamicShadowMaps")),
    ("ssao", "Ambient occlusion (iRacing SSAO) on", "Soft contact shadows where objects meet.", ("SSAO",)),
    ("effects", "Effects up: particles, soft particles, heat haze, sky", "Richer smoke, dust, heat and sky.",
     ("ParticleDetail", "ParticlesSoft", "HeatHaze", "SkyRefreshRate")),
    ("detail", "Trackside detail up: cars, objects, pits, grandstands, crowd, event", "Fuller trackside scenery.",
     ("CarDetail", "ObjectDetail", "PitObjectDetail", "GrandstandDetail", "CrowdDetail", "WeekendDetail")),
    ("mirrordetail", "Mirror detail high", "More detail in the mirrors.", ("MirrorDetail",)),
    ("reflections", "Reflections up: dynamic cubemaps, screen-space reflections", "Real reflections on cars and track.",
     ("NumDynamicCubemaps", "SSRLevel")),
    ("foliage", "Grass and trees up", "Fuller grass and trees.", ("FoliageDetail", "GrassDetail", "TwoPassTrees")),
    ("motionblur", "Motion blur on (in the car)", "Smoother-looking motion at speed.", ("MotionBlurDrivingCams",)),
    ("headlights", "Headlights detail up", "Better-lit night and dusk racing.", ("HeadlightLevel",)),
    ("trackdetail", "Track texture updates up", "Sharper rubber, marbles and track wear.",
     ("DynamicTrackTextureUpdateRate",)),
]
# Settings only changed when iRacing's own comment in your file gives their range; keys your file doesn't have are left
# out by themselves.


# Every other NVIDIA 3D setting, and why the test doesn't switch it.
NV_NOT_TRIED = [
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
    ("Antialiasing gamma correction",
     "VERIFIED: NVIDIA describes it as an OpenGL setting; iRacing uses DirectX 11." + _src("nv_cpl")),
    ("Driver antialiasing Override mode",
     "Override replaces iRacing's own MSAA rather than adding to it, so it can't beat it; Enhance, which adds to it, is "
     "tested. NOT VERIFIED on your PC." + _src("npi_aa")),
    ("Texture filtering optimisations (trilinear, anisotropic sample and filter)",
     "Covered by Texture filtering quality, which is tested: the Control Panel only offers them below High quality. "
     "NOT VERIFIED from an NVIDIA document that High quality switches all three off." + _src("nv_cpl")),
    ("Shader cache size",
     "Only changes how often shaders are compiled after loading; a replay benchmark can't measure that. The Audit "
     "tab checks the shader cache is on. NOT VERIFIED that size matters for iRacing."),
    ("Preferred refresh rate",
     "Overrides the refresh rate a full-screen program asks for; iRacing runs borderless at the desktop rate, and the "
     "Audit tab checks every screen is at its maximum. NOT VERIFIED that it has no effect in borderless." + _src("nv_cpl")),
    ("Triple buffering",
     "VERIFIED: an OpenGL setting (OGL_TRIPLE_BUFFER in NVIDIA's list); iRacing uses DirectX 11." + _src("nv_header")),
    ("CUDA, OpenGL, stereo, VR pre-rendered frames, background frame rate",
     "VERIFIED: they don't apply to iRacing in DirectX 11 on monitors." + _src("nv_cpl")),
]


FILE_KEYS = {"core": ("disable_worker_boost",), "app": ("carPreloadAll", "trackTexturePreload")}


def ranges_from_comments(path) -> dict[str, int]:
    """{key: highest value} from iRacing's own comments in the settings file, e.g.
    "CarDetail=2 ; 0=low, 1=med, 2=high" gives 2. Keys without such a comment are left out."""
    import re as _re
    out = {}
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return out
    for line in text.splitlines():
        m = _re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*[^;]*;(.*)$", line)
        if not m:
            continue
        vals = [int(v) for v in _re.findall(r"(?<![\w.])(\d+)\s*=", m.group(2))]
        if len(vals) >= 2 and vals == sorted(vals) and vals[0] == 0:
            out[m.group(1)] = max(vals[-1], out.get(m.group(1), 0))
    return out


# Everything else on the checklist, and why this unattended run doesn't switch it.
OTHER_NOT_TRIED = [
    ("Hardware-accelerated GPU scheduling (HAGS)", "Needs a restart to switch, so it can't be A/B tested while you're "
     "away. On today (Audit). NOT VERIFIED which is better for iRacing: no source measured it."),
    ("Multiplane overlay (MPO)", "Needs a restart to switch. iRacing says leave it on while G-SYNC is off (VERIFIED, "
     "iRacing triple-screen article)." + _src("iracing_triples")),
    ("Memory integrity / VBS", "Needs a restart, and it's a security feature. Off today (VERIFIED, Audit)."),
    ("Timer resolution tools", "VERIFIED: since Windows 10 2004 the timer resolution is per process, so a tool can't "
     "change iRacing's. Source: Microsoft timeBeginPeriod docs, "
     "https://learn.microsoft.com/en-us/windows/win32/api/timeapi/nf-timeapi-timebeginperiod."),
    ("Power throttling / efficiency mode", "Windows applies it to background programs, not the game in front. NOT "
     "VERIFIED for helper apps (SimHub, Crew Chief): the background test measures their effect."),
    ("CPU Sets, affinity, Process Lasso", "VERIFIED: the 7800X3D has one CCD (AMD), so there are no slower cores to "
     "steer away from. Easy Anti-Cheat restricting affinity is NOT VERIFIED. iRacing's priority is tested on its own, "
     "and Process Lasso, if running, is measured paused vs running."),
    ("Defender exclusions", "A security change, so not made unattended. Defender's activity during a race shows in "
     "the background test. NOT VERIFIED that an exclusion helps."),
    ("Disabling Windows services", "Needs restarts; no source shows a gain on this PC class. NOT VERIFIED."),
    ("GPU overclock vs stock", "The app can't switch your Afterburner profile safely while you're away. Manual A/B: "
     "Measure my PC once with stock and once with your OC. NOT VERIFIED which is smoother."),
    ("DPC latency per driver (LatencyMon)", "The test records Windows' total DPC and interrupt time in every run "
     "(VERIFIED, measured). Which driver causes it needs LatencyMon during a session; the app can't run it. iRacing's "
     "stutter article lists it (VERIFIED)." + _src("iracing_stutter")),
    ("RAM / EXPO stability", "Speed is read (Audit). Stability needs a memory test such as TestMem5, which takes the "
     "PC for an hour or more. NOT VERIFIED stable."),
    ("BIOS: CPPC, C-states, PBO", "Windows can't read them, so the app can't check them. Listed for you; no source "
     "shows C-states off helps on a 7800X3D (NOT VERIFIED)."),
    ("NVIDIA colour: RGB full range, bpc", "Set per screen in the NVIDIA Control Panel; the app can't read it yet. "
     "NOT VERIFIED on your screens."),
    ("iRacing sharpening", "Frame times can't judge it: it's a look, not smoothness. Shown in Audit for an eye check. "
     "NOT VERIFIED which looks better to you."),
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

SIM_EXE = "iRacingSim64DX11.exe"
PRIORITY = ("reg", "HKLM", r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options"
            "\\" + SIM_EXE + r"\PerfOptions", "CpuPriorityClass")
PRIORITY_HIGH = 3
# Installed apps measured paused vs running, when they are running at the start. (process name, what it is)
BACKGROUND_APPS = [
    ("simhubwpf.exe", "SimHub"), ("crewchiefv4.exe", "Crew Chief"), ("windhawk.exe", "Windhawk"),
    ("msiafterburner.exe", "MSI Afterburner"), ("processlasso.exe", "Process Lasso"),
    ("icue.exe", "Corsair iCUE"), ("signalrgb.exe", "SignalRGB"), ("openrgb.exe", "OpenRGB"),
    ("lightingservice.exe", "ASUS Aura"), ("nzxt cam.exe", "NZXT CAM"), ("discord.exe", "Discord"),
    ("steam.exe", "Steam"), ("trading paints.exe", "Trading Paints"), ("garage61.exe", "Garage 61"),
]
BACKGROUND_MAX = 6
BACKGROUND_NOT_PAUSED = [
    ("RivaTuner Statistics Server", "Not paused: its hook runs inside iRacing, and freezing the server could freeze the "
     "sim. NOT VERIFIED either way; measure it by closing it."),
]
CLOSE_FPS = 3.0            # a 1% low this close to the bar is a close call
CLOSE_SHARE = 0.6          # a change this share of the noise level or more, without a verdict, is a close call
CLOSE_MAX = 6              # at most this many close calls measured again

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
    files: dict = field(default_factory=dict)         # other iRacing files: {"core" | "app": {key: value}}
    win: dict = field(default_factory=dict)           # Windows: {winswitch key: value}
    sources: tuple = ()
    pause: tuple = ()                                 # process names paused while this one is measured


def _int(flat: dict, key: str):
    try:
        return int(float(flat.get(key.lower())))
    except (TypeError, ValueError):
        return None


def candidates(flat: dict, nv_now: dict | None, nv_problem: str | None, other_plan: tuple[str, str] | None,
               refresh: int | None = 240, maxes: dict | None = None, other: dict | None = None,
               win_now: dict | None = None, scheme: str | None = None,
               running: set | None = None) -> tuple[list[Candidate], list[dict]]:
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
    # ShadowMapType's range comes from iRacing's own comment in your file ("0=off, 1=on"): on 5 Dec the app wrote 3,
    # which iRacing reset to 1 at its next start, so that test measured nothing.
    smt, smt_max = _int(flat, "ShadowMapType"), {k.lower(): v for k, v in (maxes or {}).items()}.get("shadowmaptype")
    if smt is not None and smt_max is not None and smt < smt_max:
        out.append(Candidate("shadows", "iRacing", "quality", "Shadow maps on",
                             "Shadows on track objects as well.", ini={"ShadowMapType": str(smt_max)},
                             sources=("ir_ini",)))
    mc = _int(flat, "MaxCarsToDraw")
    if mc is not None and mc < CARS_UP_TO:
        out.append(Candidate("cars", "iRacing", "quality", f"Cars drawn {mc} to {CARS_UP_TO}",
                             "Every car in the field drawn, none popping in.", ini={"MaxCarsToDraw": str(CARS_UP_TO)}))
    maxes = {k.lower(): v for k, v in (maxes or {}).items()}
    for gid, lab, why, keys in QUALITY_GROUPS:
        up = {k: str(maxes[k.lower()]) for k in keys
              if k.lower() in maxes and _int(flat, k) is not None and _int(flat, k) < maxes[k.lower()]}
        if up:
            out.append(Candidate(gid, "iRacing", "quality", lab, why, ini=up, sources=("ir_ini",)))
    # --- iRacing engine files
    core = {k.lower(): v for k, v in ((other or {}).get("core") or {}).items()}
    if str(core.get("disable_worker_boost", "")).strip() == "1":
        out.append(Candidate("workerboost", "iRacing", "system", "core.ini: worker-thread priority boost back on",
                             "disable_worker_boost=1 is set in core.ini, origin unknown and undocumented; this "
                             "tests the default.", files={"core": {"disable_worker_boost": "0"}}))
    app = {k.lower(): v for k, v in ((other or {}).get("app") or {}).items()}
    pre = {k: "1" for k in ("carPreloadAll", "trackTexturePreload") if str(app.get(k.lower(), "1")).strip() == "0"}
    if pre:
        out.append(Candidate("preload", "iRacing", "system", "app.ini: preload car and track textures",
                             "Loads textures at session start instead of while driving. Community claim only.",
                             files={"app": pre}, sources=("comm_7800x3d",)))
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
        if nv_now.get("rbar") is not None and nv_now.get("rbar") != 1:
            out.append(Candidate("rbar", "NVIDIA", "system", "Resizable BAR forced on for iRacing (driver profile)",
                                 "Lets the CPU reach all of the card's memory at once. NVIDIA turns it on only for "
                                 "games on its own list; iRacing isn't on it on your PC (read from the driver). The "
                                 "setting ids aren't in NVIDIA's public list (NOT VERIFIED); the measurement decides.",
                                 nv={("app", nvdrs.RBAR_FEATURE): 1, ("app", nvdrs.RBAR_OPTIONS): 1},
                                 sources=("npi_rebar",)))
        # driver anti-aliasing on top of iRacing's MSAA: measured, and kept only if it measurably changed the GPU's work
        if aa == 1 and samples:
            drv = [("fxaa", "FXAA (driver) on top of MSAA", "Post-process edge smoothing.", {nvdrs.FXAA_ENABLE: 1}),
                   ("trms", "Transparency multisampling (driver)", "Smoother edges on fences, trees and grass.",
                    {nvdrs.AA_TR_MULTISAMPLE: 4}),
                   ("trss", "Transparency supersampling 2x (driver)", "Smoother edges on fences, trees and grass.",
                    {nvdrs.AA_TR_SUPERSAMPLE: 0x14}),
                   ("enhance", "Driver AA: enhance iRacing's MSAA to 8xQ", "More edge samples than iRacing offers.",
                    {nvdrs.AA_MODE_SELECTOR: 2, nvdrs.AA_MODE_METHOD: 0x25})]
            for i, lab, why, vals in drv:
                out.append(Candidate(i, "NVIDIA", "drv_quality", lab, why,
                                     nv={("app", k): v for k, v in vals.items()}, sources=("npi_aa", "nv_cpl")))
            if not nv_now.get(nvdrs.MFAA):
                out.append(Candidate("mfaa", "NVIDIA", "quality", f"MFAA with iRacing's MSAA {samples}x",
                                     "NVIDIA: MFAA looks like the next MSAA level up for about the cost of the one you "
                                     "have.", nv={("app", nvdrs.MFAA): 1}, sources=("nv_mfaa", "nv_header")))
        # latency: Reflex (iRacing) and Low Latency Mode (driver), on and off
        rfx = _int(flat, "NvReflexMode")
        if rfx is not None:
            names = {0: "Reflex off", 1: "Reflex on", 2: "Reflex on + boost"}
            ult = {("app", nvdrs.LOW_LATENCY_MODE): 1, ("app", nvdrs.PRERENDERLIMIT): 1}
            lat = [(f"rfx{m}", names[m], {"NvReflexMode": str(m)}, {}) for m in (2, 1, 0) if m != rfx]
            lat += [("llm_on", "Reflex off, Low Latency Mode On", {"NvReflexMode": "0"},
                     {("app", nvdrs.PRERENDERLIMIT): 1}),
                    ("llm_ultra", "Reflex off, Low Latency Mode Ultra", {"NvReflexMode": "0"}, ult)]
            if rfx:
                lat.append(("rfx_ultra", f"{names[rfx]} plus Low Latency Mode Ultra", {}, ult))
            for i, lab, ini, nv in lat:
                out.append(Candidate(i, "NVIDIA" if nv else "iRacing", "latency", lab,
                                     "Lower delay from the sim to the screen.", ini=ini, nv=nv,
                                     sources=("ir_reflex", "ir_reflex_notes", "nv_reflex")
                                     + (("g3d_llm",) if nvdrs.LOW_LATENCY_MODE in {k[1] for k in nv} else ())))
        skipped += [{"item": n, "why": w} for n, w in NV_NOT_TRIED]
    skipped += [{"item": n, "why": w} for n, w in OTHER_NOT_TRIED]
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
    from . import winswitch
    win_now = win_now or {}
    if win_now.get("gamemode") not in (None, 0):
        out.append(Candidate("gamemode", "Windows", "system", "Game Mode off",
                             "Game Mode is on today. This checks it really helps here; kept off only if smoother.",
                             win={winswitch.GAME_MODE: 0}))
    if scheme and win_now.get("parking") is not None and win_now["parking"] < 100:
        out.append(Candidate("parking", "Windows", "system", "Core parking off (all cores kept awake)",
                             "Stops Windows parking CPU cores between frames.",
                             win={("pcfg", scheme, winswitch.SUB_PROCESSOR, winswitch.CPMINCORES): 100},
                             sources=("ms_parking",)))
    if win_now.get("priority", 0) != PRIORITY_HIGH and "priority" in win_now:
        out.append(Candidate("priority", "Windows", "system", "iRacing at High priority",
                             "Windows gives the sim's threads the CPU first. Checked after the sim opens: if Windows "
                             "or the anti-cheat ignored it, it's reported as not applied.",
                             win={PRIORITY: PRIORITY_HIGH}, sources=("ifeo_priority",)))
    # --- installed apps: paused vs running (the app never closes or changes them for good)
    if running is not None:
        run = {str(n).lower() for n in running}
        apps = [(exe, name) for exe, name in BACKGROUND_APPS if exe in run]
        for exe, name in apps[:BACKGROUND_MAX]:
            out.append(Candidate(f"bg_{exe}", "Apps", "background", f"{name} paused",
                                 f"Measures what {name} running costs while you race.", pause=(exe,)))
        for exe, name in apps[BACKGROUND_MAX:]:
            skipped.append({"item": f"{name} paused", "why": f"Only {BACKGROUND_MAX} apps a run; next run."})
        if "rtss.exe" in run:
            skipped += [{"item": n, "why": w} for n, w in BACKGROUND_NOT_PAUSED]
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
        noise = ((c.get("metrics") or {}).get("low1_fps") or {}).get("noise_pct")
        row["noise_pct"] = noise
        row["delta_pct"] = ((c.get("metrics") or {}).get("low1_fps") or {}).get("delta_pct")
        nums = (f"1% low {low_a:.0f} to {low_b:.0f} FPS, slowest 1% of frames {p99_a:.1f} to {p99_b:.1f} ms"
                + (f", noise level ±{noise:.0f}%" if noise is not None else "")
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
        elif cd.kind == "drv_quality":
            g_a, g_b = _m(c, "gpu_busy_p50_ms", "a"), _m(c, "gpu_busy_p50_ms", "b")
            row["gpu"] = [g_a, g_b]
            effect = None if None in (g_a, g_b) or not g_a else abs(g_b - g_a) / g_a * 100 >= GPU_EFFECT_PCT
            if effect is None:
                row["verified"] = "NOT VERIFIED"
                row["line"] = (f"{cd.label}: not kept. GPU time wasn't recorded, so whether the driver applied it in "
                               f"iRacing can't be told ({nums}).")
            elif not effect:
                row["line"] = (f"{cd.label}: not kept. GPU time per frame stayed {g_a:.2f} to {g_b:.2f} ms, so the "
                               f"driver didn't apply it in iRacing ({nums}).")
            else:
                ok = v in ("same", "better") and low_b >= bar
                row["keep"] = ok
                row["verified"] = "VERIFIED (it took effect and smoothness, measured) / NOT VERIFIED (how it looks)"
                row["line"] = (f"{cd.label}: " + ("kept. " if ok else "not kept, less smooth. ") +
                               f"It took effect (GPU time {g_a:.2f} to {g_b:.2f} ms); {nums}.")
        elif cd.kind == "latency":
            la, lb = _m(c, "display_latency_p50_ms", "a"), _m(c, "display_latency_p50_ms", "b")
            lres = ((c.get("metrics") or {}).get("display_latency_p50_ms") or {}).get("result")
            row["latency"] = [la, lb]
            if None in (la, lb):
                row["verified"] = "NOT VERIFIED"
                row["line"] = f"{cd.label}: not kept. Latency wasn't recorded ({nums})."
            else:
                ok = v in ("same", "better") and low_b >= bar and lres == "better"
                row["keep"] = ok
                lt = f"latency {la:.1f} to {lb:.1f} ms"
                row["line"] = (f"{cd.label}: kept, lower delay with no loss of smoothness ({lt}; {nums})." if ok else
                               f"{cd.label}: not kept, " + ("less smooth" if v in ("worse", "mixed") or low_b < bar
                                                           else "no measurable gain") + f" ({lt}; {nums}).")
        elif cd.kind == "background":
            # b = paused. The app never closes your apps: it says what running one costs, you decide.
            name = cd.label.removesuffix(" paused")
            row["cost"] = v == "better"
            row["line"] = (f"{name}: running it costs smoothness. Paused, it measured smoother ({nums}). Close it "
                           "before racing if you can do without it." if v == "better" else
                           f"{name}: no measurable cost while running ({nums}). Leave it." if v == "same" else
                           f"{name}: measured {v} when paused ({nums}), so no gain from closing it. Leave it.")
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
    # at most one way of pacing frames (the smoothest) and one latency setup (the quickest)
    for kind, key, word in (("sync", lambda r: r["p99"][1] or 1e9, "smoother"),
                            ("latency", lambda r: (r.get("latency") or [0, 1e9])[1] or 1e9, "quicker")):
        kept = [r for r in rows if r["kind"] == kind and r["keep"]]
        if len(kept) > 1:
            best = min(kept, key=key)
            for r in kept:
                if r is not best:
                    r["keep"] = False
                    r["line"] += f" Dropped for {best['label']}, which measured {word}."
    return rows


def close_calls(rows: list[dict], bar: float) -> list[str]:
    """Ids of measured changes whose verdict could flip with another run: a 1% low within CLOSE_FPS of the bar, or a
    move of at least CLOSE_SHARE of the noise level that didn't reach a verdict. Closest first, at most CLOSE_MAX."""
    out = []
    for r in rows:
        if r.get("verified", "").startswith("NOT") or r["kind"] in ("gsync",) or r["low1"][1] is None:
            continue
        near_bar = r["kind"] in ("quality", "drv_quality") and abs(r["low1"][1] - bar) < CLOSE_FPS
        d, n = r.get("delta_pct"), r.get("noise_pct")
        near_line = (r.get("verdict") == "same" and d is not None and n and abs(d) >= CLOSE_SHARE * n)
        near_keep = r["keep"] and r.get("verdict") == "same" and r["kind"] in ("quality", "drv_quality")
        if near_bar or near_line:
            out.append((0 if near_bar else 1, -abs(d or 0) / (n or 1), r["id"]))
        elif near_keep and d is not None and d < 0:
            out.append((2, -abs(d) / (n or 1), r["id"]))
    return [i for *_, i in sorted(out)][:CLOSE_MAX]


def settle(rows: list[dict], again: list[dict]) -> None:
    """Second measurement of close calls. Same answer twice: it stands. Different answers: not kept, and said so."""
    by = {r["id"]: r for r in again}
    for r in rows:
        r2 = by.get(r["id"])
        if not r2:
            continue
        first = "kept" if r["keep"] else "costs" if r.get("cost") else "not kept"
        second = "kept" if r2["keep"] else "costs" if r2.get("cost") else "not kept"
        a, b = r["low1"][1], r2["low1"][1]
        if r2.get("verified", "").startswith("NOT") or b is None:
            r["line"] += " Measured again, but the second run had no valid numbers."
        elif first == second:
            r["line"] += f" Measured twice, same answer (second time 1% low {b:.0f} FPS)."
            r["checked_twice"] = True
        else:
            r["keep"] = False
            r["cost"] = False
            r["too_close"] = True
            r["verified"] = "NOT VERIFIED (too close to call)"
            r["line"] = (f"{r['label']}: too close to call. First run said {first} (1% low {a:.0f}), the second said "
                         f"{second} ({b:.0f}). Left as it was.")


def combined(cands: list[Candidate], rows: list[dict]) -> Candidate | None:
    keep = {r["id"] for r in rows if r["keep"]}
    sel = [c for c in cands if c.id in keep]
    if not sel:
        return None
    out = Candidate("combined", "All", "combined", "All kept changes together", "")
    for c in sel:
        out.ini.update(c.ini)
        out.nv.update(c.nv)
        out.win.update(c.win)
        for fk, vals in c.files.items():
            out.files.setdefault(fk, {}).update(vals)
        out.power_plan = c.power_plan or out.power_plan
    return out


def combined_ok(comparison: dict, bar: float) -> bool:
    v = comparison.get("verdict")
    low_b = _m(comparison, "low1_fps", "b")
    return v in ("same", "better") and low_b is not None and low_b >= bar


def short_summary(rows: list[dict], kept: list[str], combined_cmp: dict | None, noise: dict | None = None,
                  load: dict | None = None) -> list[str]:
    """The lines shown at the top of the result: what changed, how smooth it is now against before, how much the
    numbers wobble, what was left off, what costs smoothness and what (if anything) the user must do. The full
    per-change lines go below, folded away. noise: repeatability of your settings across the run (low1 spread %,
    min, max). load: whole-PC DPC and interrupt time on your settings."""
    out = []
    out.append(("Changed: " + "; ".join(kept) + ".") if kept else "Nothing changed: your settings stay as they were.")
    c = combined_cmp or {}
    la, lb = _m(c, "low1_fps", "a"), _m(c, "low1_fps", "b")
    aa, ab = _m(c, "avg_fps", "a"), _m(c, "avg_fps", "b")
    if kept and None not in (la, lb):
        word = {"better": "smoother", "same": "just as smooth"}.get(c.get("verdict"), "checked")
        avg = f", average {aa:.0f} to {ab:.0f} FPS" if None not in (aa, ab) else ""
        out.append(f"Smoothness: {word}. 1% low {la:.1f} to {lb:.1f} FPS{avg}. VERIFIED (measured on your PC).")
    if noise and noise.get("spread_pct") is not None:
        out.append(f"Accuracy: your own settings, measured from the start to the end of the test, read "
                   f"{noise['min']:.0f} to {noise['max']:.0f} FPS 1% low (±{noise['spread_pct'] / 2:.0f}%). Smaller "
                   "differences than that count as the same. VERIFIED (measured).")
    test_rows = [r for r in rows if r.get("kind") != "background"]
    measured = [r for r in test_rows if not r.get("keep") and r.get("verdict") and r["low1"][1] is not None
                and not r.get("too_close")]
    untested = [r["label"] for r in test_rows if not r.get("verdict") or r["low1"][1] is None]
    close = [r["label"] for r in rows if r.get("too_close")]
    if measured:
        worst = min(measured, key=lambda r: r["low1"][1])
        out.append(f"Left off: {len(measured)} other change{'s' if len(measured) != 1 else ''}, because they were less "
                   f"smooth or gave no gain (the worst, {worst['label']}, dropped the 1% low to {worst['low1'][1]:.0f}).")
    if close:
        out.append(f"Too close to call (measured twice, different answers, left as they were): {', '.join(close)}.")
    bg = [r for r in rows if r.get("kind") == "background" and r.get("verdict")]
    costly = [r["label"].removesuffix(" paused") for r in bg if r.get("cost")]
    if bg:
        free = [r["label"].removesuffix(" paused") for r in bg if not r.get("cost") and not r.get("too_close")]
        out.append("Your apps: " + (f"{', '.join(costly)} cost{'s' if len(costly) == 1 else ''} smoothness while "
                                    "running. " if costly else "") +
                   (f"No measurable cost from {', '.join(free)}." if free else ""))
    if load and load.get("dpc_pct") is not None:
        out.append(f"Driver time (DPC): {load['dpc_pct']:.1f}% of the CPU, interrupts "
                   f"{(load.get('interrupt_pct') or 0):.1f}%, while racing. Recorded every run so a jump after a "
                   "driver or Windows update shows up.")
    if untested:
        out.append(f"Couldn't measure: {', '.join(untested)}. Nothing was changed for these.")
    out.append(("To do: close " + " and ".join(costly) + " before racing (the app never closes your apps)."
                if costly else "Nothing for you to do.") + " Everything else the test changed was put back.")
    return out
