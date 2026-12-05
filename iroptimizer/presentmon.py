"""Integración con PresentMon (Intel, licencia MIT) para medir frametimes reales.

El SDK de iRacing da FrameRate como media de 1 s: no ve microtirones. PresentMon registra cada frame
(tiempo entre frames, CPU ocupada, GPU ocupada), así que da 1 % / 0,1 % lows reales y dice frame a
frame si limita la CPU o la GPU.

Permisos: PresentMon usa ETW de Windows y necesita que el usuario sea administrador o pertenezca al
grupo "Performance Log Users" (SID S-1-5-32-559; en Windows en español: "Usuarios del registro de
rendimiento"). La app NO se eleva a sí misma: si hace falta, ofrece añadir tu usuario a ese grupo
una sola vez (pide confirmación de Windows/UAC) y después funciona sin administrador.
"""
from __future__ import annotations

from .i18n import _

import csv
import gzip
import math
import os
import re
from typing import Callable
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from .safety import system_exe

PROCESS_NAMES = ("iRacingSim64DX11.exe", "iRacingSim64DX12.exe")
SESSION = "iRacingOptimizer"
PERF_LOG_USERS_SID = "S-1-5-32-559"

# Alias de columnas entre versiones de PresentMon (1.x, 2.x y actual)
COL_FRAMETIME = ("MsBetweenPresents", "FrameTime", "MsBetweenAppStart", "msBetweenPresents")
COL_CPU = ("MsCPUBusy", "CPUBusy")
COL_GPU = ("MsGPUBusy", "GPUBusy")
COL_TIME_DATE = ("CPUStartDateTime",)
COL_TIME_S = ("TimeInSeconds", "CPUStartTimeInSeconds", "CPUStartTime")
COL_TIME_MS = ("CPUStartTimeInMs",)
COL_APP = ("Application", "ProcessName")

# Tope de frames leídos: ~7 h a 240 fps. Evita agotar la memoria con un .gz recibido manipulado.
MAX_FRAMES = 6_000_000


def cache_dir() -> Path:
    """A stable copy of the bundled PresentMon, outside the exe's temp folder (not in Documents: OneDrive)."""
    root = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(root) / "iRacingOptimizer" / "tools"


def _bundled_dirs() -> list[Path]:
    dirs = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        dirs.append(Path(base) / "tools")
    dirs.append(Path(__file__).resolve().parent.parent / "tools")
    return dirs


def _resource_dirs() -> list[Path]:
    # The stable copy first: a PresentMon started from the exe's temp folder keeps that folder locked, so Windows
    # can't delete it when the app closes ("Failed to remove temporary directory").
    return [cache_dir(), *_bundled_dirs()]


def ensure_cached() -> Path | None:
    """Copies the bundled PresentMon to cache_dir() when the copy is missing or a different size (new build)."""
    import shutil
    for d in _bundled_dirs():
        src = sorted(d.glob("PresentMon*.exe")) if d.is_dir() else []
        if src:
            dst = cache_dir() / "PresentMon.exe"
            if not dst.is_file() or dst.stat().st_size != src[-1].stat().st_size:
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_suffix(".tmp")
                shutil.copy2(src[-1], tmp)
                os.replace(tmp, dst)
            return dst
    return None


def find_exe(extra_dirs: list[Path] | None = None) -> Path | None:
    """PresentMon incluido en el .exe, en ./tools o en Documentos\\iRacingOptimizer\\tools."""
    for d in [*(extra_dirs or []), *_resource_dirs()]:
        if d and d.is_dir():
            cands = sorted(d.glob("PresentMon*.exe"))
            if cands:
                return cands[-1]
    return None


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def in_perf_log_users() -> bool | None:
    """¿El token actual pertenece al grupo? (requiere cerrar sesión tras añadirse)."""
    if sys.platform != "win32":
        return None
    exe = system_exe("whoami.exe")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "/groups"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return PERF_LOG_USERS_SID in out
    except Exception:
        return None


def can_capture() -> bool:
    return is_admin() or bool(in_perf_log_users())


