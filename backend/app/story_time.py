"""Story-time scope is independent of edit versions and chapter presentation order."""
from collections import defaultdict, deque
from fastapi import HTTPException
from typing import Annotated
from pydantic import Field
import re

# Whole events keep their integer IDs. A gap is keyed by its directed edge and
# a fixed-point fraction in ten-thousandths, independent of layout and zoom.
GAP = r"^[1-9][0-9]{0,18}:[1-9][0-9]{0,18}:[1-9][0-9]{0,3}$"
Position = Annotated[int,Field(strict=True,gt=0)] | Annotated[str,Field(pattern=GAP)]


def anchor(pos):
    return int(pos.split(":")[0]) if isinstance(pos,str) else pos


def expand(events,edges,positions):
    """Subdivide only in memory, so graph traversal also compares positions inside an edge."""
    groups=defaultdict(list)
    links=set(edges)
    for pos in set(positions):
        if not isinstance(pos,str):
            continue
        if not re.fullmatch(GAP,pos):
            raise HTTPException(409,"时间位置格式无效，请重新选择")
        a,b,tick=map(int,pos.split(":"))
        if (a,b) not in links or a not in events or b not in events:
            raise HTTPException(409,"时间段已失效或仍被设定引用，请检查两个端点和先后关系")
        groups[a,b].append((tick,pos))
    if not groups:
        return events,edges
    nodes=dict(events)
    for (a,b),points in groups.items():
        links.remove((a,b))
        last=a
        for tick,pos in sorted(points):
            nodes[pos]=None
            links.add((last,pos))
            last=pos
        links.add((last,b))
    return nodes,list(links)


def describe(pos):
    if isinstance(pos,int):
        return f"#{pos}"
    a,b,tick=pos.split(":")
    return f"#{a} → #{b} 的 {int(tick)/100:g}%"


def observed_position(pos):
    """A position inside an edge does not authorize its future endpoint."""
    if isinstance(pos, int):
        return f"#{pos}"
    origin, _, tick = pos.split(":")
    return f"#{origin} 之后的段内位置 {int(tick)/100:g}%"


def create_time_tables(conn):
    conn.execute("DROP INDEX IF EXISTS active_entity_attribute")
    conn.execute("""CREATE TABLE IF NOT EXISTS setting_times (
        project_id INTEGER NOT NULL,
        setting_id INTEGER PRIMARY KEY,
        start_event INTEGER NOT NULL,
        end_event INTEGER,
        FOREIGN KEY(project_id,setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,start_event) REFERENCES story_events(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,end_event) REFERENCES story_events(project_id,id) ON DELETE CASCADE
    )""")
    columns={r[1] for r in conn.execute("PRAGMA table_info(setting_times)")}
    for field in ("start_position","end_position"):
        if field not in columns:
            conn.execute(f"ALTER TABLE setting_times ADD COLUMN {field} TEXT")
    columns={r[1] for r in conn.execute("PRAGMA table_info(setting_history)")}
    for field in ("start_event","end_event"):
        if field not in columns:
            conn.execute(f"ALTER TABLE setting_history ADD COLUMN {field} INTEGER")
    if "focus_event" not in {r[1] for r in conn.execute("PRAGMA table_info(setting_inputs)")}:
        conn.execute("ALTER TABLE setting_inputs ADD COLUMN focus_event INTEGER")


def trace(edges, start, reverse=False):
    neighbors=defaultdict(list)
    for a,b in edges:
        if reverse:
            a,b=b,a
        neighbors[a].append(b)
    seen=set()
    todo=[start]
    while todo:
        n=todo.pop()
        if n not in seen:
            seen.add(n)
            todo.extend(neighbors[n])
    return seen


def graph(conn,pid):
    events={r["id"]:dict(r) for r in conn.execute(
        "SELECT id,title,description FROM story_events WHERE project_id=? ORDER BY id",(pid,))}
    edges=[tuple(r) for r in conn.execute("SELECT earlier,later FROM story_order WHERE project_id=?",(pid,))]
    return events,edges


def covers(start,end,events,edges):
    nodes,links=expand(events,edges,[start,end])
    return covered_nodes(start,end,nodes,links)


def covered_nodes(start,end,events,edges):
    if start is None:
        if end is None:
            return set(events)
        if end not in events:
            raise HTTPException(409,"终止位置已失效，请重新核对")
        return set(events) - trace(edges,end)
    if start not in events or (end is not None and end not in events):
        raise HTTPException(409,"此时间节点已删除或不属于当前作品，请重新选择")
    if start==end:
        return {start}
    later=trace(edges,start)
    if end is None:
        return later
    if end not in later:
        raise HTTPException(409,"区间终点必须明确晚于起点，不能跨越顺序未定的分支")
    return (later & trace(edges,end,True))-{end}


def validate_times(conn,pid,events,edges):
    rows = timed_facts(conn,pid)
    nodes,links=expand(events,edges,[p for r in rows for p in (r["start_event"],r["end_event"])])
    for row in rows:
        covered_nodes(row["start_event"],row["end_event"],nodes,links)


