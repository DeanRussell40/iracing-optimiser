"""Windows probes and actions the optimiser needs around a bench run.

* Elevation: if iRacing runs as administrator and this app does not, Windows silently drops the SDK's
  replay commands (seek, play, camera). The bench must detect that up front.
* Render surface: the size of iRacing's window and which monitors it covers. On a triple-screen rig
  without NVIDIA Surround, the primary monitor's mode (2560x1440) says nothing about the real load.
* Background CPU: which other processes use CPU while the sim runs (SimHub, simmixer…). On the first real
  bench these caused every stutter.
* Pausing processes: suspend chosen background apps for a measured run and always resume them afterwards.

Every function degrades to a harmless default off Windows so the rest of the app stays testable.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

import psutil

IRACING_PREFIX = "iracingsim"
# Never suspend or blame these: the sim itself, Windows, GPU driver and this app
PROTECTED = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe",
    "services.exe", "lsass.exe", "svchost.exe", "dwm.exe", "explorer.exe", "audiodg.exe", "fontdrvhost.exe",
    "memory compression", "nvcontainer.exe", "nvdisplay.container.exe", "presentmon.exe", "conhost.exe",
    "msmpeng.exe", "searchindexer.exe", "taskmgr.exe", "iracingservice.exe", "iracingservice64.exe",
    "iracingui.exe", "iracingoptimizer.exe", "python.exe", "claude.exe",
}
# "iracingoptimizer" as a prefix: a re-downloaded exe runs as "iRacingOptimizer (1).exe"
PROTECTED_PREFIXES = (IRACING_PREFIX, "presentmon", "nvidia", "eos", "easyanticheat", "iracingoptimizer")


# Helper processes other apps start (embedded browsers, consoles). Their CPU belongs to the app that started them, so
# they are never listed or paused on their own: pausing a WebView2 process could freeze this app's own window or a
# part of Windows. Pausing the owning app pauses its helpers with it.
HELPERS = {"msedgewebview2.exe", "conhost.exe", "cefsharp.browsersubprocess.exe", "crashpad_handler.exe"}


def process_table() -> dict[int, tuple[str, int]]:
    """pid -> (name, parent pid) for every process, from one scan."""
    out = {}
    for p in psutil.process_iter(["name", "ppid"]):
        out[p.pid] = (p.info["name"] or "", p.info["ppid"] or 0)
    return out


def family_in(table: dict[int, tuple[str, int]], pid: int) -> set[int]:
    """pid, its ancestors and all its descendants, from a process table."""
    fam = {pid}
    cur, hops = pid, 0
    while cur in table and hops < 64:  # ancestors
        cur = table[cur][1]
        if not cur or cur in fam:
            break
        fam.add(cur)
        hops += 1
    kids: dict[int, list[int]] = {}
    for c, (_, pp) in table.items():
        kids.setdefault(pp, []).append(c)
    todo = [pid]
    while todo:  # descendants
        for c in kids.get(todo.pop(), []):
            if c not in fam:
                fam.add(c)
                todo.append(c)
    return fam


def descendants_in(table: dict[int, tuple[str, int]], pid: int) -> set[int]:
    kids: dict[int, list[int]] = {}
    for c, (_, pp) in table.items():
        kids.setdefault(pp, []).append(c)
    out, todo = set(), [pid]
    while todo:
        for c in kids.get(todo.pop(), []):
            if c not in out and c != pid:
                out.add(c)
                todo.append(c)
    return out


def owner_in(table: dict[int, tuple[str, int]], pid: int) -> int | None:
    """For a helper process, the nearest ancestor that isn't a helper (the app it works for)."""
    cur, hops = pid, 0
    while cur in table and hops < 16:
        name, pp = table[cur]
        if name.lower() not in HELPERS:
            return cur
        if not pp or pp == cur:
            return None
        cur, hops = pp, hops + 1
    return None


def own_family(table: dict[int, tuple[str, int]] | None = None) -> set[int]:
    """This app's pids: itself, what launched it (the one-file bootloader) and everything it started (WebView2,
    PresentMon). Never blamed, never paused, whatever the exe is called."""
    try:
        return family_in(table if table is not None else process_table(), os.getpid())
    except psutil.Error:
        return {os.getpid()}


def is_windows() -> bool:
    return sys.platform == "win32"


def is_protected(name: str) -> bool:
    n = (name or "").lower()
    return n in PROTECTED or n.startswith(PROTECTED_PREFIXES)


# ---------------------------------------------------------------------------- elevation

def self_elevated() -> bool:
    if not is_windows():
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def find_iracing() -> psutil.Process | None:
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower().startswith(IRACING_PREFIX):
            return p
    return None


