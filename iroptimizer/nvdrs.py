"""Writes NVIDIA driver settings (DRS) for the all-layers test, and always puts them back.

Only two places are touched: iRacing's own driver profile (found the same way the audit finds it) and, for the G-SYNC
mode, the global profile. Every original value is written to a journal before the first change, so a crash or a
closed app still gets them back on the next start (restore_leftover). A value that wasn't set before is deleted again,
which returns it to the driver's own default.

Function and setting ids are NVIDIA's public ones: NvAPI_IDs (release 535) and NvApiDriverSettings.h from
github.com/NVIDIA/nvapi. Checked against those files on 4 Dec 2026.
"""
from __future__ import annotations

import ctypes
import json
import sys
import time
from pathlib import Path

# Setting ids (NvApiDriverSettings.h)
VRR_MODE = 0x1194F158                 # "Enable G-SYNC globally": 0 off, 1 full screen only, 2 full screen and windowed
VRR_APP_OVERRIDE = 0x10A879CF         # per app "G-SYNC": 0 allow, 1 force off, 2 disallow, 3 ULMB, 4 fixed refresh
VSYNCMODE = 0x00A879CF                # 0x60925292 app decides, 0x08416747 force off, 0x47814940 force on
FRL_FPS = 0x10835002                  # driver frame limiter, 0 = off
PREFERRED_PSTATE = 0x1057EB71         # 0 adaptive, 1 prefer maximum performance, 5 optimal power (default)
QUALITY_ENHANCEMENTS = 0x00CE2691     # texture filtering quality: 0xFFFFFFF6 high quality, 0 quality (default)
NO_NEG_LODBIAS = 0x0019BB68           # texture filtering negative LOD bias: 1 clamp, 0 allow (default)
ANISO_MODE_SELECTOR = 0x10D2BB16      # 0 the app decides, 1 user defined
ANISO_MODE_LEVEL = 0x101E61A9         # 16 = 16x
VSYNC_FORCE_ON, VSYNC_APP = 0x47814940, 0x60925292
TEXQ_HIGH = 0xFFFFFFF6
THREAD_CONTROL = 0x20C1221E           # "Threaded optimization": 0 auto (default), 1 on, 2 off
AO_MODE = 0x00667329                  # "Ambient Occlusion": 0 off, 1 low, 2 medium, 3 high
FXAA_ENABLE = 0x1074C972              # 0 off, 1 on
AA_MODE_SELECTOR = 0x107EFC5B         # 0 application-controlled, 1 override, 2 enhance the application setting
AA_MODE_METHOD = 0x10D773D2           # the driver's AA level: 0x25 = 8xQ (8x multisampling)
AA_TR_MULTISAMPLE = 0x10FC2D9C        # transparency multisampling: 4 on
AA_TR_SUPERSAMPLE = 0x10D48A85        # transparency supersampling: 0x14 = 2x (Profile Inspector's value list)
MFAA = 0x0098C1AC                     # "Enable sample interleaving (MFAA)": 1 on
PRERENDERLIMIT = 0x007BA09E           # "Maximum pre-rendered frames": 0 app-controlled, 1 = Low Latency Mode On
LOW_LATENCY_MODE = 0x10835000         # "Ultra Low Latency - Enabled": 0 off, 1 on (Profile Inspector CustomSettingNames.xml;
                                     # NOT in NVIDIA's public list). With PRERENDERLIMIT 1 this is the Control Panel's
                                     # "Ultra". 0x0005F543 only records the Control Panel's choice; the driver refused it
                                     # (NVAPI -160) on Dean's PC, 6 Dec.
RBAR_FEATURE = 0x000F00BA             # NOT in NVIDIA's public list: rBAR Feature, 1 = enabled (Profile Inspector)
RBAR_OPTIONS = 0x000F00BB             # NOT in NVIDIA's public list: rBAR Options, 1 (Profile Inspector)
AO_MODE_ACTIVE = 0x00664339           # "NVIDIA Predefined Ambient Occlusion Usage": 1 = the driver supports AO here

