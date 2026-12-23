"""Use project-local names and explicit time expressions as extraction evidence."""
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from .setting_ai import ExtractedSetting, structured_task

class Usage(BaseModel):
    meaning:Literal["口语评价或比喻","明确事实","无法判断"]


def is_literal(text):
    return structured_task(Usage,
        "你是中文语用分析员。判断这个短语在日常中文中的通常意思。挖苦、嘲讽、辱骂、俚语和夸张评价选口语评价或比喻，不能理解成具体疾病。例如脑子进水、缺根筋、一肚子坏水都是口语评价，不是心理或身体状态。明确发生的具体客观情况或情绪选明确事实。",
        text).meaning=="明确事实"

class FieldName(BaseModel):
    attribute: str = Field(min_length=1,max_length=60)
    literal: bool


def classify(subject,detail):
    result=structured_task(FieldName,
        "为一条已知主体的描述选一个简短的中文属性类别，不要把描述复述成字段。仅客观、字面含义明确的描述 literal 为 true，夸张、俚语、辱骂或含义不明时 literal 为 false。"
        "身体损伤或疾病用身体状态，情感变化用心理状态，所在位置用所在地，"
        "物品归属用持有物，职务用职业。允许其他准确类别。无法归类、比喻或贬称用未分类。",
        {"主体":subject,"描述":detail})
    return result.attribute if result.literal else "未分类"


COMMAND = re.compile(r"^(?:请|麻烦)?(?:帮我|给我|替我)?(?:在(?:人物|世界观|剧情)中)?(?:添加|插入|新增|录入|记录|记下|补充|更新|设定|写入)(?:一条|一个)?(?:设定|信息)?[：:，,\s]*")
AT_TIME = re.compile(r"(?:在|于|当)([^，。；、！？\n]{1,40}?)(?:的时候|之时|期间|当时|时(?!间|代|期))")
UNSURE = re.compile(r"假设|如果|假如|也许|可能|是否|据说|传闻|听说|并非|没有|并未|不要|别把|不是|[?？]")
FRAGMENTS = {"主体","属性","字段","属性名","属性值","取值","时间顺序","时间节点","时间点"}


def create_review_schema(conn):
    columns={r[1] for r in conn.execute("PRAGMA table_info(setting_candidates)")}
    for field,kind in (("target_section","TEXT"),("suggested_event","INTEGER"),
                       ("superseded","INTEGER NOT NULL DEFAULT 0"),("corrects","INTEGER")):
        if field not in columns:
            conn.execute(f"ALTER TABLE setting_candidates ADD COLUMN {field} {kind}")


def references(conn,pid,text):
    rows=conn.execute("""SELECT name,section FROM entities
        WHERE project_id=? AND instr(lower(?),lower(name))>0 ORDER BY length(name) DESC""",(pid,text))
    names={}
    for name,section in rows:
        if any(name in other and name!=other and name not in text.replace(other,"") for other in names):
            continue
        names.setdefault(name,set()).add(section)
    return names


def event_reference(text,events):
    mentions=list(AT_TIME.finditer(text))
    if not mentions:
        return None,None,None
    if len(mentions)>1:
        return None,None,"原文涉及多个时间，请逐条核对生效范围。"
    match=mentions[0]
    phrase=match[1].strip(" 「」《》“”")
    exact=[n for n,e in events.items() if e["title"]==phrase]
    options=exact or [n for n,e in events.items() if len(phrase)>=2 and phrase in e["title"]]
    if len(options)==1:
        return options[0],match,None
    return None,None,("多个事件匹配" if options else "没有匹配的事件")+"「"+phrase+"」，请核对生效时间。"


def prepare(conn,source,events):
    raw=source["original_text"].strip()
    section=source["section"]
    names=references(conn,source["project_id"],raw)
    node,match,note=event_reference(raw,events)
    clean=raw
    if section!="正文":
        if match:
            clean=(raw[:match.start()]+raw[match.end():]).strip(" ，,")
        clean=COMMAND.sub("",clean).strip(" ，,。")
    if not clean:
        clean=raw
    subject=next(iter(names)) if len(names)==1 else None
    if subject and section!="正文" and len(names[subject])==1 and clean.lower().startswith(subject.lower()):
        section=next(iter(names[subject]))
    return clean,section,names,node,note