def process_elevated(pid: int) -> bool | None:
    """True if the process runs elevated, None if unknown. A non-elevated caller can't open an elevated
    process's token, so 'access denied' there means elevated."""
    if not is_windows():
        return None
    import ctypes
    from ctypes import wintypes
    k32, adv = ctypes.windll.kernel32, ctypes.windll.advapi32
    PROCESS_QUERY_LIMITED_INFORMATION, TOKEN_QUERY, TokenElevation = 0x1000, 0x0008, 20
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        tok = wintypes.HANDLE()
        if not adv.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
            return True if ctypes.GetLastError() == 5 else None  # 5 = ERROR_ACCESS_DENIED
        try:
            elev = wintypes.DWORD()
            size = wintypes.DWORD()
            if adv.GetTokenInformation(tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(size)):
                return bool(elev.value)
            return None
        finally:
            k32.CloseHandle(tok)
    finally:
        k32.CloseHandle(h)


def elevation_mismatch() -> str | None:
    """A plain-English problem description when iRacing is elevated and this app is not, else None."""
    p = find_iracing()
    if not p or self_elevated():
        return None
    if process_elevated(p.pid):
        return ("iRacing is running as administrator, but this app is not. Windows blocks a normal app from "
                "sending commands to an administrator app, so the bench can't move the replay.\n\n"
                "Click 'Restart as administrator', or untick 'Run this program as an administrator' on "
                "iRacingUI.exe (Properties > Compatibility) and restart iRacing.")
    return None


def child_env(base: dict | None = None) -> dict:
    """Environment for starting another copy of this exe.

    A PyInstaller one-file exe unpacks itself to a temp _MEI folder and tells its own child processes about it
    through _PYI*/_MEIPASS2 variables. A new copy that inherits them reuses this copy's folder, which is deleted
    when this copy exits: tools/PresentMon.exe vanished after "Update and restart". Strip them and ask the
    bootloader for a fresh start (PyInstaller 6.9+)."""
    env = {k: v for k, v in (base if base is not None else os.environ).items()
           if not (k.upper().startswith("_PYI") or k.upper() == "_MEIPASS2")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def prepare_env_for_shell_launch() -> None:
    """ShellExecute (used for "run as administrator") passes our own environment on, so clean it in place.
    Only call this right before this copy hands over to a new one."""
    clean = child_env()
    for k in list(os.environ):
        if k not in clean:
            del os.environ[k]
    os.environ.update(clean)


def run_elevated(exe, args: list[str] | None = None) -> bool:
    """Starts exe through the UAC prompt with a clean environment. Returns whether it was launched."""
    if not is_windows():
        return False
    import ctypes
    import subprocess
    prepare_env_for_shell_launch()
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", str(exe), subprocess.list2cmdline(args or []),
                                             os.path.dirname(str(exe)) or None, 1)
    return rc > 32


def relaunch_as_admin(args: list[str] | None = None) -> bool:
    """Starts a new elevated copy of this app (UAC prompt). Returns whether it was launched."""
    if not is_windows():
        return False
    import ctypes
    import subprocess
    prepare_env_for_shell_launch()
    exe = sys.executable
    params = subprocess.list2cmdline(args or []) if getattr(sys, "frozen", False) else \
        subprocess.list2cmdline([os.path.abspath(sys.argv[0]), *(args or [])])
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return rc > 32


# ---------------------------------------------------------------------------- render surface

def monitors() -> list[dict]:
    """All monitors: position, size, refresh rate, primary flag."""
    if not is_windows():
        return []
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    out: list[dict] = []

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    class DEVMODEW(ctypes.Structure):
        _fields_ = [("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
                    ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
                    ("dmFields", wintypes.DWORD), ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
                    ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
                    ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                    ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
                    ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
                    ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
                    ("dmDisplayFrequency", wintypes.DWORD)]

    MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                         ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, _hdc, _rc, _lp):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            dm = DEVMODEW()
            dm.dmSize = ctypes.sizeof(dm)
            hz = dm.dmDisplayFrequency if u32.EnumDisplaySettingsW(mi.szDevice, -1, ctypes.byref(dm)) else None
            out.append({"device": mi.szDevice, "left": r.left, "top": r.top, "width": r.right - r.left,
                        "height": r.bottom - r.top, "refresh": hz, "primary": bool(mi.dwFlags & 1)})
        return True

    u32.EnumDisplayMonitors(None, None, MonitorEnumProc(cb), 0)
    return out


def window_rect(pid: int) -> dict | None:
    """Largest visible top-level window of a process: {left, top, width, height}."""
    if not is_windows():
        return None
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    best: list[dict] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lp):
        wpid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and u32.IsWindowVisible(hwnd):
            r = wintypes.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(r)):
                best.append({"left": r.left, "top": r.top, "width": r.right - r.left, "height": r.bottom - r.top})
        return True

    u32.EnumWindows(EnumWindowsProc(cb), 0)
    return max(best, key=lambda w: w["width"] * w["height"]) if best else None