NAMES = {VRR_MODE: "G-SYNC mode (global)", VRR_APP_OVERRIDE: "G-SYNC for iRacing", VSYNCMODE: "Vertical sync",
         FRL_FPS: "Max frame rate", PREFERRED_PSTATE: "Power management mode",
         QUALITY_ENHANCEMENTS: "Texture filtering quality", NO_NEG_LODBIAS: "Texture filtering negative LOD bias",
         ANISO_MODE_SELECTOR: "Anisotropic filtering mode", ANISO_MODE_LEVEL: "Anisotropic filtering",
         THREAD_CONTROL: "Threaded optimization", AO_MODE: "Ambient occlusion",
         AO_MODE_ACTIVE: "NVIDIA predefined ambient occlusion usage", FXAA_ENABLE: "FXAA",
         AA_MODE_SELECTOR: "Antialiasing mode", AA_MODE_METHOD: "Antialiasing setting",
         AA_TR_MULTISAMPLE: "Antialiasing transparency multisampling",
         AA_TR_SUPERSAMPLE: "Antialiasing transparency supersampling", MFAA: "MFAA",
         PRERENDERLIMIT: "Maximum pre-rendered frames", LOW_LATENCY_MODE: "Ultra Low Latency", RBAR_FEATURE: "Resizable BAR",
         RBAR_OPTIONS: "Resizable BAR options"}

_IDS = {"Initialize": 0x0150E828, "CreateSession": 0x0694D52E, "LoadSettings": 0x375DBD6B,
        "GetBaseProfile": 0xDA8466A0, "FindApplicationByName": 0xEEE566B2, "FindProfileByName": 0x7E4A9A0B,
        "GetSetting": 0x73BF8338, "SetSetting": 0x577DD202, "DeleteProfileSetting": 0xE4A26362,
        "SaveSettings": 0xFCBC7E14, "DestroySession": 0xDAD9CFF8, "SaveSettingsToFile": 0x2BE25DF8}
NOT_SET = -160  # NVAPI_SETTING_NOT_FOUND
JOURNAL = "nvdrs_restore.json"


class DrsError(RuntimeError):
    pass


def _u32(v):
    return None if v is None else int(v) & 0xFFFFFFFF


