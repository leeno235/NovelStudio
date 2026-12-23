"""Run with python -B -m docs.examples.time_scope_trial. Temporary SQLite, fixed candidates.

Probe T2–T4, including whether an unconfirmed edit can change effective coverage.
Exit 1 for a reproduced violation. A refusal alone does not verify the preview UI.
"""
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from backend.app import assist, database, settings, story_time, timeline
from backend.app.setting_ai import ExtractedSetting, ExtractionResult


def example(pid):
    with closing(database.get_connection()) as db, db:
        db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,'','')", (pid, f"样本{pid}"))
    ids = {}
    for name, earlier, later in [("A","",""), ("B","A",""), ("C","B",""), ("D","C",""), ("X","A","C")]:
        data = timeline.add_event(pid, timeline.Event(
            revision=len(ids), title=name, predecessors=[ids[x] for x in earlier],
            successors=[ids[x] for x in later]))
        ids[name] = data["events"][-1]["id"]
    return ids


def link(pid, ids, direction, **options):
    parents = "AB" if direction == "B→X" else "A"
    children = "BC" if direction == "X→B" else "C"
    return timeline.edit_event(pid, ids["X"], timeline.Event(
        revision=timeline.timeline(pid)["revision"], title="X",
        predecessors=[ids[x] for x in parents], successors=[ids[x] for x in children]), **options)


def proposal(pid, ids, start="B"):
    src = settings.save_setting_input(pid, settings.SettingInput(original_text="林岚是向导", focus_event=ids[start]))
    fixed = ExtractionResult(candidates=[ExtractedSetting(subject="林岚", attribute="职业", value="向导")])
    with patch.object(settings, "extract_settings", return_value=fixed):
        candidate, = settings.extract_setting_input(pid, src["id"])["candidates"]
    return settings.review_candidate(pid, candidate, start_event=ids[start], end_event=ids["C"])

def state(pid, ids, start="B"):
    graph = timeline.timeline(pid)
    with closing(database.get_connection()) as db:
        active = story_time.covers(ids[start], ids["C"], *story_time.graph(db, pid))
        plan = db.execute("SELECT * FROM setting_submissions WHERE project_id=? ORDER BY rowid DESC", (pid,)).fetchone()
        history = db.execute("SELECT count(*) FROM setting_history WHERE project_id=?", (pid,)).fetchone()[0]
    hits = {}
    for event, ident in ids.items():
        rows = assist.lookup(pid, "林岚", [], focus_event=ident)
        if rows:
            assert len(rows) == 1 and rows[0].endswith("职业 = 向导"), rows
            hits[event] = rows[0]
    return dict(revision=graph["revision"], edges=graph["edges"],
                coverage=[k for k,n in ids.items() if n in active], hits=hits,
                submission=plan["id"] if plan else None, applied=plan["applied_at"] if plan else None,
                planFields=list(json.loads(plan["authorized_plan_json"])) if plan else [],
                history=history, facts=[(s["id"],s["version"]) for s in settings.list_settings(pid)])


