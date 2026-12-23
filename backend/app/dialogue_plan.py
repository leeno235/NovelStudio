"""Server-owned dialogue revisions. No inference under a SQLite write lock."""
from contextlib import closing
import json
import sqlite3
from typing import Literal
from uuid import uuid4
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import dialogue_claims as claims, dialogue_model as model, dialogue_write as write
from . import timeline, dialogue_evidence, story_query
from .credentials import check_origin
from .database import get_connection, get_current_time
from .review import fingerprint, reference, revision
from .settings import require_project
from .story_time import Position, time_context
from .storylines import knowledge_revision

router=APIRouter(prefix="/api/projects/{project_id}/assist/tasks/{task_id}")


def dump(data):
    return json.dumps(data,ensure_ascii=False,separators=(",",":"))


def check(ok,message="任务已更新，旧预览失效，请刷新后重新核对。"):
    if not ok:
        raise HTTPException(409,message)


class Context(BaseModel):
    model_config=ConfigDict(extra="forbid")
    thread_id: str
    view: Literal["author"]
    focus_event: Position | None = None
    provider: str
    model: str
    revision: int = Field(gt=0)


class Selection(Context):
    selected_item_ids: list[str] = Field(min_length=1)


class Confirmation(Selection):
    review_ref: str


def scope(body):
    return fingerprint([body.thread_id,body.view,body.focus_event,body.provider,body.model])


def latest(conn,pid,tid,body,active=True):
    require_project(conn,pid)
    r=conn.execute("""SELECT t.scope,t.status,v.snapshot FROM dialogue_tasks t JOIN dialogue_turns v
             USING(project_id,task_id,revision) WHERE t.project_id=? AND t.task_id=? AND t.thread_id=?""",
             (pid,tid,body.thread_id)).fetchone()
    check(r and r["scope"]==scope(body),"作品、会话、时间或模型范围不匹配，请切回原任务。")
    snap=json.loads(r["snapshot"])
    if active:
        check(r["status"]=="active" and snap["revision"]==getattr(body,"base_revision",getattr(body,"revision",None)))
    return snap


def versions(conn,pid):
    return dict(timeline_revision=revision(conn,pid),knowledge_revision=knowledge_revision(conn,pid))


def current(conn,pid,snap):
    return all(snap[k]==v for k,v in versions(conn,pid).items())


def require_current(conn,pid,snap):
    check(current(conn,pid,snap),"时间轴、工作库或正史已变化，原授权失效。请补充消息重新规划。")


def public(snap):
    return {k:v for k,v in snap.items() if k not in ("originals","text","trace","model_input","raw","unresolved_facts")}


def persist(conn,pid,snap,turn=None,digest=None):
    rev=snap["revision"]
    tid=snap["task_id"]
    changed=conn.execute("""UPDATE dialogue_tasks SET revision=?,status=? WHERE project_id=?
        AND task_id=? AND revision=? AND status='active'""",(rev,snap["status"],pid,tid,rev-1))
    check(changed.rowcount==1)
    conn.execute("INSERT INTO dialogue_turns VALUES(?,?,?,?,?,?,?)",
        (pid,tid,rev,snap["thread_id"],turn,digest,dump(snap)))


def retry(conn,pid,body,digest):
    r=conn.execute("""SELECT task_id,digest FROM dialogue_turns WHERE project_id=? AND thread_id=? AND turn_id=?""",
                   (pid,body.thread_id,body.turn_id)).fetchone()
    if r:
        check(r["digest"]==digest,"同一消息编号不能更改内容。")
        return public(latest(conn,pid,r["task_id"],body,False))


