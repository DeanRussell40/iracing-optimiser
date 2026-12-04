"""v0.35: the original app's race monitor (record, analyse, P1-P3, profiles) in the main window."""
from __future__ import annotations

import json
import time

from iroptimizer import demo, racemon, webapp
from tests.test_ui import FakeCapture, FakeDriver


def make_api(tmp_path, **kw):
    return webapp.Api(tmp_path, capture_factory=FakeCapture, driver_factory=FakeDriver, elevation=lambda: None,
                      settings_snapshot=lambda: None, simhub_capture=lambda: None, **kw)


class FakeMon:
    def __init__(self, csv_path, rows=3):
        self.csv, self.rows = csv_path, rows

    def run(self, on_tick=None, stop_event=None, log=print):
        for i in range(self.rows):
            on_tick({"session_type": "Race", "fps": 120 + i, "gpu_util": 90, "cars_near": 5, "chan_latency": 0.03}, i)
        return self.csv, None


def _wait(rm, s=20):
    end = time.time() + s
    while rm.running() and time.time() < end:
        time.sleep(0.05)
    assert not rm.running()


def test_records_analyses_and_keeps_last(tmp_path):
    csv_path, _ini = demo.make(tmp_path / "demo")
    rm = racemon.RaceMonitor(tmp_path, monitor_factory=lambda *a: FakeMon(csv_path))
    assert rm.start()["ok"]
    _wait(rm)
    v = rm.view()
    assert v["state"] == "idle" and v["live"] == {}
    last = v["last"]
    assert last["session"] == "Race" and last["avg"] > 0 and last["low1"] > 0
    assert any(r["applicable"] and r["priority"] in (1, 2, 3) for r in last["recs"])
    assert set(last["profiles"]) == {"Performance", "Balanced", "Quality"}
    # kept across restarts
    saved = json.loads((tmp_path / "sessions" / "last_analysis.json").read_text(encoding="utf-8"))
    assert saved["csv"] == str(csv_path)
    assert racemon.RaceMonitor(tmp_path).last["avg"] == last["avg"]


def test_auto_discards_short_sessions(tmp_path, monkeypatch):
    csv_path, _ini = demo.make(tmp_path / "demo")
    from iroptimizer import autorec
    monkeypatch.setattr(autorec, "too_short", lambda *a, **k: True)
    gone = []
    monkeypatch.setattr(autorec, "discard", gone.append)
    rm = racemon.RaceMonitor(tmp_path, monitor_factory=lambda *a: FakeMon(csv_path))
    rm.start(auto=True)
    _wait(rm)
    assert gone == [csv_path] and rm.last is None
    assert any("not kept" in l["text"] for l in rm.view()["logs"])


def test_nothing_recorded_is_not_analysed(tmp_path):
    class Empty(FakeMon):
        def run(self, **k):
            return None, None
    rm = racemon.RaceMonitor(tmp_path, monitor_factory=lambda *a: Empty(None))
    rm.start()
    _wait(rm)
    assert rm.last is None and "before anything" in rm.view()["logs"][-1]["text"]


def test_api_applies_ticked_recommendations_and_profiles(tmp_path, monkeypatch):
    csv_path, ini_dir = demo.make(tmp_path / "demo")
    from iroptimizer import apply as applier
    monkeypatch.setattr(applier, "iracing_running", lambda: False)
    rm = racemon.RaceMonitor(tmp_path, monitor_factory=lambda *a: FakeMon(csv_path))
    assert rm.analyse(csv_path)  # works without a recording first (folder made on demand)
    api = make_api(tmp_path, race_monitor=rm, ini_dir=lambda: ini_dir)
    assert api.view()["race"]["last"]["avg"] > 0
    assert api.race_apply({"recs": []})["ok"] is False
    rec = next(r for r in rm.last["recs"] if r["applicable"] and r["file"] == "renderer")
    r = api.race_apply({"recs": [rec["id"]]})
    assert r["ok"], r
    text = (ini_dir / "rendererDX11Monitor.ini").read_text()
    assert f"{rec['key']}={rec['proposed']}".lower() in text.lower()
    assert api.race_apply({"profile": "Quality"})["ok"]


def test_api_refuses_while_iracing_runs(tmp_path, monkeypatch):
    csv_path, ini_dir = demo.make(tmp_path / "demo")
    from iroptimizer import apply as applier
    monkeypatch.setattr(applier, "iracing_running", lambda: True)
    rm = racemon.RaceMonitor(tmp_path)
    rm.analyse(csv_path)
    api = make_api(tmp_path, race_monitor=rm, ini_dir=lambda: ini_dir)
    before = (ini_dir / "rendererDX11Monitor.ini").read_text()
    r = api.race_apply({"profile": "Quality"})
    assert not r["ok"] and (ini_dir / "rendererDX11Monitor.ini").read_text() == before


def test_page_has_race_tab():
    from pathlib import Path
    ui = Path(webapp.__file__).parent / "webui"
    html, js = (ui / "index.html").read_text(), (ui / "app.js").read_text()
    assert 'data-screen="race"' in html and 'id="race"' in html
    for name in ("race", "race_start", "race_stop", "race_auto", "race_apply", "race_report"):
        assert f'call("{name}"' in js
        assert hasattr(webapp.Api, name)


def test_smooth_race_never_suggests_lower_picture_quality(tmp_path):
    csv_path, _ini = demo.make(tmp_path / "demo")
    smooth = racemon.RaceMonitor(tmp_path / "a", min_fps=lambda: 120).analyse(csv_path)  # demo 1% low ~121
    assert smooth["smooth"] and smooth["held"] > 0 and smooth["pick"] == "Quality"
    for r in smooth["recs"]:
        assert not (r["applicable"] and racemon.lowers_quality(r["key"], r["current"], r["proposed"])), r
    rough = racemon.RaceMonitor(tmp_path / "b", min_fps=lambda: 200).analyse(csv_path)  # bar 160: not smooth
    assert not rough["smooth"] and rough["held"] == 0 and rough["pick"] == "Balanced"
    assert any(racemon.lowers_quality(r["key"], r["current"], r["proposed"]) for r in rough["recs"])


def test_lowers_quality():
    assert racemon.lowers_quality("MaxAniso", "16", "8")
    assert not racemon.lowers_quality("MaxAniso", "8", "16")
    assert not racemon.lowers_quality("MaxPitObjsToDrawInMirrors", "8", "0")
    assert not racemon.lowers_quality(None, 1, 0)
