"""Bind only references issued with the author's current, unscoped rule context."""
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .review import fingerprint


def catalog(records):
    """The model sees a turn-local alias, never a database id. Keep the first definition source."""
    originals = {}
    for index, record in enumerate(records, 1):
        if record["meaning"] and record["source_ref"] == record["definition_source"]:
            key = (record["definition_id"], record["definition_version"])
            originals.setdefault(key, dict(ref=f"关系{index}", name=record["relation"].name,
                version=record["definition_version"], meaning=record["meaning"],
                evidence=record["evidence"], source_ref=record["definition_source"],
                pin=fingerprint(key)))
    return {f"关系{i}": originals[key] for i, r in enumerate(records, 1)
            if (key := (r["definition_id"], r["definition_version"])) in originals}


def offer(row, rule, visible):
    """Names narrow the list of choices but never grant a link."""
    if rule.definition_ref and rule.meaning:
        raise ValueError("沿用已有释义和提出本次释义不能同时填写，请指明希望采用的含义。")
    options = {c["ref"]:c for c in visible.values() if c["name"] == rule.name}
    if rule.definition_ref:
        choice = visible.get(rule.definition_ref)
        if not choice or choice["name"] != rule.name:
            raise ValueError("找不到本轮可沿用的同名释义，请核对名称、含义和可见范围。")
        row["definition"] = choice
        row["rule"]["definition_ref"] = choice["ref"]
    if options:
        row["definition_options"] = list(options.values())
        if rule.meaning and not any(c["meaning"] == rule.meaning for c in options.values()):
            row["requires_definition_choice"] = True


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    item_id: str = Field(min_length=1, max_length=180)
    # null keeps only the instance. "new" accepts the original, author-grounded wording.
    definition_ref: str | None = Field(max_length=80)


def select(snapshot, selected, edits):
    """Accept only choices from this row. The signed preview covers the resolved decision."""
    pending = {e.item_id:e.definition_ref for e in edits}
    if len(pending) != len(edits) or not pending.keys() <= set(selected):
        raise HTTPException(409, "请只为本次所选的每条关系指定一次释义。")
    rows = []
    for row in snapshot["items"]:
        if row["id"] in pending and row.get("definition_options") and row["operation"] == "rule":
            ref = pending.pop(row["id"])
            row = dict(row, rule=dict(row["rule"]))
            row.pop("requires_definition_choice", None)
            row.pop("definition", None)
            row["rule"].pop("definition_ref", None)
            if ref == "new":
                if not row["rule"].get("meaning"):
                    raise HTTPException(409, "这条关系没有本次原文提供的释义。")
                row["separate_definition"] = not any(
                    o["meaning"] == row["rule"]["meaning"] for o in row["definition_options"])
            else:
                row["rule"]["meaning"] = None
                if ref is not None:
                    choice = next((c for c in row["definition_options"] if c["ref"] == ref), None)
                    if not choice:
                        raise HTTPException(409, "释义不在该项的可选范围内，请重新预览。")
                    row["definition"] = choice
                    row["rule"]["definition_ref"] = ref
        if row["id"] in selected and row.get("requires_definition_choice"):
            raise HTTPException(409, "已有同名释义，请选择沿用、另存本次释义或只记录关系。")
        rows.append(row)
    if pending:
        raise HTTPException(409, "候选已变化，请重新选择释义。")
    return dict(snapshot, items=rows)


def resolve(records, row, rule):
    """Recheck the exact alias, source, version and definition in the same write transaction."""
    ref = rule.definition_ref
    choice = catalog(records).get(ref)
    if (not choice or rule.meaning or choice["name"] != rule.name or choice != row.get("definition")
            or choice not in row.get("definition_options", ())):
        raise HTTPException(409, "沿用的释义、版本或来源已变化，请重新核对。")
    stored = next(r for i, r in enumerate(records, 1) if f"关系{i}" == ref)
    return stored["definition_id"], stored["definition_version"]
