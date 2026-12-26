"""Author-accepted, version-pinned relationships. No parser or executor for free text."""
from typing import Literal
from unicodedata import category

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, PrivateAttr, ValidationError, model_validator

from . import conditions as logic
from . import definition_links
from .database import get_current_time
from .relations import Binding, Effect, InstanceKey, Outcome, OutcomeError, Relation, Target, Text
from .review import fingerprint


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def ignore_empty_optional_text(cls, data):
        # Chat models sometimes emit null for unused fields. Never drop a supplied value.
        if isinstance(data, dict):
            return {k:v for k,v in data.items()
                    if v is not None and not (v == "" and k in {"meaning", "definition_ref", "condition_text", "reason"})}
        return data


class Actor(Draft):
    name: Text = Field(max_length=180)
    section: Literal["人物", "世界观", "剧情"]
    role: Text = Field(max_length=100)
    use: Literal["participant", "target", "observer"]


class MissingEffectTarget(ValueError):
    """An unbound result needs clarification, including on a pre-upgrade draft."""


class Clause(Draft):
    result: Text = Field(max_length=1000)
    outcome: Outcome | None = Field(default=None, exclude_if=lambda v: v is None)
    targets: list[PositiveInt] = Field(default_factory=list, max_length=24)
    when: list[logic.Term] = Field(default_factory=list, max_length=16)
    only_if: list[logic.Term] = Field(default_factory=list, max_length=16)
    unless: list[logic.Term] = Field(default_factory=list, max_length=16)
    condition_text: Text | None = Field(default=None, max_length=2000)
    reason: Text | None = Field(default=None, max_length=240)

    @property
    def terms(self):
        return self.when + self.only_if + self.unless

    @model_validator(mode="after")
    def bounded(self):
        logic.validate_terms(self.terms)
        return self