def time_context(conn,pid,focus,storyline_id=None):
    events,edges=graph(conn,pid)
    expand(events,edges,[focus])
    origin=anchor(focus)
    if origin is not None and origin not in events:
        raise HTTPException(409,"对话时间节点已失效，请在时间轴重新选择")
    # Keep the closest predecessors when a long manuscript exceeds the prompt budget.
    if focus is None:
        shown=list(events)
    else:
        parents=defaultdict(list)
        for a,b in edges:
            parents[b].append(a)
        queue=deque([origin])
        visited=set()
        shown=[]
        while queue:
            n=queue.popleft()
            if n in visited:
                continue
            visited.add(n)
            shown.append(n)
            queue.extend(parents[n])
    if storyline_id is not None:
        from .storylines import catalog
        catalog(conn,pid,events)
        shown = [n for n in shown if storyline_id in events[n]["storyline_ids"]]
        for n in shown:
            # A joint event does not authorize free-form notes or a revealing title.
            events[n]["description"] = ""
            if len(events[n]["storyline_ids"]) > 1:
                events[n].update(title="共同事件",description="")
        if origin not in shown:
            raise HTTPException(409,"当前事件未授权此线")
    truncated=len(shown)>60
    shown=shown[:60]
    if isinstance(focus,str):
        tick=int(focus.split(":")[2])
        lines=[f"当前在 #{origin} {events[origin]['title']} 之后，至下一事件的 {tick/100:g}%。下一事件尚未发生。"]
    else:
        lines=["全局规划，区分各时期" if focus is None else f"当前事件 #{focus} {events[focus]['title']}"]
    if focus is not None:
        lines.append("时间判断仅供内部使用。当前状态已核实，正史中列出的当前设定此时都成立。"
                     "每条设定的开始时间只看该条自己的起点，不能沿用其他属性的时间或从查询位置倒推。"
                     "起点未知不影响当前判断，只是不能确定从什么时候开始。"
                     "当前状态只覆盖查询位置，过去的情况要看对应时期的资料，动作时间须有动作本身的证据。"
                     "本次未查到不能说成作者没写，也不能据此断言正文内容。")
    lines.extend(f"#{n} {events[n]['title']} {events[n]['description'][:160]}" for n in shown)
    relations=[f"#{a} 早于 #{b}" for a,b in edges if a in shown and b in shown]
    lines.extend(relations[:180])
    if truncated or len(relations)>180:
        lines.append("仅展示部分事件或关系，未列出不代表不存在")
    return "\n".join(lines) if events else ""


def timed_facts(conn,pid):
    return [dict(r) for r in conn.execute("""SELECT s.id,s.entity_id,lower(s.attribute) AS attr,
          s.subject,s.attribute,s.value,s.version,s.input_id,s.series_id,
          coalesce(t.start_position,t.start_event) AS start_event,coalesce(t.end_position,t.end_event,s.global_end) AS end_event
          FROM settings s LEFT JOIN setting_times t ON t.setting_id=s.id
          WHERE s.project_id=? AND s.deleted_at IS NULL ORDER BY s.id""",(pid,))]


def effective(rows, events, edges, positions):
    """Resolve point > interval > global on the complete graph before any scope restriction."""
    nodes,links=expand(events,edges,[*positions, *(p for r in rows for p in (r["start_event"],r["end_event"]))])
    if not positions <= nodes.keys():
        raise HTTPException(409,"所选时间位置不存在")
    chosen={pos:{} for pos in positions}
    def priority(row):
        start,end=row["start_event"],row["end_event"]
        return 0 if start is None else (2 if start==end else 1)
    levels = defaultdict(list)
    for row in rows:
        key = (row["entity_id"],row["attr"],row.get("series_id",0))
        levels[key].append(row)
    for group in levels.values():
        best = {}
        for row in sorted(group,key=priority,reverse=True):
            active = positions & covered_nodes(row["start_event"],row["end_event"],nodes,links)
            for pos in active:
                if best.setdefault(pos,priority(row)) == priority(row):
                    chosen[pos][row["id"]] = row
    return chosen


def period_label(start, end, focus, storyline_id, events=None):
    """Render an already visible fact, without revealing a hidden boundary."""
    if focus is None:
        if start is None:
            return "全局" if end is None else f"全局，至 {describe(end)} 前"
        if start==end:
            return f"仅 {describe(start)}"
        return f"从 {describe(start)} 起"+(f" 至 {describe(end)} 前" if end else "")
    if start is None:
        return "全局（未提供起点）"
    if start==end:
        return f"仅此位置 {observed_position(focus)} 有效"
    if storyline_id is not None:
        # A grant on the current value does not grant its origin.
        return "当前有效（未提供起点）"
    if isinstance(start,int) and events and start in events:
        # Bind the name to this fact, even when unrelated attributes start earlier.
        return f"有效期起点 {describe(start)}「{events[start]['title']}」"
    # The far endpoint of the current edge is still in the future.
    # Earlier edges have been traversed, so keep both ends to distinguish forks.
    same_edge=(isinstance(start,str) and isinstance(focus,str)
               and start.rsplit(":",1)[0]==focus.rsplit(":",1)[0])
    return f"有效期起点 {observed_position(start) if same_edge else describe(start)}"


def time_filter(conn,pid,focus,storyline_id=None):
    rows=timed_facts(conn,pid)
    events=None
    if focus is not None:
        events,edges=graph(conn,pid)
        winners=effective(rows,events,edges,{focus})[focus]
        if storyline_id is not None:
            from .storylines import access_at
            access = access_at(conn,pid,focus)
            if storyline_id not in access.at(focus):
                raise HTTPException(409,"当前位置没有该线归属，请重新选择")
            winners = access.visible(winners,focus,storyline_id)
        rows=winners.values()
    elif storyline_id is not None:
        raise HTTPException(409,"本线查询需要明确时间位置")
    labels={r["id"]:period_label(r["start_event"],r["end_event"],focus,storyline_id,events) for r in rows}
    conn.create_function("in_story_time",1,lambda n:int(n in labels))
    return labels
