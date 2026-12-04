from __future__ import annotations


def test_audit_and_change_log_see_msaa():
    from iroptimizer import audit, changelog
    snap = {"renderer": {"Graphics Options": {"AntiAliasMethod": "1", "MSAASamples": "4", "MotionBlurDrivingCams": "1"},
                         "Replay Graphics": {"MotionBlurDrivingCams": "1"}}}
    a = changelog.snapshot({"items": audit.iracing_items(snap)})
    assert a["iRacing/MSAASamples"] == "4" and "iRacing/MotionBlurDrivingCams" in a
    snap["renderer"]["Graphics Options"]["MSAASamples"] = "2"
    b = changelog.snapshot({"items": audit.iracing_items(snap)})
    assert [d["name"] for d in changelog.diff(a, b)] == ["MSAASamples"]
