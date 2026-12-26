"""Rehearse exactly the selected operations and execute them under one outer transaction."""
from contextlib import closing
import json
import sqlite3

from fastapi import HTTPException

from . import settings, story_plan, storylines, timeline, relation_store
from .database import get_current_time
from .review import fingerprint
from .story_time import covers, graph, validate_times


def selected(snapshot,ids):
    wanted=set(ids)
    ready=[row for row in snapshot["items"] if row["status"] in ("ready","review")]
    rows=[row for row in ready if row["id"] in wanted]
    if not rows or len(wanted)!=len(ids) or len(rows)!=len(ids):
        raise HTTPException(409,"选择为空、重复或已失效，请刷新任务。")
    if "supplement_ids" in snapshot:
        added=set(snapshot["supplement_ids"])
        if wanted & added and wanted - added:
            raise HTTPException(409,"补录项与此前候选须分开预览。")
        if wanted & added and any(r["operation"] not in ("add","coexist","add_source","rule") for r in rows):
            raise HTTPException(409,"补录不能改变已有资料。")
    groups={r["group_id"] for r in rows if r["group_id"]}
    missing={i for r in rows for i in r["depends_on"] if i not in wanted}
    if any(r["group_id"] in groups and r["status"]!="ready" for r in snapshot["items"]):
        raise HTTPException(409,"这组操作中还有暂缓的项目，请重新核对整组。")
    missing.update(r["id"] for r in ready if r["group_id"] in groups and r["id"] not in wanted)
    if missing:
        raise HTTPException(409,"请连同关联项选择，或暂不采纳。涉及 "+ "、".join(
            r["subject"]+" · "+r["value"] for r in ready if r["id"] in missing))
    return rows


def paths_for(state,snapshot,rows):
    names={r["subject"] for r in rows if r["node"]}
    starts={r["subject"] for r in rows if r["operation"]=="line"}
    members={(r["subject"],r["value"]) for r in rows if r["attribute"]=="所属故事线" and r["section"]=="人物"}
    existing={e["title"] for e in state["events"]}
    result=[]
    for path in snapshot["paths"]:
        name=path["name"]
        people=[p for p in path["people"] if (p,name) in members]
        if not names.intersection(path["events"]) and name not in starts and not people:
            continue
        # On partial adoption keep only the last committed anchor. Do not
        # resubmit earlier edges or implicitly bridge an unselected event.
        events=[]
        for e in path["events"]:
            if e in existing:
                events=[e]
            elif e in names or (e==name+"起点" and name in starts):
                events.append(e)
        result.append(story_plan.Path(name=name,people=people,events=events))
    return result


def primary_text(snapshot,row):
    return snapshot["originals"][row["source_refs"][0]["source_ref"]]


def audit(conn,pid,snapshot,row,result):
    sid=result["setting_id"]
    conn.execute("""UPDATE setting_candidates SET task_id=?,revision=?,unit_id=? WHERE project_id=? AND id=?""",
                 (snapshot["task_id"],snapshot["revision"],row["unit_id"],pid,result["candidate_id"]))
    conn.execute("DELETE FROM setting_sources WHERE setting_id=? AND version=?",(sid,result["version"]))
    grouped={}
    for ref in row["source_refs"]:
        grouped.setdefault(ref["source_ref"],[]).append(ref["text"])
    for key,spans in grouped.items():
        text=snapshot["originals"][key]
        input_id=result["input_id"]
        if text!=primary_text(snapshot,row):
            now=get_current_time()
            input_id=conn.execute("""INSERT INTO setting_inputs(project_id,original_text,created_at,section,extracted_at)
                    VALUES(?,?,?,?,?)""",(pid,text,now,row["section"],now)).lastrowid
        conn.execute("INSERT INTO setting_sources VALUES(?,?,?,?,?,?)",
            (pid,sid,result["version"],input_id,key," … ".join(spans)))
    result.update(item_id=row["id"],operation=row["operation"],subject=row["subject"],value=row["value"])
    if row.get("review_fields"):
        result["review_fields"]=row["review_fields"]


