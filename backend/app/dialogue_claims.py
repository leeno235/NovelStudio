"""Ground the model's proposal, resolve identities and compare authorized claims."""
from collections import defaultdict
import re

from fastapi import HTTPException

from . import settings, story_plan, storylines
from .review import fingerprint
from .story_time import covers, describe, effective, graph, timed_facts, time_filter, trace


def canonical(conn,pid,focus):
    labels=time_filter(conn,pid,focus)
    sections=dict(conn.execute("SELECT id,section FROM entities WHERE project_id=?",(pid,)))
    return [dict(r,section=sections[r["entity_id"]],period=labels[r["id"]])
            for r in timed_facts(conn,pid) if r["id"] in labels]


def locate(sources,word,occurrence=1):
    if word:
        for ref,text in reversed(list(sources.items())):
            if text.count(word)>=occurrence:
                return dict(source_ref=ref,text=word,occurrence=occurrence)
    raise ValueError(f"找不到「{word}」的作者原文，请补充依据。")


def identify(row):
    return fingerprint({k:row.get(k) for k in (
        "section","subject","attribute","value","operation","start","end","line",
        "giver","identity","previous","qualifier","separate","entity_id")})[:18]


def item(entry,refs,**fields):
    row=dict(entry.model_dump(),source_refs=refs,operation="add",before=[],depends_on=[],
             status="ready",group_id="",visibility=entry.line or "仅作者")
    row.update(fields)
    row["id"]="i"+identify(row)
    if row.get("separate"):
        row["id"]+=fingerprint(refs)[:8]
    row["unit_id"]="u"+row["id"][1:]
    row["entity_ref"]=row.get("entity_id") or fingerprint([row["section"],row["subject"],row.get("identity")])[:16]
    row["range"]=("仅 "+row["start"] if row["start"] and row["start"]==row["end"] else
                  (row["start"]+" 起" if row["start"] else "全局")+(" 至 "+row["end"]+" 前" if row["end"] else ""))
    return row


def point_holdings(proposal,text,source_ref,state,known):
    """An observation at a named event is neither initial possession nor a transfer."""
    people={p["name"] for p in state["people"]} | {p for path in proposal.lines for p in path.people}
    titles=[e["title"] for e in state["events"]]+[e for path in proposal.lines for e in path.events]
    result=[]
    for clause in re.split("[，。；！？,;]",text):
        if any(clause in quote for quote in proposal.rule_quotes()):
            continue
        matches=[title for title in titles if clause.startswith(title+"时")]
        if len(matches)!=1 or text.count(clause)!=1:
            continue
        title=matches[0]
        match=re.fullmatch(
            r"(?P<report>(?:另有|有)?(?:一份)?(?:口供称|证词称|传闻称|据说))?"
            r"(?P<thing>[^由在]{1,100}?)(?:由(?P<owner>.+?)持有|在(?P<hand>.+?)手里)",
            clause[len(title)+1:])
        if not match:
            continue
        thing=match["thing"]
        person=match["owner"] or match["hand"]
        testimony=bool(match["report"])
        if person not in people or thing==person or (not testimony and re.search("口供|传闻|据说|如果|假设|并非|并不",clause)):
            continue
        paths=[p.name for p in proposal.lines if person in p.people and title in p.events]
        if not paths and not any(e["title"]==title for e in state["events"]):
            continue
        entity_ids={r["entity_id"] for r in known if r["subject"]==thing and r["section"]=="世界观"}
        if len(entity_ids)>1:
            continue
        if any(t.item==thing for t in proposal.transfers):
            if not re.search("没有(?:发生)?交接|未(?:发生)?交接",text):
                continue
            proposal.transfers=[t for t in proposal.transfers if t.item!=thing]
        # Drop only the model's redundant encodings of this exact observation.
        proposal.holdings=[h for h in proposal.holdings if not (thing in h.item and h.person==person)]
        proposal.facts=[f for f in proposal.facts if not (
            (thing in f.evidence or thing in f.subject or thing in f.value)
            and (person in f.evidence or person in f.subject or person in f.value)
            and (f.evidence in clause or clause in f.evidence or f.start==title))]
        entry=story_plan.Entry(section="世界观",subject=thing,
            attribute="持有说法" if testimony else "持有人",value=clause if testimony else person,
            start=title,end=title,entity_id=next(iter(entity_ids),None),evidence=clause,
            line=paths[0] if len(paths)==1 and not testimony else None)
        result.append(item(entry,[locate({source_ref:text},clause)]))
    return result


