import json
import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from .database import get_connection, get_current_time
from .setting_ai import extract_settings
from .grounding import extraction_parts, normalize
from .relations import Binding, InstanceKey, Relation
from .storylines import (annotate_settings, knowledge_revision, protect_transfer, save_grants,
                         validate_assignments, validate_selection)
from .review import fingerprint, reference, revision
from .story_time import Position, anchor, covers, graph, time_filter, validate_times


router = APIRouter(prefix="/api/projects/{project_id}", tags=["settings"])
SubmissionId = Annotated[str, Path(min_length=1, max_length=100)]


Section = Literal["人物", "世界观", "剧情", "正文"]


class SettingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    section: Section = "人物"
    focus_event: Position | None = None
    original_text: str = Field(min_length=1, max_length=16000)


class Scope(BaseModel):
    start_event: Position | None = None
    end_event: Position | None = None


class Selection(Scope):
    model_config = ConfigDict(extra="forbid")

    candidate_id: int = Field(gt=0)
    independent: bool = False
    separate: bool = False
    candidate_ref: str | None = None
    visibility: Literal["pending","shared","lines"] = "pending"
    storyline_ids: list[int] = Field(default_factory=list)
    holder_id: int | None = Field(default=None,gt=0)
    handover_from: int | None = Field(default=None,gt=0)
    handover_version: int | None = Field(default=None,gt=0)
    entity_id: int | None = Field(default=None, ge=0)
    replace_setting_id: int | None = Field(default=None, gt=0)
    expected_version: int | None = Field(default=None, gt=0)


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selections: list[Selection] = Field(min_length=1, max_length=30)
    timeline_revision: int | None = Field(default=None, ge=0, strict=True)


class Confirmation(Review):
    plan_id: str | None = None
    # Display only. The server recomputes coverage in both write transactions.
    coverage: dict[str,dict] = Field(default_factory=dict)


def require_project(conn, project_id):
    if conn.execute(
        "SELECT 1 FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,)
    ).fetchone() is None:
        raise HTTPException(404, "没有找到这个正常状态的作品")


