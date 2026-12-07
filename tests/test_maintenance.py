"""v0.42: maintenance. Drift against the measured best, updates, quick re-measure, Put back only when pressed."""
from __future__ import annotations

import json

from iroptimizer import maintenance, nvdrs, tuneall, winswitch
from test_simrestart import FakeSim
from test_ui import make_api

INI = "[Graphics Options]\nMSAASamples=2\nShadowMapType=1\nMaxCarsToDraw=28\n[Replay Graphics]\nMaxCarsToDraw=28\n"


def _best(**kw):
    d = {"t": "2026-12-07T10:00:00", "values": {"MSAASamples": "2", "nv:fps": 120, "win:plan": "Ultimate"},
         "names": {"MSAASamples": "Anti-aliasing (MSAA)", "nv:fps": "Max frame rate", "win:plan": "Power plan"},
         "versions": {"driver": "621.47", "iracing": "build of 2026-12-01 10:00"}, "low1": 106.0, "avg": 137.0,
         "noise_pct": 2.0, "apply": {"MSAASamples": {"kind": "ini"}, "nv:fps": {"kind": "nv"}}, "capture": []}
    d.update(kw)
    return d


def test_drift_lists_only_readable_changes():
    dr = maintenance.drift(_best(), {"MSAASamples": "1", "nv:fps": None, "win:plan": "Paragon"})
    assert [d["key"] for d in dr] == ["MSAASamples", "win:plan"]
    assert dr[0]["was"] == "2" and dr[0]["now"] == "1" and dr[0]["can_put_back"]
    assert not dr[1]["can_put_back"]  # no apply entry: shown, not touched


def test_updates_and_quick_compare_inside_noise():
    up = maintenance.updates(_best(), {"driver": "622.10", "iracing": "build of 2026-12-01 10:00"})
    assert up == [{"what": "NVIDIA driver", "was": "621.47", "now": "622.10"}]
    assert maintenance.compare_quick(_best(), 104)["verdict"] == "same"      # -1.9 % against ±3 % floor
    assert maintenance.compare_quick(_best(), 98)["verdict"] == "slower"
    assert maintenance.compare_quick(_best(), None)["verdict"] is None


def test_report_headline_order_and_capture_creep():
    r = maintenance.report(_best(), {"MSAASamples": "1"}, {}, ())
    assert r["headline"].startswith("1 setting changed") and "nothing changes until you press it" in r["headline"]
    r = maintenance.report(_best(), {"MSAASamples": "2"}, {"driver": "622.10"}, ())
    assert "NVIDIA driver changed" in r["headline"] and r["remeasure"]
    r = maintenance.report(_best(), {"MSAASamples": "2"}, {}, {"obs64.exe"})
    assert r["capture"] == ["OBS"] and "OBS" in r["headline"]
    r = maintenance.report(_best(), {"MSAASamples": "2"}, {}, ())
    assert r["headline"].startswith("All good")
    assert not maintenance.report(None, {}, {}, ())["has_best"]


class Win:
    store = {}

    def get(self, k):
        return self.store.get(k)

    def set(self, k, v):
        if v is None:
            self.store.pop(k, None)
        else:
            self.store[k] = v


def test_put_back_only_writes_drifted_settings_and_needs_iracing_closed(tmp_path):
    d = tmp_path / "ini"
    d.mkdir()
    f = d / "rendererDX11Monitor.ini"
    f.write_text(INI, encoding="utf-8")
    sim = FakeSim(f)
    Win.store = {}
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, win_backend=Win(), process_names=set,
                   housekeeping=list)  # the real disk and Windows Update state aren't this test's
    assert api.save_best(106.0, 137.0, 2.0)["ok"]
    best = json.loads((tmp_path / maintenance.BEST).read_text(encoding="utf-8"))
    assert best["values"]["MSAASamples"] == "2" and best["low1"] == 106.0
    assert best["values"]["win:priority"] == 2  # absent = Normal
    r = api.maintenance()
    assert r["ok"] and not r["updates"] and r["headline"].startswith("All good"), r
    # iRacing resets MSAA, something sets High priority
    f.write_text(INI.replace("MSAASamples=2", "MSAASamples=1"), encoding="utf-8")
    Win.store[tuneall.PRIORITY] = 3
    r = api.maintenance()
    assert {x["key"] for x in r["drift"]} == {"MSAASamples", "win:priority"}
    assert "MSAASamples=1" in f.read_text(encoding="utf-8")  # the check itself changes nothing
    sim.running = True
    r = api.put_back()
    assert not r["ok"] and "Close iRacing" in r["error"]
    sim.running = False
    r = api.put_back()
    assert r["ok"], r
    assert "MSAASamples=2" in f.read_text(encoding="utf-8") and tuneall.PRIORITY not in Win.store
    assert not (tmp_path / "ini_put_back.json").exists()
    assert api.maintenance()["headline"].startswith("All good")