def time_clarification(text,prior,state):
    """Only resolve a sole outstanding time reference with an explicit short answer."""
    if not prior:
        return None
    pending=re.findall("无法唯一定位「([^」]+)」"," ".join(q["text"] for q in prior["questions"]))
    titles=[e["title"] for e in state["events"] if re.fullmatch(
        r"(?:我说的是|我指的是|我指|指的是|就是|改到)[「“《]?"+re.escape(e["title"])+
        r"[」”》]?(?:[，,。]?(?:请)?(?:不要|不用|别)(?:再)?(?:另建|新建|新增|创建)(?:节点|事件))?[。！]?",text.strip())]
    if len(pending)!=1 or len(titles)!=1:
        return None
    original=prior.get("unresolved_facts",prior.get("raw",{}).get("facts",[]))
    facts=[]
    for raw in original:
        fact=model.Claim.model_validate(raw)
        if fact.operation not in ("add","coexist") or fact.end:
            continue
        if any(start+pending[0]+"起" in sentence and fact.subject in sentence and fact.value in sentence
               for source in prior["originals"].values() for sentence in re.split("[。；！？]",source)
               for start in ("从","自")):
            fact.start=titles[0]
            facts.append(fact)
    if facts:
        return model.Proposal(primary_task="录入",facts=facts,
            questions=[q["text"] for q in prior["questions"] if pending[0] not in q["text"]],
            reply=f"按这次说明，生效起点引用已有事件「{titles[0]}」，不新增事件。请核对下方清单。")


