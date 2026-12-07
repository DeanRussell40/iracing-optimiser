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
    assert ids == ["msaa", "shaders", "cars", "lodclamp", "texq", "pstate", "threaded", "fxaa", "trms", "trss",
                   "enhance", "mfaa", "cap120", "drvcap", "vsync120", "gsync", "powerplan"]
    assert next(x for x in c if x.id == "vsync120").nv == {("app", nvdrs.VSYNCMODE): nvdrs.VSYNC_FORCE_ON}
    assert {s["item"] for s in sk} >= {"Smooth Motion (driver frame generation)", "DSR and DLDSR (driver supersampling)",
                                       "Hardware-accelerated GPU scheduling (HAGS)", "GPU overclock vs stock"}
    assert all(("VERIFIED" in s["why"]) or s["why"].startswith(("Covered", "Only", "Overrides", "Frame times"))
               for s in sk)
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
             _cmp(L["cars"], "better", 100, 104),
             _cmp(L["texq"], "same"), _cmp(L["lodclamp"], "same"), _cmp(L["pstate"], "same"),
             _cmp(L["threaded"], "same"), _cmp(L["drvcap"], "same"), _cmp(L["vsync120"], "better", pb=9.5), _cmp(L["cap120"], "better", pb=8.0),
             _cmp(L["gsync"], "better", pb=7.0), _cmp(L["powerplan"], "better", pb=9.0)]
    rows = {r["id"]: r for r in tuneall.judge(comps, c, 96, {L["gsync"]: {"kind": "composed_flip",
                                                                           "dominant": "Composed: Flip"}})}
    assert rows["msaa"]["keep"] and rows["cars"]["keep"] and rows["texq"]["keep"]
    assert not rows["shaders"]["keep"]  # less smooth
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
    assert {k for k, x in rows.items() if x["keep"]} == {"msaa", "shaders", "cars", "texq", "lodclamp", "mfaa"}
    assert not rows["fxaa"]["keep"]  # no measurable GPU effect: the driver didn't apply it
    assert out["combined"]["verdict"] == "same" and out["kept"]
    txt = f.read_text(encoding="utf-8")
    assert "MSAASamples=8" in txt and "ShaderQuality=3" in txt and "MaxCarsToDraw=28" in txt
    assert "LimitFrameRate=0" in txt and "DesiredFPSLimit=240" in txt  # cap and G-SYNC cap not kept
    assert txt.count("MaxCarsToDraw=28") == 2  # race and replay copies alike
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


def test_quality_ranges_come_from_iracings_own_comments(tmp_path):
    f = tmp_path / "r.ini"
    f.write_text("[Graphics Options]\nShadowMapType=1 ; map onto: 0=off, 1=on\nCarDetail=1 ; 0=low, 1=med, 2=high\n"
                 "SSAO=0 ; 0=off, 1=screen space ambient occlusion enabled\nMaxCarsToDraw=20 ; cars\n", encoding="utf-8")
    mx = tuneall.ranges_from_comments(f)
    assert mx == {"ShadowMapType": 1, "CarDetail": 2, "SSAO": 1}
    c, _ = tuneall.candidates({"shadowmaptype": "1", "cardetail": "1", "ssao": "0"}, {}, None, None, 240, maxes=mx)
    ids = {x.id: x for x in c}
    assert "shadows" not in ids  # already at iRacing's top (5 Dec wrote 3, which iRacing reset)
    assert ids["detail"].ini == {"CarDetail": "2"} and ids["ssao"].ini == {"SSAO": "1"}


def test_latency_combinations_and_judging():
    c, _ = tuneall.candidates(flat() | {"nvreflexmode": "2"}, {}, None, None, 240)
    lat = {x.id: x for x in c if x.kind == "latency"}
    assert set(lat) == {"rfx1", "rfx0", "llm_on", "llm_ultra", "rfx_ultra"}
    assert lat["llm_ultra"].ini == {"NvReflexMode": "0"} and lat["llm_ultra"].nv[("app", nvdrs.LOW_LATENCY_MODE)] == 1
    comp = _cmp(lat["rfx0"].label, "same")
    comp["metrics"]["display_latency_p50_ms"] = {"a": 20.0, "b": 15.0, "result": "better"}
    comp2 = _cmp(lat["llm_on"].label, "same")
    comp2["metrics"]["display_latency_p50_ms"] = {"a": 20.0, "b": 17.0, "result": "better"}
    rows = {r["id"]: r for r in tuneall.judge([comp, comp2], c, 96)}
    assert rows["rfx0"]["keep"] and not rows["llm_on"]["keep"] and "Dropped" in rows["llm_on"]["line"]


def test_driver_aa_kept_only_when_it_took_effect():
    c, _ = tuneall.candidates(flat(), {}, None, None, 240)
    L = {x.id: x.label for x in c}
    a = _cmp(L["trss"], "same")
    a["metrics"]["gpu_busy_p50_ms"] = {"a": 6.0, "b": 6.6}
    b = _cmp(L["enhance"], "same")
    b["metrics"]["gpu_busy_p50_ms"] = {"a": 6.0, "b": 6.05}
    rows = {r["id"]: r for r in tuneall.judge([a, b], c, 96)}
    assert rows["trss"]["keep"] and not rows["enhance"]["keep"] and "didn't apply" in rows["enhance"]["line"]