def get_setting_input(conn, project_id, input_id):
    require_project(conn, project_id)
    row = conn.execute(
        "SELECT * FROM setting_inputs WHERE project_id = ? AND id = ?",
        (project_id, input_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "没有找到这条原文")
    return dict(row)


def identities(conn, project_id, subject, input_id):
    return conn.execute("""
        SELECT e.id,e.name FROM entities e JOIN setting_inputs i
          ON i.project_id=e.project_id AND i.section=e.section
        WHERE e.project_id=? AND e.name=? AND i.id=? ORDER BY e.id
    """,(project_id,subject,input_id)).fetchall()


def versions(conn,project_id,entity_id,attribute):
    return conn.execute("""
        SELECT s.*,r.target_entity_id AS holder_id,l.storyline_id, coalesce(t.start_position,t.start_event) AS start_event,coalesce(t.end_position,t.end_event,s.global_end) AS end_event FROM settings s
        LEFT JOIN entity_relations r ON r.setting_id=s.id
        LEFT JOIN setting_storylines l ON l.setting_id=s.id AND r.setting_id IS NOT NULL
        LEFT JOIN setting_times t ON t.setting_id=s.id
        WHERE s.project_id=? AND s.entity_id=? AND s.attribute=? COLLATE NOCASE
        AND s.deleted_at IS NULL
    """,(project_id,entity_id,attribute)).fetchall()


def matching_settings(conn,project_id,entity_id,attribute,start=None,end=None):
    rows = [dict(r) for r in versions(conn,project_id,entity_id,attribute)]
    nodes,edges=graph(conn,project_id)
    for r in rows:
        r["same_range"] = (r["start_event"],r["end_event"]) == (start,end)
        r["overlap"] = r["same_range"] or bool(
            covers(start,end,nodes,edges) & covers(r["start_event"],r["end_event"],nodes,edges))
    return annotate_settings(conn,project_id,rows)


def find_setting(conn,project_id,entity_id,attribute,start=None,end=None):
    return next((r for r in matching_settings(conn,project_id,entity_id,attribute,start,end)
                 if r["same_range"]),None)


def bind_time(conn,pid,sid,start,end):
    conn.execute("UPDATE settings SET global_end=? WHERE project_id=? AND id=?",
                 (end if start is None else None,pid,sid))
    conn.execute("DELETE FROM setting_times WHERE setting_id=? AND project_id=?",(sid,pid))
    if start is not None:
        conn.execute("""INSERT INTO setting_times(project_id,setting_id,start_event,end_event,start_position,end_position)
                     VALUES(?,?,?,?,?,?)""",(pid,sid,anchor(start),anchor(end),
                     start if isinstance(start,str) else None,end if isinstance(end,str) else None))


def candidate_ref(source, candidate, options, rev):
    return fingerprint([source, dict(candidate), [dict(o) for o in options], rev])


def show_input(conn, source):
    rev = revision(conn, source["project_id"])
    candidates = []
    for row in conn.execute(
        "SELECT * FROM setting_candidates WHERE project_id = ? AND input_id = ? AND superseded=0 ORDER BY id",
        (source["project_id"], source["id"]),
    ):
        candidate = dict(row)
        choices = []
        candidate["target_section"]=row["target_section"] or source["section"]
        options = options_for(conn,source["project_id"],row["subject"],candidate["target_section"])
        candidate["candidate_ref"] = candidate_ref(source, row, options, rev)
        candidate["timeline_revision"] = rev
        for entity in options:
            states=matching_settings(conn,source["project_id"],entity["id"],row["attribute"])
            choices.append({"id":entity["id"],"current":next((r for r in states if r["same_range"]),None),
                            "states":states})
        candidate["entities"] = choices
        candidate["existing_setting"] = choices[0]["current"] if len(choices)==1 else None
        candidates.append(candidate)
    names=[dict(r) for r in conn.execute("SELECT DISTINCT name,section FROM entities WHERE project_id=? ORDER BY name",(source["project_id"],))]
    return {"input":source,"candidates":candidates,"names":names,"timeline_revision":rev}


@router.post("/setting-inputs", status_code=201)
def save_setting_input(project_id: int, request: SettingInput):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        require_project(conn, project_id)
        if request.focus_event is not None:
            covers(request.focus_event,request.focus_event,*graph(conn,project_id))
        input_id = conn.execute(
            "INSERT INTO setting_inputs (project_id, original_text, created_at, section, focus_event) VALUES (?, ?, ?, ?, ?)",
            (project_id, request.original_text, get_current_time(), request.section,request.focus_event),
        ).lastrowid
        return get_setting_input(conn, project_id, input_id)


@router.get("/setting-inputs")
def list_setting_inputs(
    project_id: int,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    pending_only: bool = False,
    section: Section = "人物",
):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        rows = conn.execute(
            """SELECT i.id, substr(i.original_text, 1, 100) AS preview, i.extracted_at,
                      count(c.id) AS pending_count
               FROM setting_inputs AS i
               LEFT JOIN setting_candidates AS c
                 ON c.project_id = i.project_id AND c.input_id = i.id AND c.accepted_at IS NULL AND c.superseded=0
                 AND NOT EXISTS (
                     SELECT 1 FROM settings AS s WHERE s.deleted_at IS NULL AND s.project_id = c.project_id
                       AND s.entity_id IN (SELECT min(id) FROM entities WHERE project_id=i.project_id
                           AND section=i.section AND name=c.subject HAVING count(*)=1)
                       AND NOT EXISTS (SELECT 1 FROM setting_times t WHERE t.setting_id=s.id)
                       AND i.focus_event IS NULL AND c.suggested_event IS NULL AND COALESCE(c.target_section,i.section)=i.section
                       AND s.attribute = c.attribute COLLATE NOCASE AND s.value = c.value
                       AND c.clarification IS NULL
                       AND s.input_id IN (SELECT id FROM setting_inputs WHERE project_id = i.project_id AND section = i.section))
               WHERE i.project_id = ? AND i.section = ?
               GROUP BY i.id
               HAVING ? = 0 OR i.extracted_at IS NULL OR count(c.id) > 0
               ORDER BY i.id DESC LIMIT ? OFFSET ?""",
            (project_id, section, pending_only, limit, offset),
        )
        return [dict(row) for row in rows]


@router.get("/setting-inputs/{input_id}")
def read_setting_input(project_id: int, input_id: int):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        return show_input(conn, get_setting_input(conn, project_id, input_id))


def numbered_attribute(n):
    digits = "零一二三四五六七八九"
    if n < 10:
        return "属性" + digits[n]
    if n < 100:
        return "属性" + (digits[n // 10] if n >= 20 else "") + "十" + (digits[n % 10] if n % 10 else "")
    return f"属性{n}"


def allocate_attributes(conn, source, candidates):
    # Reserve names for pending proposals too, inside the write transaction.
    if source["section"] != "人物":
        return
    for item in candidates:
        if item.attribute != "未分类" or not item.subject or not item.value:
            continue
        rows = conn.execute("""
            SELECT c.attribute,c.value FROM setting_candidates c
            JOIN setting_inputs i ON i.id=c.input_id AND i.project_id=c.project_id
            WHERE c.project_id=? AND c.subject=? COLLATE NOCASE AND COALESCE(c.target_section,i.section)='人物' AND c.superseded=0
              AND c.attribute LIKE '属性%'
            ORDER BY c.id DESC
        """, (source["project_id"], item.subject)).fetchall()
        used = {r["attribute"] for r in rows}
        used.update(c.attribute for c in candidates if c.subject == item.subject)
        n = 1
        while numbered_attribute(n) in used:
            n += 1
        item.attribute = next((r["attribute"] for r in rows if r["value"] == item.value), numbered_attribute(n))


def options_for(conn,pid,name,section):
    return conn.execute("SELECT id,name FROM entities WHERE project_id=? AND section=? AND name=? ORDER BY id",
                        (pid,section,name)).fetchall()


class Correction(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    subject:str=Field(min_length=1,max_length=200)
    attribute:str=Field(min_length=1,max_length=200)
    value:str=Field(min_length=1,max_length=2000)
    section:Section


@router.put("/setting-candidates/{candidate_id}")
def correct_candidate(project_id:int,candidate_id:int,request:Correction):
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        old=conn.execute("SELECT * FROM setting_candidates WHERE project_id=? AND id=?",
                         (project_id,candidate_id)).fetchone()
        if not old or old["accepted_at"] or old["superseded"]:
            raise HTTPException(409,"候选已经变化，请刷新后核对。")
        source=get_setting_input(conn,project_id,old["input_id"])
        conn.execute("UPDATE setting_candidates SET superseded=1 WHERE id=?",(candidate_id,))
        result=conn.execute("""INSERT INTO setting_candidates
             (project_id,input_id,subject,attribute,value,target_section,suggested_event,corrects)
             VALUES(?,?,?,?,?,?,?,?)""",(project_id,source["id"],request.subject,request.attribute,
                 request.value,request.section,old["suggested_event"],candidate_id))
        return {"id":result.lastrowid}


def check_candidates(conn,pid,iid,expected):
    active=conn.execute("""SELECT id,accepted_at,corrects FROM setting_candidates
        WHERE project_id=? AND input_id=? AND superseded=0 ORDER BY id""",(pid,iid)).fetchall()
    if [r["id"] for r in active]!=expected or any(r["accepted_at"] or r["corrects"] for r in active):
        raise HTTPException(409,"已有采纳、人工修正或候选变化，不能覆盖，请刷新后核对。")


class ExtractionHints(BaseModel):
    focus: str = Field(default="", max_length=500)
    redo: list[int] | None = Field(default=None,max_length=30)


@router.post("/setting-inputs/{input_id}/extract")
def extract_setting_input(project_id: int, input_id: int, hints: ExtractionHints | None = None):
    redo=hints.redo if hints else None
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        source=get_setting_input(conn,project_id,input_id)
        if redo is not None:
            check_candidates(conn,project_id,input_id,redo)
        elif source["extracted_at"] is not None:
            return show_input(conn,source)
        events,_=graph(conn,project_id)
        tasks=[]
        for text,section,names,suggested,note in extraction_parts(conn,source,events):
            node=suggested or source["focus_event"]
            guidance=hints.focus if hints else ""
            if names:
                guidance="原文明确提及的档案名："+"、".join(list(names)[:20])+"。"+guidance
            if node in events:
                guidance+=" 当前事件仅用于定位："+events[node]["title"]
            if isinstance(node,str):
                guidance+=" 当前处于前一事件之后、下一事件之前。"
            missing=node is not None and anchor(node) not in events
            related=[]
            if not missing:
                time_filter(conn,project_id,node)
                related=[dict(r) for r in conn.execute("""
                    SELECT DISTINCT e.name AS subject,s.attribute FROM settings s
                    JOIN entities e ON e.id=s.entity_id
                    WHERE s.project_id=? AND e.section=? AND s.deleted_at IS NULL AND in_story_time(s.id)
                    AND instr(lower(?),lower(e.name))>0 LIMIT 20""",(project_id,section,text))]
            tasks.append((text,section,names,suggested,note,related,guidance))
    items=[]
    for text,section,names,suggested,note,related,guidance in tasks:
        result=extract_settings(text,related,section,guidance)
        for item in normalize(result.candidates,text,section,names,note):
            sections=names.get(item.subject,set())
            # A known name at the start can be the actor rather than the extracted subject.
            target=next(iter(sections)) if section!="正文" and len(sections)==1 else item.section or source["section"]
            if len(sections)>1:
                item.clarification="存在跨板块同名档案，请确认所属板块。"
            items.append((item,target,suggested))
    if len(items)>30:
        raise HTTPException(422,"候选超过 30 条，请分段拆解。")
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        source=get_setting_input(conn,project_id,input_id)
        if redo is not None:
            check_candidates(conn,project_id,input_id,redo)
            if not items and redo:
                raise HTTPException(409,"本次没有提取到事实，保留了原候选。")
            conn.execute("UPDATE setting_candidates SET superseded=1 WHERE project_id=? AND input_id=? AND accepted_at IS NULL",
                         (project_id,input_id))
        elif source["extracted_at"] is not None:
            return show_input(conn,source)
        current_events,_=graph(conn,project_id)
        for item,target,suggested in items:
            if suggested and current_events.get(suggested)!=events[suggested]:
                raise HTTPException(409,"匹配的时间节点已变化，请重新拆解。")
            allocate_attributes(conn,{**source,"section":target},[item])
            conn.execute("""INSERT INTO setting_candidates
                (project_id,input_id,subject,attribute,value,clarification,target_section,suggested_event)
                VALUES(?,?,?,?,?,?,?,?)""",(project_id,input_id,item.subject,item.attribute,item.value,
                        item.clarification,target,suggested))
        source["extracted_at"]=get_current_time()
        conn.execute("UPDATE setting_inputs SET extracted_at=? WHERE project_id=? AND id=?",
                     (source["extracted_at"],project_id,input_id))
        return show_input(conn,source)


def _holding_relation(item: dict) -> Relation | None:
    """Project one confirmed link for the author, never infer an identity from text."""
    if item["attribute"] != "持有人" or item["holder_id"] is None:
        return None
    # A handover can end this state and increment its version without
    # changing the original input. Keep that source, not the recipient's.
    refs = {s["source_ref"] for s in item["sources"] if s["input_id"] == item["input_id"]}
    if len(refs) != 1:
        return None
    return Relation(
        key=InstanceKey(project_id=item["project_id"], instance_id=f"setting:{item['id']}",
                        version=item["version"]),
        name="持有", source_ref=next(iter(refs)),
        roles=(
            Binding(slot="holder", role="持有人", entity_id=item["holder_id"]),
            Binding(slot="item", role="物件", entity_id=item["entity_id"], use="target"),
        ),
    )


@router.get("/settings")
def list_settings(
    project_id: int,
    section: Section = "人物",
    subject: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    attribute: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    by_entity: bool = False,
    entity_id: int | None = None,
):
    filters = ["s.deleted_at IS NULL", "s.project_id = ?", "i.section = ?"]
    values = [project_id, section]
    if entity_id is not None:
        filters.append("e.id = ?")
        values.append(entity_id)
    if subject is not None:
        filters.append("e.name = ? COLLATE NOCASE")
        values.append(subject.strip())
    if attribute is not None:
        filters.append("s.attribute = ? COLLATE NOCASE")
        values.append(attribute.strip())
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        rank = "dense_rank() OVER (ORDER BY e.name,e.id)" if by_entity else "row_number() OVER (ORDER BY e.name,e.id,s.id)"
        rows = conn.execute(
            f"""WITH matching AS (
                SELECT s.*,coalesce(t.start_position,t.start_event) AS start_event,coalesce(t.end_position,t.end_event,s.global_end) AS end_event,e.name AS entity_name,i.original_text,{rank} AS position
                FROM settings s JOIN entities e ON e.id=s.entity_id AND e.project_id=s.project_id
                LEFT JOIN setting_times t ON t.setting_id=s.id
                JOIN setting_inputs i ON i.project_id=s.project_id AND i.id=s.input_id
                WHERE {" AND ".join(filters)})
                SELECT * FROM matching WHERE position>? AND position<=? ORDER BY position,id""",
            (*values,offset,offset+limit),
        )
        items=annotate_settings(conn,project_id,[dict(row) for row in rows])
        for item in items:
            item["sources"]=[dict(r) for r in conn.execute(
                "SELECT * FROM setting_sources WHERE project_id=? AND setting_id=? ORDER BY version,input_id",
                (project_id,item["id"]))]
            relation = _holding_relation(item)
            if relation is not None:
                item["relation"] = relation.model_dump(mode="json")
        return items


@router.get("/settings/{setting_id}/history")
def list_setting_history(project_id: int, setting_id: int):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        if conn.execute(
            "SELECT 1 FROM settings WHERE project_id = ? AND id = ?", (project_id, setting_id)
        ).fetchone() is None:
            raise HTTPException(404, "没有找到这条设定")
        rows = conn.execute(
            """SELECT h.*, i.original_text FROM setting_history AS h
               JOIN setting_inputs AS i ON i.project_id = h.project_id AND i.id = h.input_id
               WHERE h.project_id = ? AND h.setting_id = ? ORDER BY h.version DESC""",
            (project_id, setting_id),
        )
        return [dict(row) for row in rows]


def verify_target(conn, project_id, plan_item):
    start,end=plan_item.get("start_event"),plan_item.get("end_event")
    covers(start,end,*graph(conn,project_id))
    expected_id = plan_item["replace_setting_id"]
    expected_version = plan_item["expected_version"]
    if expected_id is None and expected_version is None:
        return None
    for current in versions(conn,project_id,plan_item["entity_id"],plan_item["attribute"]):
        if (current["id"]==expected_id and current["version"]==expected_version and
                (current["start_event"],current["end_event"])==(start,end)):
            return current
    raise HTTPException(409, "当前设定与已确认的版本不一致，请查看最新设定后重新确认")


def get_submission(conn, project_id, submission_id):
    row = conn.execute(
        "SELECT * FROM setting_submissions WHERE id = ?", (submission_id,)
    ).fetchone()
    if row is not None and row["project_id"] != project_id:
        raise HTTPException(409, "提交编号已被使用")
    return row


def check_revision(conn, pid, expected, snapshots=()):
    if expected == revision(conn, pid):
        return
    message = "时间轴已变化，请重新核对"
    for item in snapshots:
        if item.get("covered") is None:
            continue
        try:
            events, edges = graph(conn, pid)
            current = covers(item["start_event"], item["end_event"], events, edges)
        except HTTPException:
            continue
        old = {int(k): v for k,v in item["covered"].items()}
        added = [events[n]["title"] for n in events if n in current and n not in old]
        removed = [old[n] for n in old if n not in current]
        if added or removed:
            message += (f"。{item['subject']} · {item['attribute']}，新增节点"
                        f"「{'、'.join(added) or '无'}」，移除节点「{'、'.join(removed) or '无'}」")
    raise HTTPException(409, message)


def build_plan(conn, project_id, selections, expected):
    check_revision(conn, project_id, expected)
    if len({s["candidate_id"] for s in selections}) != len(selections):
        raise HTTPException(409, "不能重复勾选同一候选")
    entries = []
    for selection in selections:
        candidate = conn.execute(
            """SELECT * FROM setting_candidates WHERE project_id = ? AND id = ?""",
            (project_id, selection["candidate_id"]),
        ).fetchone()
        if candidate is None:
            raise HTTPException(404, "没有找到所选候选命题")
        if candidate["accepted_at"] is not None or candidate["superseded"]:
            raise HTTPException(409, "所选候选已变更或已被采纳，请刷新后核对")

        subject, attribute, value = (candidate[key] for key in ("subject", "attribute", "value"))
        if candidate["clarification"] or not all((subject, attribute, value)):
            raise HTTPException(409, "所选候选命题仍需澄清")

        source=get_setting_input(conn,project_id,candidate["input_id"])
        section=candidate["target_section"] or source["section"]
        options=options_for(conn,project_id,subject,section)
        if selection.get("candidate_ref") != candidate_ref(source,candidate,options,expected):
            raise HTTPException(409,"原文、候选或档案已变化，请重新核对")
        target = selection.get("entity_id")
        if target is None:
            if len(options)>1:
                raise HTTPException(409,"存在同名对象，请先选择实体")
            target = options[0]["id"] if options else 0
        if target and target not in [o["id"] for o in options]:
            raise HTTPException(409,"目标实体已变化，请重新核对")
        item = {
            **selection,
            "entity_id": target, "section": section, "explicit_new": selection.get("entity_id")==0,
            "input_id": candidate["input_id"],
            "focus_event": source["focus_event"],
            "subject": subject,
            "attribute": attribute,
            "value": value,
        }
        if target and not item["replace_setting_id"] and not item.get("separate") and not item["handover_from"]:
            same = [r for r in matching_settings(conn,project_id,target,attribute,item["start_event"],item["end_event"])
                    if r["same_range"] and r["value"]==value and r["visibility"]==item["visibility"]
                    and sorted(item["storyline_ids"])==r["storyline_ids"] and r["holder_id"]==item["holder_id"]]
            if len(same)==1:
                item.update(replace_setting_id=same[0]["id"],expected_version=same[0]["version"],add_source=True)
        verify_target(conn, project_id, item)
        validate_selection(conn,project_id,item)
        if source["focus_event"] is not None:
            covers(source["focus_event"], source["focus_event"], *graph(conn,project_id))
        if item["start_event"] is not None:
            events, edges = graph(conn,project_id)
            active = covers(item["start_event"], item["end_event"], events, edges)
            item["covered"] = {str(n): events[n]["title"] for n in events if n in active}
        entries.append(item)

    plan = dict(plan_version=2, project_id=project_id, timeline_revision=expected,
                selections=selections, entries=entries)
    plan["knowledge_revision"] = knowledge_revision(conn,project_id)
    return plan


@router.post("/setting-review")
def review_selection(project_id:int, request:Review):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        plan = build_plan(conn,project_id,[s.model_dump() for s in request.selections],request.timeline_revision)
        coverage = {str(item["candidate_id"]):item["coverage"] for item in plan["entries"] if "coverage" in item}
        return Confirmation(**request.model_dump(), plan_id=reference(conn, "settings", plan), coverage=coverage)


def review_candidate(pid, row, **selection):
    """Single-item equivalent of the client review request."""
    choice = Selection(candidate_id=row["id"], candidate_ref=row["candidate_ref"], **selection)
    return review_selection(pid, Review(timeline_revision=row["timeline_revision"], selections=[choice]))


def prepare_submission(conn, project_id, submission_id, request):
    selections = [s.model_dump() for s in request.selections]
    stored = get_submission(conn, project_id, submission_id)
    if stored is not None:
        prior = json.loads(stored["authorized_plan_json"])
        if ([Selection.model_validate(v).model_dump() for v in prior["selections"]] != selections
                or prior.get("plan_id") != request.plan_id
                or prior.get("timeline_revision") != request.timeline_revision):
            raise HTTPException(409, "此提交编号已绑定其他变更")
        return
    bound = build_plan(conn,project_id,selections,request.timeline_revision)
    if request.plan_id != reference(conn, "settings", bound):
        raise HTTPException(409, "清单已过期或选择已变化，请重新核对")
    plan = json.dumps(dict(bound, plan_id=request.plan_id), ensure_ascii=False)
    conn.execute(
        """INSERT INTO setting_submissions (id, project_id, authorized_plan_json, authorized_at)
           VALUES (?, ?, ?, ?)""",
        (submission_id, project_id, plan, get_current_time()),
    )


def record_history(conn,project_id,setting_id):
    conn.execute("""INSERT INTO setting_history
        (project_id,setting_id,version,input_id,submission_id,subject,attribute,value,start_event,end_event,series_id,global_end)
        SELECT s.project_id,s.id,s.version,s.input_id,s.submission_id,s.subject,s.attribute,s.value,coalesce(t.start_position,t.start_event) AS start_event,coalesce(t.end_position,t.end_event,s.global_end) AS end_event,s.series_id,s.global_end
        FROM settings s LEFT JOIN setting_times t ON t.setting_id=s.id
        WHERE s.project_id=? AND s.id=?""",(project_id,setting_id))


def apply_submission(conn, project_id, submission):
    if submission["applied_at"] is not None:
        return submission["applied_at"]

    prior = json.loads(submission["authorized_plan_json"])
    check_revision(conn, project_id, prior.get("timeline_revision"), prior["entries"])
    if prior.get("plan_version") != 2 or not prior.get("plan_id"):
        raise HTTPException(409, "旧版计划缺少核对信息，请重新核对")
    checked = build_plan(conn,project_id,prior["selections"],prior["timeline_revision"])
    if dict(checked,plan_id=prior["plan_id"]) != prior:
        raise HTTPException(409, "提交依据已变化，请重新核对")
    applied_at = get_current_time()
    created = {}
    sources = {}
    for item in checked["entries"]:
        # A corrected candidate may belong to a different section from its source.
        # Preserve the original and share a single source copy per destination in this batch.
        source=get_setting_input(conn,project_id,item["input_id"])
        if source["section"]!=item["section"]:
            source_key=(source["id"],item["section"])
            if source_key not in sources:
                sources[source_key]=conn.execute("""INSERT INTO setting_inputs
                    (project_id,original_text,created_at,section,extracted_at,focus_event)
                    VALUES(?,?,?,?,?,?)""",(project_id,source["original_text"],source["created_at"],
                       item["section"],source["extracted_at"],source["focus_event"])).lastrowid
            item["input_id"]=sources[source_key]
        if not item["entity_id"]:
            key = (item["section"],item["subject"].translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")))
            if key not in created:
                if not item.get("explicit_new") and identities(conn,project_id,item["subject"],item["input_id"]):
                    raise HTTPException(409,"同名档案刚刚建立，请重新确认归属")
                created[key] = conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,?,?)",
                    (project_id,item["section"],item["subject"])).lastrowid
            item["entity_id"] = created[key]
        current = verify_target(conn, project_id, item)
        if item.get("handover"):
            old = item["handover_from"]
            record_history(conn,project_id,old)
            changed = conn.execute("UPDATE settings SET version=version+1 WHERE project_id=? AND id=? AND version=?",
                                   (project_id,old,item["handover_version"]))
            if changed.rowcount != 1:
                raise HTTPException(409,"原持有记录已变化，请重新核对")
            bind_time(conn,project_id,old,item["handover"]["previous"]["start"],item["start_event"])
        fields = (item["input_id"], submission["id"], item["subject"], item["attribute"], item["value"])
        if current is None:
            inserted = conn.execute(
                """INSERT INTO settings (project_id, entity_id, input_id, submission_id, subject, attribute, value)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (project_id, item["entity_id"], *fields),
            )
            bind_time(conn,project_id,inserted.lastrowid,item.get("start_event"),item.get("end_event"))
        else:
            record_history(conn,project_id,current["id"])
            conn.execute(
                """UPDATE settings SET input_id = ?, submission_id = ?, subject = ?, attribute = ?,
                       value = ?, version = version + 1 WHERE project_id = ? AND id = ?""",
                (*fields, project_id, current["id"]),
            )
        sid=current["id"] if current else inserted.lastrowid
        if current is None and item.get("independent"):
            conn.execute("UPDATE settings SET series_id=id WHERE id=?",(sid,))
        conn.execute("""INSERT INTO setting_sources SELECT s.project_id,s.id,s.version,s.input_id,
                  'input-'||s.input_id,i.original_text FROM settings s JOIN setting_inputs i ON i.id=s.input_id
                  WHERE s.id=?""",(sid,))
        if not item.get("add_source"):
            save_grants(conn,project_id,sid,item)
        claimed = conn.execute(
            """UPDATE setting_candidates SET accepted_at = ?
               WHERE project_id = ? AND id = ? AND accepted_at IS NULL AND superseded=0""",
            (applied_at, project_id, item["candidate_id"]),
        )
        if claimed.rowcount != 1:
            raise HTTPException(409, "所选候选命题已被处理，请查看最新状态")

    validate_times(conn,project_id,*graph(conn,project_id))
    validate_assignments(conn,project_id,*graph(conn,project_id))
    conn.execute(
        "UPDATE setting_submissions SET applied_at = ?, last_error = NULL WHERE id = ?",
        (applied_at, submission["id"]),
    )
    return applied_at


@router.put("/setting-submissions/{submission_id}")
def confirm_setting_changes(project_id: int, submission_id: SubmissionId, request: Confirmation):
    with closing(get_connection()) as conn:
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                require_project(conn, project_id)
                prepare_submission(conn, project_id, submission_id, request)
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "确认暂时无法保存，请使用同一提交编号重试") from exc

        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                require_project(conn, project_id)
                submission = get_submission(conn, project_id, submission_id)
                if submission is None:
                    raise HTTPException(404, "没有找到这次提交")
                applied_at = apply_submission(conn, project_id, submission)
        except (HTTPException, sqlite3.Error) as exc:
            message = exc.detail if isinstance(exc, HTTPException) else "正式资料暂时无法写入，请使用同一提交编号重试"
            try:
                with conn:
                    conn.execute(
                        """UPDATE setting_submissions SET last_error = ?
                           WHERE id = ? AND project_id = ? AND applied_at IS NULL""",
                        (message, submission_id, project_id),
                    )
            except sqlite3.Error:
                # The previously committed plan remains available for retry.
                pass
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(503, message) from exc

    return {"id": submission_id, "applied_at": applied_at}


DeleteScope = Literal["value","attribute"]


def removal_plan(conn,pid,sid,version,scope):
    require_project(conn,pid)
    target=conn.execute("""SELECT entity_id,attribute FROM settings
        WHERE project_id=? AND id=? AND version=? AND deleted_at IS NULL""",(pid,sid,version)).fetchone()
    if not target or scope not in ("value","attribute"):
        raise HTTPException(409,"资料或删除范围已变化，请重新核对。")
    rows=conn.execute("""SELECT id,subject,attribute,value,version,input_id FROM settings
        WHERE project_id=? AND entity_id=? AND attribute=? COLLATE NOCASE AND deleted_at IS NULL
        AND (?='attribute' OR id=?) ORDER BY id""",(pid,target["entity_id"],target["attribute"],scope,sid))
    periods=time_filter(conn,pid,None)
    items=[]
    for row in rows:
        protect_transfer(conn,pid,row["id"])
        items.append(dict(row,period=periods[row["id"]]))
    plan=dict(scope=scope,entity_id=target["entity_id"],items=items,
              knowledge_revision=knowledge_revision(conn,pid),timeline_revision=revision(conn,pid))
    return dict(plan,review_ref=reference(conn,"remove-setting",[pid,sid,version,plan]))


@router.get("/settings/{setting_id}/deletion-preview")
def deletion_preview(project_id:int,setting_id:int,expected_version:int,scope:DeleteScope="value"):
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        return removal_plan(conn,project_id,setting_id,expected_version,scope)


@router.delete("/settings/{setting_id}")
def delete_setting(project_id:int,setting_id:int,expected_version:int,scope:DeleteScope="value",
                   review_ref:str="",confirmed:bool=False):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        plan=removal_plan(conn,project_id,setting_id,expected_version,scope)
        if not confirmed or review_ref!=plan["review_ref"]:
            raise HTTPException(409,"请重新预览并单独确认本次删除范围。")
        now=get_current_time()
        for item in plan["items"]:
            record_history(conn,project_id,item["id"])
            conn.execute("""UPDATE settings SET deleted_at=?,version=version+1
                WHERE project_id=? AND id=?""",(now,project_id,item["id"]))
        validate_times(conn,project_id,*graph(conn,project_id))
        validate_assignments(conn,project_id,*graph(conn,project_id))
        return {"deleted":True,"count":len(plan["items"])}


class MoveTime(Scope):
    expected_version: int = Field(gt=0)


@router.put("/settings/{setting_id}/time")
def move_time(project_id:int,setting_id:int,request:MoveTime):
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN IMMEDIATE")
        require_project(conn,project_id)
        fact=conn.execute("SELECT * FROM settings WHERE project_id=? AND id=? AND deleted_at IS NULL",
                          (project_id,setting_id)).fetchone()
        if not fact or fact["version"]!=request.expected_version:
            raise HTTPException(409,"资料已改变，请刷新后重试")
        start,end=request.start_event,request.end_event
        events,edges=graph(conn,project_id)
        covers(start,end,events,edges)
        if any(r["id"]==setting_id and r["same_range"] for r in
               matching_settings(conn,project_id,fact["entity_id"],fact["attribute"],start,end)):
            return {"version":fact["version"]}
        protect_transfer(conn,project_id,setting_id)
        record_history(conn,project_id,setting_id)
        bind_time(conn,project_id,setting_id,start,end)
        validate_times(conn,project_id,events,edges)
        validate_assignments(conn,project_id,events,edges)
        conn.execute("UPDATE settings SET version=version+1 WHERE id=?",(setting_id,))
        return {"version":fact["version"]+1}
