"""Run from the repository root with python -B -m docs.examples.canon_demo [--bench]."""
import argparse
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

from fastapi import HTTPException

from backend.app import database


def demo(scope_change=False):
    from backend.app import assist, settings, timeline
    from backend.app.setting_ai import ExtractedSetting, ExtractionResult

    def event(title, *parents):
        state = timeline.timeline(1)
        result = timeline.add_event(1, timeline.Event(
            revision=state["revision"], title=title, predecessors=list(parents)))
        return result["events"][-1]["id"]

    def candidate(value, start=None, end=None, subject="林岚", **replace):
        source = settings.save_setting_input(1, settings.SettingInput(
            original_text=subject + "的职业是" + value, focus_event=start))
        fixed = ExtractionResult(candidates=[ExtractedSetting(
            subject=subject, attribute="职业", value=value)])
        with patch.object(settings, "extract_settings", return_value=fixed):
            row = settings.extract_setting_input(1, source["id"])["candidates"][0]
        return settings.review_candidate(1, row, start_event=start, end_event=end, **replace)

    def check(label, pos, expected):
        hits = assist.lookup(1, "林岚", [], focus_event=pos)
        assert [h.rsplit(" = ", 1)[1] for h in hits] == [expected], hits
        print(f"  {label} → {expected}")

    a = event("出港")
    b = event("北线", a)
    c = event("南线", a)
    d = event("会合", b, c)
    mid = f"{a}:{b}:5000"
    submit = settings.confirm_setting_changes
    base = candidate("学徒")
    assert not settings.list_settings(1)
    print("1  已生成候选，正式设定仍为 0 条。")
    submit(1, "base", base)
    submit(1, "north", candidate("水手", f"{a}:{b}:2500", d))
    submit(1, "point", candidate("代理船长", mid, mid))
    print("2  共同起点，两条分支，一个会合点。")
    for label, pos, expected in [
        ("出港", a, "学徒"), ("北线途中 24.99%", f"{a}:{b}:2499", "学徒"),
        ("北线途中 25%", f"{a}:{b}:2500", "水手"), ("北线途中 50%", mid, "代理船长"),
        ("北线途中 50.01%", f"{a}:{b}:5001", "水手"), ("北线", b, "水手"),
        ("南线", c, "学徒"), ("会合", d, "学徒")]:
        check(label, pos, expected)

    old = next(r for r in settings.list_settings(1) if r["value"] == "学徒")
    target = dict(replace_setting_id=old["id"], expected_version=old["version"])
    edit = candidate("见习生", **target)
    stale = candidate("实习生", **target)
    # Fail after the business writes but before their transaction commits.
    with patch.object(settings, "validate_times", side_effect=sqlite3.OperationalError("demo")):
        try:
            submit(1, "edit", edit)
        except HTTPException as exc:
            assert exc.status_code == 503
        else:
            raise AssertionError("预期模拟写入失败")
    with closing(database.get_connection()) as conn:
        row = conn.execute("SELECT * FROM setting_submissions WHERE id='edit'").fetchone()
        assert row["authorized_at"] and not row["applied_at"] and row["last_error"]
    assert not settings.list_setting_history(1, old["id"])
    print("3  模拟正式写入失败，已保存确认，旧值及历史未被改写。")
    check("故障后的出港", a, "学徒")
    receipt = submit(1, "edit", edit)
    replay = submit(1, "edit", edit)
    assert receipt == replay and receipt["applied_at"]
    history = settings.list_setting_history(1, old["id"])
    assert len(history) == 1 and history[0]["value"] == "学徒"
    current = next(r for r in settings.list_settings(1) if r["id"] == old["id"])
    assert current["version"] == 2
    print("4  原编号重试和再次提交，只有一个旧版本，当前为 v2。")
    check("修订后的出港", a, "见习生")
    check("修订后的北线", b, "水手")
    try:
        submit(1, "stale", stale)
    except HTTPException as exc:
        assert exc.status_code == 409
        print("5  另一份基于 v1 的修改被拒绝，HTTP 409。")
    else:
        raise AssertionError("预期拒绝过期版本")

    if scope_change:
        # Diagnostic only. Compare the same interval before and after a graph edit.
        print("6  探索边界：确认后改变事件先后关系。")
        def coverage():
            with closing(database.get_connection()) as db:
                return sorted(settings.covers(b, d, *settings.graph(db, 1)))

        # Use a separate entity, so no existing interval masks the change.
        proposal = candidate("向导", b, d, subject="陆遥")
        print("  确认时覆盖的节点", coverage())
        with patch.object(settings, "validate_times", side_effect=sqlite3.OperationalError("demo")):
            try:
                submit(1, "scope", proposal)
            except HTTPException as exc:
                assert exc.status_code == 503
            else:
                raise AssertionError("预期模拟写入失败")
        edit_line = timeline.Event(title="南线", predecessors=[a,b], successors=[d],
                                   revision=timeline.timeline(1)["revision"])
        preview = timeline.edit_event(1, c, edit_line, preview=True)
        timeline.edit_event(1, c, edit_line, proof=preview["proof"])
        print("  增加北线早于南线的关系，重试时覆盖的节点", coverage())
        try:
            submit(1, "scope", proposal)
        except HTTPException as exc:
            assert exc.status_code == 409 and not assist.lookup(1, "陆遥", [], focus_event=c)
            print("  重试被阻止", exc.status_code, exc.detail)
        else:
            raise AssertionError("旧授权不能随时间图扩大")