class Rule(Draft):
    name: Text = Field(max_length=180)
    evidence: Text = Field(max_length=2000)
    roles: list[Actor] = Field(min_length=1, max_length=24)
    effects: list[Clause] = Field(default_factory=list, max_length=12)
    meaning: Text | None = Field(default=None, max_length=2000)
    definition_ref: Text | None = Field(default=None, max_length=80, exclude_if=lambda v: v is None)
    _original_proposal: dict | None = PrivateAttr(default=None)
    _source_notes: list[str] = PrivateAttr(default_factory=list)

    @classmethod
    def from_proposal(cls, data):
        """Accept a redundant source label only if explicit references substantiate it."""
        roles = data.get("roles") if isinstance(data, dict) else None
        if not isinstance(roles, list):
            return cls.model_validate(data)
        aliases = [i for i, a in enumerate(roles, 1) if isinstance(a, dict) and a.get("use") == "source"]
        if not aliases:
            return cls.model_validate(data)
        checked = cls.model_validate(dict(data, roles=[
            dict(a, use="participant") if i in aliases else a for i, a in enumerate(roles, 1)]))
        sources = {c.outcome.source for c in checked.effects if c.outcome}
        recipients = {i for c in checked.effects for i in c.targets}
        if (len({a.name for a in checked.roles}) != len(roles)
                or not set(aliases) <= sources - recipients):
            return cls.model_validate(data)  # Keep the normal invalid-use diagnostic.
        checked._original_proposal = data
        checked._source_notes = [f"「{checked.roles[i-1].name}」已标明为动作来源，按参与者列出，来源编号不变。"
                                 for i in aliases]
        return checked

    @property
    def needs_approval(self):
        return any(c.condition_text is not None or any(isinstance(t, logic.Quotation)
                   for t in logic.walk(c.terms)) for c in self.effects)

    @property
    def triggerless_effects(self):
        """Only these effects can apply by default. Exceptions alone do not supply a trigger."""
        return [n for n, c in enumerate(self.effects, 1)
                if not (c.when or c.only_if or c.condition_text)]

    def guard_model_format(self):
        """Only fresh model proposals pass here. Never reinterpret stored string conditions."""
        for clause in self.effects:
            legacy = [t for t in clause.terms if isinstance(t, str)]
            if not legacy or clause.condition_text or any(t not in self.evidence for t in legacy):
                continue
            reason = "模型未标明逻辑分组，请按原文核对。"
            if len(legacy) == len(clause.terms):
                clause.condition_text = self.evidence
                clause.reason = reason
                clause.when, clause.only_if, clause.unless = [], [], []
            elif any(len(t) > 500 for t in legacy):
                clause.condition_text, clause.reason = self.evidence, reason
            else:
                for terms in (clause.when, clause.only_if, clause.unless):
                    for i, term in enumerate(terms):
                        if isinstance(term, str):
                            terms[i] = logic.Quotation(op="text", text=term, reason=reason)

    def locate(self, source):
        pos = source.find(self.evidence)
        if pos < 0 or pos != source.rfind(self.evidence):
            raise ValueError("请为关系提供一段能唯一定位的连续原文。")
        if self.name not in self.evidence:
            if self.name in source:
                raise ValueError(f"本次原文有「{self.name}」，但模型摘取的引文未包含名称。请将名称和对应条款一起重发。")
            raise ValueError("模型给出的规则名称未出现在本次原文中，请核对原称谓。")
        self.check_literals()
        return pos

    def check_literals(self):
        literals = [a.name for a in self.roles]
        if self.meaning:
            literals.append(self.meaning)
        for clause in self.effects:
            literals.append(clause.result)
            for term in logic.walk(clause.terms):
                if isinstance(term, str):
                    literals.append(term)
                elif isinstance(term, (logic.Fact, logic.Quotation)):
                    literals.append(term.text)
                elif isinstance(term, logic.Comparison) and not term.grounded(self.evidence):
                    raise ValueError("属性名称、比较值和单位须有同一段原文依据。")
            if clause.condition_text:
                if not clause.reason:
                    raise ValueError("需要说明哪部分条件无法可靠拆分。")
                literals.append(clause.condition_text)
            elif clause.reason and not clause.terms:
                raise ValueError("缺少需保留的条件原文。")
        if any(word not in self.evidence for word in literals):
            raise ValueError("关系名称、对象、定义、条件和结果均需来自同一段作者原文。")

    def bind(self, key, source_ref, ids):
        roles = tuple(Binding(slot=str(n), role=a.role, use=a.use, entity_id=eid)
                      for n, (a, eid) in enumerate(zip(self.roles, ids, strict=True), 1))
        effects = []
        # Only a single result with a single target role may omit its slot.
        fallback = [int(a.slot) for a in roles if a.use == "target"] if len(self.effects) == 1 else []
        if len(fallback) != 1:
            missing = [f"第 {i} 项「{c.result}」" for i, c in enumerate(self.effects, 1) if not c.targets]
            if missing:
                raise MissingEffectTarget(f"规则「{self.name}」的{'、'.join(missing)}缺少作用对象，请逐项说明谁或什么受到影响。")
        for c in self.effects:
            effects.append(Effect(result=c.result, outcome=c.outcome, when=tuple(c.when), only_if=tuple(c.only_if),
                                  unless=tuple(c.unless), condition_text=c.condition_text,
                                  targets=tuple(Target(instance=key, slot=str(i)) for i in c.targets or fallback)))
        bound = Relation(key=key, name=self.name, roles=roles, effects=tuple(effects), source_ref=source_ref)
        if any(len(c.targets) > 1 and c.outcome and c.outcome.content for c in self.effects):
            # Also check overlap with clauses where a sole recipient was de-duplicated.
            # Do not change the recorded content or other targets' comparison keys.
            bound.check_conclusions({str(i): actor.name for i, actor in enumerate(self.roles, 1)})
        return bound