class FakeWin:
    vals = {}

    def get(self, key):
        return self.vals.get(key)

    def set(self, key, v):
        self.vals[key] = v


def test_windows_switches_restore_after_a_crash(tmp_path):
    from iroptimizer import winswitch
    FakeWin.vals = {winswitch.GAME_MODE: 1}
    sw = winswitch.WinSwitch(tmp_path, FakeWin())
    sw.set({winswitch.GAME_MODE: 0, ("pcfg", "g", "s", "p"): 100})
    assert FakeWin.vals[winswitch.GAME_MODE] == 0
    assert winswitch.restore_leftover(tmp_path, FakeWin())
    assert FakeWin.vals == {winswitch.GAME_MODE: 1, ("pcfg", "g", "s", "p"): None} and not sw.journal.exists()


def test_results_stay_current_when_only_non_graphics_lines_change():
    from iroptimizer import config_reader
    a = {"renderer": {"Graphics Options": {"MSAASamples": "2", "MaxCarsToDraw": "28", "SomethingIRacingRewrites": "1"}}}
    b = {"renderer": {"Graphics Options": {"MSAASamples": "2", "MaxCarsToDraw": "28", "SomethingIRacingRewrites": "7"}}}
    assert config_reader.graphics_diff(config_reader.graphics_values(a), config_reader.graphics_values(b)) == []
    b["renderer"]["Graphics Options"]["MSAASamples"] = "4"
    assert config_reader.graphics_diff(config_reader.graphics_values(a), config_reader.graphics_values(b)) == [
        "MSAASamples 2 to 4"]


def test_short_summary():
    from iroptimizer import tuneall
    rows = [{"label": "Mirror detail high", "keep": True, "verdict": "same", "low1": [106, 106]},
            {"label": "MSAA 2x to 4x", "keep": False, "verdict": "worse", "low1": [106, 98]},
            {"label": "V-Sync on, cap 120 FPS", "keep": False, "verdict": "worse", "low1": [106, 77]},
            {"label": "Low Latency Mode Ultra", "keep": False, "verdict": None, "low1": [None, None]}]
    comb = {"verdict": "same", "metrics": {"low1_fps": {"a": 104.5, "b": 104.7}, "avg_fps": {"a": 136.8, "b": 136.5}}}
    s = tuneall.short_summary(rows, ["Mirror detail high"], comb)
    assert s[0] == "Changed: Mirror detail high."
    assert "just as smooth" in s[1] and "104.5 to 104.7" in s[1] and "137 to 136" in s[1]
    assert "2 other changes" in s[2] and "V-Sync on, cap 120 FPS" in s[2] and "77" in s[2]
    assert "Low Latency Mode Ultra" in s[3]
    assert len(s) <= 5
    assert tuneall.short_summary([], [], None)[0].startswith("Nothing changed")


def test_reflections_foliage_motionblur_from_comments(tmp_path):
    f = tmp_path / "r.ini"
    f.write_text("[Graphics Options]\nNumDynamicCubemaps=0 ; 0=off, 1=one, 2=two\nFoliageDetail=1 ; 0=low, 1=med, 2=high\n"
                 "MotionBlurDrivingCams=0 ; 0=off, 1=on\nHeadlightLevel=2 ; 0=low, 1=med, 2=high\n", encoding="utf-8")
    mx = tuneall.ranges_from_comments(f)
    c, _ = tuneall.candidates({"numdynamiccubemaps": "0", "foliagedetail": "1", "motionblurdrivingcams": "0",
                               "headlightlevel": "2"}, {}, None, None, 240, maxes=mx)
    ids = {x.id: x for x in c}
    assert ids["reflections"].ini == {"NumDynamicCubemaps": "2"}
    assert ids["foliage"].ini == {"FoliageDetail": "2"} and ids["motionblur"].ini == {"MotionBlurDrivingCams": "1"}
    assert "headlights" not in ids  # already at the top


# ------------------------------------------------------------------ v0.41: accuracy, apps, priority, DPC

def _cmpn(label, verdict, a=100, b=100, noise=4.0, pa=10.0, pb=10.0):
    d = (b - a) / a * 100
    return {"variant": label, "verdict": verdict,
            "metrics": {"low1_fps": {"a": a, "b": b, "noise_pct": noise, "delta_pct": d},
                        "frametime_p99_ms": {"a": pa, "b": pb}}}


def test_running_apps_become_paused_vs_running_candidates_never_kept():
    c, sk = tuneall.candidates(flat(), {}, None, None, 240, running={"SimHubWPF.exe", "rtss.exe", "explorer.exe"})
    bg = [x for x in c if x.kind == "background"]
    assert [x.pause for x in bg] == [("simhubwpf.exe",)]
    assert any("RivaTuner" in s["item"] for s in sk)  # never paused: its hook lives inside the sim
    rows = {r["id"]: r for r in tuneall.judge([_cmpn(bg[0].label, "better", 100, 106)], c, 96)}
    r = rows[bg[0].id]
    assert not r["keep"] and r["cost"] and "Close it before racing" in r["line"] and "noise level ±4%" in r["line"]
    s = tuneall.short_summary(list(rows.values()), [], None)
    assert any(l.startswith("Your apps: SimHub costs") for l in s) and s[-1].startswith("To do: close SimHub")
    assert tuneall.combined(c, list(rows.values())) is None


