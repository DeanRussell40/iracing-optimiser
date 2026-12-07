"""'My settings': every setting the app knows about, its value now, and how sure the app is that it's the best one.

Status, per setting:
  raised   - a test raised it and it measured as smooth or smoother (kept)
  best     - a higher value was tested on this PC and was less smooth or gave no gain, so this is the best measured
  top      - already the highest value iRacing allows (from iRacing's own comment in the settings file)
  untested - never tested higher on this PC
  unknown  - the app couldn't read it
"""
from __future__ import annotations

import json
from pathlib import Path

from . import nvdrs, tuneall

MEASURED = "measured.json"

# which test changed which setting
TEST_KEYS = {
    "msaa": ("MSAASamples",), "shaders": ("ShaderQuality",), "shadows": ("ShadowMapType",),
    "cars": ("MaxCarsToDraw",), "cap120": ("LimitFrameRate",),
    "rfx0": ("NvReflexMode",), "rfx1": ("NvReflexMode",), "rfx2": ("NvReflexMode",),
    "llm_on": ("NvReflexMode", "nv:prerender"), "llm_ultra": ("nv:ull",), "rfx_ultra": ("nv:ull",),
    "texq": ("nv:texq",), "lodclamp": ("nv:lodclamp",), "pstate": ("nv:pstate",), "threaded": ("nv:threaded",),
    "fxaa": ("nv:fxaa",), "enhance": ("nv:aa",), "mfaa": ("nv:mfaa",), "trms": ("nv:trms",), "trss": ("nv:trss",),
    "ao": ("nv:ao",), "rbar": ("nv:rbar",), "drvcap": ("nv:fps",), "vsync120": ("nv:vsync",), "gsync": ("nv:gsync",),
    "gamemode": ("win:gamemode",), "parking": ("win:parking",), "powerplan": ("win:plan",),
    "priority": ("win:priority",),
    "workerboost": ("core:disable_worker_boost",), "preload": ("app:carPreloadAll",),
}
for _gid, _lab, _why, _keys in tuneall.QUALITY_GROUPS:
    TEST_KEYS[_gid] = _keys

IRACING = [  # (key, plain name)
    ("MSAASamples", "Anti-aliasing (MSAA)"), ("ShaderQuality", "Shader quality"), ("ShadowMapType", "Shadows"),
    ("ShadowDetail", "Shadow detail"), ("DynamicShadowMaps", "Dynamic shadows"), ("SSAO", "Ambient occlusion"),
    ("MirrorDetail", "Mirror detail"), ("CarDetail", "Car detail"), ("ObjectDetail", "Object detail"),
    ("PitObjectDetail", "Pit objects"), ("GrandstandDetail", "Grandstands"), ("CrowdDetail", "Crowd"),
    ("WeekendDetail", "Event detail"), ("ParticleDetail", "Particles"), ("ParticlesSoft", "Soft particles"),
    ("HeatHaze", "Heat haze"), ("SkyRefreshRate", "Sky"), ("NumDynamicCubemaps", "Reflections (cubemaps)"),
    ("SSRLevel", "Screen-space reflections"), ("FoliageDetail", "Grass and trees"), ("GrassDetail", "Grass"),
    ("TwoPassTrees", "Tree quality"), ("HeadlightLevel", "Headlights"),
    ("DynamicTrackTextureUpdateRate", "Track texture updates"), ("MotionBlurDrivingCams", "Motion blur (in car)"),
    ("MaxCarsToDraw", "Cars drawn"), ("ResolutionScaling", "Resolution scaling"), ("MaxAniso", "Anisotropic filtering"),
    ("NvReflexMode", "NVIDIA Reflex"), ("VerticalSync", "V-Sync (iRacing)"), ("LimitFrameRate", "Frame limiter (iRacing)"),
    ("DesiredFPSLimit", "Frame limiter value"),
]

