"""只在一次隔离的作者规划回放中观察每条原始提议，不给模型评分信息。"""
from collections import defaultdict, deque
from contextlib import contextmanager
from copy import deepcopy
import json
from unittest.mock import patch

from pydantic import ValidationError
from backend.app import relation_store as store
from .anchored_rules import excerpt, resolve
from .compiled_roles import derive


def _wire(rule):
    # 条件组在内存中是 tuple，SQLite 预览重读时为 JSON 数组。
    return json.dumps(rule, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _reason(exc):
    if isinstance(exc, ValidationError):
        return "、".join(".".join(map(str, v["loc"])) + " " + v["type"]
                        for v in exc.errors(include_input=False))
    return str(exc)


def _range(rule, text):
    if not isinstance(rule, dict):
        return None
    try:
        return excerpt(rule.get("evidence"), text)
    except ValueError:
        return None


def _entry(i, rule):
    data = rule if isinstance(rule, dict) else {}
    effects = data.get("effects") or []
    return dict(index=i, name=data.get("name"), status="未生成候选", reason="",
                effects=[dict(index=j, result=x.get("result") if isinstance(x, dict) else None)
                         for j, x in enumerate(effects, 1)] if isinstance(effects, list) else [])


class MixedProposal(ValueError):
    """本实验不执行引用未解决的混合操作，仍为每条输入提供去向。"""

    def __init__(self, plan, errors):
        super().__init__("引用未解决，混合操作不在隔离实验的回放范围内")
        self.records = []
        for i, rule in enumerate(plan["rules"], 1):
            record = _entry(i, rule)
            if i in errors:
                record.update(status="引用转换拒收", reason=errors[i])
            else:
                record.update(status="未回放", reason=str(self))
            self.records.append(record)


def convert(plan, text, *, derive_uses=False):
    """仅处理实验格式。保留错误位置，禁止以失败项的残余数据冒充正常规则。"""
    new = deepcopy(plan)
    rules = new.get("rules") or []
    if not isinstance(rules, list):
        raise ValueError("规则清单格式错误")
    quotes = [_range(r, text) for r in rules]
    owners = defaultdict(set)
    for i, quote in enumerate(quotes):
        if quote:
            for s in rules[i]["evidence"]:
                owners[s].add(i)
    errors = {}
    for i, rule in enumerate(rules):
        try:
            if quotes[i] and any(len(owners[s]) > 1 for s in rule["evidence"]):
                raise ValueError("多条规则选择了同一句，不能自动分配依据")
            rules[i] = resolve(derive(rule) if derive_uses else rule, text)
        except (ValueError, TypeError, RecursionError) as e:
            errors[i + 1] = _reason(e)
            # 交给原入口的坏项拒收分支，保留能还原的引文，防止同段又被当作事实。
            rules[i] = {"evidence": quotes[i] or "", "unresolved_reference": True}
    if errors and any(new.get(k) for k in ("facts", "lines", "relations", "holdings", "transfers", "draft")):
        raise MixedProposal(plan, errors)
    return new, errors


class Audit:
    """按原规则序号和作用序号登记，不用结果文本或模型名称猜测归属。"""

    def __init__(self, plan, prepared, errors):
        self.records = []
        self.pending = defaultdict(deque)
        self.lineage = {}
        self.proposed = {}
        self.ids = {}
        for i, r in enumerate(plan.get("rules") or [], 1):
            record = _entry(i, r)
            self.records.append(record)
            if i in errors:
                record.update(status="引用转换拒收", reason=errors[i])
                continue
            try:
                item = store.Rule.from_proposal(prepared["rules"][i - 1])
                item.guard_model_format()
                self.pending[item.model_dump_json()].append(i)
            except (TypeError, ValueError, RecursionError) as e:
                record.update(status="字段校验拒收", reason=_reason(e))

    @contextmanager
    def observe(self):
        """串行回放独占当前进程。包装函数保留生产实现的结果和异常。"""
        group, include, candidate = store.grouped_proposals, store._include_fragment, store.candidate

        def grouping(rules, source):
            for rule in rules:
                queue = self.pending[rule.model_dump_json()]
                if not queue:
                    raise AssertionError("未能追溯到校验前的原规则")
                self.lineage[id(rule)] = [queue.popleft()]
            yield from group(rules, source)

        def including(parent, part):
            merged = include(parent, part)
            if merged is not None:
                self.lineage[id(merged)] = self.lineage[id(parent)] + self.lineage[id(part)]
            return merged

        def creating(conn, pid, rule, *args, **kwargs):
            origins = self.lineage[id(rule)]
            try:
                row = candidate(conn, pid, rule, *args, **kwargs)
            except ValueError as e:
                why = _reason(e)
                if rule.name not in rule.evidence and rule.name in args[0]:
                    why = "本轮原话包含名称，但本条引文未包含该名称"
                for i in origins:
                    self.records[i - 1].update(status="候选校验拒收", reason=why)
                raise
            rid = row["id"]
            encoded = _wire(row["rule"])
            if rid in self.proposed and self.proposed[rid] != encoded:
                raise AssertionError("候选编号冲突")
            duplicate = rid in self.proposed
            self.proposed[rid] = encoded
            pos = 0
            for i in origins:
                rec = self.records[i - 1]
                self.ids[i] = rid
                rec["status"] = "重复候选" if duplicate else "片段归并" if len(origins) > 1 else "独立候选"
                for effect in rec["effects"]:
                    after = row["rule"]["effects"][pos]
                    if effect["result"].strip() != after["result"]:
                        raise AssertionError("作用已改变或错位")
                    pos += 1
                    effect["to"] = pos
                    if not after.get("outcome"):
                        effect["note"] = "仅保留作用原句"
                    elif not after["outcome"].get("source"):
                        effect["note"] = "未填来源，须与作者原意核对"
            if pos != len(row["rule"]["effects"]):
                raise AssertionError("归并后作用数量变化")
            return row

        with patch.object(store, "grouped_proposals", grouping), \
             patch.object(store, "_include_fragment", including), \
             patch.object(store, "candidate", creating):
            yield self

    def finish(self, rows):
        """只有最终预览仍保留同一个候选及完整字段才报告去向。"""
        preview = {}
        for j, row in enumerate(rows, 1):
            rid = row["id"]
            if rid not in self.proposed or _wire(row["rule"]) != self.proposed[rid] or rid in preview:
                raise AssertionError("预览存在未追溯的候选或候选内容改变")
            preview[rid] = j
        for r in self.records:
            to = preview.get(self.ids.get(r["index"]))
            if to is not None:
                r["preview"] = to
            elif r["index"] in self.ids:
                r.update(status="未进预览", reason="生成过候选，最终预览未包含该条")
                for effect in r["effects"]:
                    effect.pop("to", None)
        return self.records
