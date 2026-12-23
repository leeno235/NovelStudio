"""DeepSeek proposes names and evidence. Only a reviewed, project-bound plan can commit."""
import hmac
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import settings, timeline, timeline_plan
from .credentials import check_origin
from .database import get_connection, get_current_time
from .review import reference, revision
from .story_time import Position

router = APIRouter(prefix="/api/projects/{project_id}/story-plan")

INSTRUCTION = """
对作者主动设定、提供确定剧情、建线、添加节点、给人物物件等写入请求，选 task="编排"，
即使只有一个板块也逐项拆分。查询已有资料、讨论、假设、否定指令、试写不要编排。
编排时另给 draft 对象，以下为字段说明，数组没有内容用 []，仅按本次原文给出，不沿用上文事实。
{"lines":[{"name":"原文线名","people":["本线人名"],"events":["按顺序排列的事件原文短语"]}],
"facts":[{"section":"人物或世界观或剧情","subject":"实体名","attribute":"属性","value":"原文取值","evidence":"包含该事实的连续原文"}],
"relations":[{"a":"人名","b":"人名","value":"原文关系短语","until":"终止事件或null"}],
"holdings":[{"item":"物件名","person":"最初持有人的姓名"}],
"transfers":[{"item":"物件名","giver":"交出者","receiver":"接收者","event":"事件名","items":["此次一起变更的全部物件名"]}]}
1. 线名、人名、物件名、事件、取值必须是本次输入连续原文的逐字摘录，保留同音异字。不要输出 ID。
2. 只为明确的故事线编排路径。仅列真实事件，不把领有初始物件写成事件，程序将为新线补起点。
发生在同一时点的事实共用一个原文事件标题，在所涉路径各列一次。后续行动仍按各自路径排列。
标题保留人物、对象、结果的原句，不能推断未说明的动作。
如果是追加路径，第一项写明确提到的原节点。无线路时可只列 facts、relations、holdings。
3. facts 仅列其他独立事实。人物属性归人物，物件、地点、组织、规则归世界观，独立情节归剧情。
主体用实际名称，禁止用人物、剧情、物品等类别当名称。只有人物或物件时也能按类别分别拆，不强造线路。
4. 归属线路、事件、人物关系、持有人、交接不在 facts 重复。双人关系在 relations 中列一次，until 指明确截止点。
5. 有交出和接收双方才列 transfers。先确定同一事件一起变化的全部物件 items，再逐件列明原持有人和接收者。
同组每条都带相同的完整 items。单向只变一件时 items 只列这一件。不能补出作者没有陈述的变更。
无把握时返回 task="澄清"，focus 中只问一个具体问题。编排时仍返回 section、terms、focus、overview。
"""


class Data(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Name = Annotated[str, StringConstraints(min_length=1, max_length=180)]
Category = Literal["人物", "世界观", "剧情"]


class Path(Data):
    name: str = Field(min_length=1, max_length=80)
    people: list[Name] = Field(default_factory=list, max_length=20)
    events: list[Name] = Field(default_factory=list, max_length=38)


class Fact(Data):
    section: Category
    subject: Name
    attribute: Name
    value: str = Field(min_length=1, max_length=2000)
    evidence: str = Field(min_length=1, max_length=4000)


class Relation(Data):
    a: Name
    b: Name
    value: Name
    until: Name | None = None


class Holding(Data):
    item: Name
    person: Name


class Transfer(Data):
    item: Name
    giver: Name
    receiver: Name
    event: Name
    items: list[Name] = Field(default_factory=list,max_length=20)


class Draft(Data):
    lines: list[Path] = Field(default_factory=list, max_length=12)
    facts: list[Fact] = Field(default_factory=list, max_length=30)
    relations: list[Relation] = Field(default_factory=list, max_length=12)
    holdings: list[Holding] = Field(default_factory=list, max_length=20)
    transfers: list[Transfer] = Field(default_factory=list, max_length=20)


class Entry(Data):
    section: Category
    subject: Name
    attribute: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=2000)
    start: Name | None = None
    end: Name | None = None
    line: Name | None = None
    giver: Name | None = None
    node: bool = False
    evidence: str | None = None
    independent: bool = False
    separate: bool = False
    entity_id: int | None = None
    group_ref: str = ""