def benchmark():
    """Synthetic read-only workload after direct SQL fixture setup, no inference."""
    from backend.app.assist import lookup

    print("本机合成查询，100 个串联事件，单次预热后 7 次取中位数。")
    with closing(database.get_connection()) as db, db:
        db.executemany("INSERT INTO story_events(id,project_id,title,description) VALUES(?,2,?,'')",
                       [(i, str(i)) for i in range(101, 201)])
        db.executemany("INSERT INTO story_order VALUES(2,?,?)", [(i, i+1) for i in range(101, 200)])
        db.execute("INSERT INTO setting_inputs(id,project_id,original_text,created_at) VALUES(100,2,'合成','')")
        db.execute("""INSERT INTO setting_submissions(id,project_id,authorized_plan_json,authorized_at,applied_at)
                      VALUES('fixture',2,'{}','demo','demo')""")
        db.execute("INSERT INTO entities(id,project_id,section,name) VALUES(100,2,'人物','测试人')")
    last = 0
    for n in (1000, 5000, 10000):
        with closing(database.get_connection()) as db, db:
            db.executemany("""INSERT INTO settings(id,project_id,input_id,submission_id,entity_id,subject,attribute,value)
                              VALUES(?,2,100,'fixture',100,'测试人',?,'示例值')""",
                           [(100+i, f"属性{i:05d}") for i in range(last+1, n+1)])
        for timed in (False, True):
            with closing(database.get_connection()) as db, db:
                db.execute("DELETE FROM setting_times WHERE project_id=2")
                if timed:
                    db.executemany("""INSERT INTO setting_times(project_id,setting_id,start_event,end_event)
                                      VALUES(2,?,?,?)""",
                                   [(100+i, 101+i % 45, 151+i % 49) for i in range(5, n+1, 5)])
            samples = []
            for _ in range(8):
                start = perf_counter()
                hits = lookup(2, "属性00005", [], focus_event=150)
                samples.append((perf_counter()-start)*1000)
                assert len(hits) == 1 and "属性00005" in hits[0]
            print(f"  {n:5d} 条，区间占比 {20 if timed else 0:2d}%  {median(samples[1:]):.1f} ms")
        last = n


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NovelStudio 临时库演示，固定模型输出，不调用外部服务")
    parser.add_argument("--bench", action="store_true", help="附加合成数据查询计时")
    parser.add_argument("--scope-change", action="store_true", help="演示重试前修改时间轴的影响")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder, patch.object(
        database, "DB_PATH", Path(folder) / "demo.db"
    ):
        # Import only after redirecting startup migrations and snapshots to the temporary directory.
        from backend.app import main

        with closing(database.get_connection()) as conn, conn:
            conn.executemany("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,'','')",
                             [(1, "分航"), (2, "查询计时")])
        demo(args.scope_change)
        if args.bench:
            benchmark()
        with closing(database.get_connection()) as conn:
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        print("临时库检查通过。")
