#!/usr/bin/env python3
"""Verify model/vr_profile_merge.py, which makes one save of two when staff join a learner's accounts: nothing played on
either side is lost, a reset still counts, merging again changes nothing, and a broken save never stops it.

It needs no app and no database: merge() only works on the saves it is given.

Usage:  python scripts/verify/verify_vr_profile_merge.py        (from the flask repo root)
Exit:   0 all checks passed, 1 otherwise.
"""
import copy, importlib.util, json, os, random, sys
from datetime import datetime

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
spec = importlib.util.spec_from_file_location("vr_profile_merge", os.path.join(REPO, "model", "vr_profile_merge.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
merge = module.merge

NOW = datetime(2026, 12, 26, 20, 0, 0, 500000)
_failures = []


def check(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + label + (f"   [{detail}]" if detail and not cond else ""))
    if not cond:
        _failures.append(label)


def at(day, hour=10):
    return f"2026-12-{day:02d}T{hour:02d}:00:00.000Z"


def result(best=50, last=50, day=1, **more):
    return {"best_score": best, "last_score": last, "attempts": 1, "completions": 1, "best_time_s": 60, "completed_at": at(day), "hints": 0, **more}


def save(uid, day, **parts):
    """A save in the game's shape (vr-game scripts/save/save_service.gd, schema 2)."""
    return {"schema_version": 2, "learner_uid": uid, "updated_at": at(day), "free_play": {},
            "story": {name: {"current": "", "completed": [], "results": {}} for name in ("irl", "cloud", "bridge")},
            "open_world": {"layout": [], "unlocked_items": [], "saved_at": ""}, "reset_at": {},
            "activity": {"days": [], "notes": [], "seen": []},
            "settings": {"input": "controllers", "comfort": "standing", "pointer_hand": "right"}, **parts}


def chapter(current="", completed=(), results=None, **more):
    return {"current": current, "completed": list(completed), "results": results or {}, **more}


def without_stamp(data):
    return {key: value for key, value in data.items() if key != "updated_at"}


def main():
    # ---- the save itself
    old, new = save("ana", 3), save("ana-ocs", 9, schema_version=3)
    before = copy.deepcopy((old, new))
    out = merge(old, new, NOW)
    check("neither save is changed", (old, new) == before)
    check("the higher schema_version, and the kept account's learner_uid", (out["schema_version"], out["learner_uid"]) == (3, "ana"), out)
    check("updated_at is now, written like the game does", out["updated_at"] == "2026-12-26T20:00:00.500Z", out["updated_at"])
    for ahead in ("2027-06-01T10:00:00.123Z", "2027-06-01T10:00:00Z", "2027-06-01T10:00:00.999Z", "2026-12-26T20:00:00.500Z"):
        stamp = merge(save("ana", 3), save("x", 1, updated_at=ahead), NOW)["updated_at"]
        check(f"and after {ahead}, from a device whose clock is ahead", stamp > ahead and module._time(stamp) == stamp, stamp)

    # ---- results
    a = result(best=90, last=20, day=2, attempts=5, hints=1, completions=2, best_time_s=40, medal="old", only_old=1)
    b = result(best=70, last=65, day=5, attempts=2, hints=3, completions=1, best_time_s=0, medal="new")
    for label, kept, other in (("kept", {"m": a, "k": result()}, {"m": b, "o": result()}), ("other", {"m": b, "k": result()}, {"m": a, "o": result()})):
        out = merge(save("ana", 3, free_play=kept), save("x", 9, free_play=other), NOW)["free_play"]
        check(f"a mission on both sides, the {label} one played first: the best of each, and the last run's own fields",
              out["m"] == {**result(best=90, last=65, day=5, attempts=5, hints=3, completions=2, best_time_s=40), "medal": "new", "only_old": 1}, out["m"])
        check("a mission on one side only stays as it was", out["k"] == out["o"] == result())
    same = merge(save("ana", 3, free_play={"m": result(last=1, tag="kept")}), save("x", 9, free_play={"m": result(last=2, tag="other")}), NOW)
    check("two runs at the same time: the newer save's", (same["free_play"]["m"]["last_score"], same["free_play"]["m"]["tag"]) == (2, "other"))
    same = merge(save("ana", 9, free_play={"m": result(last=1)}), save("x", 9, free_play={"m": result(last=2)}), NOW)
    check("and with two saves of the same time, the kept account's", same["free_play"]["m"]["last_score"] == 1)

    # ---- Story
    kept = save("ana", 3, story={"irl": chapter("c", ["a", "b"], {"a": result(), "b": result(best=10)}, badge="kept"), "mars": chapter("m1")})
    other = save("x", 9, story={"irl": chapter("z", ["b", "x"], {"b": result(best=99), "x": result()}), "cloud": chapter("", ["n"], {"n": result()})})
    story = merge(kept, other, NOW)["story"]
    check("a chapter has every step from both, each once and in order", story["irl"]["completed"] == ["a", "b", "x"], story["irl"])
    check("with every result, and the best of a shared one", set(story["irl"]["results"]) == {"a", "b", "x"} and story["irl"]["results"]["b"]["best_score"] == 99)
    check("the place on the roadmap is the newer save's", story["irl"]["current"] == "z")
    check("a chapter's unknown field, and a chapter only one side has, stay", story["irl"]["badge"] == "kept" and story["mars"]["current"] == "m1" and story["cloud"]["completed"] == ["n"])
    check("an empty place takes the other side's", merge(save("ana", 9), kept, NOW)["story"]["irl"]["current"] == "c")

    # ---- resets
    results = {"before": result(day=2), "after": result(day=6), "never": {**result(), "completed_at": ""}}
    reset = save("ana", 9, reset_at={"story": at(4), "free_play": at(4)}, free_play={"mine": result(day=1)})
    behind = save("x", 8, free_play=results, reset_at={"free_play": at(1)},
                  story={"irl": chapter("p", ["before", "after"], {k: results[k] for k in ("before", "after")}), "cloud": chapter("q", ["before"], {"before": results["before"]})},
                  activity={"days": ["2026-12-02"], "notes": ["n1"], "seen": ["finale_irl", "intro"]})
    for kept, other in ((reset, behind), (behind, reset)):
        out = merge(kept, other, NOW)
        check("a reset takes away what the other side did before it, and only that", set(out["free_play"]) == {"mine", "after"}, list(out["free_play"]))
        check("in the Story too, with the steps and the place of a chapter with none left",
              out["story"]["irl"]["completed"] == ["after"] and set(out["story"]["irl"]["results"]) == {"after"} and out["story"]["irl"]["current"] == "p"
              and out["story"]["cloud"] == chapter(), out["story"])
        check("the endings watched before it go, and the rest of the activity stays", out["activity"] == {"days": ["2026-12-02"], "notes": ["n1"], "seen": ["intro"]}, out["activity"])
        check("the later reset is kept", out["reset_at"] == {"story": at(4), "free_play": at(4)}, out["reset_at"])
    out = merge(save("ana", 9, reset_at={"story": at(4)}), save("x", 3, free_play=results), NOW)
    check("a Story reset takes nothing from Free Play", set(out["free_play"]) == set(results))
    out = merge(reset, save("x", 8, story={"irl": chapter("", ["after"], {"after": results["after"]})}, activity={"seen": ["finale_irl"]}), NOW)
    check("an ending stays when the reset took none of that side's steps", out["activity"]["seen"] == ["finale_irl"])
    out = merge(save("ana", 9, reset_at={"free_play": "zzz", "story": 5}), save("x", 3, free_play=results), NOW)
    check("a reset that isn't a time takes nothing away", set(out["free_play"]) == set(results) and out["reset_at"] == {}, out["reset_at"])

    # ---- Open World, activity, settings and the rest
    def desk(item, day=None):
        return {"layout": [{"item": item}] if item else [], "unlocked_items": [item], "saved_at": at(day) if day else ""}
    for label, one, two, wanted in (("the desk changed last", desk("k", 5), desk("o", 2), "k"), ("a desk with a time over one without", desk("k", 1), desk("o"), "k"),
                                    ("without times, the newer save's", desk("k"), desk("o"), "o"), ("but not an empty one over a real one", desk("k"), desk(None), "k")):
        out = merge(save("ana", 3, open_world=one), save("x", 9, open_world=two), NOW)["open_world"]
        check(f"Open World: {label}, whole", out["unlocked_items"] == [wanted], out)
    days = [f"{year}-{month:02d}-{day:02d}" for year in (2025, 2026) for month in range(1, 13) for day in range(1, 29)]
    out = merge(save("ana", 3, activity={"days": days[::2], "notes": ["b", "a", 5], "worked_out": ["t2 d", "t1 d"], "future": [{"x": 1}]}),
                save("x", 9, activity={"days": days[1::2] + ["soon", "2026-W01-1", 7, None], "notes": ["c", "a", ""], "worked_out": ["t1 d"], "future": [{"x": 1}, {"x": 2}]}), NOW)["activity"]
    check("the days of both, once, sorted, and the newest 400", out["days"] == days[-400:], len(out["days"]))
    check("every other list has what is on either side, a newer game's too", (out["notes"], out["worked_out"], out["future"]) == (["a", "b", "c"], ["t1 d", "t2 d"], [{"x": 1}, {"x": 2}]), out)
    mine = {"input": "hands", "volume": 0.2, "desk_anchor": [1, 2]}
    theirs = {"input": "controllers", "comfort": "seated", "volume": 0.9, "sound": "off", "vibration": "off"}
    out = merge(save("ana", 3, settings=mine), save("x", 9, settings=theirs), NOW)["settings"]
    check("the newer save's settings, but the device's own are the kept account's or left out", out == {"input": "controllers", "comfort": "seated", "volume": 0.2, "desk_anchor": [1, 2]}, out)
    check("an older save's settings are not mixed in", merge(save("ana", 9, settings=mine), save("x", 3, settings=theirs), NOW)["settings"] == mine)
    out = merge(save("ana", 3, extra={"k": 1}), save("x", 9, extra={"o": 1}, more=[1]), NOW)
    check("unknown parts stay, and the kept account's when both have one", (out["extra"], out["more"]) == ({"k": 1}, [1]))
    out = merge({"schema_version": 1, "tasks": {"m": result(best=80)}, "updated_at": at(1)}, save("x", 9, free_play={"m": result()}), NOW)
    check("the results of a save from the game's first version count too", out["free_play"]["m"]["best_score"] == 80 and out["schema_version"] == 2 and "tasks" not in out, out)

    # ---- broken saves, and saves with anything in them
    full = save("x", 9, free_play=results, story={"irl": chapter("p", ["after"], {"after": results["after"]})}, settings=theirs, activity={"days": ["2026-12-02"]}, open_world=desk("o", 2))
    broken = [None, [], "text", 7, {}] + [save("ana", 3, **{part: bad}) for part in ("free_play", "story", "open_world", "reset_at", "activity", "settings", "updated_at", "schema_version", "learner_uid")
                                          for bad in (None, 5, "text", [1], {"m": None}, {"irl": 3}, {"m": [2]})]
    broken += [save("ana", 3, story={"irl": {"current": 4, "completed": "ab", "results": [1]}}), save("ana", 3, free_play={"after": {"best_score": "9", "completed_at": 7, "best_time_s": float("inf")}}),
               save("ana", 3, activity={"days": 4, "seen": {"a": 1}}, reset_at={"story": at(1)})]
    lost = []
    for bad in broken:
        for kept, other in ((bad, full), (full, bad), (bad, bad)):
            try:
                out = merge(kept, other, NOW)
                json.dumps(out)
                if full in (kept, other) and not (set(results) <= set(out["free_play"]) and "after" in out["story"]["irl"]["completed"]):
                    lost.append(bad)
            except Exception as error:
                lost.append((bad, repr(error)))
    check(f"{len(broken)} broken saves on either side: none stops the merge or loses the good save's results", not lost, lost[:2])

    pick = random.Random(26)

    def any_save(uid):
        def any_results():
            return {m: result(best=pick.randint(0, 100), last=pick.randint(0, 100), day=pick.randint(1, 9), best_time_s=pick.choice([0, 30, 90]), tag=pick.random()) for m in "abcde" if pick.random() < .6}

        def any_chapter():
            found = any_results()
            return chapter(pick.choice(["", "a", "b"]), pick.sample(sorted(found), len(found)), found)
        return save(uid, pick.randint(1, 9), free_play=any_results(), story={name: any_chapter() for name in ("irl", "cloud") if pick.random() < .8},
                    reset_at={mode: at(pick.randint(1, 9)) for mode in ("story", "free_play") if pick.random() < .3},
                    open_world=pick.choice([desk("k", pick.randint(1, 9)), desk(uid), desk(None)]), settings={"input": uid, **({"volume": pick.random()} if pick.random() < .5 else {})},
                    activity={"days": pick.sample(days, 5), "seen": pick.sample(["finale_irl", "finale_cloud", "x"], 2)})
    again, dropped = 0, 0
    for _ in range(2000):
        kept, other = any_save("ana"), any_save("x")
        once = merge(kept, other, NOW)
        again += without_stamp(merge(once, other, NOW)) != without_stamp(once) or merge(once, other, NOW)["updated_at"] <= once["updated_at"]
        for side in (kept, other):
            for mission, found in side["free_play"].items():
                if found["completed_at"] > once["reset_at"].get("free_play", "") and once["free_play"].get(mission, {"best_score": -1})["best_score"] < found["best_score"]:
                    dropped += 1
    check("2000 pairs of made-up saves: merging the same save in again changes only updated_at", again == 0, again)
    check("and no result or best score is lost that no reset took away", dropped == 0, dropped)

    print(f"\n{'ALL PASSED' if not _failures else f'{len(_failures)} FAILED'}")
    sys.exit(1 if _failures else 0)


if __name__ == "__main__":
    main()