def structure(proposal,text,source_ref,state):
    existing={l["name"] for l in state["storylines"]}
    titles={e["title"] for e in state["events"]}
    # A path composed exclusively of known locations is a time reference.
    lines=[p for p in proposal.lines if p.name not in existing or any(e not in titles for e in p.events)]
    if not any([lines,proposal.relations,proposal.holdings,proposal.transfers]):
        return [],[]
    draft=story_plan.Draft(lines=lines,relations=proposal.relations,
                           holdings=proposal.holdings,transfers=proposal.transfers)
    # Reuse a literal endpoint only when it is the unique common anchor
    # for these participants. Do not infer the event from its title.
    for relation in draft.relations:
        if relation.until or "直到" not in text:
            continue
        earlier,later=text.split("直到",1)
        paths=[set(p.events) for p in draft.lines if {relation.a,relation.b}.intersection(p.people)]
        if len(paths)==2 and relation.value in earlier:
            choices=[e for e in set.intersection(*paths) if e in later.split("，",1)[0]]
            if len(choices)==1:
                relation.until=choices[0]
    entries=story_plan.plan_entries(proposal.statement_source(text),draft,state)
    paths=[p.model_dump() for p in draft.lines]
    refs=[dict(source_ref=source_ref,text=text,occurrence=1)]
    rows=[]
    for path in paths:
        if path["name"] not in {line["name"] for line in state["storylines"]}:
            e=story_plan.Entry(section="剧情",subject=path["name"],attribute="结构起点",value=path["events"][0])
            rows.append(item(e,refs,operation="line"))
    for e in entries:
        group=""
        if e.giver:
            group="交接 · "+e.start
        elif e.attribute.endswith("的关系"):
            group="关系 · "+e.value
        rows.append(item(e,refs,group_id=group,operation="handover" if e.giver else "add"))
    return rows,paths


def link_periods(conn,pid,items,state):
    """A new segment following a proposed closure must not be applied alone."""
    events={e["title"]:e["id"] for e in state["events"]}
    def key(r):
        return (r["entity_ref"],r["attribute"],r["value"])
    ends=defaultdict(list)
    for row in items:
        if row["operation"]=="end" and row["start"] in events:
            ends[key(row)].append(row)
    if not ends:
        return
    _,edges=graph(conn,pid)
    for row in items:
        if (row["operation"]!="add" or row.get("separate") or row["start"] not in events
                or len(ends[key(row)])!=1):
            continue
        old=ends[key(row)][0]
        a,b=events[old["start"]],events[row["start"]]
        if a==b or b not in trace(edges,a):
            continue
        row["requires_end"]=old["id"]
        if row["attribute"]=="持有人" and old["line"] and not row["line"]:
            access=storylines.access_at(conn,pid,b)
            sid=old["before"][0]["id"]
            if any(b in access.members[access.holders.get(sid),line] for line in access.grants[sid] & access.at(b)):
                row["visibility"]=row["line"]=old["line"]
                row["id"]="i"+identify(row)
                row["unit_id"]="u"+row["id"][1:]


def dependencies(rows,paths):
    nodes={r["subject"]:r["id"] for r in rows if r["node"]}
    starts={r["value"]:r["id"] for r in rows if r["operation"]=="line"}
    members={r["subject"]:r["id"] for r in rows if r["section"]=="人物" and r["attribute"]=="所属故事线"}
    holders={(r["subject"],r["value"]):r["id"] for r in rows if r["attribute"]=="持有人"
             and r["operation"] in ("add","coexist")}
    ids={r["id"] for r in rows}
    by_event={**nodes,**starts}
    for row in rows:
        if row["attribute"]=="持有人" and row["operation"] in ("add","coexist") and not row["end"]:
            transfers=[r for r in rows if r["subject"]==row["subject"] and r["giver"]==row["value"]]
            row["range"]=(row["start"]+" 起" if row["start"] else "全局")+(
                " · 若同时采纳交接则至 "+transfers[0]["start"]+" 前" if len(transfers)==1 else "")
        deps=set()
        if row.get("requires_end") in ids:
            deps.add(row["requires_end"])
        if row["node"]:
            for p in paths:
                if row["subject"] in p["events"]:
                    idx=p["events"].index(row["subject"])
                    if idx:
                        deps.add(by_event.get(p["events"][idx-1]))
        else:
            for key in ("start","end"):
                deps.add(by_event.get(row[key]))
        if row["attribute"]=="持有人":
            deps.add(members.get(row["value"]))
            if row["giver"]:
                deps.add(holders.get((row["subject"],row["giver"])))
        row["depends_on"]=sorted(deps-{None,row["id"]})