NVIDIA = [  # (key, sid, plain name, scope)
    ("nv:fps", nvdrs.FRL_FPS, "Max frame rate", "app"), ("nv:vsync", nvdrs.VSYNCMODE, "Vertical sync", "app"),
    ("nv:prerender", nvdrs.PRERENDERLIMIT, "Low latency mode (pre-rendered frames)", "app"),
    ("nv:ull", nvdrs.LOW_LATENCY_MODE, "Ultra low latency", "app"),
    ("nv:pstate", nvdrs.PREFERRED_PSTATE, "Power management", "app"),
    ("nv:texq", nvdrs.QUALITY_ENHANCEMENTS, "Texture filtering quality", "app"),
    ("nv:lodclamp", nvdrs.NO_NEG_LODBIAS, "Negative LOD bias", "app"),
    ("nv:threaded", nvdrs.THREAD_CONTROL, "Threaded optimisation", "app"),
    ("nv:fxaa", nvdrs.FXAA_ENABLE, "FXAA", "app"), ("nv:aa", nvdrs.AA_MODE_SELECTOR, "Anti-aliasing mode", "app"),
    ("nv:mfaa", nvdrs.MFAA, "MFAA", "app"), ("nv:trms", nvdrs.AA_TR_MULTISAMPLE, "Transparency multisampling", "app"),
    ("nv:trss", nvdrs.AA_TR_SUPERSAMPLE, "Transparency supersampling", "app"),
    ("nv:ao", nvdrs.AO_MODE, "Ambient occlusion (driver)", "app"), ("nv:rbar", nvdrs.RBAR_FEATURE, "Resizable BAR", "app"),
    ("nv:gsync", nvdrs.VRR_MODE, "G-SYNC", "global"),
]

NV_TEXT = {
    "nv:fps": lambda v: "Off" if v == 0 else f"{v} FPS",
    "nv:vsync": lambda v: {0x60925292: "Use the app setting", 0x08416747: "Off", 0x47814940: "On"}.get(v, hex(v)),
    "nv:prerender": lambda v: "App decides" if v == 0 else f"{v} frame{'s' if v != 1 else ''} (Low Latency On)" if v == 1
    else f"{v} frames",
    "nv:ull": lambda v: {0: "Off", 1: "On (Ultra)"}.get(v, str(v)),
    "nv:pstate": lambda v: {0: "Adaptive", 1: "Prefer maximum performance", 5: "Optimal power"}.get(v, str(v)),
    "nv:texq": lambda v: "High quality" if v == nvdrs.TEXQ_HIGH else "Quality" if v == 0 else str(v),
    "nv:lodclamp": lambda v: {0: "Allow", 1: "Clamp"}.get(v, str(v)),
    "nv:threaded": lambda v: {0: "Auto", 1: "On", 2: "Off"}.get(v, str(v)),
    "nv:aa": lambda v: {0: "App controlled", 1: "Override", 2: "Enhance"}.get(v, str(v)),
    "nv:gsync": lambda v: {0: "Off", 1: "Full screen only", 2: "Full screen and windowed"}.get(v, str(v)),
    "nv:ao": lambda v: {0: "Off", 1: "Performance", 2: "Quality", 3: "High quality"}.get(v, str(v)),
}
ONOFF = {"nv:fxaa", "nv:mfaa", "nv:rbar"}

STATUS_TEXT = {
    "raised": "Raised by the test, just as smooth (VERIFIED)",
    "best": "Best measured: higher was tested and wasn't smoother (VERIFIED)",
    "top": "Already at the top iRacing allows (VERIFIED, from iRacing's file)",
    "untested": "Not tested higher yet (NOT VERIFIED best)",
    "unknown": "Couldn't be read (NOT VERIFIED)",
}