def compile_items(conn,pid,body,prior,proposal,state,known,originals,ref):
    rows={r["id"]:r for r in prior.get("items",[]) if r["status"] in ("ready","deferred")}
    paths=prior.get("paths",[])
    questions=[q for q in proposal.questions if not re.search(
        "推演|走向|展开|假设|若指|如果|是否都由|是否即|是否持有|是否需要补充|是否需要指定",q)]
    if proposal.lines and not any(r["name"] in body.text for r in state["storylines"]) and not known:
        questions=[q for q in questions if not re.search("参与|是否指|具体时间|是否需要",q)]
    if proposal.read_only:
        return list(rows.values()),paths,prior.get("questions",[])
    proposal=proposal.model_copy(deep=True)
    points=claims.point_holdings(proposal,body.text,ref,state,known)
    if not model.explicit_path(body.text) and not proposal.transfers and not proposal.relations:
        # A timeline used as context is not a request to rewrite it.
        proposal.lines=[line for line in proposal.lines if line.name in body.text]
    # Revalidate unresolved facts when a new round changes their classification.
    for key,row in list(rows.items()):
        if row["attribute"]=="职业" and row.get("qualifier") in ("掩护身份","伪装身份","假身份","对外身份"):
            if any(row["qualifier"] in s["text"] and row["value"].split("（")[0] in s["text"]
                   for s in row["source_refs"]):
                del rows[key]
                row.update(attribute=row["qualifier"],value=row["value"].split("（")[0],qualifier="")
                row["id"]="i"+claims.identify(row)
                row["unit_id"]="u"+row["id"][1:]
                rows[row["id"]]=row
    def linked(key):
        group=rows[key]["group_id"]
        return [i for i,r in rows.items() if i==key or (group and r["group_id"]==group)]

    for key in proposal.withdraw:
        # Never let unsupported model output discard an unrelated candidate.
        if key in rows and (re.search("取消|撤回|不要|不记|放弃|算了|删掉",body.text)
                            or any(f.subject==rows[key]["subject"] for f in proposal.facts)):
            for peer in linked(key):
                rows.pop(peer,None)
    for key in proposal.defer:
        if key in rows:
            for peer in linked(key):
                rows[peer]["status"]="deferred"
    try:
        additions,new_paths=claims.structure(proposal,body.text,ref,state)
        if new_paths:
            paths=new_paths
        if new_paths and proposal.transfers:
            questions=[q for q in questions if not re.search(r"同一时刻|之后还是|先后|同一扇|同时发生|是否就是",q)]
        for row in additions+points:
            if row["attribute"]=="持有人":
                people=[p for p in state["people"] if p["name"]==row["value"]]
                if len(people)>1:
                    labels=["、".join(r["value"] for r in known if r["entity_id"]==p["id"]
                            and r["attribute"] in ("职业","身份")) or "档案 #"+str(p["id"]) for p in people]
                    questions.append(f"「{row['subject']}」属于哪位{row['value']}，{'还是'.join(labels)}？")
                    continue
            rows[row["id"]]=row
    except (HTTPException,ValueError) as e:
        questions.append(e.detail if isinstance(e,HTTPException) else "线路或交接规划不完整，请核对事件名称和双方归属。")
    applied={tuple(r) for r in prior.get("applied",[])}
    for fact in proposal.facts:
        if (fact.operation in ("end","transition") and fact.value not in body.text
                and any(f.subject==fact.subject and f.attribute==fact.attribute and f.operation=="transition"
                        and fact.value in f.previous and f.value in body.text for f in proposal.facts)):
            continue
        if (fact.operation=="add_source" and fact.value not in body.text
                and any(r["subject"]==fact.subject and r["value"]==fact.value for r in known)):
            continue
        if (fact.section=="人物" and re.search(r"同名|都叫",body.text) and not fact.identity
                and len({f.value for f in proposal.facts if f.subject==fact.subject
                         and f.attribute==fact.attribute})>1 and fact.attribute in ("职业","身份")):
            fact.identity=fact.value
        if proposal.lines:
            names={p.name for p in proposal.lines}
            if (fact.subject in names or fact.subject.removesuffix("人物") in names or
                    fact.attribute in {"所属故事线","所属线路"} and fact.value in names
                    or (fact.section=="剧情" or re.search("节点|事件",fact.attribute)) and any(fact.value in event or event in fact.evidence
                         for path in proposal.lines for event in path.events)
                    or any(fact.subject in (rel.a,rel.b) and fact.value==rel.value for rel in proposal.relations)
                    or fact.attribute=="持有人" and fact.operation=="add" and not fact.qualifier and (
                        any(fact.subject==t.item and fact.value==t.receiver and fact.start==t.event for t in proposal.transfers)
                        or any(fact.subject==h.item and fact.value==h.person and not fact.start for h in proposal.holdings))):
                continue
        try:
            row=claims.resolve(conn,pid,fact,originals,known,state,paths)
            signature=claim_key(row)
            for key,old in list(rows.items()):
                if (old.get("section")==row["section"] and old["subject"]==row["subject"]
                        and old["value"].split("（")[0]==row["value"].split("（")[0]
                        and old["id"]!=row["id"] and not old["node"] and not row.get("separate")
                        and (old["attribute"]==row["attribute"] or row.get("qualifier"))
                        and (old.get("identity") or "")==(row.get("identity") or "")
                        and key in {r["id"] for r in prior.get("items",[])}):
                    del rows[key]
            if (signature in applied or signature[:5] in applied) and not fact.separate:
                continue
            for key,old in list(rows.items()):
                if (not fact.separate and claim_key(old)==signature and not old["giver"] and not old["node"]):
                    if old["id"]!=row["id"]:
                        del rows[key]
                    else:
                        row=old
                        row["status"]="ready"
            rows[row["id"]]=row
        except (ValueError,HTTPException) as e:
            questions.append(e.detail if isinstance(e,HTTPException) else str(e))
    items=list(rows.values())
    # A short reply can explicitly bind an existing unit without restating its subject.
    # Never authorize a change from a model guess about which unit was meant.
    for event in state["events"]:
        title=event["title"]
        for clause in re.split("[。；！？]",body.text):
            if not re.search("(?:从|自)"+re.escape(title)+"(?:开始|起|时起)",clause):
                continue
            matches=[row for row in items if not row["node"] and row["operation"] in ("add","coexist")
                     and any(len(token)>1 and (token in row["subject"] or row["value"].endswith(token))
                             for token in re.findall(r"[^，、。；]+?(?=也是从|也从|是从|从)",clause))]
            if len(matches)==1:
                row=matches[0]
                row["start"]=title
                row["range"]=title+" 起"+(" 至 "+row["end"]+" 前" if row["end"] else "")
                row["source_refs"].append(dict(source_ref=ref,text=clause,occurrence=1))
                row["id"]="i"+claims.identify(row)
                row["unit_id"]="u"+row["id"][1:]
    if any(r["operation"]=="transition" and r["attribute"]=="职业" for r in items):
        questions=[q for q in questions if not re.search("是否.*(辞|兼任)|是否.*保留|还是兼任|弃.+从|转职",q)]
    if re.search(r"这条先不记|这条不记|取消这条",body.text):
        questions=[q for q in questions if not re.search("同名|哪一位|哪位|是指",q)]
    if any("原职业是" in q for q in questions):
        questions=[q for q in questions if "原职业是" in q or not re.search("职业|兼任|转职",q)]
    questions=[q for q in questions if not (any(r["start"] and r["start"] in q for r in items)
                and re.search("沿用|另有具体|起始时刻",q))]
    for title in re.findall("无法唯一定位「([^」]+)」"," ".join(questions)):
        questions=[q for q in questions if not (title in q and q in proposal.questions)]
    claims.link_periods(conn,pid,items,state)
    claims.dependencies(items,paths)
    return items,paths,[dict(id="q"+fingerprint(q)[:12],text=q,status="needs_answer") for q in dict.fromkeys(questions)]