class StoryPlan(Data):
    text: str = Field(min_length=1, max_length=16000)
    revision: int
    focus: Position | None
    lines: list[Path]
    entries: list[Entry] = Field(default_factory=list)
    changes: list[dict] = Field(default_factory=list)
    plan_id: str = Field(default="", pattern=r"^[a-f0-9]{64}$")


def require(ok, detail):
    if not ok:
        raise HTTPException(422, detail)


def reconcile_events(text, draft):
    """Unify event references only when supported by a single unambiguous source span."""
    by_person = {p: path for path in draft.lines for p in path.people}
    # Match a shared anchor against literal spans in the two declared paths.
    # Ambiguous/repeated phrases never establish that two nodes are one.
    def resolve_anchor(label, left, right):
        if (not label or text.count(label)!=1 or left not in by_person or right not in by_person
                or by_person[left] is by_person[right]):
            return []
        found=[]
        for person in (left,right):
            events=by_person[person].events
            matches=[i for i,e in enumerate(events) if label in e and text.count(e)==1]
            if len(matches)!=1:
                return []
            found.append((events,matches[0]))
        return found

    for relation in draft.relations:
        anchor=relation.until
        anchors=resolve_anchor(anchor,relation.a,relation.b)
        if not anchors:
            continue
        for events,i in anchors:
            events[i]=anchor
        for change in draft.transfers:
            if ({change.giver,change.receiver}!={relation.a,relation.b} or change.event==anchor):
                continue
            next_labels=resolve_anchor(change.event,relation.a,relation.b)
            if not next_labels or not all(b==a+1 for (_,a),(_,b) in zip(anchors,next_labels)):
                continue
            # Only repair a split alias when both paths point at the same
            # source clause. Preserve separate events with intervening timing.
            labels={events[i] for events,i in next_labels}
            if len(labels)==1:
                continue
            end=text.index(anchor)+len(anchor)
            start=min(text.index(label) for label in labels)
            if start<end or not re.fullmatch(r"[，,、\s]*(?:并且|并)?",text[end:start]):
                continue
            for events,i in next_labels:
                events.pop(i)
            for other in draft.transfers:
                if other.event in labels and {other.giver,other.receiver}=={relation.a,relation.b}:
                    other.event=anchor

    def bind(name, a, b):
        if a not in by_person or b not in by_person:
            return name
        common = set(by_person[a].events).intersection(by_person[b].events)
        if name in common:
            return name
        matches = [e for e in common if (name in e or e in name) and name in text]
        return matches[0] if len(matches)==1 else name

    for r in draft.relations:
        if r.until:
            r.until = bind(r.until, r.a, r.b)
    for t in draft.transfers:
        t.event = bind(t.event, t.giver, t.receiver)


def validate_transfers(transfers, owners):
    """Validate a declared set of changes per event without interpreting a verb."""
    by_event = defaultdict(list)
    for transfer in transfers:
        by_event[transfer.event].append(transfer)
    for event, rows in by_event.items():
        actual = {row.item for row in rows}
        require(len(actual)==len(rows), f"「{event}」同一物件的变更重复。")
        if any(row.items for row in rows):
            require(all(len(row.items)==len(actual) and set(row.items)==actual for row in rows),
                    f"「{event}」声明的关联物件与实际变更不完整，请逐项核对。")
        else:
            # Older proposals omit the manifest. If several items could be
            # involved, don't guess whether an absent change was intentional.
            participants = {p for row in rows for p in (row.giver,row.receiver)}
            possible = {obj for obj,owner in owners.items() if owner in participants}
            require(possible <= actual, f"请明确「{event}」本次一起变化的物件，其他记录将保持原样。")


