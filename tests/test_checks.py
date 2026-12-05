"""v0.36: read-only checks from the master checklist."""
from __future__ import annotations

from collections import namedtuple
from pathlib import Path, PureWindowsPath

from iroptimizer import checks

U = namedtuple("U", "total used free")


def test_onedrive_documents_flagged_with_source():
    w = checks.onedrive(Path(r"C:\Users\x\OneDrive\Documents"))
    assert w["level"] == "warn" and w["note"].startswith("VERIFIED") and "iRacing support" in w["note"]
    assert checks.onedrive(Path(r"C:\Users\x\Documents"))["level"] == "ok"


def test_free_space_bar_and_one_row_per_drive():
    rows = checks.free_space({"Documents": PureWindowsPath("C:/a"), "iRacing": PureWindowsPath("C:/b")},
                             usage=lambda p: U(0, 0, 20 * 1024 ** 3))
    assert len(rows) == 1 and rows[0]["level"] == "warn"


def test_every_screen_checked_not_only_the_main_one():
    rows = checks.screens([{"refresh": 240, "refresh_max": 240, "primary": True},
                           {"refresh": 120, "refresh_max": 240}, {"refresh": 240, "refresh_max": 240}])
    assert [r["level"] for r in rows] == ["ok", "warn", "ok"] and "(main)" in rows[0]["name"]


def test_sim_memory_and_reboot_and_monitor_list():
    m = checks.sim_memory({"Graphics": {"VidMemMB": "4096"}}, 32768, 16303)
    assert m[0]["level"] == "warn" and m[0]["note"].startswith("NOT VERIFIED")
    assert checks.pending_reboot(lambda p: True)["level"] == "warn"
    assert checks.pending_reboot(lambda p: False)["level"] == "ok"
    names = [r["name"] for r in checks.monitor_manual()]
    assert "VRR Control" in names and all(r["area"] == "Monitors" for r in checks.monitor_manual())


def test_run_never_raises_and_labels_everything():
    rows = checks.run(docs=lambda: Path("/tmp"), displays=lambda: [], app=lambda: {}, hw=lambda: {"gpus": []},
                      exists=lambda p: False)
    assert rows and all(r["note"].split(":")[0].split(" by ")[0] in ("VERIFIED", "NOT VERIFIED") or
                        "VERIFIED" in r["note"] for r in rows)
