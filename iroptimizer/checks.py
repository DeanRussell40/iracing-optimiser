"""Read-only checks from the master checklist (4 Dec 2026) that frame-time tests can't see. Nothing is changed.

Every note starts with VERIFIED (the value was read on this PC and a cited source gives the advice) or NOT VERIFIED
(and what would settle it). Monitor menu settings can't be read from Windows, so they are listed for you to check.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Callable

ONEDRIVE_SRC = "iRacing support: 'Disabling OneDrive backups of sim data' (support.iracing.com, article 31000178048)"
STUTTER_SRC = "iRacing support: 'Stutters and how to prevent them' (support.iracing.com, article 31000141916)"
MEMORY_SRC = "iRacing support: 'Manually setting RAM and VRAM allocated to the sim' (article 31000172032)"
DN_SRC = "DisplayNinja review of the Odyssey G6 (G65B)"
MIN_FREE_GB = 30


def _item(area, name, value, level, note):
    return {"area": area, "name": name, "value": value, "level": level, "note": note, "test": None}


def onedrive(docs: Path) -> dict:
    inside = "onedrive" in str(docs).lower()
    return _item("iRacing", "Documents\\iRacing backed up by OneDrive", "Yes" if inside else "No",
                 "warn" if inside else "ok",
                 ("VERIFIED: your Documents folder is inside OneDrive, so iRacing's settings, replays and telemetry "
                  "are synced while the sim writes them. iRacing says this 'consistently causes issues'. Fix: in "
                  "OneDrive settings, Manage backup, turn off Documents (or exclude Documents\\iRacing). Source: "
                  + ONEDRIVE_SRC + ".") if inside else
                 "VERIFIED: Documents isn't in OneDrive. Source: " + ONEDRIVE_SRC + ".")


def free_space(paths: dict[str, Path], usage: Callable = shutil.disk_usage) -> list[dict]:
    out, seen = [], set()
    for label, p in paths.items():
        try:
            anchor = getattr(p, "anchor", "") or str(p)
            if anchor in seen:
                continue
            seen.add(anchor)
            gb = usage(p).free / 1024 ** 3
        except OSError:
            continue
        low = gb < MIN_FREE_GB
        out.append(_item("Windows", f"Free space ({label}, {anchor})", f"{gb:.0f} GB", "warn" if low else "ok",
                         f"VERIFIED: iRacing asks for at least {MIN_FREE_GB} GB free" + (", and this drive has less." if
                                                                                        low else ".")
                         + " Source: " + STUTTER_SRC + "."))
    return out


def screens(displays: list[dict]) -> list[dict]:
    if not displays:
        return [_item("Monitors", "Refresh rate of each screen", None, "info",
                      "NOT VERIFIED: Windows didn't list the screens.")]
    out = []
    for i, d in enumerate(displays, 1):
        r, mx = d.get("refresh"), d.get("refresh_max")
        low = r and mx and r < mx
        out.append(_item("Monitors", f"Screen {i} refresh rate{' (main)' if d.get('primary') else ''}",
                         f"{r} Hz of {mx} Hz", "warn" if low else "ok",
                         ("VERIFIED: this screen runs below its maximum. Three screens at different rates pace frames "
                          "unevenly. Set it to " + f"{mx} Hz in Windows display settings, Advanced display."
                          if low else "VERIFIED: at its maximum.")))
    return out


def sim_memory(app: dict, ram_mb: int | None, vram_mb: int | None) -> list[dict]:
    """app: {section: {key: value}} of app.ini."""
    found = {}
    for sec in (app or {}).values():
        for k, v in (sec or {}).items():
            if k.lower() in ("sysmemtousemb", "vidmemtousemb", "maxworkingsetmb_64bit", "vidmemmb"):
                found[k] = v
    if not found:
        return [_item("iRacing", "Sim RAM and VRAM budget", "Not set in app.ini", "info",
                      "NOT VERIFIED: the keys from iRacing's article weren't found in app.ini, so the sim uses what Auto "
                      "Configure chose. Source: " + MEMORY_SRC + ".")]
    out = []
    for k, v in found.items():
        total = vram_mb if "vid" in k.lower() else ram_mb
        try:
            val = int(float(v))
        except (TypeError, ValueError):
            continue
        low = bool(total) and val < 0.6 * total
        out.append(_item("iRacing", f"Sim memory: {k}", f"{val} MB" + (f" of {total} MB" if total else ""),
                         "warn" if low else "info",
                         ("NOT VERIFIED: well under the roughly 80% of the PC's memory iRacing's article suggests; too low "
                          "gives blurry screens and texture swapping. Which app.ini key the article means isn't certain "
                          "for this build. Source: " + MEMORY_SRC + ".") if low else
                         "NOT VERIFIED: within range of iRacing's 80% guidance. Source: " + MEMORY_SRC + "."))
    return out


REBOOT_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"


def key_exists(path: str) -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path))
        return True
    except OSError:
        return False


def pending_reboot(exists: Callable[[str], bool]) -> dict:
    pend = exists(REBOOT_KEY)
    return _item("Windows", "Windows Update restart pending", "Yes" if pend else "No", "warn" if pend else "ok",
                 "VERIFIED: an update is waiting for a restart; restart before racing so it can't install mid-session. "
                 "Source: " + STUTTER_SRC + "." if pend else
                 "VERIFIED: nothing waiting. iRacing advises against updates during a session. Source: " + STUTTER_SRC + ".")


def driver(gpus: list[dict]) -> dict:
    d = next((g.get("driver") for g in gpus or [] if g.get("vendor") == "nvidia"), None)
    return _item("NVIDIA", "Driver version", d, "info",
                 "VERIFIED: read from the driver. Whether it is the latest is NOT VERIFIED: compare with NVIDIA's "
                 "driver page. iRacing advises a recent Game Ready driver, clean installed. Source: " + STUTTER_SRC + ".")


MONITOR_MANUAL = [
    ("Response time (overdrive)", "Standard on all 3",
     "VERIFIED by review: Faster and Extreme overshoot and leave trails. Source: " + DN_SRC + "."),
    ("VRR Control", "Off on all 3",
     "VERIFIED by review: it adds micro-stutter and input lag. Source: " + DN_SRC + "."),
    ("Local dimming and HDR", "Off on all 3",
     "VERIFIED by review: this panel's HDR and dimming are weak and bloom. Source: " + DN_SRC + "."),
    ("Sharpness, Black Equalizer, picture mode", "Default, and the same on all 3",
     "NOT VERIFIED: sharpening adds halos and shimmer, and mismatched screens look worse; check by eye."),
    ("Eco light sensor", "Off on all 3", "NOT VERIFIED: so brightness can't change mid-race; check by eye."),
]


def monitor_manual() -> list[dict]:
    return [_item("Monitors", n, "Check in each screen's menu", "info", f"Set to: {s}. {note}")
            for n, s, note in MONITOR_MANUAL]


def run(docs: Callable | None = None, displays: Callable | None = None, app: Callable | None = None,
        hw: Callable | None = None, exists: Callable | None = None, usage: Callable = shutil.disk_usage) -> list[dict]:
    from . import config_reader, hardware, sysinfo
    docs = docs or config_reader.documents_dir
    hw_box = {}

    def hwv():
        if "v" not in hw_box:
            hw_box["v"] = (hw or hardware.get_hardware)()
        return hw_box["v"]
    out = []
    for f in (lambda: [onedrive(docs())],
              lambda: free_space({"Documents": docs(),
                                  "iRacing": Path(r"C:\Program Files (x86)\iRacing") if sys.platform == "win32"
                                  else docs()}, usage),
              lambda: screens((displays or sysinfo.displays)()),
              lambda: sim_memory((app or (lambda: (config_reader.snapshot(config_reader.load()) or {}).get("app")))(),
                                 hwv().get("ram_mb"), next((g.get("vram_mb") for g in hwv().get("gpus") or []), None)),
              lambda: [pending_reboot(exists or key_exists)],
              lambda: [driver(hwv().get("gpus"))],
              monitor_manual):
        try:
            out += f()
        except Exception:
            pass
    return out
