"""抓取隔离作者会话的首次请求。默认仅本机。显式 --live DeepSeek 只发送固定合成案例。"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException

from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp
from backend.tests.test_time_review import Isolated
from tests.semantic_v1.run_calibration import LOG, archive, batch
from tests.semantic_v1.replay_instructions import replay_instructions


CASES = {
    "P1": ("沈知来问陆遥借艇。提出借艇请求的人是领航员。", "陆遥", "沈知", "沈知来", "领航员"),
    "P2": ("柳青先告诉唐棠轮渡晚点了。传话的人是调度员。", "唐棠", "柳青", "柳青先", "调度员"),
}
PREFIX = "请把下面提到的职业按人名整理成待确认的设定候选。"
META = "可见人物名册（只辅助分辨姓名，未必出场，不作本次事实依据）"
GROUPS = ("empty", "bareS", "bareL", "factS", "factL", "listS", "listL")
REPS = (1, 2)


def planning(case, group, answer=None, bindings=None):
    scene, other, short, long, job = case
    who = short if group.endswith("S") else long
    roster = [] if group == "empty" else [other, "韩宁", who]
    if group == "listBoth":
        # 同一行文确实可以指两个人，核对追问和预览，不能假定较长的姓名正确。
        roster = [other, short, "韩宁", long]
        who = None
    if group == "listNew":
        # 名册不完备；作者明确引入的新人物应独立列出。
        roster = [other, "韩宁", short]
        scene = f"这次新出场的人全名叫{long}，和{short}是不同的人。" + scene
    facts = roster if group.startswith("fact") else []
    fixture = Isolated()
    try:
        fixture.setUp()
        with closing(database.get_connection()) as db, db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('合成例','','')")
            if roster and not facts:
                db.executemany("INSERT INTO entities(project_id,section,name) VALUES(1,'人物',?)",
                               [(name,) for name in roster])
        for name in facts:
            fixture.save(name, "爱好", "篆刻")
        ctx = dict(provider="DeepSeek", model="deepseek-chat", view="author", thread_id="context")
        body = assist.Request(**ctx, mode="编排", text=PREFIX + scene, turn_id="only")
        calls = []
        http = Mock(headers={})

        def capture(req, _http, *, system=""):
            # Historical prompt controls compare the two parts as one text.
            calls.append(system+"\n"+req.messages[0].content if system else req.messages[0].content)
            if len(calls) > 1:
                raise HTTPException(502, "仅回放首次规划")
            return {"content": answer or '{"primary_task":"编排","reply":"预检","read_only":true}'}

        with patch.object(dm, "chat", capture), patch.dict("os.environ", NOVELSTUDIO_OLLAMA_MODEL=""):
            snap = assist.assist(1, body, http)
            prefix, _, raw = calls[0].rpartition("\n")
            expected = {"已有线路": [], "模式": "编排", "板块提示": None,
                        "正史": [[f"档案{i}", "人物", a, "爱好", "篆刻", "全局"] for i, a in enumerate(facts, 1)],
                        "时间轴": "", "相关作者原文": {}, "上轮追问": [], "待定": [], "已采纳": [],
                        "本次作者原文": body.text}
            if prefix != dm.INSTRUCTIONS or raw != json.dumps(expected, ensure_ascii=False):
                raise ValueError("工作台输入发生变化，先复核")
            if group.startswith("list"):
                # 仅在测试副本附加一栏。实际规划器和编译器保持原样。
                expected[META] = roster
            prompt = prefix + "\n" + json.dumps(expected, ensure_ascii=False)
            if answer is None:
                return prompt
            rows = [r for r in snap["items"] if r.get("section") == "人物"
                    and r.get("attribute") == "职业" and r.get("value") == job]
            outcome = dict(subjects=[r["subject"] for r in rows], questions=snap["questions"],
                           extra_calls=len(calls)-1, preview=False)
            if rows:
                selection = dp.Selection(**ctx, revision=snap["revision"],
                                         selected_item_ids=[r["id"] for r in rows])
                execute = dp.write.execute

                def inspect_trial(conn, *args):
                    existing = {r[0] for r in conn.execute("SELECT id FROM entities")}
                    result = execute(conn, *args)
                    jobs = conn.execute("""SELECT e.id,e.name FROM settings s JOIN entities e ON e.id=s.entity_id
                                         WHERE e.section='人物' AND s.attribute='职业' AND s.value=? ORDER BY s.id""",
                                        (job,)).fetchall()
                    if [r[1] for r in jobs] != outcome["subjects"]:
                        raise ValueError("内存预演与候选的对象不一致")
                    if bindings is not None:
                        bindings.extend((name, "existing" if eid in existing else "new") for eid, name in jobs)
                    return result

                try:
                    with patch.object(dp.write, "execute", inspect_trial):
                        dp.review(1, snap["task_id"], selection, http)
                    outcome["preview"] = True
                except HTTPException as exc:
                    outcome["preview_error"] = str(exc.detail)
            if roster:
                outcome["intended"] = who
            with closing(database.get_connection()) as db:
                if (db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] != len(facts)
                        or db.execute("SELECT COUNT(*) FROM entities").fetchone()[0] != len(roster)):
                    raise RuntimeError("预览意外改变隔离档案")
            return outcome
    finally:
        fixture.doCleanups()


def prepare(limits):
    jobs = []
    for k, case in CASES.items():
        if limits:
            for group in ("listBoth", "listNew"):
                text = planning(case, group)
                jobs.extend((k, f"{group}-{i}", text) for i in REPS)
            continue
        prompts = {group: planning(case, group) for group in GROUPS}
        if len({prompts[g] for g in ("empty", "bareS", "bareL")}) != 1:
            raise ValueError("仅实体档案已影响规划输入，请更新实验")
        print(k, "空库与仅实体的两种请求相同，已确认设定会出现在正史中。", flush=True)
        jobs.extend((k, f"{g}-{i}", prompts[g]) for g in GROUPS if not g.startswith("bare") for i in REPS)
    return jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", choices=["DeepSeek"])
    mode.add_argument("--replay", type=Path)
    parser.add_argument("--limits", action="store_true", help="另跑名册有两种可能、明确新人未登记的边界对照")
    args = parser.parse_args()
    if args.replay:
        group = "listBoth" if args.limits else "empty"
        first = args.replay / f"{next(iter(CASES))}-{group}-{REPS[0]}.json"
        recorded = json.loads(first.read_text(encoding="utf-8"))["request"]["messages"][0]["content"]
        with replay_instructions(recorded):
            jobs = prepare(args.limits)
    else:
        jobs = prepare(args.limits)
    if not (args.live or args.replay):
        return
    folder = args.replay or LOG / datetime.now().strftime("planner-%Y%m%d-%H%M%S-%f")
    if args.live:
        folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    records = batch(folder, jobs, bool(args.replay))
    results = {}
    counts = Counter()
    for r in sorted(records, key=lambda r: (r["id"], r["field"])):
        group, i = r["field"].split("-")
        # 空库和两种仅人物档案使用逐字相同的请求，复用同一份答复检查下游差别。
        for g in (("empty", "bareS", "bareL") if group == "empty" else (group,)):
            key = f"{r['id']}-{g}-{i}"
            bindings = []
            try:
                results[key] = planning(CASES[r["id"]], g, r["answer"], bindings)
            except HTTPException as exc:
                results[key] = {"error": str(exc.detail)}
            row = results[key]
            if args.limits:
                row["bindings"] = bindings
                print("追问", [q["text"] for q in row.get("questions", [])])
            elif g != "empty":
                expected = CASES[r["id"]][2 if g.endswith("S") else 3]
                if "error" in row:
                    status = "错误"
                elif not row["preview"]:
                    status = "未预览到职业"
                elif bindings == [(expected, "existing")]:
                    status = "仅预期档案"
                else:
                    status = "另建或多绑"
                counts[g[:-1], status] += 1
            print(key, bindings, row.get("error", ""))
    archive(folder / "planner.json", results, bool(args.replay))
    print(counts)


if __name__ == "__main__":
    main()
