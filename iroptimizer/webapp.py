"""The main window: an HTML interface (iroptimizer/webui) in a native window (pywebview on Edge WebView2).

The page talks to the Api class below through pywebview's js_api bridge. Long tests run on a worker thread; the page
polls Api.poll() for progress, log lines and prompts. The Tk interface (gui.py) is kept as a fallback for PCs
without WebView2 and for the tray mode.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__, abtest, applog, dashboard

APP = "iRacing Optimiser"
WEBUI = Path(__file__).parent / "webui"
_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
TESTS = ("repeat", "background", "guided", "powerplan", "restart", "graphics", "floorprobe", "costrank", "pick",
         "tuneall")
REOPEN_TIMEOUT_S = 900.0
AFTER_LOAD_S = 10.0  # the sim is still streaming the track when the SDK first shows the replay


def default_out_dir() -> Path:
    from . import config_reader
    d = config_reader.documents_dir() / "iRacingOptimizer"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _open(p: Path) -> None:
    if sys.platform == "win32":
        os.startfile(p)  # noqa: S606  (a path the app built itself, checked by the caller)
    else:
        import webbrowser
        webbrowser.open(Path(p).resolve().as_uri())


@dataclass
class Job:
    test: str
    title: str
    started: float
    eta_s: float
    state: str = "running"          # running | done | stopped | error
    logs: list = field(default_factory=list)
    prompt: dict | None = None
    result: dict | None = None
    ended: float | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    answered: threading.Event = field(default_factory=threading.Event)
    cleanup: Callable[[], None] | None = None
    floor: float = 120.0
    rank_names: dict = field(default_factory=dict)
    pick: dict = field(default_factory=dict)


class Api:
    """Everything the page can ask for. Every method returns plain JSON-able data and never raises."""

    def __init__(self, out_dir: Path | None = None, *, race_monitor=None, run_bench: Callable | None = None,
                 driver_factory: Callable | None = None, capture_factory: Callable | None = None,
                 presentmon_exe: Callable[[], Path | None] | None = None, elevation: Callable[[], str | None] | None = None,
                 sampler_factory: Callable | None = None, pauser_factory: Callable | None = None,
                 ini_dir: Callable[[], Path] | None = None, scan_seconds: float = 5.0, opener: Callable = _open,
                 bench_overrides: dict | None = None, updater=None, settings_snapshot: Callable | None = None,
                 sim_ctl=None, sim_running: Callable[[], bool] | None = None,
                 simhub_capture: Callable | None = None, audit_parts: dict | None = None,
                 powercfg: Callable | None = None, reopener=None, drs_factory=None,
                 refresh: Callable[[], int | None] | None = None, win_backend=None,
                 sim_priority: Callable[[], str | None] | None = None, process_names: Callable | None = None,
                 housekeeping: Callable[[], list] | None = None):
        self._out_dir = Path(out_dir) if out_dir else default_out_dir()
        self._bench_root = self._out_dir / "bench"
        applog.setup(self._out_dir)
        applog.get().info("app start %s, results in %s", __version__, self._out_dir)
        self._removed_empty = remove_empty_runs(self._bench_root)
        self._window = None
        self._job: Job | None = None
        self._lock = threading.Lock()
        self._run_bench = run_bench
        self._driver_factory = driver_factory
        self._capture_factory = capture_factory
        self._presentmon_exe = presentmon_exe
        self._elevation = elevation
        self._sampler_factory = sampler_factory
        self._pauser_factory = pauser_factory
        self._ini_dir = ini_dir
        self._sim_running = sim_running
        self._sim_priority_fn = sim_priority
        self._process_names = process_names
        self._housekeeping = housekeeping
        self._scan_seconds = scan_seconds
        self._opener = opener
        self._bench_overrides = bench_overrides or {}
        self._machine = None
        self._resumed = 0
        self._update: dict = {"available": False, "state": "checking"}
        self._updater = updater
        self._snapshot_fn = settings_snapshot
        self._simhub_fn = simhub_capture
        self._audit_parts = audit_parts
        self._powercfg = powercfg
        try:
            from . import presentmon
            presentmon.ensure_cached()  # a copy outside the temp folder, in case that folder disappears
        except Exception:
            pass
        if sys.platform == "win32" and race_monitor is None:
            threading.Thread(target=self._clean_recorders, daemon=True).start()
        try:
            from . import winsys
            self._resumed = winsys.resume_leftovers(self._out_dir)
        except Exception:
            pass
        from . import powerplan
        kw = {"run": powercfg} if powercfg else {}
        self._plan_restored = powerplan.restore_leftover(self._out_dir, **kw)  # a crashed test's plan switch
        from . import iniswitch
        self._ini_restored = iniswitch.restore_leftover(self._out_dir, **({"running": sim_running} if sim_running
                                                                          else {}))
        from . import winswitch
        self._win_backend = win_backend
        self._win_restored = (winswitch.restore_leftover(self._out_dir, win_backend)
                              if win_backend or sys.platform == "win32" else False)
        from . import nvdrs
        self._drs_factory = drs_factory or nvdrs.NvApiBackend
        self._refresh = refresh
        self._nv_restored = (nvdrs.restore_leftover(self._out_dir, self._drs_factory)
                             if drs_factory or sys.platform == "win32" else [])
        self._sim_ctl = sim_ctl
        if reopener is None and sim_ctl is None:
            from . import clicklearn
            reopener = clicklearn.default(self._out_dir)
        self._reopener = reopener
        from . import racemon
        self._race = race_monitor or racemon.RaceMonitor(
            self._out_dir, busy=lambda: bool(self._job and self._job.state == "running"),
            meta=self._race_meta, presentmon_exe=self._race_pm,
            min_fps=lambda: self._settings().get("min_fps", 120))
        if race_monitor is None and sys.platform == "win32" and self._settings().get("auto_record", True):
            self._race.set_auto(True)

    # ------------------------------------------------------------------ race monitor (the original app's core)
    def _race_meta(self) -> dict:
        from . import config_reader, hardware
        meta = {}
        try:
            meta["hardware"] = hardware.get_hardware()
        except Exception:
            pass
        try:
            meta["config"] = config_reader.snapshot(config_reader.load(str(self._ini_dir()) if self._ini_dir else None))
        except Exception:
            pass
        return meta

    def _race_pm(self):
        try:
            from . import presentmon
            exe = presentmon.find_exe([self._out_dir / "tools"])
            return exe if exe and presentmon.can_capture() else None
        except Exception:
            return None

    def race(self) -> dict:
        return self._race.view()

    def race_start(self) -> dict:
        return self._race.start()

    def race_stop(self) -> dict:
        return self._race.stop()

    def race_report(self) -> dict:
        rep = (self._race.last or {}).get("report")
        if not rep or not Path(rep).is_file():
            return {"ok": False, "error": "That report no longer exists."}
        self._opener(Path(rep))
        return {"ok": True}

    def race_auto(self, on) -> dict:
        from . import i18n
        self._race.set_auto(bool(on))
        try:
            i18n.save_setting("auto_record", bool(on))
        except Exception:
            pass
        return {"ok": True, "auto": self._race.auto}

    def race_apply(self, what) -> dict:
        """what: {"recs": [ids]} or {"profile": name}. Writes to iRacing's files (iRacing closed), with a backup."""
        from . import apply as applier, config_reader
        last = self._race.last or {}
        what = what or {}
        if what.get("profile"):
            ch = (last.get("profiles") or {}).get(str(what["profile"])) or []
            label = f"profile_{what['profile']}"
        else:
            ids = {int(i) for i in what.get("recs") or []}
            ch = [r for r in last.get("recs") or [] if r["id"] in ids and r.get("applicable")]
            label = "recommendations"
        changes = [{"file": c.get("file") or "renderer", "section": c.get("section"), "key": c["key"],
                    "proposed": c["proposed"]} for c in ch if c.get("key")]
        if not changes:
            return {"ok": False, "error": "Nothing chosen to apply."}
        try:
            cfg = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
            applier.ensure_original(cfg.directory)
            log = applier.apply_changes(changes, cfg.directory, cfg.renderer_name, label=label,
                                        state_base=self._out_dir)
            self._record_settings(reason="you applied " + ("a profile" if what.get("profile") else "recommendations"))
            return {"ok": True, "log": log}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------ dependencies (real ones load lazily)
    def _elevation_problem(self) -> str | None:
        try:
            if self._elevation:
                return self._elevation()
            from . import winsys
            return winsys.elevation_mismatch()
        except Exception:
            return None

    def _ini(self) -> Path | None:
        try:
            if self._ini_dir:
                return Path(self._ini_dir())
            from . import config_reader
            return Path(config_reader.find_iracing_dir())
        except Exception:
            return None

    def _machine_line(self) -> str:
        if self._machine is None:
            try:
                from . import hardware
                hw = hardware.get_hardware()
                gpu = ((hw.get("gpus") or [{}])[0].get("name") or "").replace("NVIDIA GeForce ", "")
                import platform
                self._machine = " · ".join(x for x in (platform.node(), gpu) if x)
            except Exception:
                self._machine = ""
        return self._machine

    def _settings(self) -> dict:
        try:
            from . import i18n
            return i18n.load_settings()
        except Exception:
            return {}

    # ------------------------------------------------------------------ state
    def _reanalyse_old(self) -> None:
        """Bundles analysed by an older build lack newer results (stutter attribution, current verdict rules).
        Re-analysing from the saved frames brings them up to date, once."""
        if getattr(self, "_reanalysed", False):
            return
        self._reanalysed = True
        from . import bench
        if not self._bench_root.is_dir():
            return
        for d in self._bench_root.iterdir():
            try:
                sj = d / "summary.json"
                if (d / "bench.json").is_file() and (not sj.is_file() or b'"mismatch_v2"' not in sj.read_bytes()):
                    bench.analyze_bundle(d)
            except Exception:
                continue

    def _changes(self) -> list[dict]:
        try:
            from . import changelog
            return changelog.load(self._out_dir)
        except Exception:
            return []

    def _snapshot(self) -> dict | None:
        """iRacing's graphics settings as they are on disk now."""
        try:
            if self._snapshot_fn:
                return self._snapshot_fn()
            from . import config_reader
            return config_reader.snapshot(config_reader.load())
        except Exception:
            return None

    def _settings_state(self) -> tuple[str | None, str | None]:
        """(fingerprint of the current graphics settings, replay-vs-race problem text or None)."""
        from . import config_reader
        snap = self._snapshot()
        if not snap:
            return None, None
        try:
            diffs = config_reader.replay_mismatch(snap, self._last_low1())
            return config_reader.settings_key(snap), config_reader.mismatch_text(diffs) or None
        except Exception:
            return None, None

    def audit(self) -> dict:
        """Reads every Windows, NVIDIA and iRacing setting worth knowing. Read only."""
        try:
            from . import audit
            kw = {"snapshot": self._snapshot, "low1": self._last_low1()}
            if self._audit_parts:
                kw.update(self._audit_parts)
            r = audit.run(**kw)
            self._record_settings(r, "you opened the audit")
            return {"ok": True, **r}
        except Exception as e:
            return {"ok": False, "error": f"Couldn't audit the PC: {e}"}

    def _record_settings(self, audit_result: dict | None = None, reason: str = "") -> None:
        """Logs settings that changed since the last snapshot (see changelog)."""
        try:
            from . import audit, changelog
            if audit_result is None:
                kw = {"snapshot": self._snapshot, "extra": lambda: [], **(self._audit_parts or {})}  # no disk/screen noise
                audit_result = audit.run(**kw)
            changelog.record(self._out_dir, changelog.snapshot(audit_result), reason)
        except Exception:
            pass

    def add_note(self, text) -> dict:
        try:
            from . import changelog
            changelog.add_note(self._out_dir, text)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _last_low1(self) -> float | None:
        """The latest measured 1% low, to tell whether iRacing's LOD frame-rate target could ever kick in."""
        try:
            hist = dashboard.load_history(self._bench_root)
            if not hist:
                return None
            b = hist[-1]
            return b["per_variant"][b["variants"][0]].get("low1_fps")
        except Exception:
            return None

    def _simhub_capture(self) -> bool | None:
        try:
            if self._simhub_fn:
                return self._simhub_fn()
            from . import capture
            return capture.simhub_capture_on()
        except Exception:
            return None

    def view(self) -> dict:
        try:
            self._reanalyse_old()
            focus = int(self._settings().get("focus", 1))
            key, problem = self._settings_state()
            snap = self._snapshot()
            v = dashboard.view(self._bench_root, focus, self._elevation_problem(), self._machine_line(),
                               current_key=key, settings_problem=problem,
                               capture={"simhub": self._simhub_capture()}, changes=self._changes(),
                               current_snap=snap)
            from . import version_label
            v["version"] = version_label()
            v["backups"] = self.backups()
            v["focus_labels"] = list(abtest.FOCUS_LABELS)
            v["picker"] = self._picker_state()
            v["race"] = self._race.view()
            v["job"] = self._job_state(0)
            v["update"] = self.update_status()
            v["notice"] = (f"Resumed {self._resumed} app(s) that a previous test left paused."
                           if self._resumed else "")
            self._resumed = 0
            return v
        except Exception as e:
            applog.get().exception("view failed")
            return {"error": f"Couldn't read the results: {e}", "trace": traceback.format_exc(limit=3)}

    # ------------------------------------------------------------------ graphics picker
    def _read_json(self, name: str) -> dict | None:
        try:
            d = json.loads((self._out_dir / name).read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    STEP_INFO = {
        "restart": ("Sim restart check",
                    "Closes iRacing and reopens the same replay between runs, and checks a restart alone doesn't "
                    "change the numbers. The other three rely on that.", "About 20 minutes, 4 reopens."),
        "floorprobe": ("Graphics floor check",
                       "Your graphics against the lowest, in the busiest moments of the replay. Tells you whether "
                       "your graphics settings cause the dips (and are worth lowering) or not (keep them).", "About 25 minutes, 6 reopens."),
        "costrank": ("What costs the most frames",
                     "Lowers each graphics setting one step, one at a time, and ranks them by frames gained.",
                     "About 1.5 hours, around 17 reopens."),
        "pick": ("Pick my graphics",
                 "Tests the picked settings, a 120 cap and an 80 cap against yours, and picks the smoothest, "
                 "best-looking one.", "About 45 minutes, 7 reopens."),
    }

    def _picker_state(self) -> dict:
        """The graphics tests in order (restart check, floor check, cost ranking, pick): each one's status, what it
        needs from the user, and the latest pick."""
        from . import floors
        pref = self._settings().get("min_fps", floors.DEFAULT_FLOOR)
        rc, fc, cr, pk = (self._read_json(n) for n in ("restart_check.json", "floor_check.json", "cost_rank.json",
                                                         "pick.json"))
        try:
            learned = bool(self._reopener and self._reopener.has_recipe())
        except Exception:
            learned = False
        click = ("Reopening is automatic." if learned else
                 "At the first reopen, click Watch in iRacing once; the app learns it and does the rest.")
        open_replay = ("Open your test replay in iRacing and pause it (a fresh open jumps to your saved spot by "
                       "itself). ")
        results = {
            "restart": (rc, ((rc or {}).get("text", ""))),
            "floorprobe": (fc, (fc or {}).get("text", "")),
            "costrank": (cr, " ".join(r.get("name", "") + (" (real gain)" if r.get("real") else "")
                                      for r in (cr or {}).get("rows", [])[:3])),
            "pick": (pk, (pk or {}).get("text", "")),
        }
        fails = getattr(self, "_last_fail", {})
        j = self._job
        steps = []
        for test, (label, about, takes) in self.STEP_INFO.items():
            data, result = results[test]
            if j and j.state == "running" and j.test == test:
                status = "running"
            elif test in fails and (not data or fails[test]["t"] > str(data.get("t", ""))):
                status, result = "failed", fails[test]["text"]
            elif not data:
                status = "not_run"
            elif test == "restart":
                status = "passed" if data.get("passed") else "failed"
            else:
                status = "done"
            needs = open_replay + click
            if test == "restart" and not (self._read_json("start_points.json") or {}):
                needs = ("Open your test replay, go to the spot the tests should start from (yours: race "
                         "session, 1:32), pick the car and camera and pause. The app saves that spot. " + click)
            if test == "pick":
                needs += " Afterwards, close iRacing and press Apply."
            steps.append({"test": test, "label": label, "about": about, "takes": takes, "needs": needs,
                          "status": status, "result": result, "done": status in ("passed", "done")})
        pick = None
        if pk and pk.get("pick"):
            row = next((r for r in pk.get("rows") or [] if r.get("name") == pk["pick"]), {})
            pick = {"name": pk["pick"], "text": pk.get("text", ""), "changes": row.get("changes") or {},
                    "applied": bool(pk.get("applied")), "t": pk.get("t", "")}
        nxt = next((s_["test"] for s_ in steps if s_["status"] in ("not_run", "failed")), None)
        warn = ""
        if steps[0]["status"] == "failed" and rc:
            warn = ("The restart check found a restart alone changes the numbers, so the graphics tests below "
                    "can't be trusted yet. Run it again; if it fails twice, tell Claude.")
        return {"min_fps": pref, "steps": steps, "pick": pick, "next": nxt, "warn": warn,
                "running": bool(j and j.state == "running")}

    def set_min_fps(self, value) -> dict:
        try:
            from . import i18n
            v = max(30, min(240, int(value)))
            i18n.save_setting("min_fps", v)
            return {"ok": True, "min_fps": v}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def apply_pick(self) -> dict:
        """Writes the latest pick into iRacing's race and replay settings, after a backup. iRacing must be closed:
        it writes its own copy back when it exits."""
        try:
            from . import apply as applier, config_reader, iniswitch
            pk = self._read_json("pick.json")
            if not pk or not pk.get("pick"):
                return {"ok": False, "error": "There's no pick yet. Run Pick my graphics first."}
            if self._job and self._job.state == "running":
                return {"ok": False, "error": "Wait for the test to finish first."}
            row = next((r for r in pk.get("rows") or [] if r.get("name") == pk["pick"]), {})
            changes = row.get("changes") or {}
            running = self._sim_running or applier.iracing_running
            if running():
                return {"ok": False, "error": "Close iRacing first: it writes its own settings back when it exits, "
                                              "which would undo the change."}
            if not changes:
                pk["applied"] = True
                (self._out_dir / "pick.json").write_text(json.dumps(pk, default=str), encoding="utf-8")
                return {"ok": True, "text": "The pick is your current settings, so nothing needed changing."}
            cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
            if not cfgi.renderer:
                return {"ok": False, "error": "iRacing's graphics settings file wasn't found."}
            from .iniio import IniFile
            f = IniFile(cfgi.renderer.path)
            lines = iniswitch.expand(f, changes)
            bdir = applier.backup(cfgi.directory, "before_pick")
            for key, val in lines.items():
                sec, _, k = key.rpartition("/")
                f.set(k, val, sec)
            f.save()
            back = IniFile(cfgi.renderer.path)
            bad = [k for k, v in lines.items() if str(back.get(k.rpartition("/")[2], k.rpartition("/")[0])) != str(v)]
            if bad:
                return {"ok": False, "error": f"Some values didn't read back ({', '.join(bad)}). Restore the backup "
                                              f"'{bdir.name}' on the Backups tab."}
            pk["applied"] = True
            pk["applied_t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            (self._out_dir / "pick.json").write_text(json.dumps(pk, default=str), encoding="utf-8")
            self._record_settings(reason="the pick was applied")
            applog.get().info("pick applied: %s %s (backup %s)", pk["pick"], changes, bdir.name)
            return {"ok": True, "text": f"Applied: {pk['pick']}. Your old settings are saved as backup "
                                        f"'{bdir.name}' on the Backups tab."}
        except Exception as e:
            applog.get().exception("apply pick failed")
            return {"ok": False, "error": f"Couldn't apply the pick: {e}"}

    def set_focus(self, value) -> dict:
        try:
            from . import i18n
            v = max(0, min(4, int(value)))
            i18n.save_setting("focus", v)
            return {"ok": True, "focus": dashboard.focus_text(v, [])}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------ tests
    def _log(self, job: Job, text: str) -> None:
        with self._lock:
            job.logs.append({"t": time.strftime("%H:%M:%S"), "text": str(text)})
        applog.get().info("test: %s", text)  # also in app.log, so a test can be followed and checked afterwards

    LOG_TAIL = 80

    def _job_state(self, since: int = 0) -> dict | None:
        """The whole state of the current (or last) test. Every answer is complete and numbered (seq), so the
        window can always redraw from it and drop an answer older than one it already has."""
        j = self._job
        if not j:
            return None
        with self._lock:
            self._seq = getattr(self, "_seq", 0) + 1
            seq = self._seq
            tail = j.logs[-self.LOG_TAIL:]
            n = len(j.logs)
            run = next((x["text"] for x in reversed(j.logs) if x["text"].lower().startswith(("run ", "warm-up"))
                        or " run " in x["text"].lower()), "")
        end = j.ended or time.time()
        el = end - j.started
        return {"id": f"{j.started:.3f}", "seq": seq, "test": j.test, "title": j.title, "state": j.state,
                "elapsed_s": el, "eta_s": j.eta_s,
                "progress": min(0.99, el / j.eta_s) if j.state == "running" and j.eta_s else 1.0,
                "logs": tail, "next": n, "run": run, "prompt": j.prompt, "result": j.result}

    def log_js(self, text) -> dict:
        """Script errors from the window, so a UI problem leaves a trace in app.log."""
        applog.get().warning("window: %s", str(text)[:2000])
        return {"ok": True}

    def poll(self, since=0) -> dict:
        try:
            st = self._job_state()
            if st:
                applog.get().debug("poll seq=%s state=%s run=%r logs=%s", st["seq"], st["state"], st["run"],
                                   st["next"])
            return {"job": st}
        except Exception as e:
            applog.get().exception("poll failed")
            return {"error": str(e)}

    def scan_background(self) -> dict:
        """Samples per-app CPU for a few seconds and returns the busy apps that could be paused."""
        try:
            from . import winsys
            smp = self._sampler_factory() if self._sampler_factory else winsys.BackgroundSampler(interval_s=1.0)
            smp.start()
            time.sleep(self._scan_seconds)
            smp.stop()
            rows = winsys.summarize_background(smp.samples, top=12)
            names = winsys.suspects(rows)
            cores = {r["name"]: r["avg_cores"] for r in rows}
            return {"ok": True, "apps": [{"name": n, "cores": round(cores.get(n, 0), 2)} for n in names]}
        except Exception as e:
            return {"ok": False, "error": f"Couldn't scan background apps: {e}"}

    def start(self, test: str, opts: dict | None = None) -> dict:
        try:
            return self._start(test, opts or {})
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _start(self, test: str, opts: dict) -> dict:
        from . import bench
        if test not in TESTS:
            return {"ok": False, "error": "Unknown test."}
        if self._job and self._job.state == "running":
            return {"ok": False, "error": "A test is already running."}
        if self._race.running():  # a replay test isn't a race: stop recording so both don't measure at once
            self._race.stop()
            self._race.join(20)
        problem = self._elevation_problem()
        if problem:
            return {"ok": False, "error": problem, "fix": "relaunch_admin"}
        _key, mismatch = self._settings_state()
        if mismatch and not opts.get("ignore_settings"):
            return {"ok": False, "error": mismatch, "fix": "settings_mismatch"}
        try:
            cfg = bench.BenchConfig(seconds=float(opts.get("seconds") or 60), runs=int(opts.get("runs") or 5),
                                    warmup_runs=int(opts.get("warmup") if opts.get("warmup") is not None else 1),
                                    **self._bench_overrides)
            bench.validate(cfg)
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": f"Check the test length: {e}"}
        exe = None
        if not self._capture_factory:
            from . import presentmon
            exe = self._presentmon_exe() if self._presentmon_exe else presentmon.find_exe([self._out_dir / "tools"])
            if not exe:
                return {"ok": False, "error": "PresentMon, which measures the frames, is missing from this copy of "
                        "the app. Close the app completely and open it again."}

        variants, title = None, "Measure my PC"
        job = Job(test, title, time.time(), 0)
        if test == "background":
            names = [str(n) for n in opts.get("names") or [] if isinstance(n, str) and n.strip()]
            if not names:
                return {"ok": False, "error": "No apps chosen to pause."}
            from . import winsys
            pauser = self._pauser_factory(self._out_dir) if self._pauser_factory else winsys.ProcessPauser(self._out_dir)
            variants = [bench.Variant(dashboard.BG_RUNNING),
                        bench.Variant(dashboard.BG_PAUSED, description=", ".join(names),
                                      apply=lambda: self._log(job, "Paused: " + (", ".join(pauser.pause(names))
                                                                                 or "nothing (no access?)")),
                                      revert=pauser.resume)]
            job.title = "Background apps: running vs paused"
        elif test == "powerplan":
            from . import powerplan
            kw = {"run": self._powercfg} if self._powercfg else {}
            try:
                found, active = powerplan.plans(**kw)
            except Exception as e:
                return {"ok": False, "error": f"Couldn't read the power plans: {e}"}
            other = powerplan.pick_other(found, active) if active else None
            if not other:
                return {"ok": False, "error": "There's no other power plan to compare with."}
            sw = powerplan.Switcher(self._out_dir, **kw)
            a, b = f"{found[active]} plan", f"{found[other]} plan"
            variants = [bench.Variant(a),
                        bench.Variant(b, description=f"The app switched Windows to {found[other]} and back.",
                                      apply=lambda: sw.switch(other, active),
                                      revert=lambda: self._log(job, "Power plan put back: " + (sw.restore() and
                                                                                            found[active] or "?")))]
            job.title = f"{b} vs {a}"
        elif test in ("restart", "graphics", "floorprobe"):
            sim = self._sim_ctl
            if sim is None:
                from . import simctl as sim
            reopen = lambda: self._reopen_sim(job, driver, sim)  # noqa: E731
            if test == "restart":
                variants = [bench.Variant("Before restart", settle_runs=1),
                            bench.Variant("After restart", settle_runs=1, apply=lambda: (
                                self._close_sim(job, driver, sim), reopen()),
                                description="The app closed iRacing and you reopened the same replay.")]
                variants[0].apply = variants[1].apply
                job.title = "Sim restart check: same settings, before vs after a restart"
            else:
                from . import apply as applier, config_reader, floors, iniswitch, safety
                changes = opts.get("changes") or {}
                if test == "floorprobe":
                    try:
                        cfg0 = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
                        have = cfg0.renderer.flat() if cfg0.renderer else {}
                    except Exception:
                        have = {}
                    changes = {k: v for k, v in floors.LOWEST.items() if k.lower() in have}
                    opts = {**opts, "label": "Lowest graphics"}
                    try:
                        floor = float(opts.get("floor") or self._settings().get("min_fps") or floors.DEFAULT_FLOOR)
                    except (TypeError, ValueError):
                        floor = floors.DEFAULT_FLOOR
                    job.floor = max(30.0, min(500.0, floor))
                if not isinstance(changes, dict) or not changes or len(changes) > 30:
                    return {"ok": False, "error": "No graphics settings chosen to test."}
                try:
                    changes = {str(k): safety.safe_value(v) for k, v in changes.items()}
                    cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
                except Exception as e:
                    return {"ok": False, "error": f"Can't use those settings: {e}"}
                if not cfgi.renderer:
                    return {"ok": False, "error": "iRacing's graphics settings file wasn't found."}
                for key in changes:
                    sec, _, k = key.rpartition("/")
                    if cfgi.renderer.get(k, sec or None) is None:
                        return {"ok": False, "error": f"{k} isn't in {cfgi.renderer.path.name}."}
                sw = iniswitch.IniSwitch(self._out_dir, cfgi.renderer.path, **({"running": self._sim_running}
                                                                              if self._sim_running else {}),
                                         backup=lambda: applier.backup(cfgi.directory, "before_test"))
                b_name = (str(opts.get("label") or "").strip() or "Changed settings")[:60]
                desc = ", ".join(f"{k.rpartition('/')[2]}={v}" for k, v in changes.items())

                def to_a():
                    self._close_sim(job, driver, sim)
                    sw.restore()
                    reopen()

                def to_b():
                    self._close_sim(job, driver, sim)
                    sw.set(changes)
                    self._log(job, "Changed: " + desc)
                    reopen()
                variants = [bench.Variant("Your settings", settle_runs=1, apply=to_a),
                            bench.Variant(b_name, settle_runs=1, apply=to_b, description=desc)]
                job.cleanup = lambda: self._finish_ini(job, driver, sim, sw)
                job.title = (f"Floor check: can graphics reach {job.floor:.0f} FPS?" if test == "floorprobe"
                             else f"{b_name} vs your settings")
        elif test == "pick":
            import dataclasses
            from . import apply as applier, config_reader, costrank, floors, iniswitch, picker
            sim = self._sim_ctl
            if sim is None:
                from . import simctl as sim
            try:
                fc = json.loads((self._out_dir / "floor_check.json").read_text(encoding="utf-8"))
                cr = json.loads((self._out_dir / "cost_rank.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {"ok": False, "error": "Run the Graphics floor check and What costs the most frames first: "
                                              "the picker works from their results."}
            try:
                cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
            except Exception as e:
                return {"ok": False, "error": f"Couldn't read iRacing's settings: {e}"}
            if not cfgi.renderer:
                return {"ok": False, "error": "iRacing's graphics settings file wasn't found."}
            if cfgi.renderer.get("DesiredFPSLimit") is None or cfgi.renderer.get("LimitFrameRate") is None:
                return {"ok": False, "error": "iRacing's frame limiter isn't in its settings file, so the cap "
                                              "options can't be tested."}
            pref = float(fc.get("floor") or floors.DEFAULT_FLOOR)
            ch = picker.choose(fc, cr.get("rows") or [], pref)
            lowered = ch["changes"]
            low_only = bool(lowered) and all(k in picker.LOW_PRIORITY for k in lowered)
            q_pick = 10 - len(ch["lowered"])
            base = "Picked settings" if lowered else "Your settings"
            opts_list = [{"name": "Your settings", "changes": {}, "quality": 10, "capped": False,
                          "low_priority_only": False}]
            if lowered:
                opts_list.append({"name": "Picked settings", "changes": dict(lowered), "quality": q_pick,
                                  "capped": False, "low_priority_only": low_only})
            opts_list += [
                {"name": f"{base}, {picker.CAP_HIGH} cap", "changes": {**lowered, **picker.cap_changes(picker.CAP_HIGH)},
                 "quality": q_pick if lowered else 10, "capped": True, "cap": picker.CAP_HIGH,
                 "low_priority_only": low_only},
                {"name": f"Your settings, {picker.CAP_LOW} cap", "changes": picker.cap_changes(picker.CAP_LOW),
                 "quality": 10, "capped": True, "cap": picker.CAP_LOW, "low_priority_only": False}]
            cfg = dataclasses.replace(cfg, runs=costrank.PER_LOAD * costrank.CYCLES, warmup_runs=0,
                                      per_load=costrank.PER_LOAD)
            sw = iniswitch.IniSwitch(self._out_dir, cfgi.renderer.path, **({"running": self._sim_running}
                                                                          if self._sim_running else {}),
                                     backup=lambda: applier.backup(cfgi.directory, "before_test"))

            def to_opt(c: dict):
                def f():
                    self._close_sim(job, driver, sim)
                    sw.restore()
                    if c:
                        sw.set(c)
                        self._log(job, "Changed: " + ", ".join(f"{k}={v}" for k, v in c.items()))
                    self._reopen_sim(job, driver, sim)
                return f
            variants = [bench.Variant(o["name"], settle_runs=1, apply=to_opt(o["changes"]),
                                      description=", ".join(f"{k}={v}" for k, v in o["changes"].items()))
                        for o in opts_list]
            job.pick = {"options": opts_list, "choice": ch, "preferred": pref}
            job.cleanup = lambda: self._finish_ini(job, driver, sim, sw)
            job.title = "Pick: smooth first, then looks, then FPS"
        elif test == "costrank":
            import dataclasses
            from . import apply as applier, config_reader, costrank, iniswitch
            sim = self._sim_ctl
            if sim is None:
                from . import simctl as sim
            try:
                cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
            except Exception as e:
                return {"ok": False, "error": f"Couldn't read iRacing's settings: {e}"}
            if not cfgi.renderer:
                return {"ok": False, "error": "iRacing's graphics settings file wasn't found."}
            flat = {k.lower(): v for k, v in (cfgi.renderer.as_dict().get("Graphics Options") or
                                              cfgi.renderer.flat()).items()}
            cands = costrank.candidates(flat)
            if not cands:
                return {"ok": False, "error": "Every setting the ranking tries is already at its lowest."}
            cfg = dataclasses.replace(cfg, runs=costrank.PER_LOAD * costrank.CYCLES, warmup_runs=0,
                                      per_load=costrank.PER_LOAD)
            sw = iniswitch.IniSwitch(self._out_dir, cfgi.renderer.path, **({"running": self._sim_running}
                                                                          if self._sim_running else {}),
                                     backup=lambda: applier.backup(cfgi.directory, "before_test"))

            def to(ch: dict | None):
                def f():
                    self._close_sim(job, driver, sim)
                    sw.restore()
                    if ch:
                        sw.set(ch)
                        self._log(job, "Changed: " + ", ".join(f"{k}={v}" for k, v in ch.items()))
                    self._reopen_sim(job, driver, sim)
                return f
            variants = [bench.Variant("Your settings", settle_runs=1, apply=to(None))] + [
                bench.Variant(name, settle_runs=1, apply=to(ch), description=", ".join(f"{k}={v}" for k, v in ch.items()))
                for name, ch in cands]
            job.rank_names = dict(cands)
            job.cleanup = lambda: self._finish_ini(job, driver, sim, sw)
            job.title = f"What costs the most frames: {len(cands)} settings, one step lower each"
        elif test == "tuneall":
            r = self._tuneall_setup(job, cfg, opts)
            if not r.get("ok"):
                return r
            variants, cfg = r["variants"], r["cfg"]
        elif test == "guided":
            a = (str(opts.get("a") or "").strip() or "A")[:60]
            b = (str(opts.get("b") or "").strip() or "B")[:60]
            if a == b:
                return {"ok": False, "error": "A and B need different names."}
            where = {"Windows": "Windows settings", "NVIDIA": "the NVIDIA app",
                     "iRacing": "iRacing's graphics options"}.get(str(opts.get("where") or ""),
                                                                 "iRacing, Windows or the NVIDIA app")
            variants = [bench.Variant(a, manual=True, apply=lambda: self._ask(
                            job, f"Set up A: {a}", f"The replay is paused. Change it in {where}, "
                            "then press Done. Don't move the replay or the camera.")),
                        bench.Variant(b, manual=True, apply=lambda: self._ask(
                            job, f"Set up B: {b}", "The replay is paused. Change it, then press Done."))]
            job.title = f"{b} vs {a}"
        n = cfg.runs * (len(variants) if variants else 1) + cfg.warmup_runs
        job.eta_s = n * (cfg.seconds + cfg.settle_s + 2)
        if test in ("restart", "graphics", "floorprobe", "costrank", "pick", "tuneall"):
            plan = bench.schedule(variants, cfg.runs, cfg.warmup_runs, cfg.per_load)
            switches = sum(1 for k, (vi, _w) in enumerate(plan) if k == 0 or plan[k - 1][0] != vi)
            job.eta_s += switches * (90 + cfg.seconds + cfg.settle_s)  # restart, reload, one settling run
        job.eta_s += getattr(job, "eta_extra_s", 0)
        self._job = job
        run_bench = self._run_bench or bench.run_bench
        driver = self._driver_factory() if self._driver_factory else bench.IRSDKDriver()
        if test == "tuneall":
            job.tune["driver_box"]["d"] = driver
        if self._capture_factory:
            capture = self._capture_factory
        else:
            from . import presentmon
            capture = lambda p: presentmon.Capture(exe, p)  # noqa: E731

        log = applog.get()
        log.info("test start: %s (%s), %d runs x %.0f s", test, job.title, cfg.runs, cfg.seconds)

        def run():
            final = "error"  # the window shows the end only after the settings are put back
            try:
                self._record_settings(reason="a test started")
                extra = {"start_points": self._out_dir / "start_points.json"} if run_bench is bench.run_bench else {}
                bdir = run_bench(cfg, self._out_dir, driver, capture, log=lambda s: self._log(job, s), stop=job.stop,
                                 variants=variants, **extra)
                s = dashboard.load_bundle(bdir) or {}
                lines = [c["verdict_text"] for c in s.get("comparisons") or []]
                lines.append((s.get("repeatability") or {}).get("verdict_text", ""))
                if test == "pick":
                    from . import floors, picker
                    try:
                        full = json.loads((Path(bdir) / "summary.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        full = {}
                    pv: dict = {}
                    for r in full.get("runs") or []:
                        w, m = r.get("window") or {}, r.get("metrics") or {}
                        if not w.get("warmup") and w.get("valid", True) and m:
                            pv.setdefault(w.get("variant"), []).append(m)
                    res = picker.judge(job.pick["options"], pv, job.pick["preferred"])
                    lines = [res["text"], job.pick["choice"]["reason"]] + [picker.row_line(r) for r in res["rows"]]
                    try:
                        (self._out_dir / "pick.json").write_text(json.dumps(
                            {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), **res, "choice": job.pick["choice"]},
                            default=str), encoding="utf-8")
                    except OSError:
                        pass
                if test == "costrank":
                    from . import costrank
                    rows = costrank.rank(s.get("comparisons") or [], job.rank_names)
                    lines = costrank.lines(rows) + lines[-1:]
                    try:
                        (self._out_dir / "cost_rank.json").write_text(
                            json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "rows": rows}), encoding="utf-8")
                    except OSError:
                        pass
                if test == "tuneall":
                    lines = self._tuneall_finish(job, cfg, Path(bdir), driver, capture, run_bench, extra)
                if test == "restart":
                    c = (s.get("comparisons") or [{}])[0]
                    ok = c.get("verdict") == "same"
                    txt = ("Passed: a restart alone doesn't change the numbers." if ok else
                           f"Failed: {c.get('verdict_text') or 'the before and after runs differ'}.")
                    lines.insert(0, txt)
                    try:
                        (self._out_dir / "restart_check.json").write_text(json.dumps(
                            {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "passed": ok, "text": txt,
                             "verdict": c.get("verdict")}), encoding="utf-8")
                    except OSError:
                        pass
                if test == "floorprobe":
                    from . import floors
                    try:
                        full = json.loads((Path(bdir) / "summary.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        full = {}
                    lows, avgs = floors.lows_by_variant(full), floors.avgs_by_variant(full)
                    fv = floors.verdict(lows.get("Your settings") or [], lows.get("Lowest graphics") or [],
                                        job.floor, avgs.get("Your settings"), avgs.get("Lowest graphics"))
                    lines.insert(0, fv["text"])
                    self._save_floor(fv)
                job.result = {"id": Path(bdir).name, "lines": [x for x in lines if x],
                              "summary": getattr(job, "summary", None) or [],
                              "verdicts": [c.get("verdict") for c in s.get("comparisons") or []]}
                final = "done"
                self._log(job, "Finished.")
                log.info("test done: %s -> %s", job.result["id"], " | ".join(job.result["lines"]))
            except bench.Aborted:
                final = "stopped"
                self._log(job, "Stopped. Nothing was changed.")
                log.info("test stopped")
            except Exception as e:
                final = "error"
                job.result = {"error": str(e)}
                self._log(job, f"Error: {e}")
                log.exception("test failed")
            finally:
                job.prompt = None
                if job.cleanup:
                    try:
                        job.cleanup()
                    except Exception as e:
                        self._log(job, f"Couldn't put your iRacing settings back: {e}. The app will try again "
                                       "at its next start.")
                        log.exception("ini restore failed")
                job.ended = time.time()
                if final == "error":
                    self._last_fail = {**getattr(self, "_last_fail", {}), test: {
                        "t": time.strftime("%Y-%m-%dT%H:%M:%S"), "text": "Failed: " + str((job.result or {}).get(
                            "error", "see the test log"))}}
                job.state = final
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "eta_min": round(job.eta_s / 60, 1), "title": job.title}

    # ------------------------------------------------------------------ make it better, all layers (tuneall.py)
    def _tuneall_setup(self, job: Job, cfg, opts: dict) -> dict:
        import dataclasses
        from . import apply as applier, bench, config_reader, iniswitch, nvdrs, powerplan, tuneall
        sim = self._sim_ctl
        if sim is None:
            from . import simctl as sim
        try:
            cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
        except Exception as e:
            return {"ok": False, "error": f"Couldn't read iRacing's settings: {e}"}
        if not cfgi.renderer:
            return {"ok": False, "error": "iRacing's graphics settings file wasn't found."}
        flat = {k.lower(): v for k, v in (cfgi.renderer.as_dict().get("Graphics Options") or
                                          cfgi.renderer.flat()).items()}
        drs = nvdrs.DrsSwitch(self._out_dir, self._drs_factory)
        nv_problem = drs.available()
        nv_now = {}
        if not nv_problem:
            for sid in (nvdrs.QUALITY_ENHANCEMENTS, nvdrs.NO_NEG_LODBIAS, nvdrs.PREFERRED_PSTATE,
                        nvdrs.THREAD_CONTROL, nvdrs.AO_MODE):
                try:
                    nv_now[sid] = drs.current("app", sid)
                except Exception:
                    pass
            for key, sid in (("ao_supported", nvdrs.AO_MODE_ACTIVE), ("rbar", nvdrs.RBAR_FEATURE)):
                try:
                    nv_now[key] = drs.effective("app", sid)
                except Exception:
                    pass
        # iRacing's own value ranges, from the comments in the renderer file ("; 0=low, 1=med, 2=high")
        maxes = tuneall.ranges_from_comments(cfgi.renderer.path)
        other_files, fsw = {}, {}
        for fk in ("core", "app"):
            pth = Path(cfgi.directory) / f"{fk}.ini"
            if pth.is_file():
                try:
                    from .iniio import IniFile
                    other_files[fk] = {k: IniFile(pth).get(k) for k in tuneall.FILE_KEYS[fk]
                                       if IniFile(pth).get(k) is not None}
                except Exception:
                    other_files[fk] = {}
                fsw[fk] = iniswitch.IniSwitch(self._out_dir, pth, **({"running": self._sim_running}
                                                                    if self._sim_running else {}),
                                              state_name=f"ini_restore_{fk}.json")
        from . import winswitch
        wsw = winswitch.WinSwitch(self._out_dir, self._win_backend)
        win_now = {}
        try:
            win_now["gamemode"] = wsw.b.get(winswitch.GAME_MODE)
            if win_now["gamemode"] is None:
                win_now["gamemode"] = 1  # absent = on (Windows' default)
        except Exception:
            pass
        kw = {"run": self._powercfg} if self._powercfg else {}
        other, plan_sw, active = None, None, None
        try:
            found, active = powerplan.plans(**kw)
            o = powerplan.pick_for_tune(found, active) if active else None
            if o:
                other, plan_sw = (o, found[o]), powerplan.Switcher(self._out_dir, **kw)
        except Exception:
            pass
        try:
            from . import hardware
            refresh = self._refresh() if self._refresh else (hardware.display_info() or {}).get("refresh")
        except Exception:
            refresh = None
        scheme = active
        try:
            if scheme:
                win_now["parking"] = wsw.b.get(("pcfg", scheme, winswitch.SUB_PROCESSOR, winswitch.CPMINCORES))
        except Exception:
            pass
        try:
            win_now["priority"] = wsw.b.get(tuneall.PRIORITY)
        except Exception:
            pass
        from . import winsys
        try:
            running = (self._process_names() if self._process_names
                       else {n for n, _ in winsys.process_table().values()})
        except Exception:
            running = None
        pauser = self._pauser_factory(self._out_dir) if self._pauser_factory else winsys.ProcessPauser(self._out_dir)
        cands, skipped = tuneall.candidates(flat, nv_now, nv_problem, other, refresh, maxes=maxes,
                                            other=other_files, win_now=win_now, scheme=scheme, running=running)
        try:
            prev = json.loads((self._out_dir / "tune_all.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev = None
        cands, done = tuneall.drop_measured(cands, prev)
        skipped = done + skipped
        for key in {k for c in cands for k in c.ini}:
            if cfgi.renderer.get(key) is None:
                cands = [c for c in cands if key not in c.ini]
                skipped.append({"item": key, "why": f"{key} isn't in {cfgi.renderer.path.name}."})
        if not cands:
            return {"ok": False, "error": "Nothing left to try: every option the test covers is already at its best."}
        sw = iniswitch.IniSwitch(self._out_dir, cfgi.renderer.path, **({"running": self._sim_running}
                                                                      if self._sim_running else {}),
                                 backup=lambda: applier.backup(cfgi.directory, "before_test"))
        driver_box, failed = {}, set()

        def restore_all():
            pauser.resume()
            sw.restore()
            for x in fsw.values():
                x.restore()
            drs.restore()
            wsw.restore()
            if plan_sw:
                plan_sw.restore()

        def to(c):
            def f():
                driver = driver_box["d"]
                self._close_sim(job, driver, sim)
                restore_all()
                if c is not None:
                    try:
                        if c.ini:
                            sw.set(c.ini)
                        for fk, vals in c.files.items():
                            fsw[fk].set(vals)
                        if c.nv:
                            drs.set(c.nv)
                        if c.win:
                            wsw.set(c.win)
                        if c.power_plan and plan_sw:
                            plan_sw.switch(c.power_plan, active)
                        self._log(job, "Changed: " + c.label)
                    except Exception as e:  # never half-changed: this one runs on your settings and isn't judged
                        failed.add(c.id)
                        restore_all()
                        self._log(job, f"Couldn't switch to {c.label} ({e}). Everything was put back; this step "
                                       "runs on your settings and is reported as not measured.")
                self._reopen_sim(job, driver, sim)
                if c is not None and c.id not in failed:
                    if c.pause:
                        got = pauser.pause(list(c.pause))
                        if not got:
                            failed.add(c.id)
                        self._log(job, "Paused: " + (", ".join(got) or "nothing (it had closed, or no access)"))
                    if tuneall.PRIORITY in c.win:
                        pr = self._sim_priority()
                        if pr is not None and pr != "high":
                            failed.add(c.id)
                            self._log(job, f"iRacing started at {pr} priority, not High: Windows or the anti-cheat "
                                           "ignored the setting. Reported as not applied.")
                        elif pr == "high":
                            self._log(job, "VERIFIED: iRacing is running at High priority.")
            return f
        variants = [bench.Variant("Your settings", settle_runs=1, apply=to(None))] + [
            bench.Variant(c.label, settle_runs=1, apply=to(c), description=c.why) for c in cands]
        cfg = dataclasses.replace(cfg, seconds=min(cfg.seconds, 60.0), runs=4, warmup_runs=0, per_load=2)
        pref = float(self._settings().get("min_fps") or 120)
        job.tune = {"cands": cands, "skipped": skipped, "to": to, "sw": sw, "drs": drs, "plan_sw": plan_sw,
                    "fsw": fsw, "wsw": wsw, "restore_all": restore_all,
                    "active": active, "bar": tuneall.SMOOTH_SHARE * pref, "driver_box": driver_box, "sim": sim,
                    "failed": failed}
        # final check (12 runs, 4 switches) plus up to CLOSE_MAX close calls measured again (8 runs, 4 switches each)
        job.eta_extra_s = (12 * (cfg.seconds + cfg.settle_s + 2) + 4 * (90 + cfg.seconds + cfg.settle_s)
                           + 3 * (8 * (cfg.seconds + cfg.settle_s + 2) + 4 * 90))
        job.cleanup = lambda: self._tuneall_cleanup(job)
        job.title = f"Make it better: {len(cands)} changes across iRacing, NVIDIA and Windows"
        self._log(job, "Trying: " + "; ".join(c.label for c in cands))
        for sk in skipped:
            self._log(job, f"Not tried: {sk['item']}. {sk['why']}")
        return {"ok": True, "variants": variants, "cfg": cfg}

    def _sim_priority(self) -> str | None:
        """The running sim's priority class: "high", "normal", … or None when it isn't found."""
        if self._sim_priority_fn:
            return self._sim_priority_fn()
        try:
            import psutil
            from . import tuneall
            names = {getattr(psutil, "HIGH_PRIORITY_CLASS", -1): "high", getattr(psutil, "NORMAL_PRIORITY_CLASS", -2):
                     "normal", getattr(psutil, "ABOVE_NORMAL_PRIORITY_CLASS", -3): "above normal",
                     getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", -4): "below normal",
                     getattr(psutil, "IDLE_PRIORITY_CLASS", -5): "idle",
                     getattr(psutil, "REALTIME_PRIORITY_CLASS", -6): "realtime"}
            for p in psutil.process_iter(["name"]):
                if (p.info["name"] or "").lower() == tuneall.SIM_EXE.lower():
                    v = p.nice()
                    return names.get(v, str(v))
        except Exception:
            return None
        return None

    def _tuneall_finish(self, job: Job, cfg, bdir: Path, driver, capture, run_bench, extra) -> list[str]:
        import dataclasses
        from . import bench, tuneall
        t = job.tune
        sim_path = self._sim_path()
        s1 = bench.analyze_bundle(bdir)
        rows = tuneall.judge(s1.get("comparisons") or [], t["cands"], t["bar"], s1.get("present_modes"), t["failed"])
        for r in rows:
            self._log(job, f"[{r['verified']}] {r['line']}")
        close = tuneall.close_calls(rows, t["bar"])
        if close and not job.stop.is_set():
            again = [c for c in t["cands"] if c.id in close]
            self._log(job, "Close calls, measuring again: " + "; ".join(c.label for c in again))
            t["failed"].difference_update(close)
            vr = [bench.Variant("Your settings", settle_runs=1, apply=t["to"](None))] + [
                bench.Variant(c.label, settle_runs=1, apply=t["to"](c)) for c in again]
            br = Path(run_bench(dataclasses.replace(cfg, runs=4, per_load=2), self._out_dir, driver, capture,
                                log=lambda x: self._log(job, x), stop=job.stop, variants=vr, **extra))
            sr = bench.analyze_bundle(br)
            rows2 = tuneall.judge(sr.get("comparisons") or [], again, t["bar"], sr.get("present_modes"), t["failed"])
            tuneall.settle(rows, rows2)
            for r in rows:
                if r["id"] in close:
                    self._log(job, f"[{r['verified']}] {r['line']}")
        comb = tuneall.combined(t["cands"], rows)
        kept, final_rows = [], rows
        rep = ((s1.get("repeatability") or {}).get("metrics") or {}).get("low1_fps")
        load = (s1.get("system_load") or {}).get("Your settings")
        summary = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "phase1": bdir.name, "rows": rows,
                   "skipped": t["skipped"], "bar": t["bar"], "close_calls": close, "noise": rep,
                   "system_load": s1.get("system_load")}
        if comb:
            self._log(job, "Checking every kept change together against your settings…")
            v2 = [bench.Variant("Your settings", settle_runs=1, apply=t["to"](None)),
                  bench.Variant(comb.label, settle_runs=1, apply=t["to"](comb))]
            cfg2 = dataclasses.replace(cfg, runs=6, per_load=3)
            b2 = Path(run_bench(cfg2, self._out_dir, driver, capture, log=lambda x: self._log(job, x), stop=job.stop,
                                variants=v2, **extra))
            s2 = bench.analyze_bundle(b2)
            c2 = (s2.get("comparisons") or [{}])[0]
            summary["phase2"], summary["combined"] = b2.name, c2
            if tuneall.combined_ok(c2, t["bar"]):
                self._tuneall_keep(job, comb)
                kept = [r for r in rows if r["keep"]]
                self._log(job, "[VERIFIED] All kept changes together are as smooth as before or better: "
                               + (c2.get("verdict_text") or "no numbers") + ". They stay.")
            else:
                for r in rows:
                    r["keep"] = False
                self._log(job, "[VERIFIED] Together they measured less smooth (" + (c2.get("verdict_text") or "no numbers") +
                               "), so nothing was kept. Your settings are as they were.")
        summary["kept"] = [r["label"] for r in kept]
        # your measured best, for the maintenance check: the kept set's numbers, else your settings' own
        cm = (summary.get("combined") or {}).get("metrics") or {}
        base = (s1.get("repeatability") or {}).get("metrics") or {}
        if kept and (cm.get("low1_fps") or {}).get("b") is not None:
            b_low, b_avg = cm["low1_fps"]["b"], (cm.get("avg_fps") or {}).get("b")
        else:
            b_low, b_avg = (base.get("low1_fps") or {}).get("median"), (base.get("avg_fps") or {}).get("median")
        self.save_best(b_low, b_avg, (rep or {}).get("spread_pct") and rep["spread_pct"] / 2, sim_path)
        self._log(job, "Saved as your measured best: the app will tell you if any of these settings change.")
        from . import settingsview
        settingsview.remember(self._out_dir, final_rows, summary["t"][:10])
        job.summary = tuneall.short_summary(rows, summary["kept"], summary.get("combined"), rep, load)
        summary["short"] = job.summary
        try:
            (self._out_dir / "tune_all.json").write_text(json.dumps(summary, default=str), encoding="utf-8")
        except OSError:
            pass
        head = (f"Kept {len(kept)} change{'s' if len(kept) != 1 else ''}: " + "; ".join(r["label"] for r in kept) + "."
                if kept else "Nothing was kept: no change measured as smooth as your settings with a better picture.")
        return [head] + [f"[{r['verified']}] {r['line']}" for r in final_rows] + [
            f"Not tried: {sk['item']}. {sk['why']}" for sk in t["skipped"]]

    def _tuneall_keep(self, job: Job, comb) -> None:
        """Makes the combined changes permanent: iRacing closed, everything put back, then the kept set written for
        good (journals dropped so no restore undoes them). A backup of iRacing's files was made at the start."""
        t = job.tune
        self._close_sim(job, t["driver_box"]["d"], t["sim"])
        t["restore_all"]()
        if comb.ini:
            t["sw"].set(comb.ini)
            t["sw"].state.unlink(missing_ok=True)
        for fk, vals in comb.files.items():
            t["fsw"][fk].set(vals)
            t["fsw"][fk].state.unlink(missing_ok=True)
        if comb.nv:
            t["drs"].keep(comb.nv)
        if comb.win:
            t["wsw"].keep(comb.win)
        if comb.power_plan and t["plan_sw"]:
            t["plan_sw"].switch(comb.power_plan, t["active"])
            t["plan_sw"].state.unlink(missing_ok=True)
        self._record_settings(reason="the Make it better test kept its changes")
        self._log(job, "Kept changes written. iRacing was closed to do that; open it again as usual.")

    def _tuneall_cleanup(self, job: Job) -> None:
        t = getattr(job, "tune", None)
        if not t:
            return
        if (t["sw"].state.is_file() or t["drs"].journal.is_file() or t["wsw"].journal.is_file()
                or any(x.state.is_file() for x in t["fsw"].values()) or (t["plan_sw"] and t["plan_sw"].state.is_file())):
            if "d" in t["driver_box"]:
                self._close_sim(job, t["driver_box"]["d"], t["sim"])
            t["restore_all"]()
            self._log(job, "Everything the test changed was put back. iRacing was closed to do that.")

    def _save_floor(self, fv: dict) -> None:
        """Keeps the latest floor check, for the picker to start from."""
        try:
            f = self._out_dir / "floor_check.json"
            f.write_text(json.dumps(fv | {"t": time.strftime("%Y-%m-%dT%H:%M:%S")}), encoding="utf-8")
        except OSError:
            pass

    def _close_sim(self, job: Job, driver, sim) -> None:
        try:
            driver.disconnect()
        except Exception:
            pass
        sim.close_sim(log=lambda s: self._log(job, s))

    def _reopen_sim(self, job: Job, driver, sim) -> None:
        """Reopens the replay: by itself with the learned clicks when it can, otherwise asks the user (and learns
        their clicks for next time). Continues by itself once the replay has loaded."""
        ro = self._reopener
        auto = False
        if ro is not None and ro.has_recipe():
            self._log(job, "Reopening the replay in iRacing by itself…")
            try:
                auto, why = ro.replay(job.stop.wait, log=lambda s: self._log(job, s))
            except Exception as e:
                auto, why = False, str(e)
            if job.stop.is_set():
                from .bench import Aborted
                raise Aborted()
            if not auto:
                self._log(job, f"Couldn't reopen it by itself ({why}), so you're asked instead; the app learns "
                               "your clicks again.")
        if not auto:
            job.prompt = {"id": f"{time.time():.3f}", "title": "Reopen the same replay in iRacing",
                          "text": "iRacing was closed to change a setting. In iRacing, open the same replay file "
                                  "again (Watch replay). Don't scrub: the test jumps back to its spot by itself. "
                                  "The app watches your clicks this time and reopens it by itself from then on.",
                          "ok": "OK", "auto": True}
            if ro is not None:
                try:
                    ro.learn_start()
                except Exception as e:
                    self._log(job, f"Couldn't watch the clicks: {e}")
            self._log(job, "Waiting for the replay to be reopened…")
            self._front(True)
        try:
            sim.wait_for_replay(driver, job.stop.wait, timeout_s=REOPEN_TIMEOUT_S)
        finally:
            if not auto:
                job.prompt = None
                self._front(False)
                if ro is not None:
                    ro.learn_stop()
        if not auto and ro is not None:
            try:
                n = ro.learn_finish()
                self._log(job, f"Learned the reopen ({n} click{'s' if n != 1 else ''}); next time it's automatic."
                          if n else "Couldn't learn the reopen from those clicks; you'll be asked again.")
            except Exception as e:
                self._log(job, f"Couldn't save the reopen clicks: {e}")
        self._log(job, "Replay is open again, letting it settle.")
        if job.stop.wait(AFTER_LOAD_S):
            from .bench import Aborted
            raise Aborted()

    def _finish_ini(self, job: Job, driver, sim, sw) -> None:
        """After a graphics test: iRacing must be closed before its settings file is put back, or it would write
        the test values back over the file when it exits."""
        if not sw.state.is_file():
            return
        self._close_sim(job, driver, sim)
        sw.restore()
        self._log(job, "Your iRacing settings were put back. iRacing was closed to do that; open it again as usual.")

    def _ask(self, job: Job, title: str, text: str) -> None:
        """Blocks the test thread until the user presses Done. Brings the window over iRacing and beeps."""
        job.answered.clear()
        job.prompt = {"id": f"{time.time():.3f}", "title": title, "text": text}
        self._log(job, title)
        self._front(True)
        try:
            while not job.answered.wait(0.2):
                if job.stop.is_set():
                    from .bench import Aborted
                    raise Aborted()
        finally:
            job.prompt = None
            self._front(False)

    def _front(self, on: bool) -> None:
        w = self._window
        try:
            if on and sys.platform == "win32":
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            if w is not None:
                if on:
                    w.restore()
                w.on_top = on
        except Exception:
            pass

    def answer(self, prompt_id=None) -> dict:
        j = self._job
        if j and j.prompt and (prompt_id is None or prompt_id == j.prompt["id"]):
            j.answered.set()
            return {"ok": True}
        return {"ok": False}

    def stop(self) -> dict:
        if self._job and self._job.state == "running":
            self._job.stop.set()
            self._job.answered.set()
            return {"ok": True}
        return {"ok": False}

    # ------------------------------------------------------------------ files
    def _bundle(self, bundle_id: str) -> Path | None:
        if not isinstance(bundle_id, str) or not _ID_RE.match(bundle_id):
            return None
        d = (self._bench_root / bundle_id).resolve()
        return d if d.parent == self._bench_root.resolve() and d.is_dir() else None

    def open_report(self, bundle_id) -> dict:
        d = self._bundle(bundle_id)
        if not d or not (d / "report.html").is_file():
            return {"ok": False, "error": "That report no longer exists."}
        self._opener(d / "report.html")
        return {"ok": True}

    def open_results_folder(self) -> dict:
        self._bench_root.mkdir(parents=True, exist_ok=True)
        self._opener(self._bench_root)
        return {"ok": True}

    def relaunch_admin(self) -> dict:
        try:
            from . import winsys
            if winsys.relaunch_as_admin():
                if self._window is not None:
                    threading.Timer(0.3, self._window.destroy).start()
                return {"ok": True}
            return {"ok": False, "error": "Windows didn't start the app as administrator."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _clean_recorders(self) -> None:
        try:
            from . import presentmon
            r = presentmon.clean_leftovers()
            if r["processes"] or r["sessions"]:
                applog.get().info("closed %d leftover PresentMon(s) and %d trace session(s)",
                                  r["processes"], r["sessions"])
        except Exception:
            applog.get().exception("recorder cleanup failed")

    def shutdown(self) -> None:
        """The window has closed: stop the race monitor and any PresentMon still running, so nothing is left
        recording in the background and Windows can delete the app's temp folder."""
        try:
            stop = getattr(self, "_update_stop", None)
            if stop is not None:
                stop.set()
            self._race.stop()
            self._race.join(12)   # lets the recorder close its PresentMon trace session properly
        except Exception:
            pass
        try:
            from . import winsys
            winsys.stop_child_tools()
        except Exception:
            pass

    # ------------------------------------------------------------------ updates
    UPDATE_EVERY_S = 20 * 60   # while the app is open, look for a newer build this often

    def _check_update(self, first: bool = True) -> None:
        if self._update.get("state") in ("installing", "done"):
            return
        up = self._updater
        if up is None:
            from . import selfupdate as up
        if first:
            up.cleanup()
        r = up.check()
        if self._update.get("state") in ("installing", "done"):
            return
        if not first and r.get("error") and self._update.get("available"):
            return   # a failed re-check keeps the update already found
        r["state"] = "ready" if r.get("available") else "current"
        self._update = r

    def _update_loop(self, stop: threading.Event) -> None:
        """Checks at start, then every UPDATE_EVERY_S while the app is open. It only shows the Update bar:
        nothing is installed or restarted unless the user presses Update, which is refused during a test."""
        first = True
        while True:
            try:
                self._check_update(first)
            except Exception:
                applog.get().exception("update check failed")
            first = False
            if stop.wait(self.UPDATE_EVERY_S):
                return

    def start_update_check(self) -> None:
        self._update_stop = threading.Event()
        threading.Thread(target=self._update_loop, args=(self._update_stop,), daemon=True).start()

    def update_status(self) -> dict:
        u = self._update
        return {"available": bool(u.get("available")), "state": u.get("state"), "error": u.get("error"),
                "progress": u.get("progress")}

    def update_install(self) -> dict:
        """Downloads the newest build, swaps it in, starts it and closes this window."""
        u = self._update
        if not u.get("available") or u.get("state") in ("installing", "done"):
            return {"ok": False, "error": "No update to install."}
        if self._job and self._job.state == "running":
            return {"ok": False, "error": "Wait for the test to finish first."}
        up = self._updater
        if up is None:
            from . import selfupdate as up
        u["state"] = "installing"
        try:
            up.install(u["sha"], progress=lambda f: u.__setitem__("progress", f))
        except Exception as e:
            u["state"], u["error"] = "ready", str(e)
            applog.get().exception("update failed")
            msg = str(e) if "is installed" in str(e) else f"Update failed, nothing was changed: {e}"
            return {"ok": False, "error": msg}
        u["state"] = "done"
        applog.get().info("update installed, restarting into %s", u.get("sha", "")[:12])
        if self._window is not None:
            threading.Timer(0.5, self._window.destroy).start()
        return {"ok": True}

    def open_classic(self) -> dict:
        """Opens the older window, which still has the tools not yet moved here (profiles, diagnostics, VR)."""
        try:
            import subprocess  # nosec B404
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "--classic"]
            else:
                cmd = [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), "--classic"]
            from .winsys import child_env
            subprocess.Popen(cmd, env=child_env())  # noqa: S603  # nosec B603
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ------------------------------------------------------------------ backups
    def _read_settings(self) -> tuple[dict, dict, dict | None, dict]:
        """(iRacing graphics, iRacing value ranges, NVIDIA {key: value} or None, Windows). Read only."""
        from . import config_reader, nvdrs, settingsview, tuneall
        try:
            cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
            graphics = config_reader.graphics_values(config_reader.snapshot(cfgi))
            flat = cfgi.renderer.flat() if cfgi.renderer else {}
            graphics = {k: flat[k] for k, _n in settingsview.IRACING if k in flat} | graphics
            maxes = tuneall.ranges_from_comments(cfgi.renderer.path) if cfgi.renderer else {}
        except Exception:
            graphics, maxes = {}, {}
        nv = None
        try:
            drs = nvdrs.DrsSwitch(self._out_dir, self._drs_factory)
            if not drs.available():
                nv = {}
                for key, sid, _n, scope in settingsview.NVIDIA:
                    try:
                        nv[key] = drs.effective(scope, sid)
                    except Exception:
                        nv[key] = None
        except Exception:
            nv = None
        win = {}
        try:
            from . import powerplan
            found, active = powerplan.plans(**({"run": self._powercfg} if self._powercfg else {}))
            win["plan"] = found.get(active) if active else None
            win["plan_guid"] = active
        except Exception:
            pass
        try:
            from . import winswitch
            g = winswitch.WinSwitch(self._out_dir, self._win_backend).b.get(winswitch.GAME_MODE)
            win["gamemode"] = 1 if g is None else g
        except Exception:
            pass
        try:
            from . import tuneall, winswitch
            win["priority"] = winswitch.WinSwitch(self._out_dir, self._win_backend).b.get(tuneall.PRIORITY)
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers") as k:
                    win["hags"] = int(winreg.QueryValueEx(k, "HwSchMode")[0])
            except OSError:
                pass
        return graphics, maxes, nv, win

    def my_settings(self) -> dict:
        """Every setting the app knows, its value now, and whether it's the best measured. Read only."""
        from . import settingsview
        graphics, maxes, nv, win = self._read_settings()
        return settingsview.build(graphics, maxes, nv, win, settingsview.measured(self._out_dir))

    # ------------------------------------------------------------------ maintenance (maintenance.py)
    def _maint_values(self) -> tuple[dict, dict, dict]:
        """(values, plain names, how to put each back) for every setting the app can read now."""
        from . import settingsview, tuneall, winswitch
        graphics, _maxes, nv, win = self._read_settings()
        values, names, apply = {}, {}, {}
        ir = dict(settingsview.IRACING)
        for k, v in graphics.items():
            if k in ir:
                values[k], names[k], apply[k] = str(v), ir[k], {"kind": "ini"}
        for key, sid, n, scope in settingsview.NVIDIA:
            v = (nv or {}).get(key)
            if v is not None:
                values[key], names[key], apply[key] = v, n, {"kind": "nv", "scope": scope, "sid": sid}
        if win.get("plan"):
            values["win:plan"], names["win:plan"] = win["plan"], "Power plan"
            apply["win:plan"] = {"kind": "plan", "guid": win.get("plan_guid")}
        if win.get("gamemode") is not None:
            values["win:gamemode"], names["win:gamemode"] = win["gamemode"], "Game Mode"
            apply["win:gamemode"] = {"kind": "win", "key": list(winswitch.GAME_MODE)}
        if "priority" in win:
            values["win:priority"], names["win:priority"] = win["priority"] or 2, "iRacing priority (3 = High, 2 = Normal)"
            apply["win:priority"] = {"kind": "win", "key": list(tuneall.PRIORITY), "none_is": 2}
        if win.get("hags") is not None:
            values["win:hags"], names["win:hags"] = win["hags"], "Hardware GPU scheduling (2 = on)"
        return values, names, apply

    def _versions(self, sim_path: str | None = None) -> dict:
        out = {}
        try:
            from . import hardware
            out["driver"] = next((g.get("driver") for g in hardware.gpu_info() if g.get("vendor") == "nvidia"), None)
        except Exception:
            pass
        try:
            p = Path(sim_path or r"C:\Program Files (x86)\iRacing\iRacingSim64DX11.exe")
            if p.is_file():
                out["iracing"] = "build of " + time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))
        except OSError:
            pass
        if sys.platform == "win32":
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                    out["windows"] = (f"{winreg.QueryValueEx(k, 'CurrentBuild')[0]}."
                                      f"{winreg.QueryValueEx(k, 'UBR')[0]}")
            except OSError:
                pass
        return out

    @staticmethod
    def _sim_path() -> str | None:
        try:
            import psutil
            from . import tuneall
            for p in psutil.process_iter(["name", "exe"]):
                if (p.info["name"] or "").lower() == tuneall.SIM_EXE.lower():
                    return p.info["exe"]
        except Exception:
            return None
        return None

    def _procs(self) -> set:
        try:
            if self._process_names:
                return set(self._process_names())
            from . import winsys
            return {n for n, _ in winsys.process_table().values()}
        except Exception:
            return set()

    def save_best(self, low1=None, avg=None, noise_pct=None, sim_path: str | None = None) -> dict:
        """Saves today's settings as the measured best (after a Make it better run, or when you accept them)."""
        from . import maintenance
        try:
            values, names, apply = self._maint_values()
            old = maintenance.load_best(self._out_dir) or {}
            sim = sim_path or self._sim_path() or old.get("sim_path")
            d = maintenance.save_best(self._out_dir, values, names, self._versions(sim),
                                      low1 if low1 is not None else old.get("low1"),
                                      avg if avg is not None else old.get("avg"),
                                      noise_pct if noise_pct is not None else old.get("noise_pct"), apply, self._procs())
            if sim:
                d["sim_path"] = sim
                (self._out_dir / maintenance.BEST).write_text(json.dumps(d, default=str), encoding="utf-8")
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": f"Couldn't save: {e}"}

    def _house_items(self) -> list[dict]:
        from . import checks
        house = []
        try:
            docs = self._ini_dir() if self._ini_dir else None
            sysdrive = Path(os.environ.get("SystemDrive", "C:") + "\\") if sys.platform == "win32" else Path("/")
            house += checks.free_space({"Windows": sysdrive, **({"iRacing": Path(docs)} if docs else {})})
            house.append(checks.pending_reboot(checks.key_exists))
            if docs:
                house.append(checks.onedrive(Path(docs)))
        except Exception:
            pass
        return house

    def maintenance(self) -> dict:
        """The Maintenance card: drift, updates, new capture tools, housekeeping, trend. Read only."""
        from . import maintenance
        try:
            best = maintenance.load_best(self._out_dir)
            values, _n, _a = self._maint_values()
            house = self._housekeeping() if self._housekeeping else self._house_items()
            try:
                history = dashboard.load_history(self._bench_root)
            except Exception:
                history = []
            r = maintenance.report(best, values, self._versions((best or {}).get("sim_path")), self._procs(), house,
                                   history)
            if best and r["trend"] and str(r["trend"][-1]["when"]) > best["t"]:
                r["latest"] = maintenance.compare_quick(best, r["trend"][-1]["low1"])
            return {"ok": True, **r}
        except Exception as e:
            return {"ok": False, "error": f"Couldn't check: {e}"}

    def put_back(self, keys=None) -> dict:
        """Puts drifted settings back to the measured best. Only when you press the button; iRacing must be closed."""
        from . import apply as applier, config_reader, iniswitch, maintenance, nvdrs, winswitch
        best = maintenance.load_best(self._out_dir)
        if not best:
            return {"ok": False, "error": "No measured best saved yet."}
        values, _n, _a = self._maint_values()
        todo = [d for d in maintenance.drift(best, values) if d["can_put_back"] and (not keys or d["key"] in keys)]
        if not todo:
            return {"ok": True, "done": [], "text": "Nothing to put back."}
        running = self._sim_running() if self._sim_running else bool(self._sim_path())
        ap = best["apply"]
        if running and any(ap[d["key"]]["kind"] == "ini" for d in todo):
            return {"ok": False, "error": "Close iRacing first: it rewrites its settings file when it exits."}
        done, failed = [], []
        ini = {d["key"]: d["was"] for d in todo if ap[d["key"]]["kind"] == "ini"}
        if ini:
            try:
                cfgi = config_reader.load(str(self._ini_dir()) if self._ini_dir else None)
                sw = iniswitch.IniSwitch(self._out_dir, cfgi.renderer.path, running=lambda: running,
                                         backup=lambda: applier.backup(cfgi.directory, "before_put_back"),
                                         state_name="ini_put_back.json")
                sw.set(ini)
                sw.state.unlink(missing_ok=True)
                done += list(ini)
            except Exception as e:
                failed.append(f"iRacing ({e})")
        nv = {(ap[d["key"]]["scope"], ap[d["key"]]["sid"]): int(d["was"]) for d in todo if ap[d["key"]]["kind"] == "nv"}
        if nv:
            try:
                nvdrs.DrsSwitch(self._out_dir, self._drs_factory).keep(nv)
                done += [d["key"] for d in todo if ap[d["key"]]["kind"] == "nv"]
            except Exception as e:
                failed.append(f"NVIDIA ({e})")
        for d in todo:
            a = ap[d["key"]]
            try:
                if a["kind"] == "win":
                    v = int(d["was"])
                    winswitch.WinSwitch(self._out_dir, self._win_backend).keep(
                        {tuple(a["key"]): None if a.get("none_is") == v else v})
                    done.append(d["key"])
                elif a["kind"] == "plan" and a.get("guid"):
                    from . import powerplan
                    (self._powercfg or powerplan._powercfg)("/setactive", a["guid"])
                    done.append(d["key"])
            except Exception as e:
                failed.append(f"{d['name']} ({e})")
        self._record_settings(reason="you pressed Put back")
        names = [d["name"] for d in todo if d["key"] in done]
        return {"ok": not failed, "done": done,
                "text": ("Put back: " + ", ".join(names) + "." if names else "") +
                        (" Couldn't put back: " + "; ".join(failed) + "." if failed else ""),
                **({"error": "Couldn't put back: " + "; ".join(failed)} if failed else {})}

    def backups(self) -> dict:
        from . import apply as applier
        ini = self._ini()
        if not ini or not ini.is_dir():
            return {"available": False, "items": [], "text": "iRacing's settings folder wasn't found."}
        try:
            applier.ensure_original(ini)
        except Exception:
            pass
        items = []
        orig = applier.original_backup(ini)
        for d in applier.list_backups(ini):
            label = d.name.split("_", 2)[-1] if d.name.count("_") >= 2 else ""
            why = {"original": "Your settings before the app changed anything", "before_restore":
                   "Saved automatically before a restore", "manual": "Saved by you"}.get(label, label.replace("_", " ") or "Backup")
            items.append({"id": d.name, "when": _stamp_when(d.name), "why": why, "original": d == orig,
                          "files": sorted(p.name for p in d.iterdir() if p.is_file())})
        return {"available": True, "items": items, "folder": str(ini), "locked": bool(getattr(applier, "WRITES_LOCKED", False))}

    def backup_now(self) -> dict:
        from . import apply as applier
        ini = self._ini()
        if not ini:
            return {"ok": False, "error": "iRacing's settings folder wasn't found."}
        try:
            d = applier.backup(ini, "manual")
            return {"ok": True, "id": d.name}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def restore(self, backup_id) -> dict:
        from . import apply as applier
        ini = self._ini()
        if not ini:
            return {"ok": False, "error": "iRacing's settings folder wasn't found."}
        try:
            if not any(d.name == backup_id for d in applier.list_backups(ini)):
                return {"ok": False, "error": "That backup no longer exists."}
            applier.backup(ini, "before_restore")
            log = applier.restore(ini, backup_id)
            try:
                from . import drift
                drift.clear(self._out_dir)
            except Exception:
                pass
            return {"ok": True, "log": log}
        except Exception as e:
            return {"ok": False, "error": str(e)}


def remove_empty_runs(bench_root: Path) -> int:
    """Deletes result folders a test left behind with nothing in them (it stopped before any frames were
    saved): no bench.json and only empty files. Anything with data is kept."""
    n = 0
    if not Path(bench_root).is_dir():
        return 0
    import shutil
    for d in Path(bench_root).iterdir():
        try:
            if not d.is_dir() or (d / "bench.json").exists():
                continue
            files = [f for f in d.rglob("*") if f.is_file()]
            if all(f.stat().st_size == 0 for f in files) and time.time() - d.stat().st_mtime > 600:
                shutil.rmtree(d)
                n += 1
                applog.get().info("removed empty result folder %s", d.name)
        except OSError:
            continue
    return n


def _stamp_when(name: str) -> str:
    m = re.match(r"^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})", name)
    if not m:
        return name
    from datetime import datetime
    try:
        d = datetime(*map(int, m.groups()))
    except ValueError:
        return name
    return f"{d.day} {d:%b %Y}, {d:%I:%M %p}".replace(" 0", " ")


def main(out_dir: Path | None = None) -> bool:
    """Opens the window. Returns False when no web view is available, so the caller can fall back to Tk."""
    try:
        import webview
    except Exception:
        return False
    api = Api(out_dir)
    index = WEBUI / "index.html"
    window = webview.create_window(APP, url=str(index), js_api=api, width=1320, height=900, min_size=(960, 680),
                                   background_color="#111317", text_select=True)
    api._window = window
    api.start_update_check()
    threading.Thread(target=api._record_settings, kwargs={"reason": "the app started"}, daemon=True).start()
    try:
        from . import simwatch
        simwatch.start(api._out_dir)  # learns the sim's start-up command line for unattended restarts later
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        threading.Thread(target=_clean_temp, daemon=True).start()
    try:
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, debug=bool(os.environ.get("IRO_DEBUG")))
    except Exception:
        traceback.print_exc()
        return False
    finally:
        api.shutdown()
    return True


def _clean_temp() -> None:
    try:
        from . import winsys
        n = winsys.clean_old_temp_folders()
        if n:
            applog.get().info("deleted %d temp folder(s) left by earlier closes", n)
    except Exception:
        applog.get().exception("temp folder cleanup failed")