def plan_entries(text, draft, state):
    """Resolve model references by evidence, never by database identifiers from the model."""
    def grounded(*words):
        for word in words:
            require(word in text, f"原文里找不到「{word}」，请明确名称和事件。")

    def entity(*words):
        grounded(*words)
        require(not set(words).intersection({"人物", "物品", "剧情", "世界观", "故事线", "主体", "角色"}),
                "请使用人物或物件的具体名称。")

    reconcile_events(text, draft)
    rows = []
    home = {}
    origins = {}
    paths = {}
    at = defaultdict(list)
    existing = {l["name"] for l in state["storylines"]}
    titles = {e["title"] for e in state["events"]}
    if re.search(r"两条(?:平行)?(?:故事|剧情|情节|时间)?线|双线", text):
        require(len(draft.lines) == 2, "请核对两条线的名称和各自事件。")
    for line in draft.lines:
        grounded(line.name, *line.events)
        require(line.name not in paths and len(set(line.events)) == len(line.events), "线名或同一路径内的节点重复。")
        require(line.name not in existing or (line.events and line.events[0] in titles),
                "追加剧情请先指明这条线上的已有节点。")
        paths[line.name] = line
        for person in line.people:
            entity(person)
            require(person not in home, f"请明确「{person}」的所属线路。")
            home[person] = line.name
        for title in line.events:
            at[title].append(line.name)
        if line.name not in existing:
            start = line.name + "起点"
            require(start not in titles and start not in line.events, "线路起点重名，请换一个线名。")
            line.events.insert(0, start)
        origins[line.name] = line.events[0]

    for title, branches in at.items():
        if len(branches) > 1:
            require(any(t.event == title for t in draft.transfers) or timeline_plan.is_common(text, title)
                    or any(r.until==title and {home.get(r.a),home.get(r.b)}==set(branches)
                           for r in draft.relations),
                    f"请明确「{title}」是否为共同节点。")
    for person, line in home.items():
        if line not in existing:
            rows.append(Entry(section="人物", subject=person, attribute="所属故事线", value=line,
                              start=origins[line], line=line))
    for fact in draft.facts:
        entity(fact.subject)
        grounded(fact.value, fact.evidence)
        require(fact.value in fact.evidence and fact.subject in fact.evidence,
                f"请核对「{fact.subject}」的原文依据。")
        require(fact.attribute not in {"持有人", "所属故事线"}, "物品持有和人物归属需要单独核对。")
        rows.append(Entry(**fact.model_dump()))

    for rel in draft.relations:
        entity(rel.a, rel.b)
        grounded(rel.value)
        require(rel.a != rel.b, "关系双方不能相同。")
        for person, other in ((rel.a, rel.b), (rel.b, rel.a)):
            line = home.get(person)
            if rel.until:
                require(line in at.get(rel.until, []),
                        f"「{person}」的关系截止点「{rel.until}」未匹配到本线事件。"
                        f"请核对「{line or '未指定线'}」的路径：{' → '.join(paths[line].events) if line else '无'}。")
            rows.append(Entry(section="人物", subject=person, attribute="与"+other+"的关系",
                              value=rel.value, start=origins.get(line), end=rel.until))

    for title, branches in at.items():
        if title not in titles:
            rows.append(Entry(section="剧情", subject=title, attribute="所属故事线",
                              value="、".join(branches), start=title, end=title, node=True))

    owners = {}
    for h in draft.holdings:
        entity(h.item, h.person)
        require(h.item not in owners and h.item != h.person, "请逐件明确唯一的初始持有人。")
        line = home.get(h.person)
        require(not paths or line, f"请指明「{h.person}」的所属线路。")
        owners[h.item] = h.person
        rows.append(Entry(section="世界观", subject=h.item, attribute="持有人", value=h.person,
                          start=origins.get(line), line=line))
    validate_transfers(draft.transfers,owners)
    for t in draft.transfers:
        entity(t.item, t.giver, t.receiver)
        require(t.giver != t.receiver and owners.get(t.item) == t.giver, f"请核对「{t.item}」的交出者与初始持有人。")
        require(all(home.get(p) in at.get(t.event, []) for p in (t.giver, t.receiver)),
                f"「{t.event}」必须包含交接双方。")
        owners[t.item] = t.receiver
        rows.append(Entry(section="世界观", subject=t.item, attribute="持有人", value=t.receiver,
                          line=home[t.receiver], giver=t.giver, start=t.event))
    require(rows and len(rows) <= 80, "未能整理出完整的事实和事件，或本次内容过多，请分段补充。")
    return rows

