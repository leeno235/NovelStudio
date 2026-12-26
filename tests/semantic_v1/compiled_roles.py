"""W-008 补充对照：仅从明确目标和旁观标志生成角色用途，不推断或补写作用。"""
from copy import deepcopy

from . import anchored_rules


def request(data):
    text = anchored_rules.request(data)
    pre, tail = text.rsplit("\n", 1)
    for old, new in [
        ("、use（participant 参与、target 受作用、observer 旁观）", "。仅明确旁观时增加 observer 字段并填 true"),
        ("凡被指向的角色用 target，在其他条款中作来源时沿用该序号。仅提供前提属性的对象是 participant。"
         "只有原文明说旁观的对象才能标 observer，不把单纯旁观、条件解释另列为作用。",
         "程序根据 targets 确定受作用者，其他项中允许其作为来源。单纯旁观者不能作来源或目标，不把条件解释另列为作用。"),
        ("角色只准 name、section、role、use。", "角色只准 name、section、role、observer。"),
        ("必须指向 target。", "必须指向本规则中非旁观的角色。"),
    ]:
        if pre.count(old) != 1:
            raise ValueError("角色协议变化，需要重新核对实验")
        pre = pre.replace(old, new)
    return pre + "\n" + tail


def derive(item):
    if not isinstance(item, dict) or not isinstance(item.get("roles"), list):
        raise ValueError("角色清单格式错误")
    rule = deepcopy(item)
    actors = {}
    for role in rule["roles"]:
        if not isinstance(role, dict) or "use" in role:
            raise ValueError("角色记录含额外用途")
        n = role.get("name")
        if not isinstance(n, str) or not n.strip() or n in actors:
            raise ValueError("角色名缺失或重复")
        flag = role.pop("observer", False)
        if type(flag) is not bool:
            raise ValueError("旁观标志须为布尔值")
        role["use"] = "observer" if flag else "participant"
        actors[n] = role

    def active(name):
        if not isinstance(name, str) or name not in actors or actors[name]["use"] == "observer":
            raise ValueError("不可把未知角色或旁观者作为作用端点")
        return actors[name]

    for effect in rule.get("effects") or []:
        if not isinstance(effect, dict) or not isinstance(effect.get("targets"), list) or not effect["targets"]:
            raise ValueError("缺少明确的作用目标")
        for target in effect["targets"]:
            active(target)["use"] = "target"
        outcome = effect.get("outcome")
        if isinstance(outcome, dict) and "source" in outcome:
            active(outcome["source"])
    return rule
