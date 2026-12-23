"""K5. Two independent storylines exchange two objects at one event, then split again."""
import argparse
import asyncio
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException
from backend.app import database
from docs.examples.key_trial import submit

BEFORE = {"北":"金钥匙=林岚","南":"银钥匙=陆遥"}
AFTER = {"北":"银钥匙=林岚","南":"金钥匙=陆遥"}
POINT = "桥上互换"


def sample(name,first=None):
    from backend.app import main, settings, storylines, timeline
    from backend.app.setting_ai import ExtractedSetting, ExtractionResult
    with closing(database.get_connection()) as db, patch.object(main,"get_connection",return_value=db):
        pid = asyncio.run(main.create_project(main.ProjectCreate(name=name)))["id"]
    lines,registry,nodes = {},{},{}
    revision = 0
    for branch,person in (("北","林岚"),("南","陆遥")):
        line = storylines.new_line(pid,storylines.Storyline(name=branch+"线",revision=revision))
        member = storylines.enroll(pid,storylines.Member(name=person,storyline_id=line["id"],revision=line["revision"]))
        revision = member["revision"]
        lines[branch] = line["id"]
        registry[person] = line["id"],member["id"]

    def event(label,branches,*parents):
        nonlocal revision
        result = timeline.add_event(pid,timeline.Event(revision=revision,title=label,
            storyline_ids=[lines[b] for b in branches],predecessors=[nodes[p] for p in parents]))
        revision = result["revision"]
        nodes[label] = result["events"][-1]["id"]

    order = "南北" if first=="南" else "北南"
    for i,branch in enumerate(order):
        parents = [first+"0"] if i and first else []
        event(branch+"0",branch,*parents)
        event(branch+"1",branch,branch+"0")
    event(POINT,"北南","北1","南1")
    for branch in "南北":
        event(branch+"2",branch,POINT)
        event(branch+"3",branch,branch+"2")
    submit(pid,"金钥匙","林岚",nodes["北0"],registry,"林岚从北库领取金钥匙。领用凭条为雁 17。","北库")
    submit(pid,"银钥匙","陆遥",nodes["南0"],registry,"陆遥从南库领取银钥匙。领用凭条为潮 42。","南库")

    # One input, two checked candidates and one indivisible confirmation.
    start = nodes[POINT]
    source = settings.save_setting_input(pid,settings.SettingInput(section="世界观",focus_event=start,
        original_text="林岚将金钥匙交给陆遥，同时陆遥将银钥匙交给林岚。双方均已收到。"))
    fixed = ExtractionResult(candidates=[ExtractedSetting(subject=key,attribute="持有人",value=holder)
                              for key,holder in [("金钥匙","陆遥"),("银钥匙","林岚")]])
    with patch.object(settings,"extract_settings",return_value=fixed):
        rows = settings.extract_setting_input(pid,source["id"])["candidates"]
    selected = []
    for row in rows:
        obj, = row["entities"]
        old, = obj["states"]
        line,person = registry[row["value"]]
        selected.append(settings.Selection(candidate_id=row["id"],candidate_ref=row["candidate_ref"],
            entity_id=obj["id"],start_event=start,visibility="lines",storyline_ids=[line],holder_id=person,
            handover_from=old["id"],handover_version=old["version"]))
    plan = settings.review_selection(pid,settings.Review(timeline_revision=revision,selections=selected))
    key = f"parallel-{pid}-{start}"
    initial = settings.list_settings(pid,"世界观")
    save = settings.save_grants
    def interrupt(conn,pid,sid,item):
        save(conn,pid,sid,item)
        if item["subject"]=="银钥匙":
            raise sqlite3.OperationalError("interrupt second transfer")
    with patch.object(settings,"save_grants",side_effect=interrupt):
        try:
            settings.confirm_setting_changes(pid,key,plan)
        except HTTPException as exc:
            assert exc.status_code==503
        else:
            raise AssertionError("expected failure before second transfer commits")
    assert initial==settings.list_settings(pid,"世界观")
    assert not timeline.timeline(pid)["handovers"]
    assert all(not settings.list_setting_history(pid,r["id"]) for r in initial)
    receipt = settings.confirm_setting_changes(pid,key,plan)
    assert settings.confirm_setting_changes(pid,key,plan)==receipt
    return dict(pid=pid,first=first,nodes=nodes,lines=lines,plan=plan.model_dump(),receipt=receipt,rolledBack=True)