def claim_key(row):
    return (row["section"],row["subject"],row["attribute"],row["value"],row.get("identity",""),
            row["start"],row["end"],row["visibility"])


def respond(pid,body,http):
    check(body.thread_id and body.turn_id and body.view=="author" and not body.readonly and not body.storyline_id,
          "仅当前作品的作者会话可发起规划。")
    digest=fingerprint(body.model_dump())
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        require_project(conn,pid)
        replay=retry(conn,pid,body,digest)
        if replay:
            return replay
        prior=latest(conn,pid,body.task_id,body) if body.task_id else {}
        if body.reply_to:
            check(any(q["id"]==body.reply_to for q in prior.get("questions",[])))
        stamp=versions(conn,pid)
        check(all(getattr(body,k) in (None,v) for k,v in stamp.items()),"作品已变化，请刷新时间轴。")
        state=timeline.read(conn,pid)
        story=time_context(conn,pid,body.focus_event)
        known=claims.canonical(conn,pid,body.focus_event)
        query_focus=story_query.Read.resolve(body.text)
        history=story_query.recall(conn,pid,body.focus_event,None,query_focus) if query_focus.past else []
    tid=body.task_id or uuid4().hex
    rev=prior.get("revision",0)+1
    ref="s"+uuid4().hex
    originals={**prior.get("originals",{}),ref:body.text}
    query=dialogue_evidence.query_batches(body,ref,scope(body),known)
    # Opaque entity references keep same-name people distinct in the prompt.
    aliases={r["entity_id"]:f"档案{index}" for index,r in enumerate(known,1)}
    payload={"已有线路":[p["name"] for p in state["storylines"]] if body.focus_event is None else [],
        "模式":body.mode,"板块提示":body.section,"正史":[
        [aliases[r["entity_id"]],r["section"],r["subject"],r["attribute"],r["value"],r["period"]] for r in known],
        "时间轴":story,"相关作者原文":prior.get("originals",{}),"上轮追问":prior.get("questions",[]),
        "待定":[[r["id"],r["subject"],r["attribute"],r["value"],r["range"],r["status"]]
               for r in prior.get("items",[])],"已采纳":prior.get("applied",[]),"本次作者原文":body.text}
    if history:
        payload["回查依据（与当前状态分列）"]=history
    proposal,notices=model.propose(body,http,payload)
    raw=proposal.model_dump()
    proposal=time_clarification(body.text,prior,state) or proposal
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        require_current(conn,pid,stamp)
        rows,paths,questions=compile_items(conn,pid,body,prior,proposal,state,known,originals,ref)
        warnings=claims.compare_claims(conn,pid,rows,known,state)
    if not proposal.read_only and (warnings or body.mode=="审查" or "审查" in proposal.primary_task
                                   or paths and known and "影响" in body.text):
        try:
            report=model.assess(body,http,{**payload,"初步解释":proposal.reply,"程序比对":warnings,
                "待答问题":questions,"拟追加路径":paths,"候选前提":[[r["subject"],r["attribute"],r["value"],r["range"]]
                                              for r in rows if r["status"]=="ready"]})
            proposal.reply=report.reply
        except HTTPException:
            notices.append("语义复核尚未完成，已保留可独立核对的候选。")
    if model.local(body) and (body.mode=="审查" or "审查" in proposal.primary_task):
        notices.append("本地仅提供初步分析，尚未执行完整线上逻辑审查。")
    if proposal.read_only:
        originals=prior.get("originals",{})
    if any("属于哪位" in q["text"] or "同名人物" in q["text"] for q in questions):
        proposal.reply="同名档案已分开保留。归属未定的物品暂不列入，其他明确事项可独立采纳。"
    if not proposal.read_only and not rows and questions and any("无法唯一定位" in q["text"] for q in questions):
        proposal.reply="生效位置还未确定，暂不生成这条设定，也没有新建事件。"
    if paths and not proposal.read_only:
        if not known and proposal.primary_task=="编排" and body.mode!="审查" and not warnings and not re.search(
                "推演|影响|分析|是否|建议|创作|怎么",body.text):
            proposal.reply="拟按原文建立"+"、".join(p["name"] for p in paths)+"。请核对下方路径、归属和设定，确认前不会写入。"
        questions=[q for q in questions if not re.search("是否确认|还要把|要追加节点|是否还需要",q["text"])]
        proposal.reply=re.sub(r"[^。！？]*(?:不生成|未生成|没有生成|未列入|未提供)(?:任何)?(?:待确认)?(?:预览|候选操作)[^。！？]*[。！？]?",
                              "下面是待确认的路径，尚未写入。",proposal.reply)
    if rows and not proposal.read_only:
        proposal.reply=re.sub("已(?:经)?(录入|保存|新增|建立|建好|写入|创建|添加)","拟"+r"\1",proposal.reply)
    if proposal.read_only and prior:
        proposal.questions=[]
    snapshot=dict(task="混合",task_id=tid,thread_id=body.thread_id,revision=rev,**stamp,
        primary_task=proposal.primary_task,reply=proposal.reply,questions=questions,warnings=warnings,
        items=rows,paths=paths,notices=notices,status="active" if rows or questions else "completed",
        sources=history,originals=originals,text=next(iter(originals.values()),body.text),
        applied=prior.get("applied",[]),receipts=prior.get("receipts",[]),read_only=proposal.read_only,
        trace=dict(extraction=dialogue_evidence.extractions(originals,rows),query=query),
        model_input=payload,raw=raw,reply_to=body.reply_to,
        unresolved_facts=(prior.get("unresolved_facts",prior.get("raw",{}).get("facts",[]))
                          if proposal.read_only else proposal.model_dump()["facts"]) if questions else [],
        execution_model="本地 Qwen" if model.local(body) else body.provider+" · "+body.model)
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        require_project(conn,pid)
        replay=retry(conn,pid,body,digest)
        if replay:
            return replay
        require_current(conn,pid,stamp)
        if not prior:
            conn.execute("INSERT INTO dialogue_tasks VALUES(?,?,?,?,0,'active')",(pid,body.thread_id,tid,scope(body)))
        persist(conn,pid,snapshot,body.turn_id,digest)
    return public(snapshot)


