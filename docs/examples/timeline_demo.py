"""从项目根目录执行 python -B -m docs.examples.timeline_demo。仅使用临时库和固定候选。"""

import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from backend.app import database


def check(pid, relation):
    from backend.app import assist, settings, story_time, timeline
    from backend.app.setting_ai import ExtractedSetting, ExtractionResult

    def add(title, parents=(), children=()):
        revision = timeline.timeline(pid)["revision"]
        result = timeline.add_event(pid, timeline.Event(
            revision=revision, title=title, predecessors=list(parents), successors=list(children)))
        return result["events"][-1]["id"]

    a = add("北线开始")
    b = add("南线开始", [a])
    c = add("北线结束", [b])
    d = add("南线结束", [c])
    x = add("北线收到密报", [a], [c])
    base = timeline.timeline(pid)
    assert set(base["edges"]) == {(a, b), (b, c), (c, d), (a, x), (x, c)}
    assert base["layers"] == [[a], [b, x], [c], [d]]
    if relation == "未定":
        # 在内存中多添一个约束 A → Y → X。B、X 分属两层，仍然双向不可达。
        nodes = {row["id"]: row for row in base["events"]}
        y = max(nodes) + 1
        links = base["edges"] + [(a, y), (y, x)]
        levels = timeline.layers({**nodes, y: {"title": "Y"}}, links)
        assert levels == [[a], [b, y], [x], [c], [d]]
        assert x not in story_time.trace(links, b) and b not in story_time.trace(links, x)
        left, right = f"{a}:{b}:5000", f"{a}:{x}:5000"
        _, expanded = story_time.expand(nodes, base["edges"], [left, right])
        assert left not in story_time.trace(expanded, right)
        assert right not in story_time.trace(expanded, left)
        print("不同拓扑层、不同边的相同比例位置均可保留先后未定。")
    if relation != "未定":
        timeline.edit_event(pid, x, timeline.Event(
            revision=base["revision"], title="北线收到密报",
            predecessors=[a, b] if relation == "B→X" else [a],
            successors=[c, b] if relation == "X→B" else [c]))

    state = timeline.timeline(pid)
    edges = state["edges"]
    names = {a: "A", b: "B", c: "C", d: "D", x: "X"}
    assert (b in story_time.trace(edges, x)) == (relation == "X→B")
    assert (x in story_time.trace(edges, b)) == (relation == "B→X")
    assert story_time.covered_nodes(a, c, names, edges) == {a, b, x}
    active = story_time.covered_nodes(b, c, names, edges)
    assert active == ({b, x} if relation == "B→X" else {b})
    with closing(database.get_connection()) as conn:
        context = story_time.time_context(conn, pid, x)
        assert "北线收到密报" in context and "北线开始" in context
        assert ("南线开始" in context) == (relation == "B→X")
        assert "北线结束" not in context and "南线结束" not in context

    # 每张图完成后再写相同的设定，避免把重试和范围变更混进查询实验。
    source = settings.save_setting_input(pid, settings.SettingInput(original_text="林岚的职业是向导", focus_event=b))
    fixed = ExtractionResult(candidates=[ExtractedSetting(subject="林岚", attribute="职业", value="向导")])
    with patch.object(settings, "extract_settings", return_value=fixed):
        row = settings.extract_setting_input(pid, source["id"])["candidates"][0]
    plan = settings.review_candidate(pid, row, start_event=b, end_event=c)
    settings.confirm_setting_changes(pid, str(source["id"]), plan)
    hits = {node for node in names if assist.lookup(pid, "林岚", [], focus_event=node)}
    assert hits == active
    assert assist.lookup(pid, "林岚", [], focus_event=b)[0].endswith("向导")

    # Confirmation adds a person and advances the knowledge revision only.
    saved = timeline.timeline(pid)
    assert saved["knowledge_revision"] != state["knowledge_revision"]
    assert all(saved[key] == state[key] for key in state if key not in {"people","knowledge_revision"})
    # D → 新节点 → A 构成环。写入失败后，连同临时插入的节点一起回滚。
    try:
        add("不可能的事件", [d], [a])
    except HTTPException as exc:
        assert exc.status_code == 409 and "循环" in exc.detail
    else:
        raise AssertionError("环路应被拒绝")
    assert timeline.timeline(pid) == saved
    print(f"{relation}  [B,C) 查询命中 {sorted(names[n] for n in hits)}  环路回滚通过")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder, patch.object(database, "DB_PATH", Path(folder) / "demo.db"):
        # main 在导入时初始化资料库和快照，必须先将路径重定向到临时目录。
        from backend.app import main

        for project, mode in enumerate(("未定", "X→B", "B→X"), 1):
            with closing(database.get_connection()) as db, db:
                db.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,'','')",
                           (project, mode))
            check(project, mode)
        with closing(database.get_connection()) as db:
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
