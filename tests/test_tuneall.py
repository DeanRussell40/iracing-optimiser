"""v0.36: Make it better, all layers (iRacing quality up, NVIDIA driver, frame pacing, G-SYNC, power plan)."""
from __future__ import annotations

import json

import pytest

from iroptimizer import bench, iniswitch, nvdrs, powerplan, tuneall, webapp
from test_powerplan import FakePowercfg
from test_simrestart import FakeSim
from test_ui import make_api, wait_done

INI = ("[Graphics Options]\nAntiAliasMethod=1\nMSAASamples=4\nShaderQuality=2\nShadowMapType=2\nMaxCarsToDraw=20\n"
       "MaxAniso=16\nLimitFrameRate=0\nDesiredFPSLimit=240\n"
       "[Replay Graphics]\nShaderQuality=2\nShadowMapType=2\nMaxCarsToDraw=20\n")


@pytest.fixture(autouse=True)
def _short(monkeypatch):
    monkeypatch.setattr(bench, "MIN_SECONDS", 0.1)
    monkeypatch.setattr(webapp, "AFTER_LOAD_S", 0.01)


class FakeDrs:
    """The driver's settings store: {(scope, id): value}; absent = not set. Shared across sessions."""
    store: dict = {}
    has = True

    def has_app(self):
        return self.has

    def get(self, scope, sid):
        return self.store.get((scope, sid))

    def set(self, scope, sid, v):
        self.store[(scope, sid)] = v

    def delete(self, scope, sid):
        self.store.pop((scope, sid), None)

    def save(self):
        pass

    def close(self):
        pass


@pytest.fixture
def drs():
    FakeDrs.store = {("app", nvdrs.PREFERRED_PSTATE): 0}
    FakeDrs.has = True
    return FakeDrs


def flat(text=INI):
    return {l.split("=")[0].lower(): l.split("=")[1] for l in text.split("[Replay")[0].splitlines() if "=" in l}


# ------------------------------------------------------------------ candidates and verdicts

def test_candidates_only_raise_and_say_what_they_skip():
    c, sk = tuneall.candidates(flat(), {}, None, ("guid-b", "Balanced"), 240)
    ids = [x.id for x in c]
    assert ids == ["msaa", "shaders", "shadows", "cars", "lodclamp", "texq", "pstate", "threaded", "cap120", "drvcap",
                   "vsync120", "gsync", "powerplan"]
    assert next(x for x in c if x.id == "vsync120").nv == {("app", nvdrs.VSYNCMODE): nvdrs.VSYNC_FORCE_ON}
    assert {s["item"] for s in sk} >= {"FXAA (driver)", "Smooth Motion (driver frame generation)",
                                       "DSR and DLDSR (driver supersampling)", "Low latency mode and maximum "
                                       "pre-rendered frames"}
    assert all(s["why"].startswith(("VERIFIED", "NOT VERIFIED", "Covered", "Only", "Overrides")) for s in sk)
    assert c[0].ini == {"MSAASamples": "8"} and next(x for x in c if x.id == "gsync").ini["DesiredFPSLimit"] == "237"
    assert "af" not in ids  # iRacing already at 16x
    c2, sk2 = tuneall.candidates(flat().copy() | {"msaasamples": "8"}, {}, "NVAPI missing", None, None)
    assert not any(x.layer == "NVIDIA" for x in c2)
    assert {s["item"] for s in sk2} >= {"MSAA", "NVIDIA driver settings"}


def _cmp(label, verdict, a=100, b=100, pa=10.0, pb=10.0):
    return {"variant": label, "verdict": verdict,
            "metrics": {"low1_fps": {"a": a, "b": b}, "frametime_p99_ms": {"a": pa, "b": pb}}}


def test_judge_keeps_quality_only_when_smooth_and_system_only_when_better():
    c, _ = tuneall.candidates(flat(), {}, None, ("guid-b", "Balanced"), 240)
    L = {x.id: x.label for x in c}
    comps = [_cmp(L["msaa"], "same", 100, 99), _cmp(L["shaders"], "worse", 100, 90),
             _cmp(L["shadows"], "same", 100, 90), _cmp(L["cars"], "better", 100, 104),
             _cmp(L["texq"], "same"), _cmp(L["lodclamp"], "same"), _cmp(L["pstate"], "same"),
             _cmp(L["threaded"], "same"), _cmp(L["drvcap"], "same"), _cmp(L["vsync120"], "better", pb=9.5), _cmp(L["cap120"], "better", pb=8.0),
             _cmp(L["gsync"], "better", pb=7.0), _cmp(L["powerplan"], "better", pb=9.0)]
    rows = {r["id"]: r for r in tuneall.judge(comps, c, 96, {L["gsync"]: {"kind": "composed_flip",
                                                                           "dominant": "Composed: Flip"}})}
    assert rows["msaa"]["keep"] and rows["cars"]["keep"] and rows["texq"]["keep"]
    assert not rows["shaders"]["keep"] and not rows["shadows"]["keep"]  # less smooth / under the 96 bar
    assert not rows["pstate"]["keep"] and rows["powerplan"]["keep"] and rows["cap120"]["keep"]
    assert not rows["gsync"]["keep"] and "could not have been active" in rows["gsync"]["line"]
    assert all(r["verified"].startswith(("VERIFIED", "NOT VERIFIED")) for r in rows.values())
    comb = tuneall.combined(c, list(rows.values()))
    assert comb.ini["MSAASamples"] == "8" and comb.ini["DesiredFPSLimit"] == "120" and comb.power_plan == "guid-b"


