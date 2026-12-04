"""Race monitor for the main window: records real sessions (by itself when iRacing opens), analyses them and keeps
the recommendations, the way the original app did.

The recording itself is monitor.SessionMonitor (iRacing SDK at 4 Hz, CPU/GPU load, plus PresentMon frame times when
allowed). After a session it runs pipeline.run: FPS, 1%/5% lows, what limits the PC, and recommendations (P1 apply
now, P2 recommended, P3 optional) plus three profiles, all against the settings on disk.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Callable

HZ = 4.0
# Settings whose lower value is visibly worse (or shimmers more). Lowering one is only advised after a race that
# wasn't smooth: with headroom, picture quality is spent, not cut (Dean's brief, 4 Dec 2026).
VISUAL_KEYS = {k.lower() for k in (
    "ShadowMapType", "ShadowDetail", "MirrorDetail", "ParticleDetail", "ShaderQuality", "TwoPassTrees",
    "NumDynamicCubemaps", "DynamicTrackTextureUpdateRate", "MaxAniso", "HeadlightLevel", "MSAASamples",
    "ResolutionScaling", "StaticShadowRes", "DynamicShadowRes", "GrassDetail", "CrowdDetail", "PitCrewDetail",
    "MaxCarsToDraw", "MaxCarsToDrawInMirrors", "TextureDetail", "Sharpening", "HDR", "SSAO", "SSR",
    "MaxCockpitMirrors", "EnvMapDetail", "TrackTexDetail", "CarTexDetail", "MotionBlurDrivingCams")}
SMOOTH_LOW1_SHARE = 0.8  # smooth = 1% low at least 80 % of the frame rate he'd like (120 -> 96; his races: ~98-108)
PROFILE_NAMES = {"rendimiento": "Performance", "equilibrado": "Balanced", "calidad": "Quality"}


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# Higher means lower detail: dynamic LOD drops car/object detail below this frame rate / at this spacing.
INVERSE_KEYS = {"lodminfpstarget", "dynamiclodspacing"}


def lowers_quality(key, current, proposed) -> bool:
    c, p = _num(current), _num(proposed)
    if not key or c is None or p is None:
        return False
    k = key.lower()
    return (k in VISUAL_KEYS and p < c) or (k in INVERSE_KEYS and p > c)


def _summary(res, min_fps: float = 120.0) -> dict:
    a = res.analysis
    g = a["groups"][a["primary"]]
    f = g["fps"]
    bn = g.get("bottleneck") or {}
    top = max(bn, key=bn.get) if bn else None
    meta = a.get("meta") or {}
    recs = []
    for i, r in enumerate(res.recs):
        recs.append({"id": i, "priority": r.get("priority"), "category": r.get("category"), "key": r.get("key"),
                     "title": r.get("title") or r.get("key"), "current": r.get("current"),
                     "proposed": r.get("proposed"), "reason": r.get("reason"), "applicable": bool(r.get("key")),
                     "file": r.get("file"), "section": r.get("section")})
    low1 = _num(f.get("p1"))
    smooth = low1 is not None and low1 >= SMOOTH_LOW1_SHARE * min_fps
    held = []
    if smooth:  # already smooth: never trade picture quality away
        held = [r for r in recs if r["applicable"] and lowers_quality(r["key"], r["current"], r["proposed"])]
    profs = {PROFILE_NAMES.get(n, n): [{"key": c.get("key"), "current": c.get("current"), "proposed": c.get("proposed"),
                  "file": c.get("file"), "section": c.get("section")} for c in ch]
             for n, ch in (res.profiles or {}).items()}
    if smooth:
        recs = [r for r in recs if r not in held]
        if "Quality" in profs:
            profs["Quality"] = [c for c in profs["Quality"] if not lowers_quality(c["key"], c["current"], c["proposed"])]
    return {"track": meta.get("track"), "car": meta.get("car"), "session": a.get("primary"),
            "minutes": round(g.get("duration_min") or 0, 1), "avg": f.get("mean"), "low5": f.get("p5"),
            "low1": f.get("p1"), "target": a.get("target_fps"), "below_pct": g.get("below_target_pct"),
            "limit": top, "limit_pct": bn.get(top) if top else None, "recs": recs, "profiles": profs,
            "smooth": smooth, "smooth_bar": round(SMOOTH_LOW1_SHARE * min_fps), "held": len(held),
            "pick": ("Quality" if smooth else "Balanced") if profs else None,
            "report": str(res.html_path)}


class RaceMonitor:
    def __init__(self, out_dir: Path, *, monitor_factory: Callable | None = None, analyse: Callable | None = None,
                 sim_running: Callable[[], bool] | None = None, busy: Callable[[], bool] = lambda: False,
                 meta: Callable[[], dict] | None = None, presentmon_exe: Callable[[], object] | None = None,
                 min_fps: Callable[[], float] | None = None):
        self.dir = Path(out_dir) / "sessions"
        self._factory = monitor_factory
        self._analyse = analyse
        self._sim_running = sim_running
        self._busy = busy  # a replay test is running: it opens and closes iRacing, which isn't a race
        self._meta = meta or (lambda: {})
        self._pm = presentmon_exe or (lambda: None)
        self._min_fps = min_fps or (lambda: 120.0)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.live: dict = {}
        self.logs: list[dict] = []
        self.state = "idle"  # idle | waiting | recording | analysing
        self.auto = False
        self.last: dict | None = None
        self._arm = None
        self._watch: threading.Thread | None = None
        self._load_last()

    # ------------------------------------------------------------------ state
    def _log(self, text: str) -> None:
        with self._lock:
            self.logs.append({"t": time.strftime("%H:%M:%S"), "text": str(text)})
            del self.logs[:-60]
        try:
            from . import applog
            applog.get().info("race: %s", text)
        except Exception:
            pass

    def _load_last(self) -> None:
        try:
            self.last = json.loads((self.dir / "last_analysis.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.last = None

    def view(self) -> dict:
        with self._lock:
            return {"state": self.state, "auto": self.auto, "live": dict(self.live), "logs": list(self.logs[-20:]),
                    "last": self.last}

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ------------------------------------------------------------------ recording
    def start(self, auto: bool = False) -> dict:
        if self.running():
            return {"ok": False, "error": "Already recording."}
        self._stop.clear()
        self.state = "waiting"
        self._thread = threading.Thread(target=self._run, args=(auto,), daemon=True)
        self._thread.start()
        return {"ok": True}

    def stop(self) -> dict:
        self._stop.set()
        return {"ok": True}

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self, auto: bool) -> None:
        from . import autorec
        t0 = [None]

        def tick(row, _n):
            if t0[0] is None:
                t0[0] = time.time()
                self.state = "recording"
            g, lat = row.get("gpu_util"), row.get("chan_latency")
            with self._lock:
                self.live = {"session": row.get("session_type") or "", "fps": round(row.get("fps") or 0),
                             "gpu": None if g is None else round(g), "cars_near": row.get("cars_near"),
                             "latency_ms": None if lat is None else round(lat * 1000),
                             "elapsed_s": int(time.time() - t0[0])}
        try:
            self._log("Recording starts when you're on track." if not auto else
                      "iRacing opened: recording this session by itself.")
            self.dir.mkdir(parents=True, exist_ok=True)
            mon = self._factory(self.dir, HZ, self._meta(), self._pm()) if self._factory else self._monitor()
            csv_path, _m = mon.run(on_tick=tick, stop_event=self._stop, log=self._log)
            if not csv_path:
                self._log("Stopped before anything was recorded.")
                return
            if auto and autorec.too_short(csv_path, HZ):
                autorec.discard(csv_path)
                self._log("Less than 3 minutes on track: not kept.")
                return
            self.state = "analysing"
            self._log("Analysing the session…")
            self.analyse(csv_path)
        except Exception as e:
            self._log(f"Recording failed: {e}")
        finally:
            self.state = "idle"
            with self._lock:
                self.live = {}

    def _monitor(self):
        from . import config_reader
        from .monitor import SessionMonitor
        return SessionMonitor(self.dir, hz=HZ, meta_extra=self._meta(), presentmon_exe=self._pm(),
                              config_loader=lambda: config_reader.snapshot(config_reader.load()))

    def analyse(self, csv_path: Path) -> dict | None:
        try:
            if self._analyse:
                res = self._analyse(csv_path)
            else:
                from . import config_reader, pipeline
                try:
                    cfg = config_reader.load()
                    flat = cfg.renderer.flat() if cfg.renderer else None
                except Exception:
                    flat = None
                res = pipeline.run(csv_path, None, None, flat)
            s = _summary(res, float(self._min_fps() or 120)) | {"csv": str(csv_path), "t": time.strftime("%Y-%m-%dT%H:%M:%S")}
            self.dir.mkdir(parents=True, exist_ok=True)
            (self.dir / "last_analysis.json").write_text(json.dumps(s, default=str), encoding="utf-8")
            self.last = s
            self._log(f"Analysed: {s['avg']:.0f} FPS average, 1% low {s['low1']:.0f}. "
                      f"{sum(1 for r in s['recs'] if r['applicable'])} recommendation(s).")
            return s
        except Exception as e:
            self._log(f"Couldn't analyse the session: {e}")
            return None

    # ------------------------------------------------------------------ auto record
    def set_auto(self, on: bool) -> None:
        from . import autorec
        self.auto = bool(on)
        if self.auto and not (self._watch and self._watch.is_alive()):
            self._arm = autorec.AutoArm()
            self._watch = threading.Thread(target=self._watch_loop, daemon=True)
            self._watch.start()

    def _watch_loop(self) -> None:
        from . import autorec
        running = self._sim_running or autorec.sim_running
        while self.auto:
            try:
                sim = running() and not self._busy()
                if self._arm.step(sim, self.running()):
                    self.start(auto=True)
            except Exception:
                pass
            time.sleep(5)
