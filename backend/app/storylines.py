"""Author-confirmed storylines, identities and grants, independent of story order."""
from collections import defaultdict
from contextlib import closing

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .database import get_connection
from .review import fingerprint, revision
from .story_time import covered_nodes, covers, expand, graph, trace

router = APIRouter(prefix="/api/projects/{project_id}/storylines")


def create_line_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS storylines (
        id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        name TEXT NOT NULL, UNIQUE(project_id,name), UNIQUE(project_id,id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS event_storylines (
        project_id INTEGER NOT NULL, event_id INTEGER NOT NULL, storyline_id INTEGER NOT NULL,
        PRIMARY KEY(project_id,event_id,storyline_id),
        FOREIGN KEY(project_id,event_id) REFERENCES story_events(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,storyline_id) REFERENCES storylines(project_id,id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS entity_storylines (
        id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, entity_id INTEGER NOT NULL, storyline_id INTEGER NOT NULL,
        start_event INTEGER, end_event INTEGER,
        FOREIGN KEY(project_id,entity_id) REFERENCES entities(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,storyline_id) REFERENCES storylines(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,start_event) REFERENCES story_events(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,end_event) REFERENCES story_events(project_id,id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS setting_visibility (
        project_id INTEGER NOT NULL, setting_id INTEGER PRIMARY KEY, mode TEXT NOT NULL CHECK(mode IN ('shared','lines','pending')),
        FOREIGN KEY(project_id,setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS setting_storylines (
        project_id INTEGER NOT NULL, setting_id INTEGER NOT NULL, storyline_id INTEGER NOT NULL,
        PRIMARY KEY(project_id,setting_id,storyline_id),
        FOREIGN KEY(project_id,setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,storyline_id) REFERENCES storylines(project_id,id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS entity_relations (
        project_id INTEGER NOT NULL, setting_id INTEGER PRIMARY KEY, target_entity_id INTEGER NOT NULL,
        FOREIGN KEY(project_id,setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,target_entity_id) REFERENCES entities(project_id,id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS handovers (
        project_id INTEGER NOT NULL, old_setting_id INTEGER NOT NULL UNIQUE, new_setting_id INTEGER PRIMARY KEY,
        event_id INTEGER NOT NULL, from_line INTEGER NOT NULL, to_line INTEGER NOT NULL,
        FOREIGN KEY(project_id,old_setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,new_setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,event_id) REFERENCES story_events(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,from_line) REFERENCES storylines(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,to_line) REFERENCES storylines(project_id,id) ON DELETE CASCADE)""")


def knowledge_revision(conn, pid):
    epoch = conn.execute("SELECT epoch FROM storage_state WHERE singleton=1").fetchone()[0]
    material = [epoch, [tuple(r) for r in conn.execute(
        "SELECT id,version FROM settings WHERE project_id=? AND deleted_at IS NULL ORDER BY id", (pid,))]]
    rules = [tuple(r) for r in conn.execute("""SELECT instance_id,version,definition_id,definition_version
        FROM relation_instances WHERE project_id=? ORDER BY instance_id,version""", (pid,))]
    if rules:
        material.append(rules)
    return fingerprint(material)


def catalog(conn, pid, nodes):
    lines = [dict(r) for r in conn.execute("SELECT id,name FROM storylines WHERE project_id=? ORDER BY id", (pid,))]
    people = [dict(r) for r in conn.execute(
        "SELECT id,name FROM entities WHERE project_id=? AND section='人物' ORDER BY name,id", (pid,))]
    members = [dict(r) for r in conn.execute(
        "SELECT * FROM entity_storylines WHERE project_id=? ORDER BY id", (pid,))]
    for node in nodes.values():
        node["storyline_ids"] = []
    for event, line in conn.execute(
        "SELECT event_id,storyline_id FROM event_storylines WHERE project_id=? ORDER BY storyline_id", (pid,)):
        if event in nodes:
            nodes[event]["storyline_ids"].append(line)
    return dict(storylines=lines, people=people, members=members, knowledge_revision=knowledge_revision(conn,pid))


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(ge=0)


class Storyline(Change):
    name: str = Field(min_length=1, max_length=80)


class Member(Change):
    storyline_id: int = Field(gt=0)
    entity_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    start_event: int | None = None
    end_event: int | None = None


def begin(conn, pid, expected):
    from .settings import require_project
    conn.execute("BEGIN IMMEDIATE")
    require_project(conn,pid)
    if revision(conn,pid) != expected:
        raise HTTPException(409,"时间轴或归属已变化，请刷新后重新核对")


def bump(conn,pid):
    conn.execute("""INSERT INTO story_revisions VALUES(?,1)
        ON CONFLICT(project_id) DO UPDATE SET revision=revision+1""",(pid,))


def check_lines(conn,pid,ids):
    known = {r[0] for r in conn.execute("SELECT id FROM storylines WHERE project_id=?", (pid,))}
    if len(set(ids)) != len(ids) or set(ids)-known:
        raise HTTPException(422,"情节线重复或不属于当前作品")


@router.post("")
def new_line(project_id:int, body:Storyline):
    return save_line(project_id, body)


@router.put("/{line_id}")
def rename_line(project_id:int, line_id:int, body:Storyline):
    return save_line(project_id, body, line_id)


def save_line(pid, body, line_id=None):
    with closing(get_connection()) as conn, conn:
        begin(conn,pid,body.revision)
        if conn.execute("SELECT 1 FROM storylines WHERE project_id=? AND name=?", (pid,body.name)).fetchone():
            raise HTTPException(409,"此情节线名称已使用")
        if line_id is None:
            line_id = conn.execute("INSERT INTO storylines(project_id,name) VALUES(?,?)",(pid,body.name)).lastrowid
        else:
            check_lines(conn,pid,[line_id])
            conn.execute("UPDATE storylines SET name=? WHERE project_id=? AND id=?", (body.name,pid,line_id))
        bump(conn,pid)
        return dict(id=line_id,revision=body.revision+1)


@router.post("/members")
def enroll(project_id:int, body:Member):
    pid, person = project_id, body.entity_id
    with closing(get_connection()) as conn, conn:
        begin(conn,pid,body.revision)
        check_lines(conn,pid,[body.storyline_id])
        nodes,edges = graph(conn,pid)
        active = covers(body.start_event,body.end_event,nodes,edges)
        if person is None and body.name:
            person = conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,'人物',?)",
                                  (pid,body.name)).lastrowid
        elif body.name or not conn.execute("SELECT 1 FROM entities WHERE project_id=? AND id=? AND section='人物'",
                                           (pid,person)).fetchone():
            raise HTTPException(422,"请明确选择本作品人物或新建人物")
        for a,b in conn.execute("""SELECT start_event,end_event FROM entity_storylines
                WHERE project_id=? AND entity_id=? AND storyline_id=?""",(pid,person,body.storyline_id)):
            if a is None or body.start_event is None or active & covers(a,b,nodes,edges):
                raise HTTPException(409,"人物在此线的参与时期已登记或重叠")
        conn.execute("""INSERT INTO entity_storylines(project_id,entity_id,storyline_id,start_event,end_event)
                      VALUES(?,?,?,?,?)""",(pid,person,body.storyline_id,body.start_event,body.end_event))
        bump(conn,pid)
        return dict(id=person,revision=body.revision+1)


class Access:
    """Compute grants on the unpruned graph. A member alone never grants access."""
    def __init__(self, conn, pid, nodes, edges, positions):
        self.events = {n:set(row["storyline_ids"]) for n,row in nodes.items()}
        expanded, links = expand(nodes,edges,positions)
        self.members = defaultdict(set)
        for person,line,a,b in conn.execute("""SELECT entity_id,storyline_id,start_event,end_event
                FROM entity_storylines WHERE project_id=?""",(pid,)):
            self.members[person,line].update(covered_nodes(a,b,expanded,links))
        self.grants = defaultdict(set)
        for sid,line in conn.execute("SELECT setting_id,storyline_id FROM setting_storylines WHERE project_id=?", (pid,)):
            self.grants[sid].add(line)
        self.shared = {r[0] for r in conn.execute(
            "SELECT setting_id FROM setting_visibility WHERE project_id=? AND mode='shared'", (pid,))}
        self.holders = dict(conn.execute("SELECT setting_id,target_entity_id FROM entity_relations WHERE project_id=?", (pid,)))
        self.objects = {r[0] for r in conn.execute(
            "SELECT DISTINCT entity_id FROM settings WHERE project_id=? AND attribute='持有人' AND deleted_at IS NULL", (pid,))}

    def at(self, pos):
        if isinstance(pos,str):
            a,b,_ = map(int,pos.split(":"))
            return self.events[a] & self.events[b]
        return self.events.get(pos,set())

    def visible(self, winners, pos, line):
        if line not in self.at(pos):
            return {}
        result = {}
        authorized = defaultdict(set)
        for r in winners.values():
            if (r["attr"]=="持有人" and line in self.grants[r["id"]]
                    and pos in self.members[self.holders.get(r["id"]),line]):
                authorized[r["entity_id"]].add(r["id"])
        for key,row in winners.items():
            sid = row["id"]
            if sid not in self.shared and line not in self.grants[sid]:
                continue
            if row["entity_id"] in self.objects:
                visible = authorized[row["entity_id"]]
                if not visible or (row["attr"]=="持有人" and sid not in visible):
                    continue
            result[key] = row
        return result


def access_at(conn,pid,focus):
    nodes,edges = graph(conn,pid)
    catalog(conn,pid,nodes)
    return Access(conn,pid,nodes,edges,[focus])


def protect_transfer(conn,pid,sid):
    if conn.execute("SELECT 1 FROM handovers WHERE project_id=? AND (old_setting_id=? OR new_setting_id=?)",
                    (pid,sid,sid)).fetchone():
        raise HTTPException(409,"此记录已关联交接，不能单独修改或删除")


def check_holding_end(conn, pid, sid, event):
    """Shorten only an open interval. Its origin, grants and incoming event stay immutable."""
    row = conn.execute("""SELECT s.entity_id,s.value,coalesce(t.start_position,t.start_event) AS start,
            h.event_id AS received,h.to_line
        FROM settings s LEFT JOIN setting_times t ON t.setting_id=s.id
        LEFT JOIN handovers h ON h.project_id=s.project_id AND h.new_setting_id=s.id
        WHERE s.project_id=? AND s.id=? AND s.deleted_at IS NULL AND s.attribute='持有人'
        AND s.global_end IS NULL AND t.end_event IS NULL AND NOT EXISTS
          (SELECT 1 FROM handovers WHERE project_id=s.project_id AND old_setting_id=s.id)""",
        (pid,sid)).fetchone()
    if (not row or not event or row["start"] == event
            or event not in covers(row["start"],None,*graph(conn,pid))):
        raise HTTPException(409,"只能在持有开始之后结束仍开放的记录。")
    access = access_at(conn,pid,event)
    lines = access.grants[sid]
    holder = access.holders.get(sid)
    if not lines and not holder and not row["received"] and sid not in access.shared:
        return None
    if len(lines) != 1 or not holder:
        raise HTTPException(409,"请核对这条持有记录的归属。")
    line = next(iter(lines))
    if (line not in access.at(event) or event not in access.members[holder,line]
            or row["received"] and (row["received"] != row["start"] or row["to_line"] != line)):
        raise HTTPException(409,"结束位置与持有人的线路、参与时期或原记录不符。")
    return line


def holder_coverage(nodes, edges, access, person, line, start, end):
    active = covers(start,end,nodes,edges)
    return dict(temporal=[n for n in nodes if n in active],
                visible=[n for n in nodes if n in active and line in access.at(n)
                         and n in access.members[person,line]])


def annotate_settings(conn,pid,items):
    """Author-only metadata. The restricted retrieval path never reads original_text."""
    if not items:
        return items
    modes = dict(conn.execute("SELECT setting_id,mode FROM setting_visibility WHERE project_id=?",(pid,)))
    transfers = dict(conn.execute("SELECT new_setting_id,old_setting_id FROM handovers WHERE project_id=?",(pid,)))
    nodes,edges = graph(conn,pid)
    catalog(conn,pid,nodes)
    access = Access(conn,pid,nodes,edges,[])
    for item in items:
        sid = item["id"]
        person = access.holders.get(sid)
        ids = sorted(access.grants[sid])
        item.update(visibility=modes.get(sid,"pending"),storyline_ids=ids,holder_id=person,
                    handover_from=transfers.get(sid))
        if person and len(ids)==1:
            item["coverage"] = holder_coverage(nodes,edges,access,person,ids[0],item["start_event"],item["end_event"])
    return items


def validate_selection(conn,pid,item):
    ids = item["storyline_ids"]
    if (item["visibility"]=="lines") != bool(ids):
        raise HTTPException(422,"请核对可见范围与指定线路")
    check_lines(conn,pid,ids)
    if item["replace_setting_id"]:
        protect_transfer(conn,pid,item["replace_setting_id"])
    person, old, start = item["holder_id"], item["handover_from"], item["start_event"]
    if (old is None) != (item["handover_version"] is None):
        raise HTTPException(422,"需要同时确认原持有记录及其版本")
    if item["attribute"]!="持有人" or (item["visibility"]=="pending" and not person and not old):
        if person or old:
            raise HTTPException(422,"仅持有命题能指定持有人或交接")
        return
    if len(ids)!=1 or not person or start is None:
        raise HTTPException(422,"持有关系请指定一条线、持有人档案和开始位置")
    access = access_at(conn,pid,start)
    line = ids[0]
    if not conn.execute("SELECT 1 FROM entities WHERE project_id=? AND id=? AND section='人物' AND name=?",
                        (pid,person,item["value"])).fetchone() or start not in access.members[person,line] or line not in access.at(start):
        raise HTTPException(409,"持有人身份、参与时期或事件归属与所选线路不一致")
    nodes,edges = graph(conn,pid)
    item["coverage"] = holder_coverage(nodes,edges,access,person,line,start,item["end_event"])
    if not old:
        return
    prior = conn.execute("""SELECT s.value,s.version,s.input_id,coalesce(t.start_position,t.start_event) AS start
        FROM settings s JOIN setting_times t ON t.setting_id=s.id
        WHERE s.project_id=? AND s.entity_id=? AND s.id=? AND s.attribute='持有人'
        AND s.deleted_at IS NULL AND t.end_event IS NULL""",(pid,item["entity_id"],old)).fetchone()
    sender = access.holders.get(old)
    if (not prior or prior["version"]!=item["handover_version"] or not isinstance(start,int)
            or item["replace_setting_id"] or item["end_event"] is not None or prior["start"]==start
            or sender==person or len(access.grants[old])!=1):
        raise HTTPException(409,"请核对同一物件的开放持有记录、交接节点及双方身份")
    covers(prior["start"],start,*graph(conn,pid))
    origin = next(iter(access.grants[old]))
    if origin not in access.at(start) or start not in access.members[sender,origin]:
        raise HTTPException(409,"交接节点必须包含双方的有效归属")
    item["handover"] = dict(previous=dict(prior),sender=sender,from_line=origin,to_line=line)
    item["coverage"]["previous"] = holder_coverage(nodes,edges,access,sender,origin,prior["start"],start)


def save_grants(conn,pid,sid,item):
    for table in ("setting_visibility","setting_storylines","entity_relations"):
        conn.execute(f"DELETE FROM {table} WHERE project_id=? AND setting_id=?", (pid,sid))
    conn.execute("INSERT INTO setting_visibility VALUES(?,?,?)",(pid,sid,item["visibility"]))
    conn.executemany("INSERT INTO setting_storylines VALUES(?,?,?)",[(pid,sid,n) for n in item["storyline_ids"]])
    if item["holder_id"]:
        conn.execute("INSERT INTO entity_relations VALUES(?,?,?)",(pid,sid,item["holder_id"]))
    if item.get("handover"):
        hand = item["handover"]
        conn.execute("INSERT INTO handovers VALUES(?,?,?,?,?,?)",
                     (pid,item["handover_from"],sid,item["start_event"],hand["from_line"],hand["to_line"]))


def validate_assignments(conn,pid,nodes,edges):
    if "storyline_ids" not in next(iter(nodes.values()),{}):
        catalog(conn,pid,nodes)
    rows = list(conn.execute("""SELECT r.setting_id,r.target_entity_id,l.storyline_id,
        coalesce(t.start_position,t.start_event) FROM entity_relations r
        JOIN settings s ON s.id=r.setting_id JOIN setting_storylines l ON l.setting_id=r.setting_id
        LEFT JOIN setting_times t ON t.setting_id=r.setting_id WHERE r.project_id=? AND s.deleted_at IS NULL""",(pid,)))
    access = Access(conn,pid,nodes,edges,[r[3] for r in rows])
    for _,person,line,start in rows:
        if line not in access.at(start) or start not in access.members[person,line]:
            raise HTTPException(409,"改动会使持有起点的线路或人物归属失效")
    for old,event,line in conn.execute("SELECT old_setting_id,event_id,from_line FROM handovers WHERE project_id=?", (pid,)):
        if line not in access.at(event) or event not in access.members[access.holders[old],line]:
            raise HTTPException(409,"改动会使交接双方的线路或参与时期失效")


def transfers(conn,pid,line=None):
    """A handover is an event, never an interval. Return only the confirmed relation."""
    return [dict(r) for r in conn.execute("""SELECT h.event_id,h.from_line,h.to_line,
            b.entity_id,b.subject,a.value AS sender,b.value AS recipient
        FROM handovers h JOIN settings a ON a.id=h.old_setting_id AND a.project_id=h.project_id
        JOIN settings b ON b.id=h.new_setting_id AND b.project_id=h.project_id
        WHERE h.project_id=? AND (? IS NULL OR h.from_line=? OR h.to_line=?) ORDER BY h.new_setting_id""",
        (pid,line,line,line))]


def evidence(conn,pid,focus,line,*,at_point=False,subject="",text="",allow_unbound=True):
    if at_point:
        if focus is None:
            raise HTTPException(409,"请先选择要核对交接的时间位置")
        reached = {focus}
    else:
        nodes,edges = graph(conn,pid)
        _,links = expand(nodes,edges,[focus])
        reached = trace(links,focus,True) if focus is not None else set(nodes)
    rows=[r for r in transfers(conn,pid,line) if r["event_id"] in reached]
    def names(row):
        return {row["subject"], row["sender"], row["recipient"]}
    mentioned = {subject} if subject else {s for row in rows for s in names(row) if s in text}
    return [f"[交接依据 #{r['event_id']}] {r['sender']}将{r['subject']}交给{r['recipient']}"
            for r in rows if (allow_unbound and not mentioned) or mentioned.intersection(names(r))]