def test_missing_numbers_are_not_verified_and_not_kept():
    c, _ = tuneall.candidates(flat(), {}, None, None, 240)
    rows = tuneall.judge([], c, 96)
    assert not any(r["keep"] for r in rows) and all(r["verified"] == "NOT VERIFIED" for r in rows if r["kind"] != "gsync")


# ------------------------------------------------------------------ NVIDIA driver settings

def test_drs_switch_restores_originals_even_after_a_crash(tmp_path, drs):
    sw = nvdrs.DrsSwitch(tmp_path, drs)
    sw.set({("app", nvdrs.QUALITY_ENHANCEMENTS): nvdrs.TEXQ_HIGH, ("app", nvdrs.PREFERRED_PSTATE): 1})
    sw.set({("app", nvdrs.PREFERRED_PSTATE): 5})  # a second change keeps the first original
    assert drs.store[("app", nvdrs.PREFERRED_PSTATE)] == 5
    assert nvdrs.restore_leftover(tmp_path, drs)  # as at the next start after a crash
    assert drs.store == {("app", nvdrs.PREFERRED_PSTATE): 0} and not sw.journal.exists()


def test_drs_keep_is_not_undone(tmp_path, drs):
    sw = nvdrs.DrsSwitch(tmp_path, drs)
    sw.set({("app", nvdrs.PREFERRED_PSTATE): 1})
    sw.keep({("app", nvdrs.NO_NEG_LODBIAS): 1})
    sw.restore()
    assert drs.store == {("app", nvdrs.PREFERRED_PSTATE): 0, ("app", nvdrs.NO_NEG_LODBIAS): 1}


def test_drs_unavailable_without_iracing_profile(tmp_path, drs):
    drs.has = False
    assert "profile" in nvdrs.DrsSwitch(tmp_path, drs).available()


# ------------------------------------------------------------------ the whole run

def test_make_it_better_runs_keeps_what_measures_and_puts_the_rest_back(tmp_path, drs):
    d = tmp_path / "ini"
    d.mkdir()
    f = d / "rendererDX11Monitor.ini"
    f.write_text(INI, encoding="utf-8")
    sim, pc = FakeSim(f), FakePowercfg()
    plan0 = pc.active
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, drs_factory=drs, powercfg=pc,
                   refresh=lambda: 240)
    r = api.start("tuneall", {"seconds": 0.6})
    assert r["ok"], r
    j = wait_done(api, timeout=120)
    assert j["state"] == "done", j["logs"][-6:]
    out = json.loads((tmp_path / "tune_all.json").read_text(encoding="utf-8"))
    rows = {x["id"]: x for x in out["rows"]}
    # identical fake frames everywhere: quality changes measure "same" and are kept, nothing else is
    assert {k for k, x in rows.items() if x["keep"]} == {"msaa", "shaders", "shadows", "cars", "texq", "lodclamp"}
    assert out["combined"]["verdict"] == "same" and out["kept"]
    txt = f.read_text(encoding="utf-8")
    assert "MSAASamples=8" in txt and "ShaderQuality=3" in txt and "MaxCarsToDraw=28" in txt
    assert "LimitFrameRate=0" in txt and "DesiredFPSLimit=240" in txt  # cap and G-SYNC cap not kept
    assert txt.count("ShadowMapType=3") == 2  # race and replay copies alike
    assert drs.store[("app", nvdrs.QUALITY_ENHANCEMENTS)] == nvdrs.TEXQ_HIGH
    assert drs.store[("app", nvdrs.PREFERRED_PSTATE)] == 0  # not better: put back
    assert ("global", nvdrs.VRR_MODE) not in drs.store  # G-SYNC never kept
    assert pc.active == plan0
    assert not (tmp_path / iniswitch.STATE).exists() and not (tmp_path / nvdrs.JOURNAL).exists()
    assert not (tmp_path / powerplan.STATE).exists()
    assert any("[VERIFIED]" in l for l in j["result"]["lines"])


def test_stopping_puts_everything_back(tmp_path, drs):
    d = tmp_path / "ini"
    d.mkdir()
    f = d / "rendererDX11Monitor.ini"
    f.write_text(INI, encoding="utf-8")
    sim, pc = FakeSim(f), FakePowercfg()
    plan0 = pc.active
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, drs_factory=drs, powercfg=pc,
                   refresh=lambda: 240)
    assert api.start("tuneall", {"seconds": 0.6})["ok"]
    import time
    t_end = time.time() + 30
    while len(sim.seen) < 4 and time.time() < t_end:
        time.sleep(0.02)
    api.stop()
    j = wait_done(api, timeout=60)
    assert j["state"] == "stopped"
    assert f.read_text(encoding="utf-8") == INI and pc.active == plan0
    assert drs.store == {("app", nvdrs.PREFERRED_PSTATE): 0}