class NvApiBackend:
    """The real driver. get(scope, id) -> int | None (None = not set); set(scope, id, value); delete(scope, id);
    save(). scope is "app" (iRacing's profile) or "global"."""

    def __init__(self):
        if sys.platform != "win32":
            raise DrsError("Not on Windows.")
        from .audit import IRACING_EXE, IRACING_PROFILES, _APP_SIZES, _Setting, _wstr
        self._Setting, self._wstr = _Setting, _wstr
        try:
            dll = ctypes.WinDLL("nvapi64.dll")
        except OSError:
            raise DrsError("The NVIDIA driver's NVAPI isn't installed.")
        qi = dll.nvapi_QueryInterface
        qi.restype, qi.argtypes = ctypes.c_void_p, [ctypes.c_uint32]

        def fn(name, *argtypes):
            p = qi(_IDS[name])
            if not p:
                raise DrsError(f"NVAPI has no {name}")
            return ctypes.CFUNCTYPE(ctypes.c_int, *argtypes)(p)
        self._fn = fn
        if fn("Initialize")() != 0:
            raise DrsError("NVAPI didn't start.")
        self.sess = ctypes.c_void_p()
        if fn("CreateSession", ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(self.sess)) != 0:
            raise DrsError("Couldn't open the driver settings.")
        fn("LoadSettings", ctypes.c_void_p)(self.sess)
        self.base = ctypes.c_void_p()
        fn("GetBaseProfile", ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(self.sess, ctypes.byref(self.base))
        self.app = None
        prof = ctypes.c_void_p()
        find = fn("FindApplicationByName", ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
                  ctypes.c_void_p)
        for ver, size in _APP_SIZES.items():
            buf = ctypes.create_string_buffer(32768)
            ctypes.c_uint32.from_buffer(buf).value = size | (ver << 16)
            if find(self.sess, _wstr(IRACING_EXE), ctypes.byref(prof), buf) == 0:
                self.app = prof
                break
        if self.app is None:
            byname = fn("FindProfileByName", ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
            for name in IRACING_PROFILES:
                if byname(self.sess, _wstr(name), ctypes.byref(prof)) == 0:
                    self.app = prof
                    break

    def _prof(self, scope):
        p = self.base if scope == "global" else self.app
        if p is None:
            raise DrsError("iRacing's NVIDIA driver profile wasn't found.")
        return p

    def has_app(self) -> bool:
        return self.app is not None

    def get(self, scope, sid):
        st = self._Setting()
        st.version = ctypes.sizeof(self._Setting) | (1 << 16)
        rc = self._fn("GetSetting", ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                      ctypes.POINTER(self._Setting))(self.sess, self._prof(scope), sid, ctypes.byref(st))
        if rc == NOT_SET:
            return None
        if rc != 0:
            raise DrsError(f"Couldn't read {NAMES.get(sid, hex(sid))} (NVAPI {rc}).")
        cur = int.from_bytes(bytes(st.current[:4]), "little")
        if st.location != 0:  # inherited from the global profile, not set in this one
            return None if scope == "app" else cur
        if st.is_predefined and st.predefined_valid and cur == int.from_bytes(bytes(st.predefined[:4]), "little"):
            return None  # NVIDIA's own value: DeleteProfileSetting puts it back (NVAPI docs)
        return cur

    def read(self, scope, sid):
        """The value in effect (for the report), set here or not."""
        st = self._Setting()
        st.version = ctypes.sizeof(self._Setting) | (1 << 16)
        rc = self._fn("GetSetting", ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                      ctypes.POINTER(self._Setting))(self.sess, self._prof(scope), sid, ctypes.byref(st))
        return int.from_bytes(bytes(st.current[:4]), "little") if rc == 0 else None

    def set(self, scope, sid, value):
        st = self._Setting()
        st.version = ctypes.sizeof(self._Setting) | (1 << 16)
        st.id, st.type = sid, 0  # NVDRS_DWORD_TYPE
        for i, b in enumerate(int(value & 0xFFFFFFFF).to_bytes(4, "little")):
            st.current[i] = b
        rc = self._fn("SetSetting", ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(self._Setting))(
            self.sess, self._prof(scope), ctypes.byref(st))
        if rc != 0:
            raise DrsError(f"Couldn't set {NAMES.get(sid, hex(sid))} (NVAPI {rc}).")

    def delete(self, scope, sid):
        rc = self._fn("DeleteProfileSetting", ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32)(
            self.sess, self._prof(scope), sid)
        if rc not in (0, NOT_SET):
            raise DrsError(f"Couldn't reset {NAMES.get(sid, hex(sid))} (NVAPI {rc}).")

    def save(self):
        rc = self._fn("SaveSettings", ctypes.c_void_p)(self.sess)
        if rc != 0:
            raise DrsError(f"The NVIDIA driver didn't save the settings (NVAPI {rc}).")

    def export(self, path):
        """The whole driver settings store, in NVIDIA's own file format (what Profile Inspector exports)."""
        rc = self._fn("SaveSettingsToFile", ctypes.c_void_p, ctypes.c_void_p)(self.sess, self._wstr(str(path)))
        if rc != 0:
            raise DrsError(f"Couldn't back up the NVIDIA settings (NVAPI {rc}).")

    def close(self):
        try:
            self._fn("DestroySession", ctypes.c_void_p)(self.sess)
        except Exception:
            pass


class DrsSwitch:
    """set({(scope, id): value}) from the original values; restore() puts every original back; keep(keys) makes
    those changes permanent (dropped from the journal). The journal survives a crash."""

    def __init__(self, state_dir: Path, backend_factory=NvApiBackend):
        self.journal = Path(state_dir) / JOURNAL
        self._factory = backend_factory

    def _load(self) -> dict:
        try:
            return json.loads(self.journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_journal(self, j: dict) -> None:
        if j:
            self.journal.parent.mkdir(parents=True, exist_ok=True)
            self.journal.write_text(json.dumps(j), encoding="utf-8")
        else:
            try:
                self.journal.unlink()
            except OSError:
                pass

    def available(self) -> str | None:
        """None when iRacing's profile can be written, else why not."""
        try:
            b = self._factory()
        except Exception as e:
            return str(e)
        try:
            return None if b.has_app() else "iRacing's NVIDIA driver profile wasn't found."
        finally:
            b.close()

    def current(self, scope: str, sid: int):
        b = self._factory()
        try:
            return b.get(scope, sid)
        finally:
            b.close()

    def effective(self, scope: str, sid: int):
        """The value in effect, whether set in this profile, inherited or NVIDIA's own (None if unreadable)."""
        b = self._factory()
        try:
            rd = getattr(b, "read", None)
            return rd(scope, sid) if rd else b.get(scope, sid)
        finally:
            b.close()

    def set(self, values: dict[tuple[str, int], int]) -> None:
        """Writes the values, then reads them back from a fresh session. Any failure or mismatch puts the touched
        settings back at once and raises DrsError, so a failed write never leaves a half-changed profile."""
        b = self._factory()
        try:
            j = self._load()
            if not j and hasattr(b, "export"):  # first change of this test: whole store backed up first
                self.journal.parent.mkdir(parents=True, exist_ok=True)
                b.export(self.journal.with_name(f"nvidia_settings_backup_{int(time.time())}.nip"))
            for (scope, sid), _v in values.items():
                k = f"{scope}:{sid}"
                if k not in j:
                    j[k] = b.get(scope, sid)
            self._save_journal(j)  # originals on disk before anything changes
            for (scope, sid), v in values.items():
                b.set(scope, sid, int(v))
            b.save()
        except Exception as e:
            b.close()
            self.restore({f"{sc}:{sid}" for sc, sid in values})
            raise DrsError(f"NVIDIA settings not changed: {e}") from e
        b.close()
        bad = self.verify(values)
        if bad:
            self.restore({f"{sc}:{sid}" for sc, sid in values})
            raise DrsError("The driver didn't keep " + ", ".join(bad) + ", so it was put back.")

    def verify(self, values: dict[tuple[str, int], int | None]) -> list[str]:
        """Names of settings that don't read back as given (None = not set) from a new session."""
        b = self._factory()
        try:
            return [NAMES.get(sid, hex(sid)) for (scope, sid), v in values.items()
                    if (b.get(scope, sid) if v is None else _u32(b.get(scope, sid))) != (None if v is None else _u32(v))]
        finally:
            b.close()

    def restore(self, only: set[str] | None = None) -> list[str]:
        """Puts the originals back and checks they read back exactly; raises DrsError if one doesn't (the journal
        keeps it, so the next start tries again)."""
        j = self._load()
        if not j:
            return []
        want = {(k.split(":")[0], int(k.split(":")[1])): v for k, v in j.items() if only is None or k in only}
        b = self._factory()
        done = []
        try:
            for k, orig in list(j.items()):
                if only is not None and k not in only:
                    continue
                scope, sid = k.split(":")[0], int(k.split(":")[1])
                if orig is None:
                    b.delete(scope, sid)
                else:
                    b.set(scope, sid, int(orig))
                done.append(NAMES.get(sid, hex(sid)))
                del j[k]
            b.save()
        finally:
            b.close()
            self._save_journal(j)
        bad = self.verify(want)
        if bad:
            j = self._load()
            for (sc, sid), v in want.items():
                if NAMES.get(sid, hex(sid)) in bad:
                    j[f"{sc}:{sid}"] = v
            self._save_journal(j)
            raise DrsError("These NVIDIA settings didn't read back as before: " + ", ".join(bad) +
                           ". The app tries again at its next start.")
        return done

    def keep(self, values: dict[tuple[str, int], int]) -> None:
        """Make these values permanent: set them, then forget their originals so restore() leaves them."""
        self.set(values)
        j = self._load()
        for scope, sid in values:
            j.pop(f"{scope}:{sid}", None)
        self._save_journal(j)


def restore_leftover(state_dir: Path, backend_factory=NvApiBackend) -> list[str]:
    sw = DrsSwitch(state_dir, backend_factory)
    if not sw.journal.is_file():
        return []
    try:
        return sw.restore()
    except Exception:
        return []
