"""One complete relationship per assertion. No text classification or access grants.

Callers supply the approved reading and the allowed records. This module never
interprets prose, authorizes reads or turns a conditional result into an event.
"""
from collections import Counter
from collections.abc import Iterable
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator

from . import conditions as logic


Text = Annotated[str, StringConstraints(pattern=r"\S")]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class InstanceKey(_Record):
    project_id: PositiveInt
    instance_id: Text
    version: PositiveInt


class Binding(_Record):
    slot: Text
    role: Text
    entity_id: PositiveInt
    use: Literal["participant", "target", "observer"] = "participant"


class Target(_Record):
    instance: InstanceKey
    slot: Text


class Outcome(_Record):
    """The claim made by a rule, independent of whether its conditions hold."""

    source: PositiveInt | None = Field(default=None, exclude_if=lambda v: v is None)
    action: Text = Field(max_length=180)
    content: Text | None = Field(default=None, max_length=1000, exclude_if=lambda v: v is None)
    value: logic.Truth  # Required. An explicit null means the author left this open.


class OutcomeError(ValueError):
    """An author-facing reason why a structured result could not be bound."""


class Effect(_Record):
    """One consequence with its own targets, triggers, prerequisites and exceptions."""

    targets: tuple[Target, ...] = Field(min_length=1)
    result: Text
    outcome: Outcome | None = Field(default=None, exclude_if=lambda v: v is None)
    when: tuple[logic.Term, ...] = ()
    only_if: tuple[logic.Term, ...] = ()
    unless: tuple[logic.Term, ...] = ()
    # An approved quotation is a constraint, never executable evidence.
    condition_text: Text | None = None

    @model_validator(mode="after")
    def check_terms(self) -> Self:
        logic.validate_terms(self.when + self.only_if + self.unless)
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("同一项作用的目标重复")
        if self.outcome:
            if self.outcome.action not in self.result or (
                    self.outcome.content is not None and self.outcome.content not in self.result):
                raise OutcomeError(f"请核对「{self.result}」的动作和作用内容，两者均须来自本项结果原文。")
        if set(map(logic.signature,self.when + self.only_if)).intersection(map(logic.signature,self.unless)):
            raise ValueError("同一条件不能既被要求又被排除")
        return self

    def conditions(self) -> tuple:
        return tuple(tuple(sorted(map(logic.signature, group)))
                     for group in (self.when, self.only_if, self.unless))

    def signature(self) -> tuple:
        """Terms within a conjunction are unordered. Keep each consequence intact."""
        return (self.result, self.outcome, self.condition_text, frozenset(self.targets), self.conditions())

    def evaluate(self, key: InstanceKey, known: logic.Evidence) -> logic.Truth:
        """Check applicability only. Passing prerequisites alone supplies no trigger."""
        if self.condition_text is not None:
            return None
        trigger = None if self.only_if and not self.when else True
        return logic.conjunction((
            trigger,
            logic.conjunction(logic.evaluate(t, key, known) for t in self.when + self.only_if),
            logic.conjunction(logic.negate(logic.evaluate(t, key, known)) for t in self.unless),
        ))


class Relation(_Record):
    key: InstanceKey
    name: Text
    source_ref: Text
    roles: tuple[Binding, ...] = Field(min_length=1)
    effects: tuple[Effect, ...] = ()

    @model_validator(mode="after")
    def check_bindings(self) -> Self:
        slots = {binding.slot: binding for binding in self.roles}
        if len(slots) != len(self.roles):
            raise ValueError("同一实例内的角色绑定标识不能重复")
        uses = {(r.entity_id, r.role, r.use) for r in self.roles}
        if len(uses) != len(self.roles):
            raise ValueError("同一对象的角色绑定重复")
        for effect in self.effects:
            outcome = effect.outcome
            if outcome and outcome.source is not None:
                source = slots.get(str(outcome.source))
                if source is None or source.use == "observer":
                    raise OutcomeError(f"「{effect.result}」的来源须指向本次关系中的参与者或作用对象。")
            for term in logic.walk(effect.when + effect.only_if + effect.unless):
                if isinstance(term, logic.Comparison) and str(term.slot) not in slots:
                    raise ValueError("比较必须指向本次关系的角色。")
            for target in effect.targets:
                binding = slots.get(target.slot)
                if target.instance != self.key or binding is None or binding.use != "target":
                    raise ValueError("作用目标必须是本次关系内的作用对象")
        self.check_conclusions()
        return self

    def check_conclusions(self, target_names: dict[str, str] | None = None) -> None:
        """A repeated name may mask a conflict for its own slot, but not for its peers."""
        conclusions = {}
        for effect in self.effects:
            outcome = effect.outcome
            # Whole-quote preservation cannot establish that two effects share a scope.
            if not outcome or effect.condition_text is not None:
                continue
            conditions = effect.conditions()
            for target in effect.targets:
                content = outcome.content
                if (content and target_names and target_names.get(target.slot) == content
                        and effect.result.count(content) == 1):
                    content = None
                key = (conditions, outcome.source, target.slot, outcome.action, content)
                if key in conclusions and conclusions[key] != outcome.value:
                    raise OutcomeError(f"「{effect.result}」与同条件下的另一项结论冲突，请核对作用内容和方向。")
                conclusions[key] = outcome.value

    def entities(self, role: str) -> tuple[int, ...]:
        """Preserve role direction even when both roles are played by one entity."""
        return tuple(r.entity_id for r in self.roles if r.role == role)

    def check_projection(self, payload: str) -> Self:
        """Compare a round-trip with a separately trusted assertion, never with model prose."""
        candidate = Relation.model_validate_json(payload)
        if (candidate.key != self.key or candidate.source_ref != self.source_ref
                or candidate.name != self.name or set(candidate.roles) != set(self.roles)
                or Counter(e.signature() for e in candidate.effects)
                != Counter(e.signature() for e in self.effects)):
            raise ValueError("关系与原确认的来源、角色、限定或结果不一致")
        return self

    def evaluate(self, known: logic.Evidence) -> tuple[logic.Truth, ...]:
        return tuple(effect.evaluate(self.key, known) for effect in self.effects)

    def applicable(self, known: logic.Evidence) -> tuple[Effect, ...]:
        """Unknown, missing and out-of-scope evidence cannot establish a result."""
        return tuple(effect for effect in self.effects if effect.evaluate(self.key, known) is True)


def find_relations(records: Iterable[Relation], *, project_id: int, entity_id: int,
                   role: str | None = None, key: InstanceKey | None = None) -> list[Relation]:
    """Match the object and optional role on one binding, never join across instances."""
    return [
        record for record in records
        if record.key.project_id == project_id and (key is None or record.key == key)
        and any(r.entity_id == entity_id and (role is None or r.role == role) for r in record.roles)
    ]
