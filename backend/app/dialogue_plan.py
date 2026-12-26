"""Server-owned dialogue revisions. No inference under a SQLite write lock."""
from contextlib import closing
import json
import sqlite3
from typing import Literal
from uuid import uuid4
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import dialogue_claims as claims, dialogue_model as model, dialogue_write as write
from . import timeline, dialogue_evidence, story_query, relation_store, definition_links
from .credentials import check_origin
from .database import get_connection, get_current_time
from .relations import OutcomeError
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
    preserve_rule_ids: list[str] = Field(default_factory=list)
    target_edits: list[relation_store.TargetEdit] = Field(default_factory=list)
    definition_edits: list[definition_links.Edit] = Field(default_factory=list)

    def effective_snapshot(self,snap):
        snap=definition_links.select(snap,self.selected_item_ids,self.definition_edits)
        snap=relation_store.retarget(snap,self.selected_item_ids,self.target_edits)
        return relation_store.preserve(snap,self.selected_item_ids,self.preserve_rule_ids)


class Confirmation(Selection):
    review_ref: str
    approved_condition_ids: list[str] = Field(default_factory=list)
    approved_triggerless_ids: list[str] = Field(default_factory=list)
    approved_quote_ids: list[str] = Field(default_factory=list)
    approved_interpretation_ids: list[str] = Field(default_factory=list)
    approved_removal_ids: list[str] = Field(default_factory=list)


class Dismiss(Context):
    item_id: str


def check_individual_approvals(rows,body):
    for predicate,approved,message in (
        (lambda r: r.get("review_fields"),body.approved_interpretation_ids,"请逐项核对归纳内容及作者原文。"),
        (lambda r: r["operation"] in ("retract","merge"),body.approved_removal_ids,"请逐项确认要撤销或合并的原记录。"),
    ):
        required={r["id"] for r in rows if predicate(r)}
        check(len(approved)==len(required) and set(approved)==required,message)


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