def covered_monitors(win: dict, mons: list[dict]) -> list[dict]:
    """Monitors the window overlaps by at least half of the monitor's area."""
    out = []
    for m in mons:
        w = min(win["left"] + win["width"], m["left"] + m["width"]) - max(win["left"], m["left"])
        h = min(win["top"] + win["height"], m["top"] + m["height"]) - max(win["top"], m["top"])
        if w > 0 and h > 0 and w * h >= 0.5 * m["width"] * m["height"]:
            out.append(m)
    return out


def describe_surface(win: dict | None, mons: list[dict]) -> dict:
    """What iRacing actually renders to, in a form the report can explain."""
    if not win:
        return {"available": False}
    cov = covered_monitors(win, mons)
    refresh = sorted({m["refresh"] for m in cov if m.get("refresh")})
    surround = len(cov) == 1 and win["width"] >= 2.5 * win["height"]  # one very wide "monitor" = Surround
    info = {"available": True, "width": win["width"], "height": win["height"], "monitors": len(cov),
            "refresh": refresh, "megapixels": round(win["width"] * win["height"] / 1e6, 1),
            "surround": surround}
    if len(cov) > 1:
        info["note"] = (f"iRacing renders one {win['width']}x{win['height']} window across {len(cov)} separate "
                        "monitors (not NVIDIA Surround). G-Sync often can't engage on a window spanning several "
                        "displays; the G-Sync test shows whether it does on this PC.")
    return info


def render_surface() -> dict:
    p = find_iracing()
    if not p:
        return {"available": False}
    return describe_surface(window_rect(p.pid), monitors())


# ---------------------------------------------------------------------------- background CPU

class BackgroundSampler:
    """Samples per-process CPU in a thread. Results are in cores (1.0 = one full logical CPU)."""

    def __init__(self, interval_s: float = 1.0):
        self.interval_s = interval_s
        self.samples: list[dict] = []  # {"t": .., "procs": {name: cores}}
        self._stop = threading.Event()
        self._t: threading.Thread | None = None
        self._procs: dict[int, psutil.Process] = {}

    def _tick(self) -> dict[str, float]:
        seen: dict[str, float] = {}
        procs = list(psutil.process_iter(["name", "ppid"]))  # one scan per tick
        table = {p.pid: (p.info["name"] or "", p.info["ppid"] or 0) for p in procs}
        mine = own_family(table)
        for p in procs:
            if p.pid in mine:
                continue
            if p.pid not in self._procs:
                self._procs[p.pid] = p
                try:
                    p.cpu_percent(None)  # first call primes the counter
                except psutil.Error:
                    pass
                continue
            try:
                c = self._procs[p.pid].cpu_percent(None) / 100
            except psutil.Error:
                continue
            if c <= 0.005:
                continue
            pid = p.pid
            if (p.info["name"] or "").lower() in HELPERS:  # count it under the app that started it
                owner = owner_in(table, pid)
                if owner is None or owner in mine:
                    continue
                pid = owner
            name = table[pid][0] or str(pid)
            if not name.lower().startswith(IRACING_PREFIX) and name.lower() != "system idle process":
                seen[name] = seen.get(name, 0) + c
        return seen

    @staticmethod
    def _sys() -> dict:
        """Whole-PC CPU, plus DPC and interrupt time (Windows): high values point at a driver, not an app."""
        x = psutil.cpu_times_percent(interval=None)
        return {"cpu_pct": round(100 - x.idle, 1), "dpc_pct": getattr(x, "dpc", None),
                "interrupt_pct": getattr(x, "interrupt", None)}

    def _loop(self):
        self._tick()
        self._sys()  # primes the counters
        while not self._stop.wait(self.interval_s):
            try:
                self.samples.append({"t": time.time(), "procs": self._tick(), "sys": self._sys()})
            except Exception:
                pass

    def start(self):
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def stop(self):
        self._stop.set()
        if self._t:
            self._t.join(timeout=3)


def summarize_background(samples: list[dict], t0: float | None = None, t1: float | None = None,
                         top: int = 8) -> list[dict]:
    """Average CPU (cores) per process name over a time window, highest first."""
    s = [x for x in samples if (t0 is None or x["t"] >= t0) and (t1 is None or x["t"] < t1)]
    if not s:
        return []
    tot: dict[str, float] = {}
    peak: dict[str, float] = {}
    for x in s:
        for n, c in x["procs"].items():
            tot[n] = tot.get(n, 0) + c
            peak[n] = max(peak.get(n, 0), c)
    rows = [{"name": n, "avg_cores": v / len(s), "peak_cores": peak[n], "protected": is_protected(n)}
            for n, v in tot.items()]
    return sorted(rows, key=lambda r: -r["avg_cores"])[:top]