@router.get("")
def recover(project_id:int,task_id:str,thread_id:str,provider:str,model:str,view:Literal["author"],
            http:Request,focus_event:str|None=None):
    check_origin(http)
    ctx=Context(thread_id=thread_id,provider=provider,model=model,view=view,revision=1,
                focus_event=int(focus_event) if focus_event and focus_event.isdecimal() else focus_event)
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        snap=latest(conn,project_id,task_id,ctx,False)
        return dict(public(snap),stale=not current(conn,project_id,snap))


def sign(conn,pid,snap,preview):
    return reference(conn,"dialogue",[pid,fingerprint(snap),preview])


@router.post("/review")
def review(project_id:int,task_id:str,body:Selection,http:Request):
    check_origin(http)
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        snap=latest(conn,project_id,task_id,body)
        require_current(conn,project_id,snap)
        preview=write.rehearse(conn,project_id,snap,body.selected_item_ids)
        return dict(preview,review_ref=sign(conn,project_id,snap,preview),revision=snap["revision"])


@router.put("/submissions/{submission_id}")
def submit(project_id:int,task_id:str,submission_id:str,body:Confirmation,http:Request):
    check_origin(http)
    pid=project_id
    digest=fingerprint([task_id,body.model_dump()])
    check(0<len(submission_id)<=100)
    with closing(get_connection()) as conn:
        def existing():
            row=conn.execute("SELECT * FROM dialogue_submissions WHERE project_id=? AND submission_id=?",
                             (pid,submission_id)).fetchone()
            if row:
                check(row["digest"]==digest,"此提交编号已绑定其他内容。")
            return row
        with conn:
            conn.execute("BEGIN")
            require_project(conn,pid)
            stored=existing()
            if stored and stored["receipt"]:
                return json.loads(stored["receipt"])
            snap=latest(conn,pid,task_id,body)
            require_current(conn,pid,snap)
            if not stored:
                # Check the exact selection on a copy before persisting any authority.
                preview=write.rehearse(conn,pid,snap,body.selected_item_ids)
                check(body.review_ref==sign(conn,pid,snap,preview))
                authorization=dump(dict(**body.model_dump(),preview=preview,
                    epoch=conn.execute("SELECT epoch FROM storage_state WHERE singleton=1").fetchone()[0]))
        if not stored:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                if not existing():
                    require_current(conn,pid,latest(conn,pid,task_id,body))
                    conn.execute("INSERT INTO dialogue_submissions VALUES(?,?,?,?,?,NULL)",
                        (pid,submission_id,task_id,digest,authorization))
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                saved=existing()
                check(saved)
                if saved["receipt"]:
                    return json.loads(saved["receipt"])
                snap=latest(conn,pid,task_id,body)
                require_current(conn,pid,snap)
                authorized=json.loads(saved["authorization"])
                epoch=conn.execute("SELECT epoch FROM storage_state WHERE singleton=1").fetchone()[0]
                check(authorized.get("epoch")==epoch,"工作库已恢复，请重新预览并确认。")
                preview,results=write.execute(conn,pid,snap,body.selected_item_ids,submission_id)
                check(fingerprint(authorized["preview"])==fingerprint(preview))
                snap["applied"].extend(claim_key(r) for r in preview["items"])
                snap["items"]=[r for r in snap["items"] if r["id"] not in body.selected_item_ids]
                if not any(r["node"] or r["operation"]=="line" or r["attribute"]=="所属故事线" for r in snap["items"]):
                    snap["paths"]=[]
                claims.dependencies(snap["items"],snap["paths"])
                snap["warnings"]=claims.compare_claims(conn,pid,snap["items"],
                    claims.canonical(conn,pid,body.focus_event),timeline.read(conn,pid))
                snap.update(versions(conn,pid),revision=snap["revision"]+1)
                if not snap["items"] and not snap["questions"]:
                    snap["status"]="completed"
                receipt=dict(submission_id=submission_id,item_results=results,applied_at=get_current_time(),
                             revision=snap["revision"],**versions(conn,pid))
                snap["receipts"].append(receipt)
                persist(conn,pid,snap)
                conn.execute("UPDATE dialogue_submissions SET receipt=? WHERE project_id=? AND submission_id=?",
                             (dump(receipt),pid,submission_id))
                return receipt
        except sqlite3.Error as exc:
            raise HTTPException(503,"整笔变更已回滚，请用相同编号重试。") from exc


@router.post("/cancel")
def cancel(project_id:int,task_id:str,body:Context,http:Request):
    check_origin(http)
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        snap=latest(conn,project_id,task_id,body)
        snap.update(status="cancelled",revision=snap["revision"]+1)
        persist(conn,project_id,snap)
        return public(snap)
