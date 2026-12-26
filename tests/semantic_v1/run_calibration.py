"""单轮用户对话模拟。默认离线。历史示范组只允许 --replay 本机复核。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import random
from threading import Event

from backend.app.semantic_reading import Reading, _payload
from tests.semantic_v1.calibration_cases import HOLDOUT, SWAPS, encode, materials, prompt
from tests.semantic_v1.run_model import HERE, call, check_turn


LOG = HERE.parents[1] / "test-logs.local" / "calibration"
REPEATS = 2
SCORES = ("received", "typed", "grounded", "actors", "columns", "joint")


def score(case, record):
    """只检查可直接对照的字段。实体覆盖不保证方向、事实或时间正确。"""
    flags = {k: False for k in SCORES}
    if not record.get("answer"):
        return dict(flags, problem="no answer")
    flags["received"] = True
    answer = record["answer"]
    try:
        reading = Reading.model_validate_json(_payload(answer))
    except ValueError as exc:
        return dict(flags, problem=str(exc).splitlines()[0])
    flags["typed"] = True
    try:
        Reading.parse(case.text, answer)
        flags["grounded"] = True
    except ValueError as exc:
        flags["problem"] = str(exc)
    labels = {r for unit in reading.units for r, _ in unit.roles}
    values = {v for unit in reading.units for _, v in unit.roles if isinstance(v, str)}
    required = set(case.actors)
    extra = (set(case.roster) - required) & values
    flags["missing"] = sorted(required - values)
    flags["irrelevant"] = sorted(extra)
    flags["reversed"] = sorted(labels & (required | set(case.roster)))
    flags["actors"] = not (flags["missing"] or extra)
    flags["columns"] = not flags["reversed"]
    flags["joint"] = flags["actors"] and flags["columns"] and flags["grounded"]
    return flags


def summarize(rows):
    return {key: sum(r[key] for r in rows) for key in SCORES} | {"n": len(rows)}


def archive(path, obj, replay):
    if replay:
        if json.loads(path.read_text(encoding="utf-8")) != json.loads(encode(obj)):
            raise ValueError(f"{path.name} 不一致，请核对输入、脚本与版本")
    else:
        with path.open("x", encoding="utf-8") as out:
            json.dump(obj, out, ensure_ascii=False, indent=2)


def batch(folder, jobs, replay):
    """交错顺序。每份答复独立保存。出错停止新请求，不自动重试。"""
    if not replay:
        for job in jobs:
            check_turn(job)
    stopped = Event()

    def run(job):
        key, group, text = job
        path = folder / f"{key}-{group}.json"
        if replay:
            record = json.loads(path.read_text(encoding="utf-8"))
        else:
            if stopped.is_set():
                return None
            record = call(job, "DeepSeek")
            archive(path, record, False)
        req = {"messages": [{"role": "user", "content": text}], "provider": "DeepSeek", "model": "deepseek-chat"}
        if (record["id"], record["field"], record["route"], record["request"]) != (key, group, "/api/chat", req):
            raise ValueError("原始请求不匹配")
        if not record.get("answer"):
            stopped.set()
            raise RuntimeError(f"{key} {group} 无答复，停止本轮。")
        return record

    random.Random(20261224).shuffle(jobs)
    results = [run(jobs[0])]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, record in enumerate(pool.map(run, jobs[1:]), 2):
            results.append(record)
            if not replay and (i % 8 == 0 or i == len(jobs)):
                print(f"收到 {i}/{len(jobs)}", flush=True)
    return results


def choose(metrics, prompts):
    # 同分选逐字引文通过较多的，再同分用较短提示。保留原版，即使它获胜也另测最优备选。
    def rank(k):
        return (-metrics[k]["joint"], -metrics[k]["grounded"], len(prompts[k]), k)
    return min(metrics, key=rank), min(set(metrics) - {"A"}, key=rank)


def run_round(folder, *, replay):
    dev, prompts = materials()
    inputs = dev | HOLDOUT | SWAPS
    training = []
    if replay:
        # 旧轮次的完整请求只在本机与原始记录逐字比对，不得作为新实验的配置。
        saved = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
        if saved.get("training"):
            training = saved["training"]
            prompts = saved["prompts"]
    plan = dict(training=training, prompts=prompts, cases={k: asdict(c) for k, c in inputs.items()},
                validation=list(dev), holdout=list(HOLDOUT), reversed_rosters=list(SWAPS), repeats=REPEATS,
                ranking=["-joint", "-grounded", "length", "id"])
    archive(folder / "plan.json", plan, replay)
    jobs = [(k, g, prompt(p, c, False)) for k, c in dev.items() for g, p in prompts.items()]
    records = batch(folder, jobs, replay)
    dev_scores = {g: {r["id"]: score(dev[r["id"]], r) for r in records if r["field"] == g} for g in prompts}
    metrics = {g: summarize(rows.values()) for g, rows in dev_scores.items()}
    best, alternative = choose(metrics, prompts)
    profile = dict(scores=dev_scores, metrics=metrics, selected=best, challenger=alternative,
                   selected_prompt=prompts[best], plan_sha256=sha256(encode(plan).encode()).hexdigest())
    archive(folder / "profile.json", profile, replay)
    print("选型", metrics, "最优", best, "对照备选", alternative, flush=True)
    jobs = [(k, f"{g}{int(names)}-{i}", prompt(prompts[g], c, names))
            for k, c in (HOLDOUT | SWAPS).items() for g in ("A", alternative)
            for names in (False, True) if names or k in HOLDOUT for i in range(1, REPEATS+1)]
    held = batch(folder, jobs, replay)
    rows = []
    blind = []
    random.Random(8717).shuffle(held)
    for idx, rec in enumerate(held, 1):
        k, field = rec["id"], rec["field"]
        name = f"V{idx:02d}"
        rows.append(dict(ref=name, case=k, group=field[:2], repeat=int(field[-1]), **score(inputs[k], rec)))
        blind.append(dict(ref=name, case=k, rubric=inputs[k].check, answer=rec["answer"]))
    metrics = {g: summarize([r for r in rows if r["group"] == g and r["case"] in HOLDOUT])
               for g in sorted({r["group"] for r in rows})}
    archive(folder / "blind.json", blind, replay)
    archive(folder / "evaluation.json", dict(metrics=metrics, rows=rows), replay)
    print("留出", metrics, "反转名册另计", Counter(r["group"] for r in rows if r["case"] in SWAPS))
    print("逐项语义请核对 blind.json，不用字段分数代替。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--simulate-dialogue", choices=["DeepSeek"], help="只模拟用户本轮输入，禁用样本示范")
    mode.add_argument("--replay", type=Path, help="已有轮次目录")
    args = parser.parse_args()
    if not (args.simulate_dialogue or args.replay):
        dev, prompts = materials()
        print(f"离线检查，{len(prompts)} 组通用指令，{len(dev)} 选型，{len(HOLDOUT)} 回归，{len(SWAPS)} 名册反转。")
        return
    folder = args.replay or LOG / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if args.simulate_dialogue:
        folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)
    run_round(folder, replay=bool(args.replay))


if __name__ == "__main__":
    main()