def system_load(samples: list[dict], t0: float | None = None, t1: float | None = None) -> dict:
    """Median whole-PC DPC and interrupt time (% of CPU) over a window. High values point at a driver."""
    s = [x.get("sys") or {} for x in samples if (t0 is None or x["t"] >= t0) and (t1 is None or x["t"] < t1)]
    out = {}
    for k in ("dpc_pct", "interrupt_pct", "cpu_pct"):
        v = sorted(x[k] for x in s if x.get(k) is not None)
        out[k] = v[len(v) // 2] if v else None
    return out


def suspects(rows: list[dict], min_avg_cores: float = 0.05) -> list[str]:
    """Background apps worth testing with an A/B pause: busy and not part of Windows, the GPU driver or iRacing."""
    return [r["name"] for r in rows if not r["protected"] and r["name"].lower() not in HELPERS
            and r["avg_cores"] >= min_avg_cores]


# ---------------------------------------------------------------------------- pausing processes

PAUSED_STATE = "paused_processes.json"


class ProcessPauser:
    """Suspends processes by name and always resumes them. A state file records what is paused, so a crash
    can be recovered with resume_leftovers() on the next start."""

    def __init__(self, state_dir: Path):
        self.state = Path(state_dir) / PAUSED_STATE
        self.paused: list[int] = []

    def _save(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"pids": self.paused}), encoding="utf-8")

    def pause(self, names: list[str]) -> list[str]:
        """Pauses the named apps and their helper processes. Returns the names actually paused (skips protected and
        inaccessible ones, and never touches this app's own processes)."""
        want = {n.lower() for n in names if not is_protected(n) and n.lower() not in HELPERS}
        table = process_table()
        never = own_family(table)  # never freeze this app, what launched it or its window
        targets: list[tuple[int, str]] = []
        for pid, (n, _) in table.items():
            if n.lower() in want and pid not in never:
                targets.append((pid, n))
                targets += [(c, table[c][0]) for c in descendants_in(table, pid)
                            if c not in never and not is_protected(table[c][0])]
        done = []
        for pid, n in dict(targets).items():
            if pid in self.paused:
                continue
            try:
                psutil.Process(pid).suspend()
                self.paused.append(pid)
                if n.lower() in want:
                    done.append(n)
                self._save()
            except psutil.Error:
                pass
        return sorted(set(done))

    def resume(self) -> None:
        for pid in self.paused:
            try:
                psutil.Process(pid).resume()
            except psutil.Error:
                pass
        self.paused = []
        try:
            self.state.unlink()
        except OSError:
            pass


def resume_leftovers(state_dir: Path) -> int:
    """Resumes anything a crashed run left suspended. Returns how many processes were resumed."""
    st = Path(state_dir) / PAUSED_STATE
    if not st.is_file():
        return 0
    n = 0
    try:
        for pid in json.loads(st.read_text(encoding="utf-8")).get("pids", []):
            try:
                psutil.Process(int(pid)).resume()
                n += 1
            except (psutil.Error, ValueError):
                pass
    finally:
        try:
            st.unlink()
        except OSError:
            pass
    return n


def stop_child_tools(names: tuple[str, ...] = ("presentmon",)) -> int:
    """Ends helper programs this app started that are still running (PresentMon). Returns how many."""
    import psutil
    n = 0
    try:
        kids = psutil.Process().children(recursive=True)
    except Exception:
        return 0
    for p in kids:
        try:
            if (p.name() or "").lower().startswith(names):
                p.terminate()
                n += 1
        except Exception:
            pass
    try:
        psutil.wait_procs(kids, timeout=3)
    except Exception:
        pass
    return n


def clean_old_temp_folders(temp: str | None = None, current: str | None = None) -> int:
    """Deletes temp _MEI folders an earlier copy of this app couldn't remove when it closed. Only folders that hold
    this app's own files, never the running copy's. A folder still in use can't be renamed on Windows, so it is
    renamed first and only deleted when that works. Returns how many were deleted."""
    import shutil
    import tempfile
    temp_dir = Path(temp or tempfile.gettempdir())
    current = os.path.normcase(os.path.abspath(current or getattr(sys, "_MEIPASS", "") or "~none~"))
    n = 0
    try:
        folders = [d for d in temp_dir.glob("_MEI*") if d.is_dir()]
    except OSError:
        return 0
    for d in folders:
        if os.path.normcase(os.path.abspath(d)) == current:
            continue
        if not (d / "iroptimizer" / "webui" / "index.html").is_file():
            continue   # another program's folder
        try:
            gone = d.with_name(d.name + "_old")
            os.rename(d, gone)
        except OSError:
            continue   # in use by a running copy
        shutil.rmtree(gone, ignore_errors=True)
        n += 1
    return n
