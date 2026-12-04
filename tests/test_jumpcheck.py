from __future__ import annotations

import json

from iroptimizer import jumpcheck, floors
from test_simrestart import FakeSim, _short, ini_dir  # noqa: F401
from test_clicklearn import FakeReopener
from test_ui import make_api, wait_done, FakeDriver

KEYS = {k: "0" for k in ("A", "B", "C", "D", "E", "F", "G")}


def fake(culprits):
    calls = []

    def trial(ch):
        calls.append(dict(ch))
        bad = any(c in ch for c in culprits)
        return {"pause_ok": not bad, "jump_ok": not bad}
    return trial, calls


def test_finds_the_single_setting():
    for c in KEYS:
        trial, calls = fake({c})
        r = jumpcheck.find(KEYS, trial, log=lambda s: None)
        assert r["verdict"] == "found" and r["culprits"] == [c], (c, r["text"])
        assert len(calls) <= 14


def test_reports_combinations_and_non_repro():
    trial, _ = fake(set())
    assert jumpcheck.find(KEYS, trial, log=lambda s: None)["verdict"] == "not_reproduced"
    r = jumpcheck.find(KEYS, lambda ch: {"pause_ok": len(ch) < 7, "jump_ok": True}, log=lambda s: None)
    assert r["verdict"] == "combination"
    r = jumpcheck.find(KEYS, lambda ch: {"pause_ok": False, "jump_ok": False}, log=lambda s: None)
    assert r["verdict"] == "broken_always"


def test_floor_check_leaves_out_the_culprit(tmp_path):
    jumpcheck.save(tmp_path, {"verdict": "found", "culprits": ["ShaderQuality"]})
    assert jumpcheck.avoid(tmp_path) == ["ShaderQuality"]
    jumpcheck.save(tmp_path, {"verdict": "combination", "culprits": ["A", "B"]})
    assert jumpcheck.avoid(tmp_path) == []


def test_jumpcheck_runs_in_the_app_and_puts_settings_back(tmp_path, monkeypatch):
    f = ini_dir(tmp_path) / "rendererDX11Monitor.ini"
    f.write_text("[Graphics Options]\nShaderQuality=3\nSSAO=1\nMSAASamples=2\n[Replay Graphics]\nSSAO=1\n",
                 encoding="utf-8")
    before = f.read_text(encoding="utf-8")
    state = {"ini": ""}

    class Sim(FakeSim):
        def wait_for_replay(self, driver, stop_wait, timeout_s=0):
            state["ini"] = f.read_text(encoding="utf-8")
            super().wait_for_replay(driver, stop_wait, timeout_s)

    class Drv(FakeDriver):
        """Ignores pause and jumps while ShaderQuality=0 is loaded."""
        def _broken(self): return "ShaderQuality=0" in state["ini"]
        def seek(self, frame):
            if not self._broken(): super().seek(frame)
        def pause(self):
            if not self._broken(): super().pause()

    sim = Sim(f)
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=FakeReopener(True))
    api._driver_factory = Drv
    import iroptimizer.webapp as w
    monkeypatch.setattr(w, "AFTER_LOAD_S", 0.01, raising=False)
    monkeypatch.setattr(api, "_probe_controls", lambda job, d, t: {
        "pause_ok": not d._broken(), "jump_ok": not d._broken()})
    r = api.start("jumpcheck")
    assert r["ok"], r
    j = wait_done(api, timeout=60) if "timeout" in wait_done.__code__.co_varnames else wait_done(api)
    assert j["state"] == "done", j["logs"][-5:]
    res = json.loads((tmp_path / "jump_check.json").read_text(encoding="utf-8"))
    assert res["verdict"] == "found" and res["culprits"] == ["ShaderQuality"]
    assert f.read_text(encoding="utf-8") == before


def test_probe_sees_working_controls(tmp_path):
    from iroptimizer.webapp import Job
    import time as _t
    api = make_api(tmp_path)
    d = FakeDriver()
    d.connect()
    d.play()
    r = api._probe_controls(Job("jumpcheck", "", _t.time(), 0), d, 1234)
    assert r["pause_ok"] and r["jump_ok"] and r["frame"] == 1234
