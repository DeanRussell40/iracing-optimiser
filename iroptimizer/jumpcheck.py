"""Finds which graphics setting makes iRacing ignore the replay controls.

On Dean's PC the floor check's "Lowest graphics" launch ignored every pause and jump the app sent, while launches on
his own settings obeyed them. This test reopens the replay on different sets of those settings and halves the list
until one setting (or a small group) is left that still breaks the controls. The floor check then leaves it out.

trial(changes) closes iRacing, applies changes (on top of the user's settings), reopens the replay and returns
{"pause_ok": bool, "jump_ok": bool, ...}. Settings are put back by the caller.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

RESULT = "jump_check.json"


def broken(r: dict) -> bool:
    return not (r.get("pause_ok") and r.get("jump_ok"))


def find(keys: dict[str, str], trial: Callable[[dict], dict], log: Callable[[str], None] = print,
         max_trials: int = 14) -> dict:
    """Runs the trials and returns {"verdict", "culprits", "trials", "text"}."""
    trials: list[dict] = []

    def run(changes: dict, label: str) -> bool:
        if len(trials) >= max_trials:
            raise RuntimeError("too many trials")
        log(f"Trial {len(trials) + 1}: {label}")
        r = trial(changes)
        bad = broken(r)
        trials.append({"label": label, "changes": changes, **r, "broken": bad})
        log(f"Trial {len(trials)}: {'iRacing IGNORED the replay controls' if bad else 'replay controls worked'}"
            f" (pause {'ok' if r.get('pause_ok') else 'ignored'}, jump {'ok' if r.get('jump_ok') else 'ignored'}).")
        return bad

    def out(verdict, culprits, text):
        return {"verdict": verdict, "culprits": culprits, "trials": trials, "text": text,
                "t": time.strftime("%Y-%m-%dT%H:%M:%S")}

    try:
        if run({}, "your settings"):
            return out("broken_always", [], "iRacing ignored the replay controls even on your own settings after a "
                                            "restart, so the graphics settings are not the cause.")
        if not run(dict(keys), "all lowest settings"):
            return out("not_reproduced", [], "This time iRacing obeyed the replay controls on the lowest settings "
                                             "too, so the problem didn't happen and nothing could be narrowed down.")
        cand = list(keys)
        while len(cand) > 1:
            half, rest = cand[:len(cand) // 2], cand[len(cand) // 2:]
            if run({k: keys[k] for k in half}, f"{len(half)} of them: " + ", ".join(half)):
                cand = half
            elif run({k: keys[k] for k in rest}, f"{len(rest)} of them: " + ", ".join(rest)):
                cand = rest
            else:
                return out("combination", cand, "No single group broke the controls on its own; it takes a "
                                                 "combination of: " + ", ".join(cand) + ".")
        others = {k: v for k, v in keys.items() if k not in cand}
        ok_without = not run(others, "all lowest settings except " + cand[0]) if others else True
        if ok_without:
            return out("found", cand, f"{cand[0]}={keys[cand[0]]} makes iRacing ignore the replay controls. "
                                      "Every other lowest setting is fine, so the floor check now leaves it out.")
        return out("found_partly", cand, f"{cand[0]}={keys[cand[0]]} breaks the replay controls, but so does "
                                         "something else in the rest of the list.")
    except RuntimeError as e:
        if "too many trials" not in str(e):
            raise
        return out("unfinished", [], "Stopped after too many trials without a clear answer.")


def save(state_dir: Path, result: dict) -> None:
    try:
        (Path(state_dir) / RESULT).write_text(json.dumps(result, default=str), encoding="utf-8")
    except OSError:
        pass


def avoid(state_dir: Path) -> list[str]:
    """Settings the floor check must leave out (found by an earlier jump check)."""
    try:
        r = json.loads((Path(state_dir) / RESULT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return list(r.get("culprits") or []) if r.get("verdict") == "found" else []
