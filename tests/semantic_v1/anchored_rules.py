"""W-008 离线对照。仅实验调用者使用，工作台没有导入本模块。"""
from copy import deepcopy
import json
import re

from backend.app import dialogue_model, relation_store


def segments(text):
    """只切标点与换行，保留原始字符。序号仅属于本次输入。"""
    result = {}
    start = 0
    for match in re.finditer(r"[。！？；\r\n]+[”’」』】）]*", text):
        result[f"s{len(result) + 1}"] = text[start:match.end()]
        start = match.end()
    if start < len(text):
        result[f"s{len(result) + 1}"] = text[start:]
    return result


def instructions():
    """沿用同版完整规划，仅替换规则的引文与角色引用格式。版本不符立即停止。"""
    text = dialogue_model.INSTRUCTIONS
    edits = [
        ("evidence（一段完整连续原文，必须从包含 name 的位置起或更早，含全部条件、对象和结果）",
         "evidence（按顺序逐个列出本次作者原文中本条规则所占的连续句子编号，使用字符串数组，"
         "须包含原称谓、全部条件、对象和结果，不含别的规则。由程序取原句，无需复制整段）"),
        ("承受者在 roles 中的序号数组，从1起", "承受者在 roles 中的 name 字符串数组，不用序号"),
        ("source 可选整数。按因果方向填引起作用的角色在 roles 中的序号",
         "source 可选字符串。按因果方向填引起作用的角色在 roles 中的 name"),
        ('"slot":1', '"slot":"角色原名"'),
        ("slot 是 roles 从1起的角色序号", "slot 是 roles 中角色的 name 字符串"),
        ("沿每个 targets 序号查 roles", "按每个 targets 名称查本规则的 roles"),
    ]
    for old, new in edits:
        if text.count(old) != 1:
            raise ValueError("工作台协议变化，请重新核对对照指令")
        text = text.replace(old, new)
    return text


def request(data):
    source = data["本次作者原文"]
    table = segments(source)
    if "".join(table.values()) != source:
        raise ValueError("切分未保留原文")
    return instructions() + "\n" + json.dumps({**data, "本次作者原文": table}, ensure_ascii=False)


def excerpt(ids, text):
    table = segments(text)
    if not isinstance(ids, list) or not ids or any(type(k) is not str or k not in table for k in ids):
        raise ValueError("缺少本轮有效的句子编号")
    start = list(table).index(ids[0])
    if ids != list(table)[start:start + len(ids)]:
        raise ValueError("所选句子不连续、乱序或重复")
    return "".join(table[s] for s in ids)


def resolve(item, text):
    """只转换显式引用。作用、真值、限定和角色指向由模型提出。"""
    if not isinstance(item, dict):
        raise ValueError("规则须为对象")
    rule = deepcopy(item)
    rule["evidence"] = excerpt(rule.get("evidence"), text)
    positions = {}
    for i, role in enumerate(rule.get("roles") or [], 1):
        name = role.get("name") if isinstance(role, dict) else None
        if not isinstance(name, str) or not name.strip() or name.strip() != name or name in positions:
            raise ValueError("角色原名缺失或不唯一")
        positions[name] = i

    def ref(name):
        if not isinstance(name, str) or name not in positions:
            raise ValueError("角色引用无法在本规则中唯一对应")
        return positions[name]

    def visit(term, depth=1):
        if depth > 8:
            raise ValueError("条件层数超过限制")
        if not isinstance(term, dict):
            return  # 兼容性及其余格式仍由原入口检查。
        if "slot" in term:
            term["slot"] = ref(term["slot"])
        for arg in term.get("args") or []:
            visit(arg, depth + 1)

    for effect in rule.get("effects") or []:
        if not isinstance(effect, dict):
            raise ValueError("作用须为对象")
        if "targets" in effect:
            if not isinstance(effect["targets"], list):
                raise ValueError("目标须为名称数组")
            effect["targets"] = list(map(ref, effect["targets"]))
        outcome = effect.get("outcome")
        if isinstance(outcome, dict) and "source" in outcome:
            outcome["source"] = ref(outcome["source"])
        for field in ("when", "only_if", "unless"):
            for term in effect.get(field) or []:
                visit(term)
    checked = relation_store.Rule.from_proposal(rule)
    if checked.name not in checked.evidence:
        raise ValueError("所选引文没有包含规则原名")
    checked.locate(text)
    return rule