def directed(conn,pid,row,events,snapshot,submission):
    op=row["operation"]
    now=get_current_time()
    target=row["before"][0]
    sid=target["id"]
    start=events.get(row["start"])
    for old in row["before"]:
        live=conn.execute("SELECT version FROM settings WHERE project_id=? AND id=? AND deleted_at IS NULL",
                          (pid,old["id"])).fetchone()
        if not live or live[0]!=old["version"]:
            raise HTTPException(409,"目标或版本已变化，请重新核对。")
        if op=="end" and row["attribute"]=="持有人":
            storylines.check_holding_end(conn,pid,old["id"],start)
        else:
            storylines.protect_transfer(conn,pid,old["id"])
    if op in ("end","transition"):
        a,b=target["start_event"],target["end_event"]
        if not start or a==start or start not in covers(a,b,*graph(conn,pid)):
            raise HTTPException(409,"结束位置须在原生效范围内且晚于原起点。")
        settings.record_history(conn,pid,sid)
        settings.bind_time(conn,pid,sid,a,start)
        conn.execute("UPDATE settings SET version=version+1 WHERE id=?",(sid,))
        if op=="transition":
            return
    elif op=="override":
        return
    else:
        settings.record_history(conn,pid,sid)
    source=conn.execute("""INSERT INTO setting_inputs(project_id,original_text,created_at,section,extracted_at)
              VALUES(?,?,?,?,?)""",(pid,primary_text(snapshot,row),now,row["section"],now)).lastrowid
    candidate=conn.execute("""INSERT INTO setting_candidates(project_id,input_id,target_section,subject,attribute,value,accepted_at)
              VALUES(?,?,?,?,?,?,?)""",(pid,source,row["section"],row["subject"],row["attribute"],row["value"],now)).lastrowid
    conn.execute("INSERT INTO setting_submissions(id,project_id,authorized_plan_json,authorized_at,applied_at) VALUES(?,?,?,?,?)",
                 (submission,pid,json.dumps(dict(dialogue_item=row,selections=[]),ensure_ascii=False),now,now))
    if op!="end":
        conn.execute("""UPDATE settings SET input_id=?,submission_id=?,value=?,version=version+1,deleted_at=?
                       WHERE id=? AND project_id=?""",(source,submission,row["value"],now if op=="retract" else None,sid,pid))
        for other in row["before"][1:]:
            if op!="merge" or any(other[k]!=target[k] for k in ("start_event","end_event","entity_id","attribute")):
                raise HTTPException(409,"合并需要同一档案、字段和范围。")
            grants=settings.annotate_settings(conn,pid,[dict(target),dict(other)])
            if any(grants[0][k]!=grants[1][k] for k in ("visibility","storyline_ids","holder_id")):
                raise HTTPException(409,"不同可见范围的出处不能合并。")
            settings.record_history(conn,pid,other["id"])
            conn.execute("UPDATE settings SET deleted_at=?,version=version+1 WHERE id=?",(now,other["id"]))
            conn.execute("""INSERT OR IGNORE INTO setting_sources SELECT project_id,?,?,input_id,source_ref,evidence
                         FROM setting_sources WHERE setting_id=?""",(sid,target["version"],other["id"]))
    return dict(setting_id=sid,version=target["version"]+1,input_id=source,candidate_id=candidate,submission_id=submission)


def execute(conn,pid,snapshot,ids,submission):
    rows=selected(snapshot,ids)
    state=timeline.read(conn,pid)
    paths=paths_for(state,snapshot,rows)
    existing={e["title"] for e in state["events"]}
    extending=[p for p in paths if any(e not in existing for e in p.events)]
    addition,changes=story_plan.graph_preview(conn,pid,state,extending)
    nonce=fingerprint([pid,snapshot["task_id"],submission])
    entries=[]
    insertions=[]
    results=[]
    for row in rows:
        if row["operation"] in {"add","coexist","transition","override","handover"}:
            entry=story_plan.Entry.model_validate({k:v for k,v in row.items() if k in story_plan.Entry.model_fields})
            entry.independent=True
            entry.separate=True
            entries.append(entry)
            insertions.append(row)
    if addition:
        story_plan.timeline_plan.commit(conn,pid,addition)
    events={e["title"]:e["id"] for e in timeline.read(conn,pid)["events"]}
    for row in rows:
        if row["operation"]=="line":
            results.append(dict(item_id=row["id"],operation="line",subject=row["subject"],value=row["value"]))
        elif row["before"]:
            result=directed(conn,pid,row,events,snapshot,"edit-"+nonce[:32]+row["id"])
            if result:
                audit(conn,pid,snapshot,row,result)
                results.append(result)
    plan=story_plan.StoryPlan(text=snapshot["text"],revision=state["revision"],focus=None,
        lines=paths,entries=entries,plan_id=nonce)
    inserted=story_plan.apply(conn,pid,plan,None,[primary_text(snapshot,row) for row in insertions])
    for row,result in zip(insertions,inserted,strict=True):
        if row["operation"] in ("transition","override"):
            old=row["before"][0]
            conn.execute("UPDATE settings SET series_id=? WHERE id=?",(old["series_id"],result["setting_id"]))
            result["previous_id"]=old["id"]
        audit(conn,pid,snapshot,row,result)
        results.append(result)
    for row in rows:
        if row["operation"]=="rule":
            results.append(relation_store.write(conn,pid,snapshot,row,submission))
    validate_times(conn,pid,*graph(conn,pid))
    storylines.validate_assignments(conn,pid,*graph(conn,pid))
    display=[]
    for row in rows:
        if row["operation"]=="rule":
            row=relation_store.review_row(row)
        if row["attribute"]=="持有人" and row["operation"] in ("add","coexist") and not row["end"]:
            stop=next((r["start"] for r in rows if r["subject"]==row["subject"] and r["giver"]==row["value"]),None)
            row=dict(row,range=(row["start"]+" 起" if row["start"] else "全局")+(" 至 "+stop+" 前" if stop else ""))
        display.append(row)
    preview=dict(items=display,paths=[p.model_dump() for p in paths],changes=changes,
        warnings=[w for w in snapshot["warnings"] if set(w["item_ids"])<=set(ids)])
    return preview,results


def rehearse(conn,pid,snapshot,ids):
    with closing(sqlite3.connect(":memory:")) as trial:
        conn.backup(trial)
        trial.row_factory=sqlite3.Row
        trial.execute("PRAGMA foreign_keys=ON")
        trial.execute("BEGIN")
        try:
            return execute(trial,pid,snapshot,ids,"preview")[0]
        except sqlite3.Error as exc:
            raise HTTPException(503,"预览校验未完成，未写入正史，请重试。") from exc