def graph_preview(conn, pid, state, paths):
    if not paths:
        return None, []
    lines = [timeline_plan.Line(name=p.name, events=p.events) for p in paths]
    return timeline_plan.prepare(conn, pid, state, lines)


def person_id(conn, pid, name):
    options = settings.options_for(conn, pid, name, "人物")
    require(len(options) <= 1, f"「{name}」有同名人物，请明确归属。")
    if options:
        return options[0]["id"]
    return conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,'人物',?)",
                        (pid, name)).lastrowid


def apply(conn, pid, plan, graph, source_texts=None):
    """Run in a single outer transaction, including all setting receipts and both legs of a swap."""
    if graph:
        timeline_plan.commit(conn, pid, graph)
    branches = {r["name"]: r["id"] for r in conn.execute("SELECT * FROM storylines WHERE project_id=?", (pid,))}
    events = {r["title"]: r["id"] for r in conn.execute("SELECT * FROM story_events WHERE project_id=?", (pid,))}
    for path in plan.lines:
        for name in path.people:
            person = person_id(conn, pid, name)
            line_id = branches[path.name]
            current = conn.execute("SELECT * FROM entity_storylines WHERE project_id=? AND entity_id=?",
                                   (pid, person)).fetchall()
            if current:
                require(len(current) == 1 and current[0]["storyline_id"] == line_id
                        and not current[0]["start_event"] and not current[0]["end_event"],
                        f"「{name}」已有不同线路或限时归属，请单独核对。")
            else:
                conn.execute("INSERT INTO entity_storylines(project_id,entity_id,storyline_id) VALUES(?,?,?)",
                             (pid, person, line_id))
    sources = {}
    rev = revision(conn, pid)
    now = get_current_time()
    grouped = {}
    results = []
    for index, entry in enumerate(plan.entries):
        # A single original per category, with full evidence available only to the author.
        source_text = plan.text if source_texts is None else source_texts[index]
        key = (entry.section, source_text)
        if key not in sources:
            sources[key] = conn.execute(
                """INSERT INTO setting_inputs(project_id,original_text,created_at,section,extracted_at,focus_event)
                   VALUES(?,?,?,?,?,?)""", (pid, source_text, now, entry.section, now, plan.focus)).lastrowid
        source = settings.get_setting_input(conn, pid, sources[key])
        candidate = conn.execute(
            """INSERT INTO setting_candidates(project_id,input_id,target_section,subject,attribute,value)
               VALUES(?,?,?,?,?,?) RETURNING *""",
            (pid, source["id"], entry.section, entry.subject, entry.attribute, entry.value)).fetchone()
        options = settings.options_for(conn, pid, entry.subject, entry.section)
        target = entry.entity_id
        if entry.group_ref:
            target = grouped.get(entry.group_ref,0)
        require(len(options) <= 1 or target is not None, f"「{entry.subject}」有多个档案，请先确认身份。")
        start = events[entry.start] if entry.start else (None if entry.independent or plan.lines else plan.focus)
        end = events[entry.end] if entry.end else (start if not entry.start else None)
        choice = settings.Selection(candidate_id=candidate["id"], start_event=start, end_event=end,
            entity_id=target,independent=entry.independent,separate=entry.separate,
            candidate_ref=settings.candidate_ref(source, candidate, options, rev))
        if entry.line:
            choice.visibility = "lines"
            choice.storyline_ids = [branches[entry.line]]
        if entry.attribute == "持有人":
            person = person_id(conn, pid, entry.value)
            if entry.line:
                choice.holder_id = person
            previous = settings.versions(conn, pid, options[0]["id"], "持有人") if options else []
            active = [r for r in previous if r["end_event"] is None]
            if entry.giver:
                active = [r for r in active if r["value"]==entry.giver]
                require(len(active) == 1,
                        f"「{entry.subject}」原持有人与交接依据不符。")
                choice.handover_from = active[0]["id"]
                choice.handover_version = active[0]["version"]

        # Reuse the same validation, versioning, history, scope and handover rules as manual adoption.
        selections = [choice.model_dump()]
        bound = settings.build_plan(conn, pid, selections, rev)
        confirmation = settings.Confirmation(timeline_revision=rev, selections=[choice],
                                              plan_id=reference(conn, "settings", bound))
        sid = f"story-{plan.plan_id}-{index}"
        settings.prepare_submission(conn, pid, sid, confirmation)
        settings.apply_submission(conn, pid, settings.get_submission(conn, pid, sid))
        row = conn.execute("SELECT * FROM settings WHERE project_id=? AND submission_id=?",(pid,sid)).fetchone()
        if entry.group_ref:
            grouped[entry.group_ref] = row["entity_id"]
        results.append(dict(setting_id=row["id"],candidate_id=candidate["id"],submission_id=sid,
                            version=row["version"],input_id=row["input_id"]))
        if entry.node:
            conn.execute("""UPDATE story_events SET source_id=(
                    SELECT id FROM settings WHERE project_id=? AND submission_id=?)
                    WHERE project_id=? AND id=?""", (pid, sid, pid, start))
    return results