# When the author names both parties and confirms receipt, a completed
# handover has exactly one new holder. Never cross-join the mentioned names.
RECEIPT = re.compile(
    r"(?:同时[，,]?\s*)?([^，,。\n]{1,200}?)(?:把|将)([^，,。\n]{1,200}?)(?:交给|转交给|移交给)(?:了)?"
    r"([^，,。\n]{1,200})[，,]\s*\3(?:已|已经)(?:收下|接过|签收)(?:了)?"
)


def completed_holders(text,names):
    if UNSURE.search(text):
        return None
    holders={}
    for clause in re.split(r"[。；;\n]+",text.strip("。；;\n ")):
        match=RECEIPT.fullmatch(clause.strip())
        if not match:
            return None
        sender,subject,recipient=match.groups()
        if (sender==recipient or subject in holders or names.get(subject)!={"世界观"}
                or any(names.get(person)!={"人物"} for person in (sender,recipient))):
            return None
        holders[subject]=recipient
    return holders


def normalize(items,text,section,names,note):
    if section=="世界观":
        holders=completed_holders(text,names)
        if holders:
            return [ExtractedSetting(subject=obj,attribute="持有人",value=who,clarification=note)
                    for obj,who in holders.items()]

    if section=="正文":
        if note:
            for item in items:
                item.clarification=note
        return items
    subject=next(iter(names)) if len(names)==1 else None
    simple=subject and text.lower().startswith(subject.lower()) and not re.search(r"[，,。；;\n！？]",text)
    detail=text[len(subject):].strip(" ：:") if simple else ""
    uncertain=UNSURE.search(text)
    results=[]
    seen=set()
    for item in items:
        if item.attribute in FRAGMENTS and item.attribute not in text:
            continue
        if simple and (not item.subject or item.subject not in text or subject.startswith(item.subject)):
            item.subject=subject
        if item.subject and item.subject.lower() not in text.lower():
            item.clarification="请核对原文中的主体。"
        if item.value and item.value not in text:
            item.value=None
            item.clarification="请核对取值，模型改写了原文。"
        if item.subject and item.value and not item.attribute and section=="人物":
            item.attribute="未分类"
        clauses = [x for x in re.split(r"[。！？；]",text) if item.value and item.value in x]
        if any(UNSURE.search(x) for x in clauses) if clauses else uncertain:
            item.clarification="原文可能包含假设、否定或转述，请确认事实。"
        if note:
            item.clarification=note
        key=(item.subject,item.attribute,item.value)
        if key not in seen:
            results.append(item)
            seen.add(key)
    # Keep the author's exact words if the model lost the subject, value or qualifiers.
    if detail and len(detail)<=2000 and not uncertain and not re.search(r"和|以及|同时|并且|、|又",detail):
        valid=[r for r in results if r.subject==subject and r.value and r.value in detail and r.attribute]
        if not valid or (len(valid)==1 and (valid[0].attribute==valid[0].value or
                (valid[0].attribute=="未分类" and note is None and len(detail)<=30))):
            try:
                category=classify(subject,detail)
            except HTTPException:
                category="未分类"
            if category in FRAGMENTS or category==detail:
                category="未分类"
            results=[ExtractedSetting(subject=subject,attribute=category,value=detail,
                clarification=note or ("请核对未能拆分的原文。" if not valid and category=="未分类" else None))]
        elif len(valid)==1:
            item=valid[0]
            if detail.endswith(item.value) and item.attribute not in detail and len(detail)>len(item.value) and not re.search(r"是|为|变成|改成|变为|成为|：|:",detail):
                item.value=detail
            if item.attribute=="未分类" and section=="人物":
                item.value=detail
            results=valid
    if simple and section=="人物" and len(results)==1 and 0<len(detail)<=40:
        item=results[0]
        if not item.clarification and item.attribute in {"身体状态","心理状态","精神状态","性格","智力","健康状态","情绪"} and item.attribute not in text:
            try:
                if not is_literal(detail):
                    item.attribute="未分类"
                    item.value=detail
            except HTTPException:
                item.clarification="无法确认描述含义，请核对。"
    if not results:
        results=[ExtractedSetting(subject=subject,clarification=note or "未提取到明确事实，请修正候选。")]
    return results

def extraction_parts(conn,source,events):
    raw=source["original_text"]
    if source["section"]!="正文" and len(AT_TIME.findall(raw))>1 and not UNSURE.search(raw):
        parts=[s.strip() for s in re.split(r"[，,；;。\n]",raw) if s.strip()]
        if 1<len(parts)<=6:
            plans=[prepare(conn,{**source,"original_text":s},events) for s in parts]
            if all(len(names)==1 and node and not note for _,_,names,node,note in plans):
                return plans
    return [prepare(conn,source,events)]