def resolve_actors(conn, pid, rule, *, create=False):
    ids = []
    for a in rule.roles:
        matches = conn.execute("SELECT id FROM entities WHERE project_id=? AND section=? AND name=?",
                               (pid, a.section, a.name)).fetchall()
        if len(matches) > 1:
            raise ValueError(f"「{a.name}」有同名档案，请先明确身份。")
        if matches:
            eid = matches[0][0]
        elif create:
            eid = conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,?,?)",
                               (pid, a.section, a.name)).lastrowid
        else:
            eid = None
        ids.append(eid)
    return ids


def _relocate_clause(clause, slots):
    """Move a clause as a unit. Every reference must exist in its own role list."""
    def relocate(term):
        if isinstance(term, logic.Comparison):
            return term.model_copy(update={"slot": slots[term.slot]})
        if isinstance(term, logic.Group):
            return term.model_copy(update={"args": tuple(map(relocate, term.args))})
        return term

    outcome = clause.outcome
    if outcome.source is not None:
        outcome = outcome.model_copy(update={"source": slots[outcome.source]})
    return clause.model_copy(update={
        "outcome": outcome, "targets": [slots[i] for i in clause.targets],
        "when": list(map(relocate, clause.when)), "only_if": list(map(relocate, clause.only_if)),
        "unless": list(map(relocate, clause.unless)),
    })


def _check_local_slots(rule):
    # Appending another role list must never legitimize an invalid local index.
    identities = {}
    ids = [identities.setdefault((a.section, a.name), i) for i, a in enumerate(rule.roles, 1)]
    rule.bind(InstanceKey(project_id=1, instance_id="proposal", version=1), "proposal", ids)


def _include_fragment(parent, part):
    """A nested quote may use its enclosing name, never another clause's evidence."""
    def actors(rule):
        return {(r.section, r.name, r.use == "observer") for r in rule.roles}

    if (not parent.effects or not part.effects or part.meaning or actors(parent) != actors(part)
            or parent.definition_ref != part.definition_ref
            or any(not c.outcome or not c.targets for c in parent.effects + part.effects)
            or any(c.result in part.evidence or part.evidence in c.result for c in parent.effects)):
        return None
    part.check_literals()
    _check_local_slots(parent)
    _check_local_slots(part)
    roles, slots = list(parent.roles), {}
    for i, actor in enumerate(part.roles, 1):
        if actor not in roles:
            roles.append(actor)
        slots[i] = roles.index(actor) + 1
    merged = Rule(name=parent.name, meaning=parent.meaning, definition_ref=parent.definition_ref,
                  evidence=parent.evidence, roles=roles,
                  effects=parent.effects + [_relocate_clause(c, slots) for c in part.effects])
    _check_local_slots(merged)
    return merged


def rejected_rule(reason, data, source):
    """Quote only results verifiable in this turn. Do not echo invented model text."""
    effects = data.get("effects") if isinstance(data, dict) else None
    if not isinstance(effects, list):
        return reason
    quotes = []
    for n, clause in enumerate(effects[:12], 1):
        result = clause.get("result") if isinstance(clause, dict) else None
        if isinstance(result, str) and result.strip() and result in source:
            excerpt = result if len(result) <= 120 else result[:120] + "…"
            quotes.append(f"第 {n} 项「{excerpt}」")
    return reason + (" 未列入候选的结果包括" + "、".join(quotes) + "。" if quotes else "")


def grouped_proposals(rules, source):
    """Only a unique enclosing quote in this message can supply a missing rule name."""
    pending = dict(enumerate(rules))
    notes = {i: list(r._source_notes) for i, r in pending.items()}
    for i, part in enumerate(rules):
        if part.name in part.evidence or source.find(part.evidence) != source.rfind(part.evidence):
            continue
        matches = [j for j, r in enumerate(rules) if r.name == part.name and r.name in r.evidence
                   and part.evidence in r.evidence]
        if len(matches) != 1:
            continue
        j, = matches
        if any(len({a.name for a in r.roles}) != len(r.roles) for r in (rules[j], part)):
            continue
        parent = pending[j]
        try:
            parent.locate(source)
            merged = _include_fragment(parent, part)
        except ValueError:
            # Malformed fragments go through normal per-rule rejection.
            continue
        if merged:
            pending[j] = merged
            del pending[i]
            notes[j].extend(notes[i])
            notes[j].append(f"同名片段「{part.evidence}」已按完整引文合并，请核对是否属于同一条规则。")
    for i, rule in pending.items():
        yield rule, notes.get(i, [])