def verify(case):
    from backend.app import assist, settings, story_time, timeline
    pid,nodes,lines = (case[k] for k in ("pid","nodes","lines"))
    board = timeline.timeline(pid)
    joint = nodes[POINT]
    assert [e["id"] for e in board["events"] if len(e["storyline_ids"])>1]==[joint]
    assert len(board["handovers"])==2 and {h["event_id"] for h in board["handovers"]}=={joint}
    assert len(board["edges"])==8+bool(case["first"])
    for i in (1,2,3):
        for a,b in (("北","南"),("南","北")):
            assert nodes[b+str(i)] not in story_time.trace(board["edges"],nodes[a+str(i)])
    readings = []
    def query(pos,line,text):
        request = assist.Request(view="line",mode="查询",text=text,focus_event=pos,
            storyline_id=line,timeline_revision=board["revision"],knowledge_revision=board["knowledge_revision"],
            previous="不应复用的历史 雁 17 潮 42")
        with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=["钥匙","来源"])):
            return assist.assist(pid,request,Mock(headers={}))

    def read(label,pos,branch,expected,history):
        line = lines[branch]
        report = query(pos,line,"这条线目前有哪些钥匙，谁拿着？")
        now = query(pos,line,"此刻交换了哪些钥匙？")
        past = query(pos,line,"查询交接依据")
        scoped = [s.split("] ")[1].replace(" · 持有人 = ","=") for s in report["sources"] if " · 持有人 = " in s]
        assert scoped==[expected],(label,scoped)
        hidden = "南" if branch=="北" else "北"
        for word in [hidden+"0",hidden+"1",hidden+"2",hidden+"3",hidden+"库",
                     "银钥匙" if "金钥匙" in expected else "金钥匙","陆遥" if branch=="北" else "林岚"]:
            assert word not in str(report),(label,word,report)
        if history:
            assert "南库" not in str(report) and "北库" not in str(report)
        else:
            assert branch+"库" in str(report)
            assert "共同事件" not in str(report)
        for word in ("雁 17","潮 42","不应复用的历史"):
            assert word not in str([report,now,past])
        assert len(now["sources"])==(2 if pos==joint else 0)
        assert len([s for s in past["sources"] if "交接依据 #" in s])==(2 if history else 0)
        if pos==joint:
            assert {s.split("] ")[1] for s in now["sources"]}=={"林岚将金钥匙交给陆遥","陆遥将银钥匙交给林岚"}
        readings.append(dict(label=label,position=pos,line=branch,current=scoped,atPoint=now["sources"],
                             historicalProof=[s for s in past["sources"] if "交接依据 #" in s],context=report["story"]))

    for branch in "北南":
        path = [branch+"0",branch+"1",POINT,branch+"2",branch+"3"]
        for i,label in enumerate(path):
            read(label,nodes[label],branch,(AFTER if i>=2 else BEFORE)[branch],i>=2)
        for i,(left,right) in enumerate(zip(path,path[1:])):
            for tick in (1,5000,9999):
                pos = f"{nodes[left]}:{nodes[right]}:{tick}"
                read(f"{left} → {right} {tick/100:g}%",pos,branch,(AFTER if i>=2 else BEFORE)[branch],i>=2)
    try:
        query(joint,None,"此刻交换了哪些物件？")
    except HTTPException as exc:
        assert exc.status_code==409
    else:
        raise AssertionError("shared node was not disambiguated")
    author = assist.lookup(pid,"钥匙",["钥匙"],focus_event=joint)
    assert sorted(s.split("] ")[1].replace(" · 持有人 = ","=") for s in author if " · 持有人 = " in s)==sorted(AFTER.values())
    facts = settings.list_settings(pid,"世界观")
    assert len({r["entity_id"] for r in facts})==2
    for r in facts:
        if r["attribute"]!="持有人":
            continue
        branch = "北" if r["value"]=="林岚" else "南"
        target = [branch+"0",branch+"1"] if r["end_event"] else [POINT,branch+"2",branch+"3"]
        assert set(r["coverage"]["visible"])=={nodes[k] for k in target}
        assert (r["end_event"]==joint and r["version"]==2) or (r["start_event"]==joint and r["version"]==1)
    with closing(database.get_connection()) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    return dict(**case,edges=board["edges"],handovers=board["handovers"],readings=readings,author=author,settings=facts)


def run(folder,seed=False):
    with patch.object(database,"DB_PATH",folder/"data"/"novelstudio.db"),patch.dict(
            os.environ,NOVELSTUDIO_OLLAMA_MODEL="",LOCALAPPDATA=str(folder)):
        from backend.app import storage
        if seed:
            from docs.examples.key_trial import seed as previous
            previous()
            cases = [sample("K5 · 双线平行，桥上互换")]
        else:
            cases = [sample(name,first) for name,first in [("独立起步",None),("北线先行","北"),("南线先行","南")]]
        results = [verify(case) for case in cases]
        if seed:
            snapshot = storage.create_snapshot("manual")
            (folder/"parallel.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf8")
            print(snapshot)
        else:
            print(json.dumps(results,ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed",type=Path)
    args = parser.parse_args()
    if args.seed:
        args.seed.mkdir(exist_ok=False)
        run(args.seed.resolve(),True)
    else:
        with tempfile.TemporaryDirectory() as temp:
            run(Path(temp))