def compile_items(conn,pid,body,prior,proposal,state,known,originals,ref,*,review_title=False,definitions=None,blocked=None):
    rows={r["id"]:r for r in prior.get("items",[]) if r["status"] in ("ready","deferred","review")}
    paths=prior.get("paths",[])
    questions=[q for q in proposal.questions if not re.search(
        "推演|走向|展开|假设|若指|如果|是否都由|是否即|是否持有|是否需要补充|是否需要指定",q)]
    if proposal.lines and not any(r["name"] in body.text for r in state["storylines"]) and not known:
        questions=[q for q in questions if not re.search("参与|是否指|具体时间|是否需要",q)]
    if proposal.read_only:
        if proposal.rules:
            questions.append("本轮为只读，未生成规则候选。需要记录时请明确提出。")
            return list(rows.values()),paths,[*prior.get("questions",[]),
                dict(id="q"+fingerprint(questions[-1])[:12],text=questions[-1],status="needs_answer")]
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
        if key in rows and re.search("取消|撤回|不要|不记|放弃|算了|删掉",body.text):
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
    for rule, quote_notes in relation_store.grouped_proposals(proposal.rules, body.text):
        try:
            row=relation_store.candidate(conn,pid,rule,body.text,ref,quote_notes=quote_notes,definitions=definitions,
                                         review_title=review_title and not rows and not questions)
            if claim_key(row) not in applied:
                rows[row["id"]]=row
        except ValidationError as exc:
            cause = exc.errors(include_input=False)[0].get("ctx", {}).get("error")
            reason = str(cause) if isinstance(cause, OutcomeError) else "请核对关系的角色和作用对象。"
            questions.append(relation_store.rejected_rule(reason, rule.model_dump(), body.text))
        except ValueError as exc:
            questions.append(relation_store.rejected_rule(str(exc), rule.model_dump(), body.text))
    # The same span attributed to multiple subjects needs an explicit check
    # when a name occurs only outside it. Do not try to resolve pronouns here.
    quote_subjects={}
    for fact in proposal.facts:
        quote_subjects.setdefault((fact.evidence,fact.occurrence),set()).add(fact.subject)
    for fact in proposal.facts:
        if any(fact.evidence in quote or (quote in fact.evidence and fact.value in quote)
               for quote in proposal.rule_quotes()):
            # A second extraction of a clause must not bypass the approval step.
            continue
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
            row=claims.resolve(conn,pid,fact,originals,known,state,paths,
                               shared_quote=len(quote_subjects[fact.evidence,fact.occurrence])>1)
            signature=claim_key(row)
            for key,old in list(rows.items()):
                if (old["operation"]!="rule" and old.get("section")==row["section"] and old["subject"]==row["subject"]
                        and old["value"].split("（")[0]==row["value"].split("（")[0]
                        and old["id"]!=row["id"] and not old["node"] and not row.get("separate")
                        and (old["attribute"]==row["attribute"] or row.get("qualifier"))
                        and (old.get("identity") or "")==(row.get("identity") or "")
                        and key in {r["id"] for r in prior.get("items",[])}):
                    del rows[key]
            new_source=(body.mode=="补录" and row["operation"]=="add_source"
                        and row["source_refs"][0]["source_ref"]==ref)
            if (signature in applied or signature[:5] in applied) and not fact.separate and not new_source:
                continue
            for key,old in list(rows.items()):
                if (not fact.separate and claim_key(old)==signature and not old["giver"] and not old["node"]):
                    if old["id"]!=row["id"]:
                        del rows[key]
                    else:
                        row=old
                        row["status"]="review" if row.get("review_fields") else "ready"
            rows[row["id"]]=row
        except (ValueError,HTTPException) as e:
            reason=e.detail if isinstance(e,HTTPException) else str(e)
            questions.append(reason)
            if blocked is not None:
                quoted=any(s.count(fact.evidence)>=fact.occurrence for s in originals.values())
                blocked.append(dict(subject=fact.subject,attribute=fact.attribute,value=fact.value,
                                    reason=reason,verified_quote=fact.evidence if quoted else None))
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
    if row["operation"]=="rule":
        return ("rule",fingerprint(row["rule"]))
    return (row["section"],row["subject"],row["attribute"],row["value"],row.get("identity",""),
            row["start"],row["end"],row["visibility"])