def _align_explicit_roles(rule):
    """Reconcile redundant fields in a new proposal only. Never choose or move a target."""
    roles, effects, notes = list(rule.roles), list(rule.effects), []
    for i, clause in enumerate(effects):
        outcome = clause.outcome
        if not outcome:
            continue
        for slot in clause.targets:
            if slot > len(roles):
                continue  # bind() rejects invalid references.
            actor = roles[slot - 1]
            if actor.name not in clause.result or sum(r.name == actor.name for r in roles) != 1:
                continue
            # The same slot is explicitly a source elsewhere and a recipient here.
            # Observers, unnamed recipients and ambiguous roles still fail binding.
            if actor.use == "participant" and any(
                    j != i and other.outcome and other.outcome.source == slot
                    for j, other in enumerate(effects)):
                roles[slot - 1] = actor.model_copy(update={"use": "target"})
                notes.append(f"第 {i+1} 项明确指向「{actor.name}」，该参与者兼任作用对象，请核对方向。")
            if outcome.content == actor.name:
                if clause.result.count(actor.name) > 1:
                    notes.append(f"第 {i+1} 项中「{actor.name}」多次出现，作用内容与对象同名，已保留，请核对是否重复。")
                    continue
                # A target alongside the recipient may be the very item acted on.
                # Removing it would collapse distinct conclusions for the recipient.
                if len(clause.targets) > 1:
                    notes.append(f"第 {i+1} 项有多个作用对象，已保留同名的作用内容「{actor.name}」，请核对指向。")
                    continue
                effects[i] = clause.model_copy(update={"outcome": outcome.model_copy(update={"content": None})})
                notes.append(f"第 {i+1} 项把「{actor.name}」重复填作作用内容。仅保留对象，请核对是否遗漏其他内容。")
    return rule.model_copy(update={"roles": roles, "effects": effects}), notes


def _adjacent_title(rule, source):
    """Only an adjacent label may be reviewed. Never borrow a missing literal from it."""
    if not rule.effects or rule.name in rule.evidence or len(source) > 2000:
        return False
    start, pos = source.find(rule.name), source.find(rule.evidence)
    if (start < 0 or start != source.rfind(rule.name) or pos <= start + len(rule.name)
            or pos != source.rfind(rule.evidence)):
        return False
    gap = source[start + len(rule.name):pos]
    tail = source[pos + len(rule.evidence):]
    if not all(c.isspace() or category(c).startswith("P") for c in gap + tail):
        return False
    rule.check_literals()
    return True


def candidate(conn, pid, rule, source, ref, *, quote_notes=(), review_title=False, definitions=None):
    from . import dialogue_claims, story_plan

    excerpt = None
    if review_title and _adjacent_title(rule, source):
        excerpt = rule.evidence
        rule = rule.model_copy(update={"evidence": source.strip()})
    pos = rule.locate(source)
    rule, notes = _align_explicit_roles(rule)
    ids = resolve_actors(conn, pid, rule)
    # Use local placeholders solely to validate role references before writing.
    temp = {}
    start = max((i for i in ids if i), default=0)
    trial = [eid or temp.setdefault((a.section, a.name), start + i)
             for i, (a, eid) in enumerate(zip(rule.roles, ids), 1)]
    rule.bind(InstanceKey(project_id=pid, instance_id="preview", version=1), ref, trial)
    entry = story_plan.Entry(section="世界观", subject=rule.name, attribute="关系规则",
                             value=rule.evidence, evidence=rule.evidence)
    row = dialogue_claims.item(entry, [dict(source_ref=ref, text=rule.evidence, occurrence=1)],
                               operation="rule", rule=rule.model_dump(), actor_ids=ids,
                               quote_start=pos)
    row["range"] = "仅作关系依据，未判定触发时间"
    definition_links.offer(row, rule, definitions or {})
    if excerpt:
        row["model_excerpt"] = excerpt
    if quote_notes or notes:
        row["rule_notes"] = [*quote_notes, *notes]
    row["id"] = "i" + fingerprint([ref, row["rule"], ids])[:18]
    row["unit_id"] = "u" + row["id"][1:]
    return review_row(row, rule)


