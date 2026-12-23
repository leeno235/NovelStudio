"""Author-confirmed, append-only timeline plans from studio conversations."""
import hmac
import re
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import timeline
from .database import get_connection
from .impact import changes
from .review import reference, revision
from .setting_ai import structured_task
from .settings import require_project
from .story_time import validate_times
from .storylines import bump, validate_assignments

router = APIRouter(prefix="/api/projects/{project_id}/timeline-plan")


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=4000)
    revision: int = Field(ge=0)


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    person: str | None = Field(default=None, min_length=1, max_length=200)
    events: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]] = Field(
        min_length=1, max_length=40)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lines: list[Line] = Field(max_length=12)


class Plan(Draft):
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    revision: int = Field(ge=0)
    changes: list[dict]


INSTRUCTION = (
    "只摘录作者明确要求新建或追加的情节线与事件。每条线一个对象，name 原样保留线名（包括“线”），"
    "person 是该线明确指定的参与人物姓名，无则 null。events 按先后给出该线事件标题，"
    "追加时把作者提及的已有起点放在第一项。共同事件在双方路径中各列一次。"
    "名称和标题必须逐字来自原文，禁止补写、概括、把人物或指令当作事件。"
    "如需删除、修改、猜测或无法确定顺序，返回空 lines。"
)
EXAMPLE = "请明确线名和事件顺序，例如「北线（林岚）：北库领用 → 北桥赴约」。追加时请把已有起点列在最前。"
ARROW = re.compile(r"\s*(?:→|->|=>|⟶)\s*")
PATH = re.compile(r"([^()（）:：，,\s]+)(?:[（(]([^()（）]+)[）)])?\s*[:：]\s*(.+)")


APPEND = re.compile(
    r"(?:请)?(?:帮我)?(?:在|从)\s*[「“《]?([^，,。；;：:\n]{1,80}?)[」”》]?的(?:节点|事件)?"
    r"[「“《]?([^，,。；;：:\n]{1,180}?)[」”》]?(?:之后|以后|后)[，,]?\s*"
    r"(?:追加|添加|新增|加上|加)(?:一个|个)?(?:新)?(?:节点|事件)[，,]?\s*"
    r"(?:(?:标题|名称|名字)(?:为|是|叫)|名为|叫做|叫|[：:])?\s*"
    r"[「“《]?([^，,。；;：:\n]{1,180}?)[」”》]?[。！!]?"
)


def explicit_paths(text):
    """Use the author's literal paths when supplied, even if the model omits a stop."""
    append = APPEND.fullmatch(text)
    if append:
        name, existing, new = append.groups()
        return [Line(name=name, events=[existing, new])]
    if not ARROW.search(text):
        return None
    lines = []
    text = re.sub(r"^(?:请)?(?:帮我)?(?:新建|建立|创建|编排|设置)?(?:两条)?(?:平行)?(?:情节线|时间轴|双线)[：:]", "", text)
    for part in re.split(r"[。；;\n]+|[，,](?=仅|只有|其中|[^，,：:]+[:：])", text):
        part = part.strip()
        if not part or not (ARROW.search(part) or re.search(r"[：:]", part)):
            continue
        if re.match(r"(?:共同|共享|交汇)节点[：:]", part):
            continue
        part = re.sub(r"^(?:请)?(?:帮我)?(?:新建|建立|创建|添加|追加|续写)\s*", "", part)
        match = PATH.fullmatch(part)
        if not match:
            raise HTTPException(422, EXAMPLE)
        name, person, path = match.groups()
        events = ARROW.split(path)
        if any(re.search(r"[:：，,]", title) for title in events):
            raise HTTPException(422, EXAMPLE)
        lines.append(Line(name=name, person=person, events=events))
    return Draft(lines=lines).lines


def is_common(text, title):
    literal = r"[「“《]?" + re.escape(title) + r"[」”》]?"
    common = r"(?:共同|共享|交汇|交集)(?:节点|事件|点)"
    return re.search(
        rf"(?:^|[。；;，,\s]|仅|只有|其中){literal}\s*(?:为|是|作为|设为)(?:两线|双方|两条线)?(?:唯一)?的?{common}"
        rf"|{common}\s*(?:为|是|[:：])\s*{literal}(?=$|[。；;，,\s])"
        rf"|只在{literal}(?:交汇|相交|汇合)", text)


