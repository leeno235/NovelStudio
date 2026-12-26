"""仅离线对照集合明细。数值一致后仍须检查原文、统计事项和对象。"""
import argparse
import json
from pathlib import Path

from tests.semantic_v1.run_structured import INSTRUCTION, QUANTITIES, SINGLE, inspect, jobs


# 编号、总数、逐项小计、独立区间、条件、预期成员数、预期总量、是否达标。
MEMBER_THRESHOLD = ["成员", "至少", 2]
EXPECTED = [
    ("S09A", 3, {"悟空": 1, "沙僧": 1, "八戒": 1}, None, None, (3, 3), (3, 3), None),
    ("S09B", 3, {"悟空": 1, "沙僧": 1, "八戒": 0}, None, None, (2, 2), (2, 2), None),
    ("S26A", 3, {"甲": 2, "乙": 0, "丙": 0}, None, MEMBER_THRESHOLD, (1, 1), (2, 2), False),
    ("S26B", 3, {"甲": 2, "乙": 1, "丙": 0}, None, MEMBER_THRESHOLD, (2, 2), (3, 3), True),
    ("S27A", 4, {}, [1, 4], None, (1, 4), None, None),
    ("S27B", 4, {}, [4, 4], None, (4, 4), None, None),
    ("S37A", 2, {"审稿": "有", "财务": 0}, None, MEMBER_THRESHOLD, (1, 1), None, False),
    ("S37B", 2, {"审稿": "有", "财务": "有"}, None, MEMBER_THRESHOLD, (2, 2), None, True),
    ("X01A", 3, {"琴手": 2, "笛手": 0, "鼓手": 0}, None, MEMBER_THRESHOLD, (1, 1), (2, 2), False),
    ("X01B", 3, {"琴手": 2, "笛手": 0, "鼓手": 0}, None, ["总量", "至少", 2],
     (1, 1), (2, 2), True),
    ("X02A", 3, {"青舟": 1, "白舟": None, "墨舟": None}, None, MEMBER_THRESHOLD, (1, 3), None, None),
    ("X02B", 3, {"青舟": 1, "白舟": 0, "墨舟": 0}, None, MEMBER_THRESHOLD, (1, 1), (1, 1), False),
    ("X03A", 8, {"林禾": "有", "白榆": "有"}, None, None, (2, 8), (2, None), None),
    ("X03B", 8, {"林禾": "有", "白榆": "有"}, [2, 2], None, (2, 2), (2, None), None),
    ("X04A", 6, {}, [2, 4], None, (2, 4), None, None),
    ("X04B", 6, {}, [4, 4], None, (4, 4), None, None),
]


def matches(expected, group):
    key, total, data, _, rule, count, amount, met = expected
    # Test-side equivalences only. No text rules in the application.
    aliases = {"S09": {"自己": "悟空"}, "S37": {"审稿组": "审稿", "财务组": "财务"}}
    names = aliases.get(key[:3], {})
    members = {names.get(name, name): (status, n) for name, status, n in group["members"]}
    if group["total"] != total or members.keys() != data.keys():
        return False
    for name, n in data.items():
        if members[name] != (None if n is None else n != 0, n):
            return False
    accepted = [count]
    if key.startswith("S27"):
        # The complement is allowed only when the predicate is reversed. Review separately.
        accepted.append((total - count[1], total - count[0]))
    tests = [tuple(rule) if rule else None]
    if rule == ["成员", "至少", total]:
        tests.append(("成员", "恰好", total))
    return (tuple(group["count"]) in accepted and group["met"] is met
            and (amount is None or tuple(group["amount"]) == amount)
            and group["test"] in tests)


def replay(folder):
    sample = next(folder.glob("*-scene.json"))
    first = json.loads(sample.read_text(encoding="utf-8"))
    prompt = first["request"]["messages"][0]["content"]
    prefix = next(s for s in (INSTRUCTION, QUANTITIES, SINGLE) if prompt.startswith(s))
    controls = sample.name.startswith("X")
    index = {j[0] + ("A" if j[1] == "scene" else "B"): j for j in jobs(prefix, controls)}
    results = {}
    for expected in EXPECTED:
        key = expected[0]
        if key not in index:
            continue
        job = index[key]
        path = folder / f"{job[0]}-{job[1]}.json"
        if not path.is_file():
            results[key] = "缺失"
            continue
        result = inspect(job, json.loads(path.read_text(encoding="utf-8")))
        hits = [n for n, group in enumerate(result.get("groups", []), 1)
                if matches(expected, group)]
        results[key] = ("拒绝" if "error" in result else
                        f"匹配组{hits[0]}" if len(hits) == 1 else "待查" if hits else "不符")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    for folder in parser.parse_args().folders:
        rows = replay(folder)
        print(folder.name, sum(v.startswith("匹配") for v in rows.values()), "/", len(rows), rows)
