"""W-008 中间语言对照。默认仅核对固定样本。--live 才请求模型，不连接作品库。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from time import monotonic

from fastapi import HTTPException

from backend.app.setting_ai import ollama_content
from tests.semantic_v1.bridge import Group, Sheet, inspect, prompt
from tests.semantic_v1.check_counts import EXPECTED, matches
from tests.semantic_v1.run_model import HERE, call
from tests.semantic_v1.run_structured import jobs

STORIES = "S07 S12 S21 S23 S24 S31 S35 S38".split()
NUMBERS = {row[0]: row for row in EXPECTED}
FIXTURE = "c85c15a3946cbc4c9588a6dfa50249439171832491ce4963bc2c135846739697"
ROOT = HERE.parents[1] / "test-logs.local" / "semantic-bridge"
LOCAL = "qwen2.5:3b"


def samples():
    data = (HERE / "bridge_controls.json").read_text(encoding="utf-8").strip()
    if sha256(data.encode()).hexdigest() != FIXTURE:
        raise ValueError("新题文本有变动")
    pairs = jobs("") + jobs("", True)
    pairs += [(r["id"], field, r[field]) for r in json.loads(data) for field in ("scene", "variant")]
    index = {}
    for name, field, source in pairs:
        key = name + ("A" if field == "scene" else "B")
        if name in STORIES or key in NUMBERS or name.startswith("Y"):
            index[key] = source
    if len(index) != 40 or not NUMBERS.keys() <= index.keys():
        raise ValueError("实验集不完整")
    return dict(sorted(index.items()))


def message(key, mode, source):
    return prompt(key in NUMBERS, mode) + "\n材料\n" + source


def payload(key, mode, text):
    numbers = key in NUMBERS
    field = "记录" if mode == "B" else "材料"
    return dict(model=LOCAL, stream=False, format=(Group if numbers else Sheet).model_json_schema(),
                options={"temperature": 0, "num_ctx": 8192, "num_predict": 1200},
                messages=[dict(role="system", content=prompt(numbers, mode)),
                          dict(role="user", content=json.dumps({field: text}, ensure_ascii=False))])


def save(folder, key, mode, rec):
    with (folder / f"{key}-{mode}.json").open("x", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=2)


def cloud(folder, key, mode, source):
    rec = call((key, mode, message(key, mode, source)), "DeepSeek")
    save(folder, key, mode, rec)
    return rec


def local(folder, key, mode, text):
    request = payload(key, mode, text)
    rec = dict(id=key, field=mode, request=request, model=LOCAL)
    start = monotonic()
    try:
        rec["answer"] = ollama_content(request, "中文记录对照")
    except HTTPException as exc:
        rec["error"] = exc.detail
    rec["seconds"] = round(monotonic() - start, 2)
    save(folder, key, mode, rec)


def live(index):
    folder = ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = {(key, mode): pool.submit(cloud, folder, key, mode, source)
                 for key, source in index.items() for mode in ("I", "A")}
        for key, source in index.items():
            raw = tasks[key, "I"].result().get("answer")
            checked = inspect(source, raw, key in NUMBERS, lines=True)
            for mode in ("BC" if key.endswith("A") else "CB"):
                if mode == "C":
                    local(folder, key, mode, source)
                elif checked["status"] == "可复核":
                    local(folder, key, mode, raw)
            print(key, checked["status"], tasks[key, "A"].result().get("http"), flush=True)
    return folder


def load(folder, key, mode, text):
    rec = json.loads((folder / f"{key}-{mode}.json").read_text(encoding="utf-8"))
    if mode in ("I", "A"):
        req = dict(provider="DeepSeek", model="deepseek-chat",
                   messages=[dict(role="user", content=message(key, mode, text))])
    else:
        req = payload(key, mode, text)
    if (rec["id"], rec["field"], rec["request"]) != (key, mode, req):
        raise ValueError(f"{key}-{mode} 输入不符")
    return rec


def replay(folder, index):
    records = {}
    for key, source in index.items():
        rows = {}
        for mode in "IACB":
            if mode == "B" and rows["D"]["status"] != "可复核":
                if (folder / f"{key}-B.json").exists():
                    raise ValueError("被拒中间稿不应调用本地转录")
                rows["B"] = {"status": "上游拒绝"}
                continue
            rec = load(folder, key, mode, rows["D"]["answer"] if mode == "B" else source)
            plan = rows["D"]["fields"] if mode == "B" else None
            row = inspect(source, rec.get("answer"), key in NUMBERS, lines=mode == "I", plan=plan)
            row.update(answer=rec.get("answer"), seconds=rec["seconds"], model=rec.get("model"))
            if "group" in row:
                row["numeric_match"] = matches(NUMBERS[key], row["group"])
            rows["D" if mode == "I" else mode] = row
        records[key] = rows
    return records


def summary(records):
    for mode in "ABCD":
        rows = [r[mode] for r in records.values()]
        times = [r["seconds"] for r in rows if "seconds" in r]
        matches_n = sum(r.get("numeric_match", False) for r in rows if r["status"] == "可复核")
        print(mode, dict(Counter(r["status"] for r in rows)), "数值一致", matches_n,
              "调用", len(times), "中位秒", median(times) if times else None)
    chain = [r["D"]["seconds"] + r["B"]["seconds"]
             for r in records.values() if "seconds" in r["B"]]
    if chain:
        print("B 两次请求用时之和的中位秒", median(chain))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--live", action="store_true")
    choice.add_argument("--replay", type=Path)
    args = parser.parse_args()
    index = samples()
    print(f"命题 {len(index)-len(NUMBERS)}，集合 {len(NUMBERS)}，每条独立一次，无重试。", flush=True)
    folder = live(index) if args.live else args.replay
    if folder:
        summary(replay(folder, index))