def request_group_membership(remove: bool = False) -> bool:
    """Lanza (con UAC) un PowerShell que añade —o quita, con remove=True— el usuario actual del grupo.
    Devuelve si se lanzó."""
    if sys.platform != "win32":
        return False
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    member = f"{domain}\\{user}" if domain else user
    if not re.fullmatch(r"[\w .\-$\\]{1,120}", member, flags=re.UNICODE):
        raise ValueError(_("Nombre de usuario no válido para añadir al grupo."))
    ps = system_exe(r"WindowsPowerShell\v1.0\powershell.exe")
    if not ps:
        return False
    verb = "Remove-LocalGroupMember" if remove else "Add-LocalGroupMember"
    cmd = f"{verb} -SID '{PERF_LOG_USERS_SID}' -Member '{member}' -ErrorAction Stop"
    import ctypes
    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", ps, f'-NoProfile -Command "{cmd}"', None, 0)
    return rc > 32


class Capture:
    """Proceso de PresentMon capturando iRacing a un CSV."""
    _n = 0

    def __init__(self, exe: Path, out_csv: Path, session_name: str | None = None):
        self.exe = Path(exe)
        self.out_csv = Path(out_csv)
        self.proc: subprocess.Popen | None = None
        self.error: str | None = None
        self.started_at: float | None = None
        # A unique trace-session name per capture: a session left behind by a crashed or elevated run can't
        # block the next one (Windows error 4201 on the first real bench).
        Capture._n += 1  # several recorders in one test (one per sim process) need different session names
        self.session = session_name or f"{SESSION}_{os.getpid()}_{int(time.time())}_{Capture._n}"

    def _terminate(self, name: str) -> None:
        try:
            subprocess.run([str(self.exe), "--terminate_existing_session", "--session_name", name],
                           capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass

    def start(self, wait_s: float = 2.5) -> bool:
        self._terminate(SESSION)  # clear a stale session from older versions, which all used the fixed name
        args = [str(self.exe)]
        for n in PROCESS_NAMES:
            args += ["--process_name", n]
        args += ["--output_file", str(self.out_csv), "--session_name", self.session, "--stop_existing_session",
                 "--no_console_stats", "--date_time"]
        # No --terminate_on_proc_exit: graphics tests close and reopen iRacing, and the capture has to carry on into
        # the new sim process (PresentMon follows the process name). It is stopped through its session instead.
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     creationflags=flags)
        self.started_at = time.time()
        t_end = time.time() + wait_s
        while time.time() < t_end:
            if self.proc.poll() is not None:
                out = (self.proc.stdout.read() if self.proc.stdout else "") or ""
                low = out.lower()
                if "4201" in low or "already exists" in low:
                    self.error = ("a PresentMon trace session from an earlier run is still active. Restart the PC, "
                                  "or run 'logman stop iRacingOptimizer -ets' in an administrator Command Prompt")
                elif "1450" in low:
                    self.error = ("Windows has no free trace sessions left (error 1450), usually because recorders "
                                  "from earlier runs are still open. Close and reopen the app, which clears them; "
                                  "if it happens again, restart the PC")
                elif "denied" in low:
                    self.error = "permiso"
                else:
                    self.error = out.strip()[-300:]
                return False
            time.sleep(0.2)
        return True

    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def size(self) -> int:
        try:
            return self.out_csv.stat().st_size
        except OSError:
            return 0

    def stop(self, timeout_s: float = 8.0) -> None:
        if not self.proc:
            return
        if self.proc.poll() is None:
            # Parar la sesión ETW hace que PresentMon termine limpio y vuelque el CSV
            self._terminate(self.session)
            try:
                self.proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()


# ---------------------------------------------------------------------------- lectura y análisis

def _col(fields, names):
    return next((c for c in names if c in fields), None)


def _parse_dt(s: str) -> float | None:
    m = re.match(r"(\d+)-(\d+)-(\d+) (\d+):(\d+):(\d+)\.(\d+)", s.strip())
    if not m:
        return None
    y, mo, d, h, mi, se, frac = m.groups()
    base = datetime(int(y), int(mo), int(d), int(h), int(mi), int(se)).timestamp()
    return base + int(frac) / (10 ** len(frac))


