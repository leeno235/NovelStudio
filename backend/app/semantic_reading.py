"""Read-only interpretation of one authorized passage. No IDs or writes to a work.

References are local to this reading. Validation checks structure and citations,
not whether the proposed interpretation is true or approved by the author.
"""
from typing import Literal, NamedTuple, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

from .relations import Text


def _payload(answer: str) -> str:
    payload = answer.strip()
    if payload.startswith("```json\n") and payload.endswith("```"):
        return payload[8:-3].strip()
    return payload


class _Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Unit(_Draft):
    kind: Literal["事实", "规则", "说法", "假设", "未定", "推断"]
    text: Text
    quote: Text
    # A string denotes a local object, an integer denotes an earlier proposition.
    roles: tuple[tuple[Text, Text | PositiveInt], ...]


Interval = tuple[int, int | None]
Amount = NonNegativeInt | Literal["有"] | None
Test = tuple[Literal["成员", "总量"], Literal["至少", "至多", "恰好"], NonNegativeInt]


class Evaluation(NamedTuple):
    count: Interval
    amount: Interval
    met: bool | None


def compare(interval: Interval, operator: str, target: int) -> bool | None:
    """A verdict must hold over every value still possible."""
    lo, hi = interval
    if operator == "至少":
        return True if lo >= target else False if hi is not None and hi < target else None
    if operator == "至多":
        return False if lo > target else True if hi is not None and hi <= target else None
    if operator != "恰好":
        raise ValueError("未知数量条件")
    if lo == hi == target:
        return True
    if target < lo or (hi is not None and target > hi):
        return False
    return None


class CountGroup(_Draft):
    """One scope, predicate and snapshot. Every member row is a subtotal, not a delta."""

    refs: tuple[PositiveInt, ...] = Field(min_length=1)
    scope: Text
    predicate: Text
    total: NonNegativeInt | None = None
    members: tuple[tuple[Text, bool | None, Amount], ...] = ()
    bounds: tuple[NonNegativeInt, NonNegativeInt | None] = (0, None)
    test: Test | None = None

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        self.evaluate()
        return self

    def evaluate(self) -> Evaluation:
        unique = {key: (status, amount) for key, status, amount in self.members}
        if len(unique) != len(set(self.members)):
            raise ValueError("同一成员的小计冲突，不能擅自选择或相加")
        if self.total is not None and len(unique) > self.total:
            raise ValueError("已列成员超过集合总数")
        yes = sum(status is True for status, _ in unique.values())
        no = sum(status is False for status, _ in unique.values())
        # Anonymous and named evidence constrain the same population. They can overlap.
        lower, upper = self.bounds
        lower = max(lower, yes)
        if self.total is not None:
            possible = self.total - no
            upper = possible if upper is None else min(possible, upper)
        if upper is not None and lower > upper:
            raise ValueError("集合数量与已知证据矛盾")
        subtotal = sum(1 if n == "有" else n for _, n in unique.values() if n is not None)
        complete = len(unique) == self.total and all(isinstance(n, int) for _, n in unique.values())
        count = lower, upper
        amount = subtotal, subtotal if complete else None
        met = None
        if self.test:
            measure, operator, target = self.test
            met = compare(count if measure == "成员" else amount, operator, target)
        return Evaluation(count, amount, met)


class Reading(_Draft):
    units: tuple[Unit, ...] = Field(min_length=1)
    groups: tuple[CountGroup, ...]

    @model_validator(mode="after")
    def check_links(self) -> Self:
        for index, unit in enumerate(self.units, start=1):
            if any(isinstance(value, int) and value >= index for _, value in unit.roles):
                raise ValueError("命题只能引用本段中已列出的命题")
        if any(ref > len(self.units) for group in self.groups for ref in group.refs):
            raise ValueError("集合所引的命题不存在")
        return self

    @classmethod
    def parse(cls, source: str, answer: str) -> Self:
        reading = cls.model_validate_json(_payload(answer))
        for index, unit in enumerate(reading.units, start=1):
            if unit.quote not in source:
                raise ValueError(f"第 {index} 条的引文不能在该片段定位")
        return reading


class Contribution(_Draft):
    """Projection for a predicate satisfied by one or more qualifying units.

    Each subtotal is local to this scope. A missing subtotal is unknown. A zero
    means no qualifying contribution at this point, not a contrary opinion.
    """
    quote: Text
    scope: Text
    predicate: Text
    total: NonNegativeInt | None = None
    members: tuple[tuple[Text, Amount], ...] = ()
    bounds: tuple[NonNegativeInt, NonNegativeInt | None] = (0, None)
    test: Test | None = None

    def to_group(self, index: int) -> CountGroup:
        rows = tuple((name, None if n is None else n != 0, n) for name, n in self.members)
        return CountGroup(refs=(index,), scope=self.scope, predicate=self.predicate,
                          total=self.total, members=rows, bounds=self.bounds, test=self.test)


class QuantityReading(_Draft):
    groups: tuple[Contribution, ...]

    @classmethod
    def parse(cls, source: str, answer: str) -> Self:
        reading = cls.model_validate_json(_payload(answer))
        for index, group in enumerate(reading.groups, start=1):
            if group.quote not in source or any(name not in source for name, _ in group.members):
                raise ValueError(f"第 {index} 组的依据或成员称呼无法在片段定位")
        reading.counts()  # Also reject contradictory subtotals before returning the draft.
        return reading

    def counts(self) -> tuple[CountGroup, ...]:
        # refs address the cited observations in this reading only.
        return tuple(group.to_group(i) for i, group in enumerate(self.groups, start=1))