def supplement(conn,pid,body,prior,proposal,state,known,originals,ref,definitions,blocked,notices):
    # Compile independently. Never let a suggested withdrawal, inferred transition
    # or reclassification rewrite a previous pending row in this mode.
    allowed={"add","coexist","add_source"}
    facts=[f for f in proposal.facts if f.operation in allowed and f.attribute not in ("持有人","所属故事线")]
    skipped=len(facts)!=len(proposal.facts) or any((proposal.lines,proposal.transfers,proposal.holdings,
                                                  proposal.withdraw,proposal.defer))
    fresh=proposal.model_copy(update=dict(facts=facts,withdraw=[],defer=[],lines=[],transfers=[],holdings=[]))
    rows,_,questions=compile_items(conn,pid,body,{"applied":prior.get("applied",[])},fresh,state,known,
                                    originals,ref,definitions=definitions,blocked=blocked)
    previous=prior.get("items",[])
    seen={claim_key(r) for r in previous}
    prior_ids={r["id"] for r in previous}
    additions=[]
    for row in rows:
        if (row["operation"] not in allowed|{"rule"} or row["node"] or row.get("giver")
                or row["attribute"] in ("持有人","所属故事线")):
            skipped=True
            continue
        if row["operation"]=="add_source" and row["source_refs"][0]["source_ref"]!=ref:
            notices.append("追加出处需本次消息中的原文，未重复追加旧引文。")
            continue
        if row["id"] in prior_ids or claim_key(row) in seen:
            continue
        additions.append(row)
    if skipped:
        notices.append("补录仅可新增、并存或追加出处。涉及撤销、替换、移交或改线的操作未执行。")
    if not additions:
        notices.append("本次没有可补录的新项，原有候选和正式资料未变。")
    questions=list({q["id"]:q for q in [*prior.get("questions",[]),*questions]}.values())
    blocked.extend(r for r in prior.get("blocked_facts",[]) if r not in blocked)
    return previous+additions,prior.get("paths",[]),questions,[r["id"] for r in additions]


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
        stored_rules=relation_store.read(conn,pid) if body.focus_event is None else []
        rules=relation_store.for_model(conn,pid,known,stored_rules=stored_rules) if stored_rules else []
        definitions=definition_links.catalog(stored_rules)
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
    if rules:
        payload["作者确认的关系规则"]=rules
    if history:
        payload["回查依据（与当前状态分列）"]=history
    proposal,notices=model.propose(body,http,payload)
    raw=proposal.original()
    review_title=(not prior and len(proposal.rules)==1 and not proposal._rejected_rules
                  and not any((proposal.facts,proposal.lines,proposal.transfers,proposal.holdings,
                               proposal.relations,proposal.withdraw,proposal.defer,proposal.questions)))
    if rules and proposal.rules:
        # An echoed background quotation is not fresh evidence from this turn.
        approved_quotes={r["原文"] for r in rules}
        proposal=proposal.model_copy(update={"rules":[r for r in proposal.rules
            if r.definition_ref or r.evidence in body.text or r.evidence not in approved_quotes]})
    if body.mode!="补录" and not proposal.has_rule_proposals:
        proposal=time_clarification(body.text,prior,state) or proposal
    blocked=[]
    new_ids=None
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        require_current(conn,pid,stamp)
        if body.mode=="补录" and not proposal.read_only:
            rows,paths,questions,new_ids=supplement(conn,pid,body,prior,proposal,state,known,originals,
                                                       ref,definitions,blocked,notices)
        else:
            rows,paths,questions=compile_items(conn,pid,body,prior,proposal,state,known,originals,ref,
                                              review_title=review_title,definitions=definitions,blocked=blocked)
        warnings=claims.compare_claims(conn,pid,rows,known,state)
    cited_rows=proposal.cited_rows
    if not proposal.read_only and (warnings or body.mode=="审查" or "审查" in proposal.primary_task
                                   or paths and known and "影响" in body.text):
        try:
            report=model.assess(body,http,{**payload,"初步解释":proposal.reply,"程序比对":warnings,
                "待答问题":questions,"拟追加路径":paths,"候选前提":[[r["subject"],r["attribute"],r["value"],r["range"]]
                                              for r in rows if r["status"] in ("ready","review")]})
            proposal.reply=report.reply
            cited_rows=report.cited_rows
        except HTTPException:
            notices.append("语义复核尚未完成，已保留可独立核对的候选。")
    if model.local(body) and (body.mode=="审查" or "审查" in proposal.primary_task):
        notices.append("本地仅提供初步分析，尚未执行完整线上逻辑审查。")
    if proposal.read_only:
        originals=prior.get("originals",{})
        # Report the actual decision, not a conflicting claim of success in the model reply.
        if (proposal.facts or proposal.has_rule_proposals or proposal.lines or proposal.relations
                or proposal.holdings or proposal.transfers or proposal.withdraw or proposal.defer):
            proposal.reply=("我没能确定这次是否要改设定，先按只读处理。未生成新候选，也没有改动作品。"
                            + ("原有候选还在。" if rows else "")
                            + "如果想记下来，请再发一次原文，告诉我要记哪部分。")
            cited_rows=[]
    if not proposal.read_only and not rows and questions and proposal.has_rule_proposals:
        proposal.reply="这条规则还有些地方需要你确认，暂时没写进作品。具体问题列在下面。"
    if not proposal.read_only and any("属于哪位" in q["text"] or "同名人物" in q["text"] for q in questions):
        proposal.reply="同名的人物已分开列出。还不确定物品归谁，先放一放。其他明确的内容可以先确认。"
    if not proposal.read_only and not rows and questions and any("无法唯一定位" in q["text"] for q in questions):
        proposal.reply="我还不确定这条设定从哪件事开始生效，所以先没加这条设定，也没新建事件。"
    if paths and not proposal.read_only and body.mode!="补录":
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
        blocked_facts=prior.get("blocked_facts",[]) if proposal.read_only else blocked,
        primary_task=proposal.primary_task,reply=proposal.reply,questions=questions,warnings=warnings,
        items=rows,paths=paths,notices=notices,status="active" if rows or questions else "completed",
        sources=dialogue_evidence.reply_sources(known,aliases,cited_rows)+history,
        originals=originals,text=next(iter(originals.values()),body.text),
        applied=prior.get("applied",[]),receipts=prior.get("receipts",[]),read_only=proposal.read_only,
        trace=dict(extraction=dialogue_evidence.extractions(originals,rows),query=query,
                   literal_review=proposal._literal_review),
        model_input=payload,raw=raw,reply_to=body.reply_to,
        unresolved_facts=(prior.get("unresolved_facts",prior.get("raw",{}).get("facts",[]))
                          if proposal.read_only else proposal.model_dump()["facts"]) if questions else [],
        execution_model="本地 Qwen" if model.local(body) else body.provider+" · "+body.model)
    if new_ids is not None:
        snapshot["supplement_ids"]=new_ids
        if prior.get("questions"):
            snapshot["unresolved_facts"]=prior.get("unresolved_facts",[])+snapshot["unresolved_facts"]
    elif proposal.read_only and "supplement_ids" in prior:
        snapshot["supplement_ids"]=prior["supplement_ids"]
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
        preview=write.rehearse(conn,project_id,body.effective_snapshot(snap),body.selected_item_ids)
        return dict(preview,review_ref=sign(conn,project_id,snap,preview),revision=snap["revision"])


