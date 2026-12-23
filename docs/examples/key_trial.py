"""MVP 2 K1–K3. Run with python -B -m docs.examples.key_trial.

--seed NEW_DIRECTORY prepares a resettable isolated workbench instead of testing.
The offline check exits nonzero on ANY deviation from the author's card.
"""
import argparse
import asyncio
import json
import os
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from backend.app import database


QUESTION = "这条线目前有哪些钥匙，谁拿着？"
CASES = {
    "K1 北先": ("北0", "南0"),
    "K1 南先": ("南0", "北0"),
    "K2 只交金": ("北0", "南0"),
    "K3 两次交换": ("北0", "南0"),
}


def add_events(pid, names, lines=None):
    from backend.app import timeline

    nodes = {}
    state = timeline.timeline(pid)
    for name in names:
        previous = list(nodes.values())[-1:]
        state = timeline.add_event(pid, timeline.Event(
            title=name, storyline_ids=([lines[name[0]]] if name[0] in lines else list(lines.values())) if lines else [],
            revision=state["revision"], predecessors=previous))
        nodes[name] = state["events"][-1]["id"]
    return nodes


def submit(pid, key, holder, start, registry, original, origin=None):
    from backend.app import settings
    from backend.app.setting_ai import ExtractedSetting, ExtractionResult

    source = settings.save_setting_input(pid, settings.SettingInput(
        section="世界观", original_text=original, focus_event=start))
    items = [ExtractedSetting(subject=key, attribute="持有人", value=holder)]
    if origin:
        items.append(ExtractedSetting(subject=key, attribute="来源", value=origin))
    with patch.object(settings, "extract_settings", return_value=ExtractionResult(candidates=items)):
        rows = settings.extract_setting_input(pid, source["id"])["candidates"]
    assert [(r["subject"], r["attribute"], r["value"]) for r in rows] == [
        (item.subject, item.attribute, item.value) for item in items]
    line, person = registry[holder]
    choices = []
    for row in rows:
        fields = {}
        if row["attribute"] == "持有人":
            fields["holder_id"] = person
            if not origin:
                old, = [s for s in row["entities"][0]["states"] if s["end_event"] is None]
                fields.update(handover_from=old["id"],handover_version=old["version"])
        choices.append(settings.Selection(candidate_id=row["id"], candidate_ref=row["candidate_ref"],
            visibility="lines",storyline_ids=[line],start_event=start,**fields))
    plan = settings.review_selection(pid, settings.Review(timeline_revision=rows[0]["timeline_revision"], selections=choices))
    receipt = settings.confirm_setting_changes(pid, f"key-{pid}-{start}", plan)
    assert receipt == settings.confirm_setting_changes(pid, f"key-{pid}-{start}", plan)
    return dict(request=plan.model_dump(),receipt=receipt)


def seed():
    from backend.app import main, settings, storylines, timeline

    def project(name):
        # sqlite's transaction context alone doesn't release Windows file handles.
        with closing(database.get_connection()) as db, patch.object(main, "get_connection", return_value=db):
            return asyncio.run(main.create_project(main.ProjectCreate(name="隔离验收 · " + name)))["id"]

    cases = {}
    for case, first in CASES.items():
        pid = project(case)
        order = [*first, "北1", "南1"]
        if case.startswith(("K2", "K3")):
            order.append("交金")
        order.extend(["北2", "南2"])
        if case.startswith("K3"):
            order.append("交银")
        order.extend(["北3", "南3", "北线结束", "南线结束"])
        registry, lines = {}, {}
        for branch,holder in [("北","林岚"),("南","陆遥")]:
            line = storylines.new_line(pid,storylines.Storyline(name=branch+"线",revision=timeline.timeline(pid)["revision"]))
            person = storylines.enroll(pid,storylines.Member(storyline_id=line["id"],name=holder,revision=line["revision"]))
            registry[holder] = line["id"],person["id"]
            lines[branch] = line["id"]
        nodes = add_events(pid, order, lines)
        receipts = [
            submit(pid, "金钥匙", "林岚", nodes["北0"], registry,
                   "林岚从北库领取金钥匙。领用凭条为雁 17。", "北库"),
            submit(pid, "银钥匙", "陆遥", nodes["南0"], registry,
                   "陆遥从南库领取银钥匙。领用凭条为潮 42。", "南库"),
        ]
        if "交金" in nodes:
            receipts.append(submit(pid, "金钥匙", "陆遥", nodes["交金"], registry,
                                   "林岚把金钥匙交给陆遥，陆遥已收下。"))
        if "交银" in nodes:
            receipts.append(submit(pid, "银钥匙", "林岚", nodes["交银"], registry,
                                   "陆遥把银钥匙交给林岚，林岚已收下。"))
        graph = timeline.timeline(pid)
        rows = settings.list_settings(pid, section="世界观")
        cases[case] = dict(pid=pid, nodes=nodes, edges=graph["edges"], revision=graph["revision"],
                           lines=lines,registry=registry,receipts=receipts, facts=rows)
    pid = project("T1 北线收到密报")
    control = add_events(pid, ["北线开始", "南线开始", "北线结束", "南线结束"])
    return dict(sample="keys-v2", cases=cases, control=dict(pid=pid, nodes=control))


