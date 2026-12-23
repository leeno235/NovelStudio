"""Read-only comparison of two story graphs over the discrete 1..9999 edge ticks."""
from collections import defaultdict

from .storylines import Access
from .story_time import effective, timed_facts


def partitions(nodes, links, endpoints):
    # An interval cannot change inside an open span with no boundary.
    ticks = {edge: {0, 10000} for edge in links}
    for pos in endpoints:
        if isinstance(pos, str):
            a, b, tick = map(int, pos.split(":"))
            ticks[a, b].add(tick)
    samples = {n: n for n in nodes}
    for (a,b), cuts in sorted(ticks.items()):
        start = 0
        for stop in sorted(cuts)[1:]:
            if stop-start > 1:
                samples[f"{a}:{b}:{start+1}"] = (a,b,start+1,stop-1)
            if stop != 10000:
                samples[f"{a}:{b}:{stop}"] = (a,b,stop,stop)
            start = stop
    return samples


def describe_locations(locations, nodes, new_id):
    def name(n):
        return ("新事件" if n == new_id else f"#{n}") + " " + nodes[n]["title"]
    labels = []
    spans = []
    for entry in locations:
        if isinstance(entry, int):
            labels.append(name(entry))
        else:
            a,b,start,end = entry
            if spans and spans[-1][:2] == (a,b) and spans[-1][3]+1 == start:
                start = spans.pop()[2]
            spans.append((a,b,start,end))
    for a,b,start,end in spans:
        part = f"{start/100:g}%" + (f"–{end/100:g}%" if start != end else "")
        labels.append(f"{name(a)} → {name(b)} · {part}")
    return labels


def changes(conn, pid, old, new):
    before, left = old
    after, right = new
    rows = timed_facts(conn,pid)
    if not rows or (before.keys() == after.keys() and left == right and
                    all(before[n]["storyline_ids"]==after[n]["storyline_ids"] for n in before)):
        return []
    all_nodes = {**before, **after}
    added_id = next(iter(after.keys() - before.keys()), None)
    endpoints = [p for r in rows for p in (r["start_event"],r["end_event"])]
    parts = partitions(all_nodes, left | right, endpoints)

    def selections(nodes, links):
        positions = {p for p,span in parts.items()
                     if (p in nodes if isinstance(p,int) else span[:2] in links)}
        return effective(rows,nodes,links,positions), Access(conn,pid,nodes,links,positions)

    prior, prior_access = selections(before,left)
    proposed, new_access = selections(after,right)
    names = dict(conn.execute("SELECT id,name FROM storylines WHERE project_id=?",(pid,)))
    diff = defaultdict(list)
    for pos, span in parts.items():
        old_values, new_values = prior.get(pos,{}), proposed.get(pos,{})
        scopes = {None:(old_values,new_values)}
        old_lines = prior_access.at(pos) if pos in prior else set()
        new_lines = new_access.at(pos) if pos in proposed else set()
        for line in sorted(old_lines | new_lines):
            scopes[line] = (prior_access.visible(old_values,pos,line) if line in old_lines else {},
                            new_access.visible(new_values,pos,line) if line in new_lines else {})
        for line,(a,b) in scopes.items():
            affected = {(r["entity_id"],r["attr"]) for sid in set(a)^set(b) for r in [a.get(sid) or b[sid]]}
            for key in sorted(affected):
                def group(items):
                    return tuple(sorted(r["id"] for r in items.values() if (r["entity_id"],r["attr"])==key))
                diff[line,group(a),group(b)].append(span)

    facts = {row["id"]:row for row in rows}
    result = []
    for (line,left_ids,right_ids), locations in diff.items():
        src = next((i for i in left_ids if i not in right_ids),None)
        dst = next((i for i in right_ids if i not in left_ids),None)
        row = facts[src or dst]
        result.append(dict(scope=names.get(line,"全书正史"),storyline_id=line,subject=row["subject"], attribute=row["attribute"],
                           before=facts.get(src), after=facts.get(dst),
                           before_items=[facts[i] for i in left_ids],after_items=[facts[i] for i in right_ids],
                           locations=describe_locations(locations,all_nodes,added_id)))
    return result
