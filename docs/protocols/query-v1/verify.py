"""Offline contract checks using synthetic application decisions, no database or model."""
from pathlib import Path
from typing import Annotated, Literal
import json
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

ROOT = Path(__file__).parent
Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")]
Text = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"\S")]
Term = Annotated[str, StringConstraints(min_length=1, max_length=64, pattern=r"\S")]
View = Literal["current", "at", "compare", "global"]
Intent = Literal["attribute", "relation", "event", "search", "overview", "review"]
Space = Literal["formal", "manuscript", "pending", "archive", "revision", "trash"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Envelope(Record):
    version: Literal["1.0"]
    request_ref: Key
    plan_id: Key
    scope_ref: Key


class Unit(Record):
    id: Key
    intent: Intent
    question: Text
    subject: Text | None
    attribute: Text | None
    counterpart: Text | None
    terms: list[Term] = Field(max_length=8)
    view: View
    time_hints: list[Text] = Field(max_length=8)
    space: Space


class Plan(Envelope):
    units: list[Unit] = Field(min_length=1, max_length=16)


class Hit(Record):
    evidence_ref: Key
    subject_ref: Key | None
    attribute: Text | None
    counterpart_ref: Key | None
    position_ref: Key
    space: Space
    role: Literal["direct", "context"]
    excerpt: Annotated[str, StringConstraints(min_length=1, max_length=2000, pattern=r"\S")]


class Result(Record):
    unit_id: Key
    status: Literal["matched", "partial", "empty", "clarify", "denied", "unsupported", "failed"]
    hits: list[Hit] = Field(max_length=50)
    reason: Text | None


class Execution(Envelope):
    results: list[Result] = Field(min_length=1, max_length=16)


class Decision(Record):
    # Trusted local fixture only. Never accept these fields from a model.
    target: Unit
    subject_ref: Key | None
    counterpart_ref: Key | None
    positions: list[Key]
    allowed: list[Hit]
    stop: Literal["clarify", "denied", "unsupported", "failed"] | None
    incomplete: bool
    limit: int = Field(ge=1, le=50)


class Fixture(Record):
    request: Text
    binding: Envelope
    decisions: list[Decision]
    plan: Plan
    execution: Execution


def require(ok, code):
    if not ok:
        raise ValueError(code)


def check(f):
    for msg in (f.plan, f.execution):
        require(all(getattr(msg, k) == v for k, v in f.binding.model_dump().items()), "E_BINDING")
    decisions = {d.target.id: d for d in f.decisions}
    results = {r.unit_id: r for r in f.execution.results}
    require(len(decisions) == len(f.decisions) == len(f.plan.units) == len(results) ==
            len(f.execution.results) and decisions.keys() == results.keys() == {u.id for u in f.plan.units},
            "E_UNITS")
    for u in f.plan.units:
        d, r = decisions[u.id], results[u.id]
        require(u.question in f.request and u == d.target, "E_TARGET")
        if d.stop:
            require(r.status == d.stop and not r.hits and r.reason, "E_STOP")
            continue
        require(u.intent != "attribute" or (u.attribute and d.subject_ref), "E_TARGET")
        require(u.intent != "relation" or (u.attribute and d.subject_ref), "E_TARGET")
        require(not u.counterpart or d.counterpart_ref, "E_TARGET")
        require((u.view == "current" and not u.time_hints and len(d.positions) == 1) or
                (u.view == "at" and len(u.time_hints) == len(d.positions) == 1) or
                (u.view == "compare" and len(set(d.positions)) == len(u.time_hints) >= 2) or
                (u.view == "global" and not u.time_hints and d.positions), "E_TIME")
        require(len(r.hits) <= d.limit, "E_LIMIT")
        seen = set()
        for h in r.hits:
            key = (h.evidence_ref, h.position_ref)
            require(key not in seen, "E_DUPLICATE")
            seen.add(key)
            require(h.position_ref in d.positions and h.space == u.space, "E_SCOPE")
            if h.role == "direct":
                require(not d.subject_ref or h.subject_ref == d.subject_ref, "E_ENTITY")
                require(not d.counterpart_ref or h.counterpart_ref == d.counterpart_ref, "E_ENTITY")
                require(not u.attribute or h.attribute == u.attribute, "E_ATTRIBUTE")
            require(h in d.allowed, "E_EVIDENCE")
        covered = {h.position_ref for h in r.hits if h.role == "direct"}
        incomplete = d.incomplete or any(h not in r.hits for h in d.allowed)
        if r.hits and (not covered or (u.view == "compare" and covered != set(d.positions))):
            incomplete = True
        status = "partial" if incomplete else "matched" if covered else "empty"
        require(r.status == status and bool(r.reason) == (status != "matched"), "E_COVERAGE")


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
