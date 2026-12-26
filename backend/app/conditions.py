"""Restricted condition trees. No code evaluation or access to the database."""
from collections.abc import Iterable, Mapping
from decimal import Decimal
from operator import eq, ne, lt, le, gt, ge
import re
from typing import Annotated, Literal, Self, TypeAlias, Union

from pydantic import (BaseModel, ConfigDict, Field, PositiveInt, StringConstraints,
                      field_validator, model_validator)


Truth: TypeAlias = bool | None
Evidence: TypeAlias = Mapping[tuple, object]
Label = Annotated[str, StringConstraints(pattern=r"\S", max_length=500)]
NUMBER = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
COMPARE = {"==":eq, "!=":ne, "<":lt, "<=":le, ">":gt, ">=":ge}


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, str_strip_whitespace=True)


class Fact(_Node):
    op: Literal["fact"]
    text: Label


class Quotation(_Node):
    op: Literal["text"]
    text: Label
    reason: Label


class Comparison(_Node):
    op: Literal["==", "!=", ">", ">=", "<", "<="]
    slot: PositiveInt
    field: Label
    value: Label
    unit: Label | None = None

    @field_validator("value", mode="before")
    @classmethod
    def literal(cls, v):
        if type(v) in (int, float):
            if not NUMBER.fullmatch(str(v)):
                raise ValueError("比较值须为有限十进制数。")
            return str(v)
        return v

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        if (self.unit or self.op not in ("==", "!=")) and not NUMBER.fullmatch(self.value):
            raise ValueError("大小比较需要十进制数，单位单列。")
        return self

    def grounded(self, source: str) -> bool:
        if self.field not in source:
            return False
        if not NUMBER.fullmatch(self.value):
            return self.value in source
        # A proposed limit of 10 must not borrow the first digits of 100 or 10.5.
        pattern = (r"(?<![\d.+-])" + re.escape(self.value) + r"(?!\d|\.\d)"
                   + (r"\s*" + re.escape(self.unit) if self.unit else ""))
        return re.search(pattern, source) is not None

    def compare(self, actual: object) -> Truth:
        if type(actual) not in (str, int, float):
            return None
        raw = str(actual).strip()
        if not raw or len(raw) > 2000:
            return None
        if self.unit:
            if not raw.endswith(self.unit):
                return None
            raw = raw[:-len(self.unit)].rstrip()
        if NUMBER.fullmatch(self.value):
            if not NUMBER.fullmatch(raw):
                return None
            return COMPARE[self.op](Decimal(raw), Decimal(self.value))
        if NUMBER.fullmatch(raw):
            return None
        return COMPARE[self.op](raw, self.value)


class Group(_Node):
    op: Literal["and", "or", "not"]
    args: tuple["Expression", ...] = Field(min_length=1, max_length=16)

    @field_validator("args", mode="before")
    @classmethod
    def immutable(cls, args):
        return tuple(args) if isinstance(args, list) else args

    @model_validator(mode="after")
    def arity(self) -> Self:
        if (self.op == "not") != (len(self.args) == 1):
            raise ValueError("非只接受一项，且和或至少需要两项。")
        return self


Expression = Annotated[Union[Group, Comparison, Fact, Quotation], Field(discriminator="op")]
Group.model_rebuild()
# Strings are retained for existing approved records. New proposals use tagged nodes.
Term = Union[Annotated[str, StringConstraints(pattern=r"\S")], Expression]


def walk(terms: Iterable[Term], depth=1):
    for term in terms:
        if depth > 8:
            raise ValueError("单项作用的条件嵌套超过八层。")
        yield term
        if isinstance(term, Group):
            yield from walk(term.args, depth + 1)


def validate_terms(terms: Iterable[Term]) -> None:
    if any(i > 64 for i, _ in enumerate(walk(terms), 1)):
        raise ValueError("单项作用最多支持 64 个条件节点。")


def signature(term: Term) -> tuple:
    if isinstance(term, Group):
        return term.op, tuple(sorted(signature(a) for a in term.args))
    if isinstance(term, Comparison):
        return term.op, term.slot, term.field, term.value, term.unit or ""
    if isinstance(term, Quotation):
        return term.op, term.text, term.reason
    return ("legacy", term) if isinstance(term, str) else (term.op, term.text)


def conjunction(values: Iterable[Truth]) -> Truth:
    result = True
    for value in values:
        if value is False:
            return False
        if value is None:
            result = None
    return result


def negate(value: Truth) -> Truth:
    return None if value is None else not value


def evaluate(term: Term, key, known: Evidence) -> Truth:
    """Only the caller supplies evidence scoped to one instance and authorized snapshot."""
    if isinstance(term, Group):
        values = (evaluate(a, key, known) for a in term.args)
        if term.op == "not":
            return negate(next(values))
        if term.op == "or":
            return negate(conjunction(negate(v) for v in values))
        return conjunction(values)
    if isinstance(term, Quotation):
        return None
    if isinstance(term, Comparison):
        return term.compare(known.get((key, str(term.slot), term.field)))
    phrase = term if isinstance(term, str) else term.text
    value = known.get((key, phrase))
    return value if type(value) is bool else None
