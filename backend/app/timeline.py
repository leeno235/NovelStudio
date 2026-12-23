"""Project-scoped story order. Edges mean strictly earlier, never chapter order."""
from contextlib import closing
from graphlib import CycleError, TopologicalSorter

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .database import get_connection
from .settings import require_project
from .story_time import create_time_tables, validate_times
from .impact import changes
from .storylines import bump, catalog, check_lines, create_line_tables, transfers, validate_assignments
from .review import reference, revision

router = APIRouter(prefix="/api/projects/{project_id}/timeline")


def create_timeline_tables(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS story_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        title TEXT NOT NULL, description TEXT NOT NULL,
        chapter TEXT, source_id INTEGER REFERENCES settings(id) ON DELETE SET NULL,
        UNIQUE(project_id,id)
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS story_order (
        project_id INTEGER NOT NULL,
        earlier INTEGER NOT NULL, later INTEGER NOT NULL,
        PRIMARY KEY(project_id,earlier,later), CHECK(earlier<>later),
        FOREIGN KEY(project_id,earlier) REFERENCES story_events(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,later) REFERENCES story_events(project_id,id) ON DELETE CASCADE
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS story_revisions (
        project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL
    )""")


    create_time_tables(conn)
    create_line_tables(conn)


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid",str_strip_whitespace=True)
    revision: int = Field(ge=0)
    title: str = Field(min_length=1,max_length=180)
    description: str = Field(default="",max_length=16000)
    chapter: str | None = None
    source_id: int | None = None
    storyline_ids: list[int] | None = None
    predecessors: list[int] = Field(default_factory=list)
    successors: list[int] = Field(default_factory=list)


def layers(nodes, edges):
    graph=TopologicalSorter()
    for node in nodes:
        graph.add(node)
    for a,b in edges:
        graph.add(b,a)
    try:
        graph.prepare()
    except CycleError as exc:
        chain=" → ".join(nodes[i]["title"] for i in exc.args[1])
        raise HTTPException(409,"事件先后形成循环，未保存："+chain) from None
    result=[]
    while graph.is_active():
        ready=sorted(graph.get_ready())
        result.append(ready)
        graph.done(*ready)
    return result


def read(conn,pid):
    require_project(conn,pid)
    nodes={r["id"]:dict(r) for r in conn.execute(
        "SELECT id,title,description,chapter,source_id FROM story_events WHERE project_id=? ORDER BY id",(pid,))}
    edges=[tuple(r) for r in conn.execute(
        "SELECT earlier,later FROM story_order WHERE project_id=? ORDER BY earlier,later",(pid,))]
    chapters=[dict(r) for r in conn.execute("""
        SELECT kind AS id,json_extract(content,'$.title') AS title,json_extract(content,'$.area') AS area
        FROM writing_chapters WHERE project_id=? AND NOT json_extract(content,'$.removed')
        ORDER BY area,json_extract(content,'$.position')""",(pid,))]
    facts=[dict(r) for r in conn.execute("""
        SELECT s.id,e.name||' · '||s.attribute AS title,s.value FROM settings s
        JOIN entities e ON e.id=s.entity_id AND e.project_id=s.project_id
        WHERE s.project_id=? AND e.section='剧情' AND s.deleted_at IS NULL ORDER BY s.id""",(pid,))]
    return dict(revision=revision(conn,pid),events=list(nodes.values()),edges=edges,
                layers=layers(nodes,edges),chapters=chapters,facts=facts,handovers=transfers(conn,pid),**catalog(conn,pid,nodes))


@router.get("")
def timeline(project_id:int):
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN")
        return read(conn,project_id)


def apply(project_id, expected, event_id=None, event=None, swap=None, *, preview=False, proof=None):
    with closing(get_connection()) as conn,conn:
        conn.execute("BEGIN" if preview else "BEGIN IMMEDIATE")
        state=read(conn,project_id)
        if state["revision"]!=expected:
            raise HTTPException(409,"时间轴已在其他窗口修改，请刷新后重新核对")
        nodes={e["id"]:e for e in state["events"]}
        before = nodes.copy()
        edges=set(state["edges"])
        previous = edges.copy()
        original_id = event_id
        if event_id is not None and event_id not in nodes:
            raise HTTPException(404,"当前作品没有这个事件")
        if swap is not None:
            order=[step[0] for step in state["layers"]]
            if len(order)!=len(nodes) or swap not in nodes or abs(order.index(event_id)-order.index(swap))!=1:
                raise HTTPException(409,"仅可交换单线时间轴中的相邻事件")
            mapping={event_id:swap,swap:event_id}
            edges={(mapping.get(a,a),mapping.get(b,b)) for a,b in edges}
        elif event is None:
            if conn.execute("""SELECT 1 FROM setting_times t JOIN settings s ON s.id=t.setting_id
                WHERE t.project_id=? AND s.deleted_at IS NULL AND (t.start_event=? OR t.end_event=?)""",
                (project_id,event_id,event_id)).fetchone():
                raise HTTPException(409,"仍有正式设定引用这个节点，请先调整设定的时间范围")
            # Preserve the established order of surviving events on either side.
            parents={a for a,b in edges if b==event_id}
            after={b for a,b in edges if a==event_id}
            edges={edge for edge in edges if event_id not in edge}|{(a,b) for a in parents for b in after}
            del nodes[event_id]
        else:
            linked=set(event.predecessors+event.successors)
            if event_id in linked or linked-set(nodes):
                raise HTTPException(422,"不能引用自身或其他作品的事件")
            old=nodes.get(event_id,{})
            for field,choices in (("chapter","chapters"),("source_id","facts")):
                value=getattr(event,field)
                if value is not None and value!=old.get(field) and value not in {r["id"] for r in state[choices]}:
                    raise HTTPException(422,"所选出处已不可用，请重新选择")
            if event_id is None:
                # Preview without inserting. Translate this local placeholder only on commit.
                event_id=max(nodes, default=0)+1
            ids = old.get("storyline_ids",[]) if event.storyline_ids is None else event.storyline_ids
            check_lines(conn,project_id,ids)
            nodes[event_id]={"title":event.title,"storyline_ids":sorted(ids)}
            edges={edge for edge in edges if event_id not in edge}
            edges.update((a,event_id) for a in event.predecessors)
            edges.update((event_id,b) for b in event.successors)
        layers(nodes,edges)
        validate_times(conn,project_id,nodes,edges)
        validate_assignments(conn,project_id,nodes,edges)
        impact = changes(conn,project_id,(before,previous),(nodes,edges))
        token = reference(conn, "timeline", [project_id, expected, original_id, swap, state["knowledge_revision"],
                                            event.model_dump() if event else None, impact])
        if preview:
            return {"proof":token,"changes":impact,"revision":expected}
        if proof is not None and proof != token:
            raise HTTPException(409,"预览已失效，资料或改动已变化，请重新核对")
        if impact and not proof:
            raise HTTPException(409,"改动影响已生效设定，请先预览并确认范围变化")

        if event is not None:
            fields=(event.title,event.description,event.chapter,event.source_id)
            if original_id is None:
                real_id=conn.execute("""INSERT INTO story_events
                    (title,description,chapter,source_id,project_id) VALUES(?,?,?,?,?)""",
                    (*fields,project_id)).lastrowid
                edges={(real_id if a==event_id else a,real_id if b==event_id else b) for a,b in edges}
            else:
                conn.execute("""UPDATE story_events SET title=?,description=?,chapter=?,source_id=?
                    WHERE project_id=? AND id=?""",(*fields,project_id,event_id))
            target = real_id if original_id is None else event_id
            conn.execute("DELETE FROM event_storylines WHERE project_id=? AND event_id=?",(project_id,target))
            conn.executemany("INSERT INTO event_storylines VALUES(?,?,?)",[(project_id,target,n) for n in ids])
        elif swap is None:
            conn.execute("DELETE FROM story_events WHERE project_id=? AND id=?",(project_id,event_id))
        conn.executemany("DELETE FROM story_order WHERE project_id=? AND earlier=? AND later=?",
                         [(project_id,a,b) for a,b in previous-edges])
        conn.executemany("INSERT INTO story_order(project_id,earlier,later) VALUES(?,?,?)",
                         [(project_id,a,b) for a,b in edges-previous])
        bump(conn,project_id)
        return read(conn,project_id)


@router.post("")
def add_event(project_id:int,event:Event,preview:bool=False,proof:str|None=None):
    return apply(project_id,event.revision,event=event,preview=preview,proof=proof)


@router.put("/{event_id}")
def edit_event(project_id:int,event_id:int,event:Event,preview:bool=False,proof:str|None=None):
    return apply(project_id,event.revision,event_id,event,preview=preview,proof=proof)


@router.delete("/{event_id}")
def remove_event(project_id:int,event_id:int,revision:int,preview:bool=False,proof:str|None=None):
    return apply(project_id,revision,event_id,preview=preview,proof=proof)


@router.post("/{event_id}/swap/{other_id}")
def swap_events(project_id:int,event_id:int,other_id:int,revision:int,preview:bool=False,proof:str|None=None):
    return apply(project_id,revision,event_id,swap=other_id,preview=preview,proof=proof)