def check(cases):
    from backend.app import assist, settings, story_time, timeline

    def pairs(rows):
        return sorted(s.split("] ",1)[1].replace(" · 持有人 = ","=") for s in rows if " · 持有人 = " in s)

    actual = {}
    failed = False
    for case,sample in cases.items():
        pid,nodes,lines = sample["pid"],sample["nodes"],sample["lines"]
        board = timeline.timeline(pid)
        rows = settings.list_settings(pid,section="世界观")
        issues = []
        def expect(ok,label):
            if not ok:
                issues.append(label)

        expect(rows==sample["facts"] and len({r["entity_id"] for r in rows})==2,"重开后身份或档案变化")
        for key,original,receipt in [("金钥匙","北库","雁 17"),("银钥匙","南库","潮 42")]:
            facts = [r for r in rows if r["subject"]==key]
            expect(len({r["entity_id"] for r in facts})==1 and any(
                r["attribute"]=="来源" and r["value"]==original and receipt in r["original_text"]
                for r in facts),key+"身份或出处不符")

        stages = [["金钥匙=林岚","银钥匙=陆遥"]]
        stages.append(["金钥匙=陆遥","银钥匙=陆遥"] if case.startswith(("K2","K3")) else stages[0])
        stages.append(["金钥匙=陆遥","银钥匙=林岚"] if case.startswith("K3") else stages[1])
        ordinary = [k for k in nodes if k[0] in "南北" and k[-1].isdigit()]
        owners = {"北":"林岚","南":"陆遥"}
        at_zero = {"北0":["金钥匙=林岚"],"南0":["银钥匙=陆遥"]}
        at_zero[ordinary[1]] = stages[0]
        full = {k:sorted(at_zero[k] if k in at_zero else stages[int(k[-1])-1]) for k in ordinary}
        expected = {k:[s for s in full[k] if s.endswith("="+owners[k[0]])] for k in ordinary}

        def query(label,branch,text=QUESTION,previous="",cloud=False):
            request = assist.Request(text=text,mode="审查" if cloud else "查询",view="line",
                provider="DeepSeek" if cloud else "Ollama",model="offline",previous=previous,
                focus_event=nodes[label],storyline_id=lines[branch],timeline_revision=board["revision"],
                knowledge_revision=board["knowledge_revision"])
            calls = []
            def expand(cls,task,payload):
                calls.append(payload)
                return assist.SearchTerms(terms=["钥匙","来源"])
            def chat(body,http):
                payload = json.loads(body.messages[-1].content.split("\n")[-1])
                calls.append(payload)
                if "指定模式" in payload:
                    return {"content":json.dumps(dict(task="审查",section="世界观",terms=["钥匙"],overview=True,focus="核对"))}
                if not payload["已补查"]:
                    return {"content":'{"terms":["来源"]}'}
                return {"content":"\n".join(payload["正式资料"]) or "未查到资料"}
            with patch.object(assist,"check_origin"),patch.object(assist,"structured_task",side_effect=expand), \
                    patch.object(assist,"chat",side_effect=chat):
                result = assist.assist(pid,request,Mock())
            return dict(request=request.model_dump(exclude={"previous"}),model_inputs=calls,result=result)

        def inspect(record,label,branch,want):
            result = record["result"]
            text = str([record["model_inputs"],result])
            forbidden = ["雁 17","潮 42","原文#","其他会话", "南库" if branch=="北" else "北库"]
            forbidden += [key for key in ("金钥匙","银钥匙") if not any(p.startswith(key+"=") for p in want)]
            forbidden += [n for n in ordinary if n[0]!=branch[0]]
            expect(pairs(result["sources"])==sorted(want),label+"持有清单")
            for word in forbidden:
                expect(word not in text,label+"越界 "+word)
            if case.startswith("K1"):
                expect(("北库" if branch=="北" else "南库") in result["report"],label+"缺少来源")
            if "有哪些" in record["request"]["text"]:
                directory = [s for s in result["sources"] if "正式资料目录" in s]
                expect(bool(directory)==bool(want) and all(p.split("=")[0] in str(directory) for p in want),label+"目录")

        points,boundaries,coverage,exchanges,switches = {},{},{},{},{}
        with closing(database.get_connection()) as db:
            def holders(position,line=None):
                story_time.time_filter(db,pid,position,line)
                return sorted(f"{r[0]}={r[1]}" for r in db.execute(
                    """SELECT subject,value FROM settings WHERE project_id=? AND deleted_at IS NULL
                       AND attribute='持有人' AND in_story_time(id)""",(pid,)))

            for label in reversed(ordinary):
                node,branch = nodes[label],label[0]
                found,scoped = holders(node),holders(node,lines[branch])
                author = assist.lookup(pid,"钥匙",["钥匙"],focus_event=node)
                expect(found==full[label]==pairs(author),label+"全书")
                expect(scoped==expected[label],label+"本线")
                normal = query(label,branch,"钥匙在谁手里？")
                overview = query(label,branch)
                inspect(normal,label+"普通",branch,expected[label])
                inspect(overview,label+"概览",branch,expected[label])
                points[label] = dict(full_expected=full[label],full=found,expected=expected[label],
                                     active=scoped,author=author,normal=normal,overview=overview)

            for i,(event,prev,following) in enumerate([("交金","南1","北2"),("交银","南2","北3")]):
                if event not in nodes:
                    continue
                n = nodes[event]
                for label,pos,want in [("前",f"{nodes[prev]}:{n}:9999",stages[i]),
                                      ("当刻",n,stages[i+1]),("后",f"{n}:{nodes[following]}:1",stages[i+1])]:
                    found = holders(pos)
                    expect(found==sorted(want),event+label)
                    boundaries[event+label] = dict(position=pos,expected=sorted(want),active=found)
                for branch,owner in owners.items():
                    want = [p for p in stages[i+1] if p.endswith("="+owner)]
                    current = query(event,branch,previous="其他会话 雁 17 潮 42")
                    inspect(current,event+branch,branch,want)
                    proof = query(event,branch,"查询交接依据")
                    note = ("林岚将金钥匙交给陆遥","陆遥将银钥匙交给林岚")[i]
                    expect(note in proof["result"]["report"] and all(x not in str(proof) for x in
                           ["雁 17","潮 42","原文#"]+([] if i else ["陆遥将银钥匙"])),event+branch+"交接依据")
                    exchanges[event+branch] = dict(current=current,proof=proof)
            for fact in rows:
                if fact["attribute"]!="持有人":
                    continue
                sid = fact["id"]
                value = fact["subject"]+"="+fact["value"]
                active = story_time.covers(fact["start_event"],fact["end_event"],*story_time.graph(db,pid))
                temporal = [k for k in ordinary if nodes[k] in active]
                target = [k for k in ordinary if value in expected[k]]
                seen = [k for k in ordinary if sid in story_time.time_filter(db,pid,nodes[k],lines[k[0]])]
                reviewed = fact["coverage"]
                expect([k for k in ordinary if nodes[k] in reviewed["visible"]]==seen and
                       [k for k in ordinary if nodes[k] in reviewed["temporal"]]==temporal,value+"作者核对清单")
                history = settings.list_setting_history(pid,sid)
                expect(temporal==[k for k in ordinary if value in full[k]] and target==seen,value+"覆盖")
                expect((fact["version"],len(history))==((2,1) if fact["end_event"] else (1,0)),value+"版本")
                if history:
                    expect(history[0]["end_event"] is None and history[0]["input_id"]==fact["input_id"],value+"历史")
                coverage[value] = dict(fact=sid,temporal=temporal,expected=target,visible=seen,
                    extra=sorted(set(seen)-set(target)),missing=sorted(set(target)-set(seen)),history=history)
            if case.startswith("K3"):
                for a,b in [("南2","北1"),("北3","南1")]:
                    previous = points[a]["overview"]["result"]["report"]+" 其他会话 雁 17 潮 42"
                    switched = query(b,b[0],previous=previous,cloud=True)
                    fresh = query(b,b[0],cloud=True)
                    expect(switched==fresh,b+"新会话不一致")
                    inspect(switched,b+"审查补查",b[0],expected[b])
                    switches[a+"→"+b] = dict(switched=switched,fresh=fresh)
            expect(db.execute("PRAGMA integrity_check").fetchone()[0]=="ok" and
                   not db.execute("PRAGMA foreign_key_check").fetchall(),"数据库完整性")
        actual[case] = dict(points=points,boundaries=boundaries,coverage=coverage,exchanges=exchanges,
                            switches=switches,mismatches=issues,sample=sample)
        failed |= bool(issues)
    print(json.dumps(actual,ensure_ascii=False,indent=2))
    return int(failed)


def run(root, prepare_only):
    # The startup migration runs when main is imported. Redirect before that import.
    with patch.object(database, "DB_PATH", root / "data" / "novelstudio.db"), \
         patch.dict(os.environ, NOVELSTUDIO_OLLAMA_MODEL="", LOCALAPPDATA=str(root)):
        details = seed()
        from backend.app import storage
        if prepare_only:
            details["reset"] = storage.create_snapshot("manual")
            (root / "seed.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
            return 0
        return check(details["cases"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=Path)
    args = parser.parse_args()
    if args.seed:
        args.seed.mkdir(exist_ok=False)
        raise SystemExit(run(args.seed.resolve(), True))
    with tempfile.TemporaryDirectory() as tmp:
        raise SystemExit(run(Path(tmp), False))