DIRECTED={"transition","end","override","correct","retract","merge","add_source"}
INTENT={
    "correct":"改正|修正|纠正|写错|更正|误写|原来写|改稿",
    "override":"临时|替代|代班|代替|顶替|仅在|取代",
    "retract":"删|撤销|撤回|移除|误录作废",
    "merge":"合并|合为|并成|整合成",
}


def previous_line(conn,pid,rows,person,event):
    """A new segment can propose the same grant only for an already authorized pair."""
    if not event:
        return None
    prior = [r for r in rows if r["value"]==person and r["end_event"] is not None]
    if not prior:
        return None
    nodes,edges = graph(conn,pid)
    access = storylines.access_at(conn,pid,event)
    eligible = set()
    for old in prior:
        sid = old["id"]
        holder = access.holders.get(sid)
        if not holder or event not in covers(old["end_event"],None,nodes,edges):
            continue
        for line in access.grants[sid] & access.at(event):
            if event in access.members[holder,line]:
                eligible.add(line)
    if len(eligible)>1:
        raise ValueError("请明确新记录适用于哪条线。")
    return next(iter(eligible),None)


def resolve(conn,pid,f,sources,known,state,paths,*,shared_quote=False):
    refs=[]
    def cite(word,occurrence=1):
        ref=locate(sources,word,occurrence)
        if ref not in refs:
            refs.append(ref)
    cite(f.evidence,f.occurrence)
    latest=list(sources.values())[-1]
    if f.section=="人物" and f.attribute in ("兼任","兼职","职业变更","职业变化","兼任职业"):
        f.attribute="职业"
    if f.attribute=="职业" and f.subject in latest and f.value in latest:
        # An explicit relinquishment and accession cannot be reduced to an addition.
        if re.search(r"(?:弃[^，。；]{1,8}从|辞去.+改任|不再担任.+改任|辞职.+转行|转职为)",latest):
            f.operation="transition"
        elif re.search(r"兼任|兼职|继续担任",latest) and f.operation=="add":
            f.operation="coexist"
    if f.qualifier in ("始终","一直","一贯","全局生效","自始至终") and re.search("一直|始终|一贯|全局",latest):
        f.qualifier=""
    # Keep dates in the time binding only. A resolved reference is not a
    # second condition on the value, even when the model repeated the old text.
    temporal=re.fullmatch(r"(?:自|从)([^，。；！？]{1,70}?)起(?:，(.+))?",f.qualifier)
    if temporal and temporal[0] in f.evidence and (
            not temporal[2] or temporal[2] in (f.subject+f.value,f.value)):
        f.start=f.start or temporal[1]
        f.qualifier=""
    if f.qualifier and f.value in f.qualifier and f.qualifier in f.evidence:
        f.value=f.qualifier
        f.qualifier=""
    if f.qualifier and f.qualifier+f.value in f.evidence:
        f.value=f.qualifier+f.value
        f.qualifier=""
    if f.attribute=="持有人" and re.search("口供|据称|据说|传闻|声称",latest) and not f.qualifier:
        f.qualifier=re.search("口供|据称|据说|传闻|声称",latest)[0]
    if f.section=="人物" and any(meaning in f.evidence and f.value in f.evidence
              for meaning in ("掩护身份","伪装身份","假身份","对外身份")):
        f.attribute=next(k for k in ("掩护身份","伪装身份","假身份","对外身份") if k in f.evidence)
        f.operation="add"
        f.previous=[]
        if f.qualifier==f.attribute:
            f.qualifier=""
    if f.qualifier:
        # Ignore redundant scope annotations or explanatory prose after a verified time phrase.
        for mark in ("全局",f"从{f.start}起",f"自{f.start}起",f"{f.start}起"):
            if f.qualifier==mark:
                f.qualifier=""
            elif f.qualifier.startswith(mark):
                tail=f.qualifier[len(mark):].lstrip("，；、 ,;")
                if tail.startswith(("原文未","未明确","未说明","与既有")):
                    f.qualifier=""
                elif tail:
                    f.qualifier=tail
    if f.identity==f.subject:
        f.identity=""
    if (f.attribute=="职业" and any(r["subject"]==f.subject and r["attr"]=="职业"
            and r["value"]!=f.value for r in known) and f.operation in ("coexist","add","transition")
            and not re.search(r"兼|同时|依然|仍|还在|两个都|并存|保留|转职|改行|弃|不再|改为|从此|代班",list(sources.values())[-1])):
        old="、".join(r["value"] for r in known if r["subject"]==f.subject and r["attr"]=="职业")
        raise ValueError(f"{f.subject}原职业是{old}。{f.value}是兼任、转职，还是另一层身份？")
    # The quote is immutable. A proposed title or gloss is an interpretation,
    # never a fabricated source span. All other guards still run below.
    review_fields=[]
    can_review=(f.operation in ("add","coexist") and not f.previous and not f.identity
                and f.attribute not in ("持有人","所属故事线","结构起点"))
    for label,word in (("主体",f.subject),("取值",f.value),("限定",f.qualifier),("身份",f.identity)):
        if not word or word in f.evidence:
            continue
        found=any(word in text for text in sources.values())
        if can_review and (label=="取值" or label=="主体" and f.section=="剧情" and not found):
            if found and len(sources)>1:
                cite(word)
            review_fields.append(label)
            continue
        if label=="取值" and len(sources)==1:
            raise ValueError(f"请提供包含「{word}」的连续原文。")
        cite(word)
        if can_review and label=="主体" and shared_quote:
            review_fields.append("主体指代")
    cited_source=sources[refs[0]["source_ref"]]
    span=cited_source.split(f.evidence,f.occurrence)
    preceding=f.evidence.join(span[:f.occurrence])
    clause=re.split("[，,。；！？]",preceding)[-1]+f.evidence
    if re.search(r"^(?:假如|假设|如果|要是|倘若)",clause.strip()):
        raise ValueError(f"「{f.value}」暂按假设讨论，是否确认为设定？")
    op=f.operation
    if op in ("end","transition"):
        # Use the proposed operation and its cited arguments, never a list of
        # verbs for one kind of event. Refuse negation and hypothetical edits.
        tail=re.split("[，,。；！？]",span[-1],maxsplit=1)[0]
        if re.search(r"(?:不要|并非|并未|没有|从未|不用|禁止|请勿|不能|假设|如果|假如|是否|[?？])",clause+tail):
            raise ValueError(f"请确认「{f.subject} · {f.attribute}」是否确实发生变化。")
        if len(f.previous)>1 or (op=="end" and f.previous and f.previous!=[f.value]):
            raise ValueError(f"请明确「{f.subject} · {f.attribute}」要结束的原值。")
    if op in INTENT and (not re.search(INTENT[op],list(sources.values())[-1])
            or re.search(r"(?:不要|并非|没有|不能|不用|别)(?:再)?(?:"+INTENT[op]+")",list(sources.values())[-1])):
        raise ValueError(f"请明确要对「{f.subject} · {f.attribute}」做哪种变更。")
    def event(title):
        if not title:
            return None
        cite(title)
        count=sum(e["title"]==title for e in state["events"])
        if count!=1 and (count or not any(title in p["events"] for p in paths)):
            raise ValueError(f"无法唯一定位「{title}」，请告诉我应引用哪个已有事件。")
        return title
    # A short answer may change the field but leave an explicit bound in its
    # original sentence. Only inherit an unambiguous, quoted event title.
    sentences=[s for source in sources.values() for s in re.split("[。！？；;\\n]",source)
               if f.subject in s and f.value in s]
    if review_fields:
        # A title or gloss need not occur in the sentence. Do not let that
        # hide a time restriction on the cited occurrence.
        boundary=r"[。！？；;\n]"
        surrounding=(re.split(boundary,preceding)[-1]+f.evidence+
                     re.split(boundary,span[-1],maxsplit=1)[0])
        if surrounding not in sentences:
            sentences.append(surrounding)
    titles=[e["title"] for e in state["events"]]+[t for p in paths for t in p["events"]]
    if len(sources)>1 and not f.start and not f.end and not re.search("全局|一直|从未",f.evidence):
        hints={t for t in titles for sentence in sentences
               if sentence not in list(sources.values())[-1] and re.search(r"(?:从|自)"+re.escape(t)+r"(?:开始|起|时起)",sentence)
               and "全局" not in sentence}
        if len(hints)>1:
            raise ValueError(f"「{f.subject} · {f.value}」提到了多个起点，应从哪个事件生效？")
        if hints:
            f.start=hints.pop()
    # A later clarification must not grant its new subject the date of
    # an unrelated proposition just because both appear in the same request.
    if f.start and len(sources)>1:
        last=list(sources.values())[-1]
        if f.start not in last and f.subject in last and f.value in last and not any(
                f.start in sentence for sentence in sentences):
            f.start=f.end=None
    # Never widen an explicitly bounded statement if the model dropped the
    # reference. A correction may identify a single existing event by name.
    hints=set()
    for sentence in sentences:
        hints.update(re.findall(r"(?:自|从)([^，。；！？]{1,70}?)起",sentence))
    if hints and not f.end and "全局" not in f.evidence:
        if len(hints)==1:
            hint=next(iter(hints))
            corrected=[t for t in titles if t in latest and re.search("指的是|说的是|我指|就是|改到",latest)]
            if hint not in titles and len(corrected)==1 and len(sources)>1 and hint not in latest:
                f.start=corrected[0]
            elif not f.start or hint not in titles:
                f.start=hint
        elif not f.start:
            raise ValueError(f"请明确「{f.value}」的生效起点。")
    start,end=event(f.start),event(f.end)
    if op in ("transition","override","end") and not start:
        raise ValueError(f"「{f.subject} · {f.attribute}」从哪个事件开始变化？")
    if op=="override" and not end:
        raise ValueError("临时替代到哪个事件结束？")
    if not start and end:
        raise ValueError(f"请明确「{f.subject}」的生效起点。")
    options=settings.options_for(conn,pid,f.subject,f.section)
    if f.identity and options:
        ids={r["entity_id"] for r in known if r["value"]==f.identity}
        options=[o for o in options if o["id"] in ids]
        if not options:
            raise ValueError(f"请核对「{f.subject}」的身份。")
    if len(options)>1:
        raise ValueError(f"「{f.subject}」有多个同名档案，具体指哪一位？")
    entity=options[0]["id"] if options else None
    old=[r for r in known if r["entity_id"]==entity and r["attr"]==f.attribute.lower()]
    event_ids={e["title"]:e["id"] for e in state["events"]}
    a,b=event_ids.get(start),event_ids.get(end)
    if start in event_ids and (not end or end in event_ids):
        covers(a,b,*graph(conn,pid))
    if f.start:
        for source_ref,source in sources.items():
            for sentence in sentences:
                if sentence in source and f.start in sentence:
                    span=dict(source_ref=source_ref,text=sentence,occurrence=1)
                    if span not in refs:
                        refs.append(span)
    value=f.value
    if f.qualifier and f.qualifier not in value:
        value+=f"（{f.qualifier}）"
    # Holder identity must remain an exact name. Testimony is a separate assertion.
    attr=f.attribute
    if attr=="持有人" and f.qualifier:
        attr="持有说法"
        old=[r for r in known if r["entity_id"]==entity and r["attribute"]==attr]
    if attr=="持有人" and len(settings.options_for(conn,pid,f.value,"人物"))>1:
        raise ValueError(f"「{f.value}」有多位同名人物，请说明「{f.subject}」归属。")
    if attr=="所属故事线":
        raise ValueError("人物归属需要明确线路，请补充线名。")
    matches=[r for r in old if r["value"]==value and (not start or a) and (not end or b)
             and (r["start_event"],r["end_event"])==(a,b)]
    if matches:
        matches=[r for r in settings.annotate_settings(conn,pid,[dict(m) for m in matches])
                 if r["visibility"]=="pending" and not r["holder_id"]]
    if op in ("add","coexist") and len(matches)==1 and not f.separate:
        op="add_source"
    if review_fields and op not in ("add","coexist"):
        raise ValueError("归纳内容不能直接改动已有命题或追加出处，请提供能核对的原文。")
    targets=[]
    line_id=None
    if op in DIRECTED:
        previous = [value] if op=="end" else f.previous
        targets=matches if op=="add_source" else [r for r in old if not previous or r["value"] in previous]
        if op in ("transition","end") and a:
            active=effective(old,*graph(conn,pid),{a})[a]
            targets=[r for r in targets if r["id"] in active and r["start_event"]!=a]
        if (op=="merge" and (len(targets)<2 or len(targets)!=len(set(f.previous)))) or (
                op!="merge" and len(targets)!=1):
            raise ValueError(f"请明确「{f.subject} · {attr}」涉及哪条旧记录。")
        if op=="retract" and targets[0]["value"]!=value:
            raise ValueError(f"请核对「{f.subject} · {attr}」要撤销的原值。")
        if attr=="持有人" and op=="end":
            line_id=storylines.check_holding_end(conn,pid,targets[0]["id"],a)
        elif attr=="持有人" and op!="add_source":
            raise ValueError("请分别明确要结束的持有或有双方依据的关系变更。")
        if op in ("correct","retract","merge","add_source"):
            events={v:k for k,v in event_ids.items()}
            r=targets[0]
            start,end=events.get(r["start_event"]),events.get(r["end_event"])
    elif attr=="持有人" and op=="add":
        line_id=previous_line(conn,pid,old,value,a)
    line=next((l["name"] for l in state["storylines"] if l["id"]==line_id),None)
    if len(sources)>1 and refs and all(r["source_ref"]!=list(sources)[-1] for r in refs):
        # A short answer can disambiguate an old quotation, not supply an invented value.
        cite(list(sources.values())[-1])
    if entity and f.identity:
        f.identity=""
    entry=story_plan.Entry(section=f.section,subject=f.subject,attribute=attr,value=value,
             start=start,end=end,line=line,evidence=f.evidence,independent=True,entity_id=entity,
             group_ref=f.identity and fingerprint([f.section,f.subject,f.identity]) or "",separate=f.separate)
    row=item(entry,refs,operation=op,identity=f.identity,qualifier=f.qualifier,
                previous=f.previous,before=targets,target_ref=[(r["id"],r["version"]) for r in targets],
                group_id=f"{f.subject} · {attr} · {start}" if op=="transition" else "")
    if review_fields:
        row.update(status="review",review_fields=review_fields)
        # Keep neighboring text distinct from evidence. This helps the author
        # check a title when the quoted clause only mentions the targets.
        row["review_context"]=cited_source[max(0,len(preceding)-160):len(preceding)+len(f.evidence)+160]
        row["id"]+=fingerprint(refs)[:8]
        row["unit_id"]="u"+row["id"][1:]
    if op=="end":
        origin=targets[0]["start_event"]
        row["range"]=(describe(origin)+" 起" if origin else "全局")+" 至 "+start+" 前"
    return row