@router.put("/submissions/{submission_id}")
def submit(project_id:int,task_id:str,submission_id:str,body:Confirmation,http:Request):
    check_origin(http)
    pid=project_id
    # Keep pre-upgrade receipts replayable when the new list is empty.
    request=body.model_dump()
    for key in ("approved_interpretation_ids","approved_removal_ids"):
        if not request[key]:
            request.pop(key)
    if not body.approved_condition_ids:
        request.pop("approved_condition_ids")
    if not body.approved_triggerless_ids:
        request.pop("approved_triggerless_ids")
    if not body.preserve_rule_ids:
        request.pop("preserve_rule_ids")
    if not body.target_edits:
        request.pop("target_edits")
    if not body.definition_edits:
        request.pop("definition_edits")
    if not body.approved_quote_ids:
        request.pop("approved_quote_ids")
    digest=fingerprint([task_id,request])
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
            effective=body.effective_snapshot(snap)
            chosen=write.selected(effective,body.selected_item_ids)
            check_individual_approvals(chosen,body)
            relation_store.check_approvals(chosen,
                                           body.approved_condition_ids, body.approved_triggerless_ids,
                                           body.approved_quote_ids)
            if not stored:
                # Check the exact selection on a copy before persisting any authority.
                preview=write.rehearse(conn,pid,effective,body.selected_item_ids)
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
                preview,results=write.execute(conn,pid,body.effective_snapshot(snap),body.selected_item_ids,submission_id)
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


@router.post("/dismiss")
def dismiss(project_id:int,task_id:str,body:Dismiss,http:Request):
    check_origin(http)
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        snap=latest(conn,project_id,task_id,body)
        require_current(conn,project_id,snap)
        row=next((r for r in snap["items"] if r["id"]==body.item_id),None)
        check(row and row.get("review_fields") and not row["group_id"]
              and not any(body.item_id in r["depends_on"] for r in snap["items"]),
              "只能放弃独立的待核对解释。")
        snap["items"].remove(row)
        snap["warnings"]=[w for w in snap["warnings"] if body.item_id not in w["item_ids"]]
        snap["revision"]+=1
        if not snap["items"] and not snap["questions"]:
            snap["status"]="completed"
        persist(conn,project_id,snap)
        return public(snap)


@router.post("/cancel")
def cancel(project_id:int,task_id:str,body:Context,http:Request):
    check_origin(http)
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        snap=latest(conn,project_id,task_id,body)
        snap.update(status="cancelled",revision=snap["revision"]+1)
        persist(conn,project_id,snap)
        return public(snap)