def check_grounding(text, lines):
    """Do not accept plausible labels taken from the wrong branch of the request."""
    for line in lines:
        if any(label not in text for label in (line.name, line.person or "", *line.events)):
            raise HTTPException(422, "模型给出的名称与原文不符。" + EXAMPLE)
        if len(lines) > 1:
            other_names = "|".join(re.escape(other.name) for other in lines if other is not line)
            spans = [re.split(other_names, tail, maxsplit=1)[0] for tail in text.split(line.name)[1:]]
            local = [e for e in line.events if not is_common(text, e)]
            if not any(all(label in span for label in (line.person or "", *local)) for span in spans):
                raise HTTPException(422, "无法核对各线人物和节点归属。" + EXAMPLE)


def extract(text):
    if re.search(r"删除|移除|改名|不要(?:创建|新建|新增|添加)|假如|如果|是否|[?？]", text):
        raise HTTPException(422, EXAMPLE)
    try:
        literal = explicit_paths(text)
    except ValidationError:
        raise HTTPException(422, EXAMPLE) from None
    try:
        parsed = structured_task(Draft, INSTRUCTION, {"原文": text})
    except HTTPException as exc:
        if exc.status_code != 502:
            raise
        if not literal:
            raise HTTPException(422, EXAMPLE) from None
        parsed = Draft(lines=literal)
    lines = parsed.lines if literal is None or parsed.lines == literal else literal
    if (not lines or len({line.name for line in lines}) != len(lines)
            or (re.search(r"两条(?:平行)?(?:情节)?线|双线", text) and len(lines) != 2)):
        raise HTTPException(422, EXAMPLE)
    if not literal:
        check_grounding(text, lines)
    occurrences = Counter(e for line in lines for e in line.events)
    for line in lines:
        if len(set(line.events)) != len(line.events):
            raise HTTPException(422, f"「{line.name}」中节点重名，请用不同标题区分。")
    for title, count in occurrences.items():
        if count > 1 and not is_common(text, title):
            raise HTTPException(422, f"多线出现「{title}」，请明确「{title}为共同节点」或使用不同标题。")
        if count == 1 and is_common(text, title):
            raise HTTPException(422, f"请在参与交汇的每条路径中都列出「{title}」。")
    return lines


@dataclass
class Addition:
    # IDs in this object are local to the preview. Only commit() allocates real IDs.
    lines: dict[int, str] = field(default_factory=dict)
    people: dict[str, int] = field(default_factory=dict)
    events: dict[int, dict] = field(default_factory=dict)
    edges: set[tuple[int, int]] = field(default_factory=set)


def prepare(conn, pid, state, lines):
    result = Addition()
    line_ids = {line["name"]: line["id"] for line in state["storylines"]}
    old = {event["id"]: event for event in state["events"]}
    old_edges = set(state["edges"])
    titles = defaultdict(list)
    for event in old.values():
        titles[event["title"]].append(event)
    new_ids = {}
    first = max(old, default=0) + 1
    seen_people = set()
    for line in lines:
        line_id = line_ids.get(line.name)
        if line_id is None:
            line_id = -len(result.lines) - 1
            result.lines[line_id] = line.name
        if line.person:
            name = line.person.casefold()
            people = [p["id"] for p in state["people"] if p["name"].casefold() == name]
            if name in seen_people or (people and not (
                len(people) == 1 and any(
                    m["entity_id"] == people[0] and m["storyline_id"] == line_id
                    and m["start_event"] is None and m["end_event"] is None
                    for m in state["members"]))):
                raise HTTPException(409, f"「{line.person}」同名或归属不明确，请核对人物，追加节点时可省略人物。")
            seen_people.add(name)
            if not people:
                result.people[line.person] = line_id
        if (any(line_id in n["storyline_ids"] for n in old.values())
                and line.events[0] not in titles):
            raise HTTPException(409, f"「{line.name}」已有节点，请把本线已有起点放在第一项。")
        previous = None
        for title in line.events:
            if title in titles:
                matches = titles[title]
                if previous is not None or len(matches) != 1 or line_id not in matches[0]["storyline_ids"]:
                    raise HTTPException(409, f"「{title}」已存在。只能以本线唯一同名节点为起点，其他节点请换名。")
                current = matches[0]["id"]
            else:
                current = new_ids.setdefault(title, first + len(new_ids))
                node = result.events.setdefault(current, {"title": title, "storyline_ids": []})
                node["storyline_ids"].append(line_id)
            if previous is not None:
                result.edges.add((previous, current))
            previous = current
        if len(line.events) == 1 and line.events[0] in titles:
            raise HTTPException(422, "请在已有起点之后列出新事件。")

    nodes, edges = old | result.events, old_edges | result.edges
    timeline.layers(nodes, edges)
    validate_times(conn, pid, nodes, edges)
    validate_assignments(conn, pid, nodes, edges)
    impacts = changes(conn, pid, (old, old_edges), (nodes, edges))
    # impact.changes labels one new event. Never present the remaining local IDs as persisted.
    for impact in impacts:
        if impact["storyline_id"] in result.lines:
            impact["scope"] = result.lines[impact["storyline_id"]]
            impact["storyline_id"] = None
        impact["locations"] = [re.sub(r"#(\d+) ", lambda m: "新事件 " if int(m[1]) in result.events
                                      else m[0], label) for label in impact["locations"]]
    return result, impacts


