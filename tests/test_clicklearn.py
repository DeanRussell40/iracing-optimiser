"""Learned reopen clicks and the saved start point."""
from __future__ import annotations

import json

from iroptimizer import bench, clicklearn
from iroptimizer.clicklearn import Reopener
from test_simrestart import FakeSim, _short, ini_dir  # noqa: F401  (_short: short runs)
from test_ui import make_api, wait_done

PATCH = bytes([100]) * (clicklearn.PATCH_W * clicklearn.PATCH_H)


class Rec:
    def __init__(self, clicks, sim_at):
        self.clicks, self.sim_started_at, self.stopped = clicks, sim_at, False

    def stop(self):
        self.stopped = True


class Screen:
    """A fake iRacing window at (100, 50), 1000 x 600, whose pixels are `look` everywhere."""
    def __init__(self, look=PATCH, client=(100, 50, 1000, 600)):
        self.look, self.client, self.clicked, self.sim = look, client, [], False
        self.rec = None

    def record_clicks(self):
        return self.rec

    def find_ui(self):
        return 1 if self.client else None

    def client_rect(self, w):
        return self.client

    def foreground(self, w):
        pass

    def move(self, x, y):
        pass

    def grab(self, x, y, w, h):
        return self.look

    def click(self, x, y):
        self.clicked.append((x, y))
        self.sim = True

    def sim_running(self):
        return self.sim


def click(t, x, y, inside=True):
    return {"t": t, "inside": inside, "x": x, "y": y, "client": [1000, 600], "pw": clicklearn.PATCH_W,
            "ph": clicklearn.PATCH_H, "patch": PATCH}


def nowait(_s):
    return False


def test_learns_the_last_clicks_before_the_sim_started(tmp_path):
    scr = Screen()
    r = Reopener(tmp_path, scr)
    scr.rec = Rec([click(1, 5, 5), click(50, 10, 10, inside=False), click(80, 300, 200), click(82, 400, 220),
                   click(200, 1, 1)], sim_at=83)
    r.learn_start()
    assert r.learn_finish() == 2  # the old click (over 20 s before) and the one after the sim started are left out
    steps = r.recipe()["steps"]
    assert [(s["x"], s["y"]) for s in steps] == [(300, 200), (400, 220)] and steps[1]["gap_s"] == 2.0


def test_nothing_learned_when_the_sim_never_started(tmp_path):
    scr = Screen()
    r = Reopener(tmp_path, scr)
    scr.rec = Rec([click(1, 5, 5)], sim_at=None)
    r.learn_start()
    assert r.learn_finish() == 0 and not r.has_recipe()


def learned(tmp_path, scr):
    r = Reopener(tmp_path, scr, clock=iter(range(0, 10_000, 5)).__next__)
    scr.rec = Rec([click(10, 300, 200)], sim_at=11)
    r.learn_start()
    r.learn_finish()
    return r


def test_replays_the_click_in_window_coordinates(tmp_path):
    scr = Screen()
    r = learned(tmp_path, scr)
    scr.client = (200, 100, 1000, 600)  # the window moved; same size, so the click follows it
    assert r.replay(nowait) == (True, "")
    assert scr.clicked == [(500, 300)]


def test_clicks_nothing_when_the_window_looks_different(tmp_path):
    scr = Screen()
    r = learned(tmp_path, scr)
    scr.look = bytes([200]) * len(PATCH)
    ok, why = r.replay(nowait)
    assert not ok and "doesn't look the same" in why and scr.clicked == []
    scr.look, scr.client = PATCH, (100, 50, 800, 600)  # window size changed
    ok, why = r.replay(nowait)
    assert not ok and scr.clicked == []


# ---------------------------------------------------------------- in a test run

class FakeReopener:
    def __init__(self, recipe, works=True):
        self.recipe_, self.works, self.calls = recipe, works, []

    def has_recipe(self):
        return self.recipe_

    def replay(self, stop_wait, log=print):
        self.calls.append("replay")
        return (True, "") if self.works else (False, "the iRacing window doesn't look the same")

    def learn_start(self):
        self.calls.append("learn")

    def learn_stop(self):
        pass

    def learn_finish(self):
        self.calls.append("saved")
        self.recipe_ = True
        return 1


def test_restart_check_reopens_by_itself_once_learned(tmp_path):
    f = ini_dir(tmp_path) / "rendererDX11Monitor.ini"
    sim = FakeSim(f)
    ro = FakeReopener(recipe=False)
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=ro)
    assert api.start("restart", {"seconds": 0.2, "runs": 3, "warmup": 0})["ok"]
    j = wait_done(api)
    assert j["state"] == "done", j["logs"][-4:]
    assert ro.calls[:2] == ["learn", "saved"] and ro.calls[2:] == ["replay"] * 3  # asked once, then automatic
    assert any("next time it's automatic" in l["text"] for l in j["logs"])


def test_failed_auto_reopen_falls_back_to_asking(tmp_path):
    f = ini_dir(tmp_path) / "rendererDX11Monitor.ini"
    sim = FakeSim(f)
    ro = FakeReopener(recipe=True, works=False)
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=ro)
    assert api.start("restart", {"seconds": 0.2, "runs": 3, "warmup": 0})["ok"]
    j = wait_done(api)
    assert j["state"] == "done"
    assert ro.calls[:3] == ["replay", "learn", "saved"]
    assert any("Couldn't reopen it by itself" in l["text"] for l in j["logs"])