def t4(pid, mode):
    ids = example(pid)
    plan = proposal(pid, ids)
    def submit():
        return settings.confirm_setting_changes(pid, mode, plan)

    result = dict(nodes=ids,request=plan.model_dump())
    if mode != "already-applied":
        with patch.object(settings, "validate_times", side_effect=sqlite3.OperationalError("temporary")):
            try:
                submit()
            except HTTPException as err:
                assert err.status_code == 503
                result["interruption"] = [err.status_code, err.detail]
            else:
                raise AssertionError("未触发模拟中断")
    else:
        result["firstReceipt"] = submit()
    before = state(pid, ids)
    assert before["submission"] == mode and before["coverage"] == ["B"]
    assert list(before["hits"]) == (["B"] if mode == "already-applied" else [])
    result["before"] = before
    if mode != "unchanged":
        try:
            link(pid, ids, "B→X")
        except HTTPException as err:
            result["editError"] = [err.status_code, err.detail]
    changed = state(pid, ids)
    result["afterEdit"] = changed
    if mode == "interrupted":
        assert changed["coverage"] == ["B","X"] and not changed["facts"]
    try:
        result["receipt"] = submit()
        result["replay"] = submit()
    except HTTPException as err:
        result["retryError"] = [err.status_code, err.detail]
    final = state(pid, ids)
    result["final"] = final
    if mode == "interrupted":
        ok = (result.get("retryError", [None])[0] == 409 and not final["applied"]
              and not final["facts"] and not final["hits"] and not final["history"])
    else:
        ok = (list(final["hits"]) == ["B"] and final["revision"] == before["revision"]
              and len(final["facts"]) == 1 and not final["history"] and "receipt" in result
              and result.get("firstReceipt",result["receipt"]) == result["receipt"] == result.get("replay"))
    if mode == "interrupted" and ok:
        with closing(database.get_connection()) as db:
            source_id = db.execute("SELECT id FROM setting_inputs WHERE project_id=?", (pid,)).fetchone()[0]
        row, = settings.read_setting_input(pid, source_id)["candidates"]
        replacement = settings.review_candidate(pid, row, start_event=ids["B"], end_event=ids["C"])
        receipt = settings.confirm_setting_changes(pid, "replacement", replacement)
        assert receipt == settings.confirm_setting_changes(pid, "replacement", replacement)
        result["replacementRequest"] = replacement.model_dump()
        result["replacement"] = receipt
        try:
            submit()
        except HTTPException as err:
            assert err.status_code == 409
        else:
            raise AssertionError("旧授权被再次启用")
        result["afterReplacement"] = new = state(pid,ids)
        assert list(new["hits"]) == ["B","X"] and len(new["facts"]) == 1 and not new["history"]
    if mode == "already-applied" and ok:
        assert result.get("editError", [None])[0] == 409
        preview = link(pid,ids,"B→X",preview=True)
        assert any(f"#{ids['X']} X" in c["locations"] for c in preview["changes"])
        assert state(pid,ids) == before
        result["preview"] = preview["changes"]
        result["cancelUnchanged"] = True
        again = link(pid,ids,"B→X",preview=True)
        link(pid,ids,"B→X",proof=again["proof"])
        result["afterConfirmation"] = new = state(pid,ids)
        assert new["revision"] == 6 and new["facts"] == before["facts"]
        assert list(new["hits"]) == ["B","X"] and submit() == result["firstReceipt"]
        assert state(pid,ids) == new
    result["unsafeChangeOrUnexpectedResult"] = not ok
    return result


def run():
    from backend.app import main  # Startup only after redirecting the database.

    result = {"T2":[]}
    for pid, (start, edge) in enumerate(((s,d) for s in "BA" for d in ("未定","X→B","B→X")),1):
        ids = example(pid)
        if edge != "未定":
            link(pid, ids, edge)
        settings.confirm_setting_changes(pid, f"t2-{pid}", proposal(pid, ids, start))
        observed = state(pid, ids, start)
        expected = ["A","B","X"] if start == "A" else (["B","X"] if edge == "B→X" else ["B"])
        assert observed["coverage"] == list(observed["hits"]) == expected
        result["T2"].append(dict(start=start, relation=edge, expected=expected, actual=observed))
    pid = 7
    ids = example(pid)
    a,b,x,d = (ids[k] for k in "ABXD")
    settings.confirm_setting_changes(pid, "t3", proposal(pid, ids))
    data = timeline.add_event(pid, timeline.Event(revision=5,title="Y",predecessors=[a],successors=[x]))
    ids["Y"] = data["events"][-1]["id"]
    prior = state(pid, ids)
    assert not any(b in group and x in group for group in data["layers"])
    assert b not in story_time.trace(data["edges"], x) and x not in story_time.trace(data["edges"], b)
    try:
        timeline.add_event(pid, timeline.Event(revision=6,title="逆序",predecessors=[d],successors=[a]))
    except HTTPException as err:
        assert err.status_code == 409 and "循环" in err.detail
        result["T3"] = dict(nodes=ids,layers=data["layers"],before=prior,
                            error=[err.status_code,err.detail],after=state(pid, ids))
    else:
        raise AssertionError("未拒绝环路")
    assert timeline.timeline(pid) == data and prior == result["T3"]["after"]
    result["T4"] = {mode:t4(i,mode) for i,mode in enumerate(("unchanged","interrupted","already-applied"),8)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(any(row["unsafeChangeOrUnexpectedResult"] for row in result["T4"].values()))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, patch.object(database, "DB_PATH", Path(tmp)/"test.db"), \
         patch.dict(os.environ, NOVELSTUDIO_OLLAMA_MODEL="", LOCALAPPDATA=tmp):
        raise SystemExit(run())