def signature(conn, pid, plan, state):
    return reference(conn, "story-plan", [pid, state["revision"], state["knowledge_revision"],
                      state["people"], plan.model_dump(exclude={"plan_id"})])


def preview(pid, request, raw):
    try:
        draft = Draft.model_validate(raw)
        with closing(get_connection()) as conn, closing(sqlite3.connect(":memory:")) as trial:
            conn.execute("BEGIN")
            state = timeline.read(conn, pid)
            if ((request.timeline_revision is not None and request.timeline_revision != state["revision"])
                    or (request.knowledge_revision and request.knowledge_revision != state["knowledge_revision"])):
                raise HTTPException(409, "作品已变化，请刷新后重新规划。")
            entries = plan_entries(request.text, draft, state)
            graph, changes = graph_preview(conn, pid, state, draft.lines)
            plan = StoryPlan(text=request.text, revision=state["revision"], lines=draft.lines,
                             focus=request.focus_event, entries=entries, changes=changes)
            plan.plan_id = signature(conn, pid, plan, state)
            # Rehearse the whole change against one consistent snapshot. No production writes.
            conn.backup(trial)
            trial.row_factory = sqlite3.Row
            trial.execute("PRAGMA foreign_keys=ON")
            trial.execute("BEGIN")
            apply(trial, pid, plan, graph)
            return plan
    except ValidationError as exc:
        raise HTTPException(422, "规划缺少有效的名称、分类或原文依据，请补充后重新规划。") from exc


@router.post("/confirm")
def confirm(project_id: int, plan: StoryPlan, http: Request):
    check_origin(http)
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = timeline.read(conn, project_id)
        if not hmac.compare_digest(signature(conn, project_id, plan, state), plan.plan_id):
            raise HTTPException(409, "作品或候选已变化，或本次预览已失效，请重新规划。")
        graph, changes = graph_preview(conn, project_id, state, plan.lines)
        if changes != plan.changes:
            raise HTTPException(409, "已有设定的生效范围已变化，请重新规划。")
        apply(conn, project_id, plan, graph)
        return {"revision": revision(conn, project_id), "applied": len(plan.entries)}