def _fnum(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _open_text(path: Path, mode: str = "r"):
    """Abre un CSV de PresentMon, comprimido (.gz) o no."""
    path = Path(path)
    if path.suffix == ".gz":
        return gzip.open(path, mode + "t", newline="", encoding="utf-8", errors="replace")
    return open(path, mode, newline="", encoding="utf-8", errors="replace")


def compact(path: str | Path) -> Path:
    """Reduce el CSV de PresentMon a lo que usa el análisis y lo comprime.

    PresentMon escribe ~25 columnas por frame (~80 MB en 50 min); el análisis solo usa la hora, el frametime y
    CPU/GPU ocupadas de iRacing. Se copian esos valores tal cual (sin redondear) a «<nombre>.gz» y se borra el
    original. Si algo falla, el original se queda como estaba y se devuelve su ruta.
    """
    src = Path(path)
    if src.suffix == ".gz" or not src.is_file():
        return src
    dst = src.with_name(src.name + ".gz")
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        with _open_text(src) as fi:
            rd = csv.DictReader(fi)
            fields = rd.fieldnames or []
            c_ft = _col(fields, COL_FRAMETIME)
            if not c_ft:
                return src
            c_time = _col(fields, COL_TIME_DATE) or _col(fields, COL_TIME_S) or _col(fields, COL_TIME_MS)
            c_cpu, c_gpu, c_app = _col(fields, COL_CPU), _col(fields, COL_GPU), _col(fields, COL_APP)
            cols = [c for c in (c_time, c_ft, c_cpu, c_gpu) if c]
            with gzip.open(tmp, "wt", newline="", encoding="utf-8", compresslevel=6) as fo:
                w = csv.writer(fo)
                w.writerow(cols)
                for r in rd:
                    if c_app and not (r.get(c_app) or "").lower().startswith("iracingsim"):
                        continue
                    w.writerow([r.get(c) or "" for c in cols])
        os.replace(tmp, dst)
    except (OSError, csv.Error, EOFError):
        try:
            tmp.unlink()
        except OSError:
            pass
        return src
    try:
        src.unlink()
    except OSError:
        pass  # queda el original además del comprimido; se usa el comprimido
    return dst


def find_file(path: str | Path) -> Path | None:
    """El CSV de PresentMon indicado o su variante comprimida/sin comprimir, si existe."""
    p = Path(path)
    alt = p.with_name(p.name[:-3]) if p.suffix == ".gz" else p.with_name(p.name + ".gz")
    return next((c for c in (p, alt) if c.is_file()), None)


def load_frames(path: str | Path, t0: float | None = None) -> list[tuple]:
    """Devuelve [(t_abs_o_rel, frametime_ms, cpu_busy_ms|None, gpu_busy_ms|None)] de iRacing."""
    frames = []
    with _open_text(path) as f:
        rd = csv.DictReader(f)
        fields = rd.fieldnames or []
        c_ft = _col(fields, COL_FRAMETIME)
        if not c_ft:
            raise ValueError(_("No encuentro la columna de frametime en el CSV de PresentMon"))
        c_cpu, c_gpu = _col(fields, COL_CPU), _col(fields, COL_GPU)
        c_dt, c_s, c_ms = _col(fields, COL_TIME_DATE), _col(fields, COL_TIME_S), _col(fields, COL_TIME_MS)
        c_app = _col(fields, COL_APP)
        for r in rd:
            if c_app and not (r.get(c_app) or "").lower().startswith("iracingsim"):
                continue
            ft = _fnum(r.get(c_ft))
            if not ft or ft <= 0 or ft > 5000:
                continue
            if c_dt:
                t = _parse_dt(r.get(c_dt) or "")
            elif c_s:
                t = _fnum(r.get(c_s))
                t = (t0 + t) if (t is not None and t0) else t
            elif c_ms:
                t = _fnum(r.get(c_ms))
                t = (t0 + t / 1000) if (t is not None and t0) else (t / 1000 if t is not None else None)
            else:
                t = None
            frames.append((t, ft, _fnum(r.get(c_cpu)) if c_cpu else None, _fnum(r.get(c_gpu)) if c_gpu else None))
            if len(frames) > MAX_FRAMES:
                raise ValueError(_("El registro de PresentMon es demasiado grande."))
    return align_clock(frames, t0)


def align_clock(frames: list[tuple], t0: float | None) -> list[tuple]:
    """Corrige un desfase horario entero en las marcas de PresentMon.

    En real (nov-2026, Windows 11, horario de invierno) PresentMon escribió la hora con +1 h respecto al reloj
    del sistema, y ningún frame coincidía con la telemetría. Si el primer frame dista de la hora de arranque de
    la captura (t0) un múltiplo de 15 min (± 2 min), se resta ese desfase.
    """
    if not t0 or not frames or frames[0][0] is None:
        return frames
    d = frames[0][0] - t0
    if abs(d) <= 120:
        return frames
    off = round(d / 900) * 900
    if off and abs(d - off) <= 120 and abs(off) <= 14 * 3600:
        return [(None if t is None else t - off, *rest) for t, *rest in frames]
    return frames


def _pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * p / 100
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] if lo == hi else sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def analyze(frames: list[tuple], telemetry: list[dict] | None = None, cap: float | None = None) -> dict:
    """Estadísticas de frametime, tirones reales y quién limita frame a frame.

    Si hay telemetría (filas del monitor con 't' absoluto), solo se usan los frames en pista y cada
    tirón se sitúa en la sesión, minuto y posición de la vuelta.
    """
    tele = sorted((r for r in (telemetry or []) if r.get("t")), key=lambda r: r["t"])
    # Como el resto del informe: si hay carrera (≥ 1 min en pista), las cifras son de la carrera
    race = [r for r in tele if (r.get("session_type") or "").lower() == "race" and r.get("on_track") and not r.get("replay")]
    if len(race) >= 240:
        tele = sorted((r for r in tele if (r.get("session_type") or "").lower() == "race"), key=lambda r: r["t"])
    tt = [r["t"] for r in tele]

    def nearest(t):
        if not tt or t is None:
            return None
        import bisect
        i = bisect.bisect_left(tt, t)
        best = min((j for j in (i - 1, i) if 0 <= j < len(tt)), key=lambda j: abs(tt[j] - t))
        return tele[best] if abs(tt[best] - t) < 2.0 else None

    use = []
    for fr in frames:
        if tele and fr[0] is not None:
            r = nearest(fr[0])
            if not r or not r.get("on_track") or r.get("replay"):
                continue
            use.append((fr, r))
        else:
            use.append((fr, None))
    if len(use) < 100:
        return {}
    fts = [u[0][1] for u in use]
    s = sorted(fts)
    mean = sum(fts) / len(fts)
    p99, p999 = _pct(s, 99), _pct(s, 99.9)

    # tirones: frame > 2× la mediana de los 60 anteriores y al menos 8 ms más largo
    from collections import deque
    from statistics import median
    win: deque = deque(maxlen=60)
    stutters = []
    for (t, ft, cpu, gpu), r in use:
        if len(win) >= 30:
            med = median(win)
            if ft > 2 * med and ft - med > 8:
                if cpu is not None and cpu >= 0.8 * ft:
                    cause = "CPU"
                elif gpu is not None and gpu >= 0.8 * ft:
                    cause = "GPU"
                else:
                    cause = _("espera/sincronización")
                stutters.append({"t": t, "ft": ft, "base": med, "cause": cause, "row": r})
        win.append(ft)
    # agrupar tirones cercanos (< 1 s) en incidentes
    events = []
    for st in stutters:
        if events and st["t"] is not None and events[-1]["t_end"] is not None and st["t"] - events[-1]["t_end"] < 1.0:
            ev = events[-1]
            ev["frames"] += 1
            ev["max_ft"] = max(ev["max_ft"], st["ft"])
            ev["t_end"] = st["t"]
            ev["causes"][st["cause"]] = ev["causes"].get(st["cause"], 0) + 1
        else:
            r = st["row"] or {}
            events.append({"t": st["t"], "t_end": st["t"], "frames": 1, "max_ft": st["ft"], "base": st["base"],
                           "causes": {st["cause"]: 1}, "session_time": r.get("session_time"),
                           "session_type": r.get("session_type"), "lap_pct": r.get("lap_pct"),
                           "cars_near": r.get("cars_near"), "on_pit_road": r.get("on_pit_road")})
    for ev in events:
        ev["cause"] = max(ev["causes"], key=ev["causes"].get)

    # quién limita frame a frame (si PresentMon da CPU/GPU busy)
    # Con tope de FPS, iRacing espera al tope dentro del frame y PresentMon lo cuenta como «CPU ocupada»:
    # los frames que llegan al tope (o más rápidos) se cuentan aparte, no como límite de CPU.
    bound = {"cap": 0, "cpu": 0, "gpu": 0}
    cap_ft = 1000 / cap * 1.05 if cap else None
    n_b = 0
    for (t, ft, cpu, gpu), _row in use:
        if gpu is None or cpu is None:
            continue
        n_b += 1
        if cap_ft and ft <= cap_ft:
            bound["cap"] += 1
        elif gpu >= 0.9 * ft:
            bound["gpu"] += 1
        else:
            bound["cpu"] += 1
    minutes = max(1e-6, sum(fts) / 60000)
    return {
        "frames": len(fts),
        "minutes": minutes,
        "avg_fps": 1000 / mean,
        "low1_fps": 1000 / p99,
        "low01_fps": 1000 / p999,
        "frametime_p99_ms": p99,
        "frametime_max_ms": s[-1],
        "stutters_over_2x": len(stutters),
        "stutters_per_min": len(stutters) / minutes,
        "stutter_events": sorted(events, key=lambda e: -e["max_ft"])[:40],
        "bound_pct": {k: 100 * v / n_b for k, v in bound.items()} if n_b else None,
        "aligned": bool(tele),
    }