def compare_claims(conn,pid,rows,known,state):
    nodes,edges=graph(conn,pid)
    events={e["title"]:e["id"] for e in state["events"]}
    warnings=[]
    seen=defaultdict(list)
    for row in rows:
        if row["status"] not in ("ready","review") or row["node"] or row["operation"] in ("line","rule"):
            continue
        attr=row["attribute"]
        key=(row["section"],row["subject"],attr,row.get("identity"))
        previous=seen[key]
        seen[key].append(row)
        start,end=events.get(row["start"]),events.get(row["end"])
        active=covers(start,end,nodes,edges) if (not row["start"] or start) and (not row["end"] or end) else set()
        old=[r for r in known if r["entity_id"]==row["entity_id"] and r["attr"]==attr.lower()
             and (not nodes or active & covers(r["start_event"],r["end_event"],nodes,edges))]
        if (old or previous[:-1]) and row["operation"] in {"add","coexist","add_source"}:
            msg="已有相同记录，将增加出处" if row["operation"]=="add_source" else "同一属性有多条记录，采纳后并存"
            warnings.append(dict(item_ids=[row["id"]]+[other["id"] for other in previous[:-1]],
                message=f"{row['subject']} · {attr} · {msg}",evidence_refs=[
                f"命题 #{r['id']} v{r['version']} · {r['value']} · {r['period']} · 原文 #{r['input_id']}" for r in old]))
        if start and row["section"]=="世界观":
            later=trace(edges,start)-{start}
            if later:
                warnings.append(dict(item_ids=[row["id"]],message=row["subject"]+" · 请核对生效范围内的后续剧情",
                    evidence_refs=[f"#{start} {row['start']} 早于 #{n} {nodes[n]['title']}" for n in sorted(later & active)]))
    return warnings