def review_row(row, rule=None):
    """Derive the signed preview from the effective clauses, including older pending drafts."""
    rule = rule or Rule.model_validate(row["rule"])
    display = dict(row, requires_condition_approval=rule.needs_approval)
    indexes = rule.triggerless_effects
    if indexes:
        display["triggerless_effects"] = indexes
    else:
        display.pop("triggerless_effects", None)
    return display


def check_approvals(rows, approvals, triggerless, quotes=()):
    linked = {row["id"] for row in rows if row.get("model_excerpt")}
    if set(quotes) != linked or len(quotes) != len(linked):
        raise HTTPException(409, "请对照完整原文，单独确认名称与摘录属于同一条规则。")
    rules = {r["id"]:Rule.model_validate(r["rule"]) for r in rows if r["operation"] == "rule"}
    needed = {i for i, rule in rules.items() if rule.needs_approval}
    if len(approvals) != len(needed) or set(approvals) != needed:
        raise HTTPException(409, "请逐项确认按原文保存复杂条件，确认不代表条件已经满足。")
    expected = {i for i, rule in rules.items() if rule.triggerless_effects}
    if len(triggerless) != len(expected) or set(triggerless) != expected:
        raise HTTPException(409, "请核对原文，单独确认标出的作用无需触发条件。若有遗漏，请补充条件或改为按原文保留。")


class TargetEdit(BaseModel):
    """Author choices use only 1-based slots in one existing rule, never entity IDs."""
    model_config = ConfigDict(extra="forbid", strict=True)
    item_id: Text
    effect: PositiveInt = Field(le=12)
    targets: list[PositiveInt] = Field(min_length=1, max_length=24)
    omit_repeated_content: bool = False


def _retarget_row(row, edits):
    rule = Rule.model_validate(row["rule"])
    # An edit must not make a malformed legacy proposal acceptable by accident.
    _check_local_slots(rule)
    before = {i for c in rule.effects for i in c.targets}
    if len(rule.effects) == 1 and not before:
        before = {i for i, r in enumerate(rule.roles, 1) if r.use == "target"}
    notes = []
    for n, edit in sorted(edits.items()):
        slots = edit.targets
        if (n > len(rule.effects) or len(set(slots)) != len(slots)
                or any(i > len(rule.roles) or rule.roles[i-1].use == "observer" for i in slots)):
            raise HTTPException(409, "请从本项规则内选择不重复的作用对象，不能选择旁观者。")
        clause = rule.effects[n-1]
        original = clause.targets or sorted(before)
        if set(original) != set(slots):
            def labels(indices):
                return "、".join(rule.roles[i-1].name for i in indices)
            notes.append(f"第 {n} 项作用对象由「{labels(original)}」调整为「{labels(slots)}」。")
            clause.targets = slots
        if edit.omit_repeated_content:
            content = clause.outcome and clause.outcome.content
            if not content or not any(rule.roles[i-1].name == content and i in original for i in slots):
                raise HTTPException(409, "仅可移除与本项原作用对象同名且仍指向该对象的重复内容。")
            clause.outcome = clause.outcome.model_copy(update={"content": None})
            notes.append(f"第 {n} 项按作者选择，仅保留「{content}」作为对象，移除重复的作用内容。")
    if not notes:
        return row
    after = {i for c in rule.effects for i in c.targets} or before
    for i in before | after:
        rule.roles[i-1].use = "target" if i in after else "participant"
    # Detect newly contradictory conclusions before any switch to quotation-only storage.
    _check_local_slots(rule)
    prior = ["原提议说明　" + note for note in row.get("rule_notes", [])]
    return dict(row, rule=rule.model_dump(), rule_notes=prior + notes)