def commit(conn, pid, addition):
    ids = {}
    for temp, name in addition.lines.items():
        ids[temp] = conn.execute("INSERT INTO storylines(project_id,name) VALUES(?,?)", (pid, name)).lastrowid
    for name, line in addition.people.items():
        person = conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,'人物',?)",
                              (pid, name)).lastrowid
        conn.execute("INSERT INTO entity_storylines(project_id,entity_id,storyline_id) VALUES(?,?,?)",
                     (pid, person, ids.get(line, line)))
    events = {}
    for temp, event in addition.events.items():
        real = conn.execute("INSERT INTO story_events(project_id,title,description) VALUES(?,?,'')",
                            (pid, event["title"])).lastrowid
        events[temp] = real
        conn.executemany("INSERT INTO event_storylines(project_id,event_id,storyline_id) VALUES(?,?,?)",
                         [(pid, real, ids.get(line, line)) for line in event["storyline_ids"]])
    conn.executemany("INSERT INTO story_order(project_id,earlier,later) VALUES(?,?,?)",
                     [(pid, events.get(a, a), events[b]) for a, b in addition.edges])
    bump(conn, pid)


def check_revision(conn, pid, expected):
    require_project(conn, pid)
    if revision(conn, pid) != expected:
        raise HTTPException(409, "时间轴已变化，请刷新后重新生成方案。")


def signature(conn, pid, state, lines, impacts):
    return reference(conn, "timeline-plan", [pid, state["revision"], state["knowledge_revision"],
                                             state["people"], [line.model_dump() for line in lines], impacts])


@router.post("")
def preview(project_id: int, body: Request) -> Plan:
    with closing(get_connection()) as conn:
        check_revision(conn, project_id, body.revision)
    lines = extract(body.text)  # Never hold a transaction open during inference.
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        check_revision(conn, project_id, body.revision)
        state = timeline.read(conn, project_id)
        if re.search(r"追加|续写|(?:之后|以后|后)[，,]?\s*(?:添加|新增|加)", body.text):
            known = {line["name"]: line["id"] for line in state["storylines"]}
            for line in lines:
                branch = known.get(line.name)
                if branch is None or not any(
                    branch in event["storyline_ids"] and event["title"] == line.events[0]
                    for event in state["events"]
                ):
                    raise HTTPException(422, "追加情节必须指定已有线路和本线起点。"+EXAMPLE)
        _, impacts = prepare(conn, project_id, state, lines)
        token = signature(conn, project_id, state, lines, impacts)
        return Plan(plan_id=token, revision=body.revision, lines=lines, changes=impacts)


@router.post("/confirm")
def confirm(project_id: int, body: Plan):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        check_revision(conn, project_id, body.revision)
        state = timeline.read(conn, project_id)
        token = signature(conn, project_id, state, body.lines, body.changes)
        if not hmac.compare_digest(body.plan_id, token):
            raise HTTPException(409, "方案或设定已变化，请重新预览并确认。")
        addition, impacts = prepare(conn, project_id, state, body.lines)
        if impacts != body.changes:
            raise HTTPException(409, "情节影响已变化，请重新预览并确认。")
        commit(conn, project_id, addition)
        return timeline.read(conn, project_id)
