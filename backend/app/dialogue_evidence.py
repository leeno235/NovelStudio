"""v1 plan/execution pairs. Application operations and IDs stay outside the model protocol."""
from collections import defaultdict

from .review import fingerprint


def quote(text,occurrence=1):
    return dict(text=text,occurrence=occurrence)


def extractions(sources,items):
    """Segment by author source. Never fabricate a cross-message quotation.

    A value spans only literal text. Additional qualifications are represented
    by their own preserved spans, linked by the application unit ID.
    """
    groups=defaultdict(list)
    for item in items:
        for ref in item["source_refs"]:
            groups[ref["source_ref"]].append((item,ref))
    batches=[]
    for source_ref in sources:
        units=groups[source_ref]
        source=sources[source_ref]
        records=[]
        seen=set()
        for row,ref in units:
            evidence=ref["text"]
            if source.count(evidence)<ref["occurrence"]:
                raise ValueError("原文证据无法定位")
            subject=row["subject"]
            value=row["value"].split("（")[0]
            key=(row["unit_id"],ref["text"],ref["occurrence"])
            if key in seen:
                continue
            seen.add(key)
            if subject not in source:
                # No standalone subject in a pronoun-only answer. The claim
                # references this answer separately from the original unit.
                continue
            if row.get("qualifier") and row["qualifier"] in evidence:
                strategy="preserve"
            elif value and value in evidence:
                strategy="extract"
            else:
                strategy="quote"
            if strategy!="extract":
                value=evidence
            # The original evidence remains on the application item. Use a
            # literal subspan for extraction, including for parallel values.
            for k in range(0,len(value),2000):
                span=value[k:k+2000]
                if not span.strip():
                    continue
                index=-1
                for _ in range(ref["occurrence"]):
                    index=source.find(evidence,index+1)
                start=index+evidence.index(value)+k
                occ=1+sum(source.startswith(span,i) for i in range(start))
                q=quote(span,occ)
                uid="u"+fingerprint([key,k])[:24]
                guards=[dict(kind="限定",evidence=q)] if strategy=="preserve" else []
                signature=(start,span,subject,row["section"],row["attribute"])
                if signature in seen:
                    continue
                seen.add(signature)
                unit=dict(id=uid,evidence=q,strategy=strategy,section=row["section"],
                    subject=quote(subject),attribute=row["attribute"],effective_hint=None,guards=guards,
                    reason="关联作者原文" if strategy=="quote" else None)
                result=dict(unit_id=uid,status="ready",value=q,reason=None)
                records.append((row["unit_id"],unit,result,start,start+len(span)))
        for start in range(0,max(1,len(records)),14):
            part=records[start:start+14]
            # Cover residual text without treating it as another assertion.
            # 14 literal spans leave room for at most 15 gaps in a v1 batch.
            cursor=0
            for a,b in sorted([(a,b) for *_,a,b in part]+[(len(source),len(source))]):
                if cursor<a and source[cursor:a].strip(" ，。；、：！？,.!?;:\n\r\t"):
                    gap=source[cursor:a]
                    occ=1+sum(source.startswith(gap,i) for i in range(cursor))
                    uid="g"+str(cursor)
                    reason="非本批独立取值，保留在作者原文中供核对"
                    part.append((None,dict(id=uid,evidence=quote(gap,occ),strategy="ignore",section=None,
                        subject=None,attribute=None,guards=[],effective_hint=None,reason=reason),
                        dict(unit_id=uid,status="skipped",value=None,reason=reason),cursor,a))
                cursor=max(cursor,b)
            if not part:
                continue
            common=dict(version="1.0",plan_id="p"+fingerprint(part)[:24],source_ref=source_ref)
            batches.append(dict(plan=dict(**common,units=[u for _,u,_,_,_ in part]),
                                execution=dict(**common,results=[r for _,_,r,_,_ in part]),
                                links={u["id"]:key for key,u,_,_,_ in part if key}))
    return batches


def reply_sources(known, aliases, cited_rows):
    """Resolve an exact, unique fact within the current model input only."""
    if not cited_rows:
        return []
    matches={}
    for row in known:
        key=(aliases[row["entity_id"]],row["attribute"],row["value"])
        matches[key]=None if key in matches else row
    result=[]
    for key in dict.fromkeys(map(tuple,cited_rows)):
        row=matches.get(key)
        if row is not None:
            result.append(f"[{row['section']} 命题#{row['id']} v{row['version']} {row['period']}] "
                          f"{row['subject']} · {row['attribute']} = {row['value']}")
    return result


def query_batches(body,source_ref,scope_ref,known):
    """Only rows returned by the server's time and permission filters are eligible."""
    pages=[]
    for offset in range(0,max(len(known),1),50):
        rows=known[offset:offset+50]
        common=dict(version="1.0",plan_id="p"+fingerprint([source_ref,offset])[:24],
                    request_ref=source_ref,scope_ref="v"+scope_ref[:40])
        unit=dict(id="q1",intent="review" if body.mode=="审查" else "search",
                  question=body.text.strip()[:200],subject=None,attribute=None,counterpart=None,
                  terms=[],time_hints=[],view="global" if body.focus_event is None else "current",space="formal")
        hits=[dict(evidence_ref="s"+str(r["id"])+"v"+str(r["version"]),subject_ref="e"+str(r["entity_id"]),
                   attribute=r["attribute"],counterpart_ref=None,position_ref="t"+fingerprint(body.focus_event)[:16],
                   space="formal",role="direct",excerpt=r["value"]) for r in rows]
        result=dict(unit_id="q1",status="matched" if hits else "empty",hits=hits,
                    reason=None if hits else "当前范围尚无正式命题")
        pages.append(dict(plan=dict(**common,units=[unit]),execution=dict(**common,results=[result])))
    return pages