def retarget(snapshot, selected, edits):
    if not edits:
        return snapshot
    pending = {}
    for edit in edits:
        group = pending.setdefault(edit.item_id, {})
        if edit.item_id not in selected or edit.effect in group:
            raise HTTPException(409, "只能逐项调整已选规则，每项限一次。")
        group[edit.effect] = edit
    rows = []
    for row in snapshot["items"]:
        if row["id"] in pending and row["operation"] == "rule" and row["status"] == "ready":
            try:
                row = _retarget_row(row, pending.pop(row["id"]))
            except ValidationError as exc:
                cause = exc.errors(include_input=False)[0].get("ctx", {}).get("error")
                detail = str(cause) if isinstance(cause, OutcomeError) else "请核对原规则和作用对象。"
                raise HTTPException(409, detail) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        rows.append(row)
    if pending:
        raise HTTPException(409, "候选已变化，无法调整作用对象，请重新核对。")
    return dict(snapshot, items=rows)


def preserve(snapshot, selected, ids):
    """Rehearse a stricter author choice without mutating or downgrading a stored proposal."""
    if not ids:
        return snapshot
    wanted = set(ids)
    if len(wanted) != len(ids) or not wanted.issubset(selected):
        raise HTTPException(409, "保留原文的选择不匹配，请重新预览。")
    rows = []
    for row in snapshot["items"]:
        if row["id"] in wanted:
            if not any(not c.get("condition_text") for c in row.get("rule", {}).get("effects", [])):
                raise HTTPException(409, "当前候选不支持切换条件保存方式。")
            rule = row["rule"]
            clauses = [dict(c, condition_text=rule["evidence"], reason="作者选择保留完整条件",
                            when=[], only_if=[], unless=[]) for c in rule["effects"]]
            row = dict(row, rule=dict(rule,effects=clauses), requires_condition_approval=True)
        rows.append(row)
    return dict(snapshot, items=rows)


