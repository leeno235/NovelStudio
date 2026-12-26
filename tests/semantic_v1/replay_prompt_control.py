"""离线检查五组对照的实际输入，回放结构化组的原始答复。不会重新调用模型。"""
from argparse import ArgumentParser
from dataclasses import asdict
from datetime import datetime
from itertools import product
import json
import re

from fastapi import HTTPException
from run_prompt_control import CASES, LOG, MODEL, REPEATS, encode, explain_first, variants, workbench, write
from backend.app.relation_store import Rule
from backend.app.relations import InstanceKey
from tests.semantic_v1.replay_instructions import replay_instructions


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def verified(run):
    plan = read(run / "plan.json")
    if plan["model"] != MODEL or plan["cases"] != json.loads(encode({k:asdict(v) for k,v in CASES.items()})):
        raise ValueError("模型或用例不一致")
    for key, case in CASES.items():
        with replay_instructions(plan["prompts"][key]["D"]):
            base = variants(case)
        if base != plan["prompts"][key]:
            raise ValueError("工作台输入与原轮次不一致")
        for n in range(1, REPEATS+1):
            for arm in "ABCDE":
                tag = f"{key}-{n}-{arm}"
                row = read(run / (tag + ".json"))
                prompt = base[arm] if arm != "E" else explain_first(base["D"], explanation)
                expected = dict(**MODEL, messages=[{"role":"user", "content":prompt}])
                if (row.get("http") != 200 or row.get("route") != "/api/chat" or
                    row["request"] != expected or row["id"] != key or row["field"] != arm or not row.get("answer")):
                    raise ValueError(f"{tag} 输入不符或缺少答复")
                if arm == "A":
                    explanation = row["answer"]
                yield tag, row["answer"]


def probes(key):
    """只在离线计算时给出边界证据。None 表示不给该证据。"""
    if key in ("P1", "P2", "P3", "P4"):
        for s, e, gate in product(("5米", "6米", None), ("11米", "12米", None), (True, False, None)):
            if s == "5米" or (e == "12米" and gate is True):
                wanted = True
            elif s == "6米" and (e == "11米" or gate is False):
                wanted = False
            else:
                wanted = None
            yield {("南站","水位"):s, ("东站","水位"):e}, {"备用闸已经落下":gate}, wanted
    elif key in ("P5", "P6"):
        for temp, expected in (("800度",False), ("801度",True), (None,None)):
            yield {("铸炉","温度"):temp}, {}, expected
    elif key == "P7":
        for points, grade in product(("19", "20", None), ("见习", "正式", None)):
            if points == "19" or grade == "见习":
                wanted = False
            elif points == "20" and grade == "正式":
                wanted = True
            else:
                wanted = None
            yield {("学员","积分"):points, ("学员","等级"):grade}, {}, wanted
    elif key == "P8":
        for height, expected in (("3米",None), ("4米",True), (None,None)):
            yield {("石台","高度"):height}, {}, expected
    else:
        raise ValueError(key)


def inspect_candidate(key, rows):
    """只比较前述合成样本。拆成多个实例时不替应用合并，额外结果单独标出。"""
    case = CASES[key]
    rules = [Rule.model_validate(r) for r in rows]
    roles = [a for r in rules for a in r.roles]
    targets = {a.name for a in roles if a.use == "target"}
    def uses(name):
        return {a.use for a in roles if a.name == name}

    report = dict(section={a.section for a in roles if a.name == case.target} == {case.section},
                  target=targets == {case.target}, targets=sorted(targets),
                  condition_roles=all(uses(n)=={"participant"} for n in case.participants),
                  observer=not case.observer or uses(case.observer)=={"observer"})
    bindings, relations = [], []
    for i, rule in enumerate(rules):
        instance = InstanceKey(project_id=1, instance_id=f"r{i}", version=1)
        ids = [(a.name, a.section) for a in rule.roles]
        relation = rule.bind(instance, "source", [ids.index(x)+1 for x in ids])
        relations.append(relation)
        for effect in relation.effects:
            names = [rule.roles[int(t.slot)-1].name for t in effect.targets]
            bindings.append([effect.result, names])
    report["bindings"] = bindings
    if len(rules) != 1 or len(bindings) != 1:
        return report
    rule, = rules
    relation, = relations
    instance = relation.key
    effect, = relation.effects
    answers = []
    for attrs, signals, wanted in probes(key):
        known = {(instance, phrase):value for phrase,value in signals.items() if value is not None}
        for slot, actor in enumerate(rule.roles,1):
            for (name,field), value in attrs.items():
                if name == actor.name and value is not None:
                    known[instance, str(slot), field] = value
        answers.append([wanted, effect.evaluate(instance, known)])
    report["probes"] = answers
    report["conditions"] = all(x is y for x,y in answers)
    return report


def summarize(results):
    for group in "CDE":
        entries = [row for tag,row in results.items() if tag[-1] == group]
        checks = [row["checks"] for row in entries if row["preview"]]
        single = [c for c in checks if "probes" in c]
        fields = ("section", "target", "condition_roles", "observer", "conditions")
        print(group, "请求", len(entries), "可预览", len(checks),
              "作用对象集合相符", sum(c["target"] for c in checks),
              "单规则单结果", len(single), "条件核对相符", sum(c["conditions"] for c in single),
              "同时满足以上角色、分区和条件检查", sum(all(c[k] for k in fields) for c in single))


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("run", help="prompt-control 下的原轮次")
    args = ap.parse_args()
    if not re.fullmatch(r"\d{8}-\d{6}-\d{6}", args.run):
        ap.error("轮次不合法")
    folder = LOG / args.run
    inputs = dict(verified(folder))
    print("已逐条核对输入", len(inputs), flush=True)
    results = {}
    for tag, answer in inputs.items():
        if tag[-1] not in "CDE":
            continue
        try:
            results[tag] = workbench(CASES[tag[:2]], answer)
        except HTTPException as exc:
            results[tag] = dict(error=exc.detail, status=exc.status_code, preview=False, rules=[])
        if results[tag]["preview"]:
            results[tag]["checks"] = inspect_candidate(tag[:2], results[tag]["rules"])
    path = folder / ("replay-" + datetime.now().strftime("%H%M%S-%f") + ".json")
    write(path, results)
    print(path)
    summarize(results)


if __name__ == "__main__":
    main()
