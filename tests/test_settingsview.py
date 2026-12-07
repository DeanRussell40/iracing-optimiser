from iroptimizer import settingsview, tuneall


def test_statuses(tmp_path):
    rows = [{"id": "msaa", "label": "MSAA 2x to 4x", "keep": False, "verdict": "worse", "low1": [106, 98]},
            {"id": "mirrordetail", "label": "Mirror detail high", "keep": True, "verdict": "same", "low1": [106, 106]},
            {"id": "llm_ultra", "label": "Ultra", "keep": False, "verdict": None, "low1": [None, None]}]
    settingsview.remember(tmp_path, rows, "2026-12-06")
    meas = settingsview.measured(tmp_path)
    assert set(meas) == {"msaa", "mirrordetail"}       # not-measured rows aren't remembered
    g = {"MSAASamples": "2", "MirrorDetail": "1", "CrowdDetail": "3", "FoliageDetail": "1", "MaxCarsToDraw": "28"}
    mx = {"MirrorDetail": 1, "CrowdDetail": 3, "FoliageDetail": 2}
    out = settingsview.build(g, mx, None, {"plan": "Ultimate", "gamemode": 1, "hags": 2}, meas)
    ir = {r["name"]: r for r in out["sections"][0]["rows"]}
    assert ir["Anti-aliasing (MSAA)"]["status"] == "best"
    assert ir["Mirror detail"]["status"] == "top" and ir["Crowd"]["status"] == "top"
    assert ir["Grass and trees"]["status"] == "untested"
    assert all(r["status"] == "unknown" for r in out["sections"][1]["rows"])   # NVIDIA not readable
    w = {r["name"]: r for r in out["sections"][2]["rows"]}
    assert w["Game Mode"]["value"] == "On" and w["Hardware GPU scheduling"]["value"] == "On"


def test_nvidia_values_readable():
    from iroptimizer import nvdrs
    nv = {"nv:fps": 120, "nv:vsync": 0x08416747, "nv:fxaa": 0, "nv:texq": 0}
    out = settingsview.build({}, {}, nv, {}, {"drvcap": {"keep": False, "verdict": "same", "label": "cap"}})
    r = {x["name"]: x for x in out["sections"][1]["rows"]}
    assert r["Max frame rate"]["value"] == "120 FPS" and r["Max frame rate"]["status"] == "best"
    assert r["Vertical sync"]["value"] == "Off" and r["FXAA"]["value"] == "Off"
    assert r["MFAA"]["status"] == "unknown"


def test_every_test_maps_to_settings():
    for gid, *_ in tuneall.QUALITY_GROUPS:
        assert gid in settingsview.TEST_KEYS
