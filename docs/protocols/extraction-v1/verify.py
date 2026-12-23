"""Executable reference contract. No runtime imports, network calls or database writes."""
from pathlib import Path
from typing import Annotated, Literal
import json

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

ROOT = Path(__file__).parent
Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Name = Annotated[Text, StringConstraints(max_length=200)]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Quote(Record):
    text: Text
    occurrence: int = Field(ge=1)

    def locate(self, source):
        start = -1
        for _ in range(self.occurrence):
            start = source.find(self.text, start + 1)
            require(start >= 0, "E_EVIDENCE")
        return start, start + len(self.text)


class Guard(Record):
    kind: Name
    evidence: Quote


class Unit(Record):
    id: Key
    evidence: Quote
    strategy: Literal["extract", "preserve", "quote", "clarify", "ignore"]
    section: Literal["人物", "世界观", "剧情", "正文"] | None
    subject: Quote | None
    attribute: Name | None
    guards: list[Guard]
    effective_hint: Quote | None
    reason: Text | None


class Plan(Record):
    version: Literal["1.0"]
    plan_id: Key
    source_ref: Key
    units: list[Unit] = Field(min_length=1, max_length=30)


class Result(Record):
    unit_id: Key
    status: Literal["ready", "blocked", "skipped"]
    value: Quote | None
    reason: Text | None


class Execution(Record):
    version: Literal["1.0"]
    plan_id: Key
    source_ref: Key
    results: list[Result] = Field(min_length=1, max_length=30)


class Fixture(Record):
    source: Text
    plan: Plan
    execution: Execution


def require(ok, code):
    if not ok:
        raise ValueError(code)


def check(f):
    source, plan, run = f.source, f.plan, f.execution
    require((plan.plan_id, plan.source_ref) == (run.plan_id, run.source_ref), "E_BINDING")
    results = {r.unit_id: r for r in run.results}
    require(len(results) == len(run.results) == len(plan.units) ==
            len({u.id for u in plan.units}) and results.keys() == {u.id for u in plan.units},
            "E_CARDINALITY")
    covered = set()
    seen = set()
    for unit in plan.units:
        r = results[unit.id]
        a, b = unit.evidence.locate(source)
        covered.update(range(a, b))
        subject = unit.subject.locate(source) if unit.subject else None
        if subject:
            covered.update(range(*subject))
        if unit.effective_hint:
            hint = unit.effective_hint.locate(source)
            covered.update(range(*hint))
        for guard in unit.guards:
            start, end = guard.evidence.locate(source)
            require(a <= start < end <= b, "E_GUARD")
        signature = (a, b, subject, unit.section, unit.attribute)
        require(signature not in seen, "E_DUPLICATE")
        seen.add(signature)
        if unit.strategy in ("ignore", "clarify"):
            expected = "skipped" if unit.strategy == "ignore" else "blocked"
            require(unit.reason and r.status == expected and r.value is None and r.reason, "E_ROUTE")
            continue
        require(unit.attribute and subject and unit.section and len(unit.subject.text) <= 200, "E_FIELDS")
        require(unit.strategy != "extract" or not unit.guards, "E_GUARD")
        require(unit.strategy != "preserve" or unit.guards, "E_GUARD")
        require(unit.strategy != "quote" or unit.reason, "E_ROUTE")
        if r.status == "blocked":
            require(r.reason and r.value is None, "E_ROUTE")
            continue
        require(r.status == "ready" and r.value and r.reason is None, "E_ROUTE")
        start, end = r.value.locate(source)
        require(a <= start < end <= b and len(r.value.text) <= 2000, "E_VALUE")
        if unit.strategy in ("preserve", "quote"):
            require((start, end) == (a, b), "E_LOSS")
    require(all(i in covered or ch.isspace() or ch in "，。；、：！？,.!?;:"
                for i, ch in enumerate(source)), "E_COVERAGE")


def main():
    fixtures = json.loads((ROOT / "examples.json").read_text(encoding="utf8"))
    for name, data in fixtures.items():
        try:
            check(Fixture.model_validate(data))
        except ValueError as exc:
            raise ValueError(name) from exc
    failures = json.loads((ROOT / "invalid.json").read_text(encoding="utf8"))
    for case in failures:
        sample = json.loads(json.dumps(fixtures[case["base"]]))
        for path, value in case["changes"]:
            target = sample
            for part in path[:-1]:
                target = target[part]
            target[path[-1]] = value
        try:
            check(Fixture.model_validate(sample))
        except ValueError as exc:
            code = "E_SCHEMA" if isinstance(exc, ValidationError) else str(exc)
            require(code == case["expect"], f"{case['name']}: {code}")
        else:
            raise ValueError(case["name"])
    for model in (Plan, Execution):
        path = ROOT / (model.__name__.lower() + ".schema.json")
        require(json.loads(path.read_text(encoding="utf8")) == model.model_json_schema(), path.name)
    print(f"{len(fixtures)} valid examples, {len(failures)} rejected cases, 2 schemas verified")


if __name__ == "__main__":
    main()