# ---------------------------------------------------------------------------- leftovers

_SESSION_RE = re.compile(r"^(" + re.escape(SESSION) + r"_(\d+)_\d+_\d+)\b", re.M)


def stale_sessions(logman_out: str, alive: Callable[[int], bool]) -> list[str]:
    """Names of this app's trace sessions whose app copy (the pid in the name) is no longer running."""
    return [m.group(1) for m in _SESSION_RE.finditer(logman_out or "") if not alive(int(m.group(2)))]


def clean_leftovers(run: Callable | None = None, procs: Callable | None = None) -> dict:
    """Ends recorders an earlier copy of this app left behind: PresentMon processes whose parent app is gone, and
    trace sessions named after an app copy that is no longer running. Windows allows only a few trace sessions, and
    leftovers made PresentMon fail with error 1450 (5 Dec). Returns {"processes": n, "sessions": n}."""
    import psutil
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    run = run or (lambda args: subprocess.run(args, capture_output=True, text=True, timeout=15,  # noqa: S603
                                              creationflags=flags).stdout)  # nosec B603
    me = os.getpid()
    n_proc = 0
    for p in (procs or (lambda: psutil.process_iter(["name", "ppid"])))():
        try:
            if not (p.info.get("name") or "").lower().startswith("presentmon"):
                continue
            ppid = p.info.get("ppid")
            if ppid == me or (ppid and psutil.pid_exists(ppid) and _is_app(ppid)):
                continue   # still owned by a running copy of this app
            p.kill()
            n_proc += 1
        except Exception:
            pass
    n_sess = 0
    logman = system_exe("logman.exe") or "logman"
    try:
        out = run([logman, "query", "-ets"])
    except Exception:
        out = ""
    for name in stale_sessions(out, lambda pid: pid == me or (psutil.pid_exists(pid) and _is_app(pid))):
        try:
            run([logman, "stop", name, "-ets"])
            n_sess += 1
        except Exception:
            pass
    return {"processes": n_proc, "sessions": n_sess}


def _is_app(pid: int) -> bool:
    import psutil
    try:
        return "iracingoptimizer" in (psutil.Process(pid).name() or "").lower()
    except Exception:
        return False
