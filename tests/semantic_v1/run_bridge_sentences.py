"""附加对照。让本地模型从短句而非固定分栏提取，和原文用完全相同的提示。"""
import argparse
from datetime import datetime
import json
from pathlib import Path
from statistics import median
from time import monotonic

from fastapi import HTTPException

from backend.app.setting_ai import ollama_content
from tests.semantic_v1.bridge import COMMON, NUMBER, inspect
from tests.semantic_v1.check_counts import matches
from tests.semantic_v1.run_bridge import NUMBERS, ROOT, payload, samples, save
from tests.semantic_v1.run_model import call

REWRITE = COMMON + NUMBER + """把当前统计问题改写为便于小模型阅读的简短中文。每句话说明一个意思，含明确主语，去掉无关背景和代词，条件与实况分开写，保留原称呼。明确写出按人还是按累计量，缺失或不确定的不要猜。数字用阿拉伯数字。只写短句，不写说明、表格、标签、分栏、JSON 或达标结论。
材料
"""
EXTRACT = COMMON + NUMBER + """输出一个 JSON 对象。每个字段都要填写，未知用 null。范围和事项用简短文字，数字用整数。明细是数组，每项包含称呼和小计，未指名时使用空数组。门槛没有时必须填 null，有时包含单位、比较和数值。
"""


def request(key, text):
    req = payload(key, "C", text)
    req["messages"][0]["content"] = EXTRACT
    return req


def live(index):
    folder = ROOT / datetime.now().strftime("sentences-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    for key in NUMBERS:
        source = index[key]
        rec = call((key, "S", REWRITE + source), "DeepSeek")
        save(folder, key, "S", rec)
        for mode in ("EF" if key.endswith("A") else "FE"):
            text = rec.get("answer") if mode == "E" else source
            if not text:
                continue
            req = request(key, text)
            row = dict(id=key, field=mode, request=req, model=req["model"])
            start = monotonic()
            try:
                row["answer"] = ollama_content(req, "短句抽取")
            except HTTPException as exc:
                row["error"] = exc.detail
            row["seconds"] = round(monotonic() - start, 2)
            save(folder, key, mode, row)
        print(key, rec.get("http"), flush=True)
    return folder


def replay(folder, index):
    def get(key, mode, expected):
        rec = json.loads((folder / f"{key}-{mode}.json").read_text(encoding="utf-8"))
        if (rec["id"], rec["field"], rec["request"]) != (key, mode, expected):
            raise ValueError(f"{key}-{mode} 输入不符")
        return rec

    records = {}
    for key in NUMBERS:
        source = index[key]
        cloud_request = dict(provider="DeepSeek", model="deepseek-chat",
                             messages=[dict(role="user", content=REWRITE + source)])
        rows = {"S": get(key, "S", cloud_request)}
        for mode in "EF":
            text = rows["S"].get("answer") if mode == "E" else source
            if not text:
                rows[mode] = {"status": "上游拒绝"}
                continue
            rec = get(key, mode, request(key, text))
            row = inspect(source, rec.get("answer"), True)
            row.update(answer=rec.get("answer"), seconds=rec["seconds"])
            if "group" in row:
                row["numeric_match"] = matches(NUMBERS[key], row["group"])
            rows[mode] = row
        records[key] = rows
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--live", action="store_true")
    choice.add_argument("--replay", type=Path)
    args = parser.parse_args()
    index = samples()
    print(len(NUMBERS), "条集合对照，每种输入一次，短句组不附原题或参考答案。", flush=True)
    folder = live(index) if args.live else args.replay
    if folder:
        records = replay(folder, index)
        for mode in "SEF":
            rows = [r[mode] for r in records.values()]
            times = [r["seconds"] for r in rows if "seconds" in r]
            print(mode, "调用", len(times), "中位秒", median(times) if times else None)
            if mode != "S":
                print("数值一致", [k for k, r in records.items() if r[mode].get("numeric_match")])