def test_render_scale_raised_only_when_fsr_is_on():
    c, sk = tuneall.candidates(flat() | {"resolutionscaling": "2"}, {}, None, None, 240)
    assert next(x for x in c if x.id == "fsr").ini == {"ResolutionScaling": "0"}
    c, sk = tuneall.candidates(flat() | {"resolutionscaling": "0"}, {}, None, None, 240)
    assert "fsr" not in [x.id for x in c]
    assert next(s for s in sk if s["item"] == "Render scale")["why"].startswith("VERIFIED")


class BadDrs(FakeDrs):
    def set(self, scope, sid, v):
        if sid == nvdrs.NO_NEG_LODBIAS:
            raise nvdrs.DrsError("refused")
        super().set(scope, sid, v)


class IgnoringDrs(FakeDrs):
    def set(self, scope, sid, v):
        if sid != nvdrs.QUALITY_ENHANCEMENTS:
            super().set(scope, sid, v)  # the driver silently drops one value


def test_failed_or_ignored_nvidia_write_leaves_nothing_half_changed(tmp_path, drs):
    for backend in (BadDrs, IgnoringDrs):
        sw = nvdrs.DrsSwitch(tmp_path, backend)
        with pytest.raises(nvdrs.DrsError):
            sw.set({("app", nvdrs.QUALITY_ENHANCEMENTS): nvdrs.TEXQ_HIGH, ("app", nvdrs.NO_NEG_LODBIAS): 1,
                    ("app", nvdrs.PREFERRED_PSTATE): 1})
        assert FakeDrs.store == {("app", nvdrs.PREFERRED_PSTATE): 0} and not sw.journal.exists()


def test_failed_switch_is_reported_not_measured_and_not_kept(tmp_path, drs):
    d = tmp_path / "ini"
    d.mkdir()
    f = d / "rendererDX11Monitor.ini"
    f.write_text(INI, encoding="utf-8")
    sim, pc = FakeSim(f), FakePowercfg()
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, drs_factory=BadDrs, powercfg=pc,
                   refresh=lambda: 240)
    assert api.start("tuneall", {"seconds": 0.6})["ok"]
    j = wait_done(api, timeout=120)
    assert j["state"] == "done", j["logs"][-6:]
    rows = {x["id"]: x for x in json.loads((tmp_path / "tune_all.json").read_text(encoding="utf-8"))["rows"]}
    assert not rows["lodclamp"]["keep"] and rows["lodclamp"]["verified"] == "NOT VERIFIED"
    assert rows["texq"]["keep"]
    assert ("app", nvdrs.NO_NEG_LODBIAS) not in FakeDrs.store and not (tmp_path / nvdrs.JOURNAL).exists()


def test_earlier_results_are_not_measured_again_except_msaa():
    c, _ = tuneall.candidates(flat(), {}, None, ("guid-b", "Balanced"), 240)
    L = {x.id: x.label for x in c}
    prev = {"t": "2026-12-05T15:12:58", "rows": [
        {"label": L["gsync"], "keep": False, "verdict": "worse", "verified": "VERIFIED (numbers)", "line": "G worse"},
        {"label": L["msaa"], "keep": False, "verdict": "worse", "verified": "VERIFIED (smoothness)", "line": "M"},
        {"label": L["cars"], "keep": True, "verdict": "same", "verified": "VERIFIED", "line": "kept"},
        {"label": L["pstate"], "keep": False, "verdict": None, "verified": "NOT VERIFIED", "line": "not measured"}]}
    left, sk = tuneall.drop_measured(c, prev)
    ids = [x.id for x in left]
    assert "gsync" not in ids and {"msaa", "cars", "pstate"} <= set(ids)
    assert sk[0]["why"].startswith("VERIFIED: measured on your PC on 2026-12-05")


def test_power_plan_compares_a_third_party_plan_with_ultimate():
    from iroptimizer import powerplan
    found = {"p": "Paragon Core Power Plan", "u": "Ultimate Performance", powerplan.BALANCED: "Balanced"}
    assert powerplan.pick_for_tune(found, "p") == "u"
    assert powerplan.pick_for_tune(found, "u") == powerplan.BALANCED


def test_driver_ambient_occlusion_only_where_nvidia_supports_it():
    c, sk = tuneall.candidates(flat(), {"ao_supported": 1}, None, None, 240)
    assert next(x for x in c if x.id == "ao").nv == {("app", nvdrs.AO_MODE): 2}
    c, sk = tuneall.candidates(flat(), {"ao_supported": 0}, None, None, 240)
    assert "ao" not in [x.id for x in c] and any(s["item"].startswith("Ambient") for s in sk)
