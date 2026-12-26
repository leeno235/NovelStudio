"""V1 单段描述实验。默认只校验样本，显式指定 --live 后才调用模型。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import cache
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from time import monotonic


HERE = Path(__file__).resolve().parent
FILES = {
    "cases.json": "8bcfd9158c0ccb95dc8d64d2b8e362a113025a7c69d6f61a5da1e73fc49d2c31",
    "roles.jsonl": "99de75c202731da69c88f1790c2c9d37577904a6432303f0fe34216e787b6c18",
    "supplement.json": "f9b1e8f3fdb29ac71fa4347fe4faf4b9f4046673087107123836b7bb23024920",
}
PROMPT = (
    "请把以下片段整理成一条能独立读懂的小说设定记录。用自然中文，约120字。"
    "保留重要对象、关系方向、时间、来源、条件和例外，说明能确定的结果及不能确定的部分。"
    "只依据这段话，不补全原著，不续写，不要建议。直接给出记录。\n\n"
)


def frozen(name):
    data = (HERE / name).read_text(encoding="utf-8").strip()
    if sha256(data.encode()).hexdigest() != FILES[name]:
        raise ValueError(f"{name} 与 V1 定稿不符，请勿将修改后的材料作为 V1 发送。")
    return data


def prepare(group="all"):
    rows = [] if group == "supplement" else json.loads(frozen("cases.json"))
    if group != "base":
        rows.extend(json.loads(frozen("supplement.json")))
    jobs = []
    for field in ("scene", "variant"):
        for row in rows:
            jobs.append((row["id"], field, PROMPT + row[field]))
    return jobs


@cache
def _sample_fields():
    # 仅供测试发送前核对。不得将整条记录或判据序列化给模型。
    rows = json.loads(frozen("cases.json")) + json.loads(frozen("supplement.json"))
    texts = {(r["id"], f): r[f] for r in rows for f in ("scene", "variant")}
    rubrics = tuple(r[f] for r in rows for f in ("required", "forbidden", "expected_change"))
    return texts, rubrics


def check_turn(job):
    """拒绝夹带 V1 整题或判据的旧请求。只允许当前模拟用户的一份原话。"""
    key, field, text = job
    texts, rubrics = _sample_fields()
    # 原题和改写可能互为子串，先整体剥离当前用户输入。中间稿实验的编号带 A/B。
    if key.endswith(("A", "B")) and (key[:-1], "scene") in texts:
        key, field = key[:-1], "scene" if key.endswith("A") else "variant"
    source = texts.get((key, field if field == "variant" else "scene"))
    if source is not None:
        if not text.endswith(source):
            raise ValueError("模拟用户原文与所选题目不一致")
        text = text.removesuffix(source)
    if any(s in text for s in texts.values()) or any(s in text for s in rubrics):
        raise ValueError("禁止把样本库题面、其他轮次或评分依据作为提示示范")


def call(job, provider):
    check_turn(job)
    case_id, field, prompt = job
    body = {"messages": [{"role": "user", "content": prompt}]}
    route = "/api/local-chat"
    if provider == "DeepSeek":
        route = "/api/chat"
        body.update(provider="DeepSeek", model="deepseek-chat")
    record = dict(id=case_id, field=field, route=route, request=body)
    started = monotonic()
    conn = HTTPConnection("127.0.0.1", 8000, timeout=195)
    try:
        conn.request("POST", route, json.dumps(body).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        record["http"] = response.status
        data = json.load(response)
        if response.status == 200 and data.get("content", "").strip():
            record["answer"] = data["content"]
            record["model"] = data.get("model", body.get("model"))
        else:
            record["error"] = str(data.get("detail", "空响应"))[:180]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        record["error"] = type(exc).__name__
    finally:
        conn.close()
    record["seconds"] = round(monotonic() - started, 2)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", choices=["DeepSeek", "Ollama"])
    parser.add_argument("--group", choices=["all", "base", "supplement"], default="all")
    parser.add_argument("--case", action="append", help="限定样本编号，可重复指定")
    args = parser.parse_args()
    jobs = prepare(args.group)
    if args.case:
        if set(args.case) - {key for key, _, _ in jobs}:
            parser.error("样本编号不存在")
        jobs = [j for j in jobs if j[0] in args.case]
    frozen("roles.jsonl")
    print(f"V1 · {len(jobs)} 条独立输入", flush=True)
    if not args.live:
        return 0
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    target = HERE.parents[1] / "test-logs.local" / "semantic-v1" / f"{stamp}-{args.live}"
    target.mkdir(parents=True, exist_ok=False)
    print(target, flush=True)

    def run(job):
        record = call(job, args.live)
        path = target / f"{job[0]}-{job[1]}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        if "error" in record:
            print(path.name, record["error"], flush=True)
        return "answer" in record

    # 首次无响应就停止，避免在服务不可用时连续提交。
    if not run(jobs[0]):
        return 1
    with ThreadPoolExecutor(max_workers=3 if args.live == "DeepSeek" else 1) as pool:
        received = 1 + sum(pool.map(run, jobs[1:]))
    print(f"收到 {received}/{len(jobs)} 条回复，语义须逐条复核。")
    return int(received != len(jobs))


if __name__ == "__main__":
    sys.exit(main())