def remember(out_dir: Path, rows: list[dict], when: str) -> None:
    """Adds a run's rows to measured.json, by test id, so later runs that skip them don't lose them."""
    p = Path(out_dir) / MEASURED
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    for r in rows:
        if r.get("verdict") and r.get("low1", [None, None])[1] is not None:
            old[r["id"]] = {"keep": bool(r.get("keep")), "verdict": r.get("verdict"), "label": r.get("label"),
                            "low1": r.get("low1"), "t": when}
    try:
        p.write_text(json.dumps(old), encoding="utf-8")
    except OSError:
        pass


def measured(out_dir: Path) -> dict:
    """{test id: row} from measured.json, plus the latest tune_all.json for runs made before measured.json."""
    out = {}
    try:
        t = json.loads((Path(out_dir) / "tune_all.json").read_text(encoding="utf-8"))
        for r in t.get("rows") or []:
            if r.get("verdict") and (r.get("low1") or [None, None])[1] is not None:
                out[r["id"]] = r | {"t": str(t.get("t", ""))[:10]}
    except (OSError, ValueError):
        pass
    try:
        out.update(json.loads((Path(out_dir) / MEASURED).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return out


def status_by_key(meas: dict) -> dict[str, tuple[str, str]]:
    """{setting key (lower case): (status, test label)}. A kept test wins over a rejected one for the same key."""
    out: dict[str, tuple[str, str]] = {}
    for tid, r in meas.items():
        for k in TEST_KEYS.get(tid, ()):
            st = "raised" if r.get("keep") else "best"
            if out.get(k.lower(), ("",))[0] != "raised":
                out[k.lower()] = (st, r.get("label") or tid)
    return out


def build(graphics: dict, maxes: dict, nv: dict | None, win: dict, meas: dict) -> dict:
    """graphics: {key: value} from iRacing's file; maxes: ranges_from_comments; nv: {key: value} or None if NVIDIA
    can't be read; win: {"plan": name, "gamemode": 0/1, "hags": 1/2}. Returns {"sections": [...], "counts": {...}}."""
    st = status_by_key(meas)
    mx = {k.lower(): v for k, v in (maxes or {}).items()}
    gl = {k.lower(): v for k, v in (graphics or {}).items()}

    def row(key, name, value, unknown=False):
        if unknown or value is None:
            s, why = "unknown", ""
        elif key.lower() in mx and _num(value) is not None and _num(value) >= mx[key.lower()]:
            s, why = "top", ""
        elif key.lower() in st:
            s, why = st[key.lower()]
        else:
            s, why = "untested", ""
        return {"name": name, "value": "–" if value is None else str(value), "status": s,
                "status_text": STATUS_TEXT[s], "test": why}

    ir = [row(k, n, gl.get(k.lower())) for k, n in IRACING if k.lower() in gl]
    if nv is None:
        nvr = [row(k, n, None, unknown=True) for k, _sid, n, _sc in NVIDIA]
    else:
        nvr = []
        for k, _sid, n, _sc in NVIDIA:
            v = nv.get(k)
            txt = None if v is None else (("On" if v else "Off") if k in ONOFF else NV_TEXT.get(k, str)(v))
            nvr.append(row(k, n, txt, unknown=v is None))
    wr = [row("win:plan", "Power plan", win.get("plan")),
          row("win:gamemode", "Game Mode", None if win.get("gamemode") is None else
              ("On" if win.get("gamemode") else "Off")),
          row("win:hags", "Hardware GPU scheduling", None if win.get("hags") is None else
              ("On" if win.get("hags") == 2 else "Off")),
          row("win:priority", "iRacing priority", None if "priority" not in win else
              ("High" if win.get("priority") == 3 else "Normal (Windows default)" if win.get("priority") is None
               else f"Set to {win['priority']}"))]
    secs = [{"title": "iRacing", "rows": ir}, {"title": "NVIDIA (iRacing profile)", "rows": nvr},
            {"title": "Windows", "rows": wr}]
    counts: dict[str, int] = {}
    for s in secs:
        for r in s["rows"]:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"sections": secs, "counts": counts}


def _num(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None
