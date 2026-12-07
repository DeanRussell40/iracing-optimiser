"""Windows settings a test may switch and must always put back: a per-user registry value (Game Mode) and a value
of a power plan (core parking). Same rules as iniswitch and nvdrs: originals go to a journal on disk before the first
change, every write is read back, and the next start puts back whatever a crash left changed.

Keys: ("reg", "HKCU" | "HKLM", path, name) -> DWORD (None = value absent); ("pcfg", scheme guid, subgroup, setting) -> int (AC).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Callable

STATE = "win_restore.json"

GAME_MODE = ("reg", "HKCU", r"Software\Microsoft\GameBar", "AutoGameModeEnabled")
SUB_PROCESSOR = "54533251-82be-4824-96c1-47b60b740d00"
CPMINCORES = "0cc5b647-c1df-4637-891a-dec35c318583"   # Processor performance core parking min cores (%)


def _hive(h: str):
    import winreg
    return winreg.HKEY_LOCAL_MACHINE if h == "HKLM" else winreg.HKEY_CURRENT_USER


def _reg_get(path: str, name: str, hive: str = "HKCU"):
    import winreg
    try:
        with winreg.OpenKey(_hive(hive), path) as k:
            return int(winreg.QueryValueEx(k, name)[0])
    except OSError:
        return None


def _reg_set(path: str, name: str, value, hive: str = "HKCU"):
    import winreg
    if value is None:  # nothing to delete if the key isn't there: don't create it
        try:
            k = winreg.OpenKey(_hive(hive), path, 0, winreg.KEY_SET_VALUE)
        except OSError:
            return
    else:
        k = winreg.CreateKey(_hive(hive), path)
    with k:
        if value is None:
            try:
                winreg.DeleteValue(k, name)
            except OSError:
                pass
        else:
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(value))


class Backend:
    """The real Windows calls. Tests pass a fake with the same four methods."""

    def __init__(self, powercfg: Callable | None = None):
        if powercfg is None:
            from .powerplan import _powercfg as powercfg
        self.powercfg = powercfg

    def get(self, key):
        if key[0] == "reg":
            if sys.platform != "win32":
                raise OSError("Windows only.")
            return _reg_get(key[2], key[3], key[1])
        out = self.powercfg("/query", key[1], key[2], key[3])
        m = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", out)
        if not m:
            raise OSError("powercfg didn't report the value.")
        return int(m.group(1), 16)

    def set(self, key, value):
        if key[0] == "reg":
            if sys.platform != "win32":
                raise OSError("Windows only.")
            _reg_set(key[2], key[3], value, key[1])
            return
        self.powercfg("/setacvalueindex", key[1], key[2], key[3], str(int(value)))
        self.powercfg("/setactive", key[1])


def _k(key) -> str:
    return "|".join(key)


class WinSwitch:
    def __init__(self, state_dir: Path, backend=None):
        self.journal = Path(state_dir) / STATE
        self.b = backend or Backend()

    def _load(self) -> dict:
        try:
            return json.loads(self.journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def set(self, values: dict) -> None:
        """Writes, then reads back. On any failure the touched values are put back and the error re-raised."""
        j = self._load()
        for key in values:
            if _k(key) not in j:
                j[_k(key)] = self.b.get(key)
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        self.journal.write_text(json.dumps(j), encoding="utf-8")
        try:
            for key, v in values.items():
                self.b.set(key, v)
                got = self.b.get(key)
                if got != v:
                    raise OSError(f"{key[-1]} reads back as {got} after writing {v}.")
        except Exception:
            self.restore()
            raise

    def restore(self) -> bool:
        j = self._load()
        if not j:
            return False
        left = {}
        for k, v in j.items():
            key = tuple(k.split("|"))
            try:
                self.b.set(key, v)
                if self.b.get(key) != v:
                    left[k] = v
            except Exception:
                left[k] = v
        if left:
            self.journal.write_text(json.dumps(left), encoding="utf-8")
        else:
            self.journal.unlink(missing_ok=True)
        return True

    def keep(self, values: dict) -> None:
        """Makes these changes permanent: written, and dropped from the journal so no restore undoes them."""
        for key, v in values.items():
            self.b.set(key, v)
        j = self._load()
        for key in values:
            j.pop(_k(key), None)
        if j:
            self.journal.write_text(json.dumps(j), encoding="utf-8")
        else:
            self.journal.unlink(missing_ok=True)


def restore_leftover(state_dir: Path, backend=None) -> bool:
    try:
        if not (Path(state_dir) / STATE).is_file():
            return False
        return WinSwitch(state_dir, backend).restore()
    except Exception:
        return False
