"""Story-time evidence for a read, independent of model-generated search terms."""
import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from . import storylines
from .story_time import effective, expand, graph, timed_facts, trace


def observed_position(pos):
    """A position inside an edge does not authorize its future endpoint."""
    if isinstance(pos, int):
        return f"#{pos}"
    origin, _, tick = pos.split(":")
    return f"#{origin} 之后的段内位置 {int(tick)/100:g}%"


class Target(BaseModel):
    """Optional semantic hint. No ids, permissions, positions or query language."""
    intent: Literal["state", "event", "both"]
    subject: str = Field(default="", max_length=180)
    attribute: str = Field(default="", max_length=180)


TARGET_HINT = (
    '可附加target对象，intent填state（状态或关系）、event（动作本身）或both（含状态变化依据），'
    'subject只填问题中逐字出现的单个实体全名，没有则空字符串。attribute只填明确的属性原词，'
    '动作本身不填属性，无属性也填空字符串。'
    '从关系任一端都能查，例如问人物有哪些物品，对应物件的持有人关系。'
    '曾经和现在分开核对。仅问当前状态时不要索取动作。'
)

# Only the author's question can open a look-back. Models can narrow the
# subject and kind of proof, but expansion and follow-up terms cannot set time.
PAST = re.compile(r"之前|以前|此前|当初|最初|原先|过去|曾经|以往|过往|历史|回查|发生过|已发生|依据|曾[有是任]|前后变化")
INSTANT = re.compile(r"此刻|当刻|此时|这一刻|这时|现在|当前节点|这个节点|这个点|此节点|这一瞬间|正在")
# Grammatical fallback for offline literal queries and earlier model responses.
ACTION = re.compile(r"正在|发生过|发生了|已发生|了(?:什么|哪些|哪件|哪一|谁)|依据|回查")


@dataclass(frozen=True)
class Read:
    text: str
    past: bool
    events: bool
    states: bool
    subject: str
    attribute: str

    @classmethod
    def resolve(cls, text, target=None):
        parts = re.split(r"[，,。；;！？\n]",text)
        past = any(PAST.search(part) and not re.search(r"不查|不要|不必|无需|不用|排除|忽略",part)
                   for part in parts)
        point = bool(INSTANT.search(text))
        if target and target.subject and target.subject not in text:
            target = None
        if target:
            attr = target.attribute if target.attribute in text or target.attribute=="持有人" else ""
            return cls(text, past, target.intent != "state", target.intent != "event",
                       target.subject, "" if target.intent=="event" else attr)
        action = bool(ACTION.search(text))
        return cls(text, past, action, not (point and action and not past), "", "")

    def literal(self):
        """Never replace a standalone search string by one of its substrings."""
        text = self.text.strip()
        return (not self.subject and not self.past and not self.events and not INSTANT.search(text)
                and not re.search(r"什么|哪些|哪个|如何|谁|怎么|是否|多少|吗|呢",text)
                and re.fullmatch(r"[\w·]{1,64}",text))

    def mentions(self, name):
        return name == self.subject if self.subject else name in self.text

    def relation(self, attribute):
        if self.attribute:
            # Relations have two directions. A predicate in the question may
            # be the stem of the stored role. Never prefix-match scalar fields.
            return self.attribute == attribute or (
                len(self.attribute)>=2 and attribute.startswith(self.attribute))
        # A reverse lookup must name the relation or ask about an association.
        return (self.events or attribute.removesuffix("人") in self.text or
                bool(re.search(r"有(?:过)?(?:什么|哪些|啥)(?=[，,。；;！？?\s]|$)",self.text)))

    def accepts(self, row):
        reverse = row["attribute"]=="持有人" and self.mentions(row["value"])
        if self.subject and row["subject"]!=self.subject and not reverse:
            return False
        if not self.attribute:
            return True
        if row["attribute"]=="持有人":
            return self.relation(row["attribute"])
        return self.attribute.casefold()==row["attribute"].casefold()


def previous_states(conn, pid, focus, line, query):
    """Only facts visible at an actual earlier position. Never use edit history."""
    if not query.past or not query.states or focus is None:
        return []
    rows = timed_facts(conn, pid)
    nodes, edges = graph(conn, pid)
    storylines.catalog(conn, pid, nodes)
    positions = {focus}
    positions.update(p for r in rows for p in (r["start_event"], r["end_event"]) if p is not None)
    _, links = expand(nodes, edges, positions)
    reached = trace(links, focus, True)
    access = storylines.Access(conn, pid, nodes, edges, reached) if line is not None else None
    if access:
        reached = {pos for pos in reached if line in access.at(pos)}
    if len(reached) <= 1:
        return []
    snapshots = effective(rows, nodes, edges, reached)
    if access:
        snapshots = {pos: access.visible(group, pos, line) for pos, group in snapshots.items()}
    current = snapshots.pop(focus)
    matches = {}
    for pos, visible in snapshots.items():
        for sid, row in visible.items():
            attr = row["attribute"]
            forward = query.mentions(row["subject"]) and (
                query.relation(attr) if attr=="持有人" else
                query.attribute == attr if query.attribute else attr in query.text)
            reverse = (attr == "持有人" and query.mentions(row["value"]) and query.relation(attr))
            if not (forward or reverse):
                continue
            # Cite a witnessed position, never the title, unfiltered endpoints,
            # private source text or an inferred start of ownership.
            matches.setdefault(sid, (row, set()))[1].add(pos)
    result = []
    for sid, (row, seen) in sorted(matches.items()):
        positions = "、".join(observed_position(p) for p in sorted(seen, key=str)[:8])
        status = "同一命题当前仍有效" if sid in current else "当前未命中该命题"
        result.append(f"[历史状态 命题#{sid} 已核实的较早位置包括 {positions}，{status}] "
                      f"{row['subject']} · {row['attribute']} 当时为 {row['value'][:300]}")
    return result


def recall(conn, pid, focus, line, query):
    if not (query.past or query.events):
        return []
    history = previous_states(conn, pid, focus, line, query)
    if query.relation("持有人"):
        history.extend(storylines.evidence(
            conn, pid, focus, line, at_point=not query.past and focus is not None,
            subject=query.subject, text=query.text, allow_unbound=query.events))
    if len(history) > 50:
        return history[:50] + ["历史依据只展示部分结果，请缩小范围核对。"]
    return history
