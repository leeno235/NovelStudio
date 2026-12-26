"""W-008 offline experiment. Only new model replies enter this adapter.

Never apply this contract to stored rules or author edits. The model is
prompted for a tagged union. Validation runs locally, after generation.
"""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator

from backend.app import conditions
from backend.app.relation_store import Rule
from backend.app.relations import Outcome, Text


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Always(_Strict):
    kind: Literal["always"]


class Logic(_Strict):
    kind: Literal["logic"]
    when: list[conditions.Expression] = Field(default_factory=list, max_length=16)
    only_if: list[conditions.Expression] = Field(default_factory=list, max_length=16)
    unless: list[conditions.Expression] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        terms = self.when + self.only_if + self.unless
        if not terms:
            raise ValueError("结构化条件不能全部为空")
        conditions.validate_terms(terms)
        return self


class Pending(_Strict):
    kind: Literal["pending"]
    text: Text = Field(max_length=2000)
    reason: Text = Field(max_length=240)


Condition = Annotated[Always | Logic | Pending, Field(discriminator="kind")]


class ProposedEffect(_Strict):
    result: Text = Field(max_length=1000)
    targets: list[PositiveInt] = Field(default_factory=list, max_length=24)
    outcome: Outcome | None = None
    condition: Condition

    def to_clause(self) -> dict:
        data = self.model_dump(mode="json", exclude={"condition"})
        if isinstance(self.condition, Logic):
            data.update(self.condition.model_dump(mode="json", exclude={"kind"}))
        elif isinstance(self.condition, Pending):
            data.update(condition_text=self.condition.text, reason=self.condition.reason)
        # Explicit always alone maps to the default empty condition lists.
        return data


def parse_rule(data) -> Rule:
    """Refuse a whole malformed rule. Other rules keep the original independent review."""
    if isinstance(data, dict) and isinstance(data.get("effects"), list):
        converted = [ProposedEffect.model_validate(e).to_clause() for e in data["effects"]]
        data = dict(data, effects=converted)
    return Rule.from_proposal(data)


def instructions(current: str) -> str:
    """Replace only the output contract in the supplied workbench instructions."""
    edits = (
        ("outcome、when、only_if、unless、可选 condition_text、reason。",
         "outcome、condition。每项必须填写唯一的 condition 对象，所有条件字段仅放在该对象内。"),
        ("when 是同时要求的触发条件数组，",
         "condition 用 kind 指定唯一形式，不能混填其他形式的字段。"
         "无任何限制只写 kind=always。可分组写 kind=logic，至少一个数组非空。"
         "整个限定无法分组才写 kind=pending，另填 text（连续条件原文）、reason（无法分组的理由）。"
         "在 logic 中，when 是同时要求的触发条件数组，"),
        ("仅在确实没有触发时才留空 when。不能确定限定如何分组时，用 condition_text 和 reason 保留原文待核对，",
         "仅在确实没有触发时才留空 when。不能确定限定如何分组时，用 pending 保留原文待核对，"),
        ("三个条件数组中的每一项", "logic 的三个条件数组中的每一项"),
        ("用 condition_text 加 reason 代替条件树", "用 pending 代替条件树"),
        ("逐项检查 when、only_if、unless，", "逐项检查 condition 及 logic 内的 when、only_if、unless，"),
    )
    for old, replacement in edits:
        if current.count(old) != 1:
            raise ValueError("原工作台条件指令已变，请先核对对照组")
        current = current.replace(old, replacement)
    return current