# ---------------------------------------------------------------- saved start point

class D:
    def __init__(self, rid="88766485"):
        self.rid = rid

    def replay_id(self):
        return self.rid


def test_start_point_is_saved_and_used_after_a_fresh_open(tmp_path):
    p = tmp_path / "start_points.json"
    cam = bench.Camera(3, "12", 4, 1)
    assert bench.start_point(p, D(), 250_000, cam) == (250_000, cam)  # placed by the user: saved
    assert json.loads(p.read_text())["88766485"]["frame"] == 250_000
    other = bench.Camera(0, "0", 1, 1)
    assert bench.start_point(p, D(), 12, other) == (250_000, cam)  # just opened: jumps to the saved spot
    assert bench.start_point(p, D(), 300_000, other) == (300_000, other)  # placed somewhere new: that wins
    assert bench.start_point(p, D("1"), 12, other) == (12, other)  # another replay: nothing saved
    assert bench.start_point(p, object(), 12, other) == (12, other)  # driver can't tell the replay


# ---------------------------------------------------------------- Tests tab steps

def test_tests_tab_steps_in_order_with_status(tmp_path):
    api = make_api(tmp_path, sim_ctl=FakeSim(None), sim_running=lambda: False, reopener=FakeReopener(False))
    p = api.view()["picker"]
    assert [s["test"] for s in p["steps"]] == ["restart", "floorprobe", "costrank", "pick"]
    assert p["next"] == "restart" and all(s["status"] == "not_run" for s in p["steps"])
    assert "1:32" in p["steps"][0]["needs"] and "click Watch" in p["steps"][1]["needs"]
    (tmp_path / "restart_check.json").write_text(json.dumps({"t": "2026-11-28T20:00:00", "passed": False,
                                                             "text": "Failed: B is worse."}))
    p = api.view()["picker"]
    assert p["steps"][0]["status"] == "failed" and p["next"] == "restart" and "can't be trusted" in p["warn"]
    (tmp_path / "restart_check.json").write_text(json.dumps({"t": "2026-11-28T20:00:00", "passed": True, "text": "ok"}))
    api._reopener = FakeReopener(True)
    api._last_fail = {"floorprobe": {"t": "2026-11-28T21:00:00", "text": "Failed: boom"}}
    p = api.view()["picker"]
    assert p["steps"][0]["status"] == "passed" and p["steps"][1]["status"] == "failed" and p["next"] == "floorprobe"
    assert "automatic" in p["steps"][1]["needs"] and not p["warn"]


def test_restart_check_saves_pass_or_fail(tmp_path):
    f = ini_dir(tmp_path) / "rendererDX11Monitor.ini"
    sim = FakeSim(f)
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=FakeReopener(True))
    assert api.start("restart", {"seconds": 0.2, "runs": 3, "warmup": 0})["ok"]
    assert wait_done(api)["state"] == "done"
    rc = json.loads((tmp_path / "restart_check.json").read_text())
    assert rc["text"].startswith(("Passed", "Failed")) and api.view()["picker"]["steps"][0]["status"] in ("passed", "failed")


def test_reopen_that_opens_another_replay_is_retried(tmp_path):
    """Floor check on Dean's PC: the second automatic reopen seemed to open another replay, so every jump to the
    test's start was ignored. The app now checks which replay opened and reopens until it is the right one."""
    from test_ui import FakeDriver
    opened = ["88766485"]
    plan = iter(["88766485", "12345", "88766485", "88766485", "88766485"])  # 2nd reopen lands on another replay

    class Sim(FakeSim):
        def wait_for_replay(self, driver, stop_wait, timeout_s=0):
            opened[0] = next(plan)
            super().wait_for_replay(driver, stop_wait, timeout_s)

    class Drv(FakeDriver):
        def replay_id(self): return opened[0]

    sim = Sim(ini_dir(tmp_path) / "rendererDX11Monitor.ini")
    ro = FakeReopener(True)
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=ro)
    api._driver_factory = Drv
    assert api.start("restart", {"seconds": 0.2, "runs": 3, "warmup": 0})["ok"]
    j = wait_done(api)
    assert j["state"] == "done", j["logs"][-4:]
    assert any("opened a different replay (12345) instead of the test's (88766485)" in l["text"] for l in j["logs"])


def test_test_stops_when_the_wrong_replay_keeps_opening(tmp_path):
    from test_ui import FakeDriver
    n = [0]

    class Sim(FakeSim):
        def wait_for_replay(self, driver, stop_wait, timeout_s=0):
            n[0] += 1
            super().wait_for_replay(driver, stop_wait, timeout_s)

    class Drv(FakeDriver):
        def replay_id(self): return "88766485" if n[0] == 0 else "12345"

    sim = Sim(ini_dir(tmp_path) / "rendererDX11Monitor.ini")
    api = make_api(tmp_path, sim_ctl=sim, sim_running=lambda: sim.running, reopener=FakeReopener(True))
    api._driver_factory = Drv
    assert api.start("restart", {"seconds": 0.2, "runs": 3, "warmup": 0})["ok"]
    j = wait_done(api)
    assert j["state"] == "error" and n[0] == 3
    assert "kept opening a different replay" in j["logs"][-1]["text"] or \
        any("kept opening a different replay" in l["text"] for l in j["logs"])