def test_priority_candidate_only_when_not_already_high():
    c, _ = tuneall.candidates(flat(), {}, None, None, 240, win_now={"priority": None})
    p = [x for x in c if x.id == "priority"]
    assert p and p[0].win == {tuneall.PRIORITY: 3} and p[0].kind == "system"
    c, _ = tuneall.candidates(flat(), {}, None, None, 240, win_now={"priority": 3})
    assert not [x for x in c if x.id == "priority"]
    c, _ = tuneall.candidates(flat(), {}, None, None, 240, win_now={})  # couldn't read: not tried
    assert not [x for x in c if x.id == "priority"]


def test_close_calls_are_measured_again_and_disagreement_is_too_close_to_call():
    c, _ = tuneall.candidates(flat(), {}, None, None, 240)
    L = {x.id: x.label for x in c}
    comps = [_cmpn(L["msaa"], "same", 100, 97), _cmpn(L["cars"], "same", 100, 100.5),
             _cmpn(L["shaders"], "worse", 100, 80), _cmpn(L["cap120"], "same", 100, 103)]
    rows = tuneall.judge(comps, c, 96)
    close = tuneall.close_calls(rows, 96)
    assert close[0] == "msaa"          # 1% low 97 against a 96 bar
    assert "cap120" in close           # +3% against ±4% noise
    assert "cars" not in close and "shaders" not in close
    again = tuneall.judge([_cmpn(L["msaa"], "same", 100, 94), _cmpn(L["cap120"], "same", 100, 101)],
                          [x for x in c if x.id in close], 96)
    tuneall.settle(rows, again)
    by = {r["id"]: r for r in rows}
    assert not by["msaa"]["keep"] and by["msaa"]["too_close"] and "too close to call" in by["msaa"]["line"]
    assert by["cap120"].get("checked_twice") and "Measured twice" in by["cap120"]["line"]
    s = tuneall.short_summary(rows, [], None)
    assert any(l.startswith("Too close to call") and "MSAA" in l for l in s)


def test_summary_reports_noise_and_dpc():
    s = tuneall.short_summary([], [], None, {"spread_pct": 6.0, "min": 103, "max": 109},
                              {"dpc_pct": 0.4, "interrupt_pct": 0.2})
    assert any("103 to 109" in l and "±3%" in l for l in s)
    assert any(l.startswith("Driver time (DPC): 0.4%") for l in s)


def test_hklm_keys_restore_through_the_journal(tmp_path):
    from iroptimizer import winswitch

    class B:
        store = {}

        def get(self, k):
            return self.store.get(k)

        def set(self, k, v):
            if v is None:
                self.store.pop(k, None)
            else:
                self.store[k] = v
    b = B()
    w = winswitch.WinSwitch(tmp_path, b)
    w.set({tuneall.PRIORITY: 3})
    assert b.store[tuneall.PRIORITY] == 3
    assert winswitch.WinSwitch(tmp_path, b).restore() and tuneall.PRIORITY not in b.store


def test_make_it_better_pauses_apps_checks_priority_and_puts_everything_back(tmp_path, drs):
    d = tmp_path / "ini"
    d.mkdir()
    f = d / "rendererDX11Monitor.ini"
    f.write_text(INI, encoding="utf-8")
    sim = FakeSim(f)
    calls = []

    class Pauser:
        def __init__(self, _d):
            pass

        def pause(self, names):
            calls.append(("pause", tuple(names)))
            return list(names)

        def resume(self):
            calls.append(("resume",))

    class Win:
        store = {}

        def get(self, k):
            return self.store.get(k)

        def set(self, k, v):
            if v is None:
                self.store.pop(k, None)
            else:
                self.store[k] = v
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, drs_factory=drs, powercfg=FakePowercfg(),
                   refresh=lambda: 240, pauser_factory=Pauser, win_backend=Win(),
                   process_names=lambda: {"CrewChiefV4.exe"}, sim_priority=lambda: "normal")
    r = api.start("tuneall", {"seconds": 0.6})
    assert r["ok"], r
    j = wait_done(api, timeout=180)
    assert j["state"] == "done", j["logs"][-6:]
    out = json.loads((tmp_path / "tune_all.json").read_text(encoding="utf-8"))
    rows = {x["id"]: x for x in out["rows"]}
    assert ("pause", ("crewchiefv4.exe",)) in calls and calls[-1] == ("resume",)
    assert not rows["bg_crewchiefv4.exe"]["keep"]
    assert rows["priority"]["verified"] == "NOT VERIFIED" and not rows["priority"]["keep"]  # sim stayed at normal
    assert tuneall.PRIORITY not in Win.store and not Win.store.get(("reg",))  # put back
