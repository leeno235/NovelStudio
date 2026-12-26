"""Score independent structured answers against the actual preview. Never infer truth from words."""
from collections import Counter
import json

from backend.app import conditions as logic
from .rule_verification import axes_for, case_grid, evaluate_cases


def _text(s):
    if not isinstance(s, str) or not s.strip():
        raise ValueError("expected a nonempty name or label")
    return s.strip()


def _optional(s):
    return "" if s is None or s == "" else _text(s)


def _truth(v):
    if v is not None and type(v) is not bool:
        raise ValueError("expected a three-valued answer")
    return "open" if v is None else "yes" if v else "no"


def _group(op, args):
    if op == "not":
        if len(args) != 1:
            raise ValueError("wrong arity")
        return (op, args[0])
    parts = []
    for a in args:
        parts.extend(a[1] if a[0] == op else [a])
    if len(parts) == 1:
        return parts[0]
    return op, tuple(sorted(parts))


def _term(raw, names):
    if isinstance(raw, str):
        return "fact", _text(raw)
    if not isinstance(raw, dict):
        raise ValueError("invalid condition expression")
    op = raw.get("op")
    if op in ("and", "or", "not"):
        args = raw.get("args")
        if not isinstance(args, list) or not args:
            raise ValueError("missing expression children")
        return _group(op, [_term(a, names) for a in args])
    if op in ("fact", "text"):
        return op, _text(raw.get("text"))
    if op in logic.COMPARE:
        who = names[raw["slot"]-1] if names else _text(raw.get("actor"))
        return (op, who, _text(raw.get("field")), str(raw["value"]).strip(), _optional(raw.get("unit")))
    raise ValueError("unknown condition operator")


def _guards(row, names=()):
    if row.get("condition_text"):
        return ("preserved", row["condition_text"])
    result = []
    for key in ("when", "only_if", "unless"):
        if not isinstance(row.get(key), list):
            raise ValueError("missing condition list")
        result.append(_group("or" if key == "unless" else "and", [_term(t, names) for t in row[key]]))
    return tuple(result)


def _records(name, source, targets, action, content, truth, guard):
    if not isinstance(targets, list) or not targets:
        raise ValueError("expected targets")
    # Split for comparison only. Re-grouping equivalent co-recipients is allowed.
    return [(_text(name), _optional(source), _text(t), _text(action), _optional(content), truth, guard) for t in targets]


def expected(rules, mode, *, states=None):
    if mode not in ("items", "worlds"):
        raise ValueError("unknown comparison mode")
    if mode == "worlds" and states is None:
        states = evaluate_cases(rules)
    records = []
    n = 0
    for rule in rules:
        names = [a.name for a in rule.roles]
        for effect in rule.effects:
            target = ([names[i-1] for i in effect.targets] or
                      [a.name for a in rule.roles if a.use == "target"])
            out = effect.outcome
            source = names[out.source-1] if out and out.source else None
            guard = (_guards(effect.model_dump(mode="json"), names) if mode == "items"
                     else tuple(map(_truth, states[n])))
            records.extend(_records(rule.name, source, target, out.action if out else "未提取动作",
                                    out.content if out else None, _truth(out.value) if out else "missing", guard))
            n += 1
    return Counter(records)


def observed(answer, mode, size):
    try:
        raw = json.loads(answer[answer.index("{"):answer.rindex("}")+1])
        if not isinstance(raw["effects"], list):
            raise ValueError("expected effects")
        result = []
        for e in raw["effects"]:
            if mode == "items":
                guard = _guards(e)
            else:
                if not isinstance(e["states"], list) or len(e["states"]) != size:
                    raise ValueError("wrong number of states")
                guard = tuple(map(_truth, e["states"]))
            result.extend(_records(e["rule"], e["source"], e["targets"], e["action"],
                                   e["content"], _truth(e["value"]), guard))
        return Counter(result)
    except (KeyError, IndexError, TypeError, RecursionError) as exc:
        raise ValueError("invalid independent answer") from exc


def compare(rules, answer, mode):
    """All differences are alerts, not proof of model or application faults."""
    left = expected(rules, mode)
    right = observed(answer, mode, len(case_grid(axes_for(rules))))
    return {"different": left != right, "preview_only": list((left-right).elements()),
            "reading_only": list((right-left).elements())}