def write(conn, pid, snapshot, row, submission):
    """Only called from the selected dialogue transaction or its in-memory rehearsal."""
    rule = Rule.model_validate(row["rule"])
    ref = row["source_refs"][0]["source_ref"]
    task, rev = snapshot["task_id"], snapshot["revision"]
    key = InstanceKey(project_id=pid, instance_id=fingerprint([pid, task, rev, row["id"]]), version=1)
    try:
        pos = rule.locate(snapshot["originals"][ref])
        ids = resolve_actors(conn, pid, rule, create=True)
        if any(before and before != after for before, after in zip(row["actor_ids"], ids, strict=True)):
            raise ValueError("档案身份已改变。")
        relation = rule.bind(key, ref, ids)
    except MissingEffectTarget as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, "关系对象或条件已变化，请重新核对。") from exc

    # Homonyms stay separate. A missing meaning never selects the most recent definition.
    definition_id = version = None
    if rule.definition_ref or row.get("definition"):
        definition_id, version = definition_links.resolve(read(conn, pid), row, rule)
    elif rule.meaning:
        definition_id = fingerprint([pid, rule.name, rule.meaning])
        version = 1
        conn.execute("""INSERT INTO relation_definitions
            (project_id,definition_id,version,name,meaning,task_id,revision,source_ref)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(project_id,definition_id,version) DO NOTHING""",
                     (pid, definition_id, version, rule.name, rule.meaning, task, rev, ref))
    conn.execute("""INSERT INTO relation_instances
        (project_id,instance_id,version,definition_id,definition_version,relation_json,
         task_id,revision,item_id,source_ref,evidence,quote_start,submission_id,approved_at)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (pid, key.instance_id, key.version, definition_id, version, relation.model_dump_json(),
                  task, rev, row["id"], ref, rule.evidence, pos, submission, get_current_time()))
    result = dict(item_id=row["id"], operation="rule", subject=rule.name, value=rule.evidence,
                  instance_id=key.instance_id, version=key.version, definition_version=version,
                  source_ref=ref, manual_condition=rule.needs_approval)
    if rule.definition_ref:
        result["definition_meaning"] = row["definition"]["meaning"]
        result["definition_evidence"] = row["definition"]["evidence"]
    elif rule.meaning:
        result["definition_meaning"] = rule.meaning
    return result


def read(conn, pid):
    """Full author context only. Never join on a label or expose another dialogue's text."""
    result = []
    for row in conn.execute("""
        SELECT i.*, d.meaning,d.source_ref AS definition_source FROM relation_instances i
        LEFT JOIN relation_definitions d ON d.project_id=i.project_id AND d.definition_id=i.definition_id
           AND d.version=i.definition_version
        WHERE i.project_id=? ORDER BY i.rowid""", (pid,)):
        relation = Relation.model_validate_json(row["relation_json"])
        if (relation.key != InstanceKey(project_id=pid, instance_id=row["instance_id"], version=row["version"])
                or relation.source_ref != row["source_ref"]):
            raise HTTPException(409, "关系版本或来源不一致，请核对资料。")
        result.append(dict(relation=relation, evidence=row["evidence"], source_ref=row["source_ref"],
                           quote_start=row["quote_start"], definition_id=row["definition_id"],
                           definition_version=row["definition_version"], meaning=row["meaning"],
                           definition_source=row["definition_source"]))
    return result


def _evaluate_effect(relation, effect, facts):
    """No position is selected. Never merge distinct periods or choose between multiple values."""
    roles = {r.slot:r.entity_id for r in relation.roles}
    known, support = {}, []
    for node in logic.walk(effect.when + effect.only_if + effect.unless):
        if not isinstance(node, logic.Comparison):
            continue
        slot = str(node.slot)
        key = (relation.key, slot, node.field)
        rows = facts.get((roles[slot], node.field), [])
        if len(rows) != 1 or key in known:
            continue
        index, row = rows[0]
        if row["start_event"] is not None or row["end_event"] is not None:
            continue
        known[key] = row["value"]
        support.append({"正史序号":index, "角色序号":slot, "属性":node.field, "值":row["value"]})
    status = {None:"未知", True:"满足", False:"不满足"}[effect.evaluate(relation.key, known)]
    if not (effect.when or effect.only_if or effect.unless or effect.condition_text):
        status = "未设条件"
    payload = effect.model_dump(mode="json", exclude={"targets", "outcome"}, exclude_none=True)
    if effect.outcome:
        # An explicit null conclusion is meaningful, even when condition evidence exists.
        payload["outcome"] = effect.outcome.model_dump(mode="json")
    return dict(payload, targets=[t.slot for t in effect.targets], 条件判断=status, 依据=support)


def for_model(conn, pid, authorized=(), *, stored_rules=None):
    names = dict(conn.execute("SELECT id,name FROM entities WHERE project_id=?", (pid,)))
    records, facts = [], {}
    for index, row in enumerate(authorized, 1):
        facts.setdefault((row["entity_id"], row["attribute"]), []).append((index, row))
    if stored_rules is None:
        stored_rules = read(conn, pid)
    definitions = definition_links.catalog(stored_rules)
    for n, stored in enumerate(stored_rules, 1):
        r = stored["relation"]
        records.append({"引用":f"关系{n}", "名称":r.name, "原文":stored["evidence"],
                        "已确认释义":stored["meaning"], "释义版本":stored["definition_version"],
                        "角色":[[b.slot, b.role, b.use, names[b.entity_id]] for b in r.roles],
                        "作用":[_evaluate_effect(r,e,facts) for e in r.effects]})
        if choice := definitions.get(f"关系{n}"):
            records[-1]["释义引用"] = choice["ref"]
            if choice["evidence"] != stored["evidence"]:
                records[-1]["释义原文"] = choice["evidence"]
    return records
