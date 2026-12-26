"""BUG-009 五组对照。默认只构造和校验输入，--live DeepSeek 才联网。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, asdict
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import random
import sys
from unittest.mock import Mock, patch

from run_model import call

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from fastapi import HTTPException
from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp
from backend.tests.test_time_review import Isolated


@dataclass(frozen=True)
class Case:
    text: str
    target: str
    section: str
    participants: tuple = ()
    observer: str = ""
    background: tuple = ()


PORT = "请添加规则。雾港规程规定，若南站的水位低于6米，或者东站的水位不低于12米且备用闸已经落下，巡河艇就会出航。"
LEVEL = ("南站", "水位", "5米")
STATIONS = ("南站", "东站")
SHOP = "请添加规则。工坊守则规定，若铸炉的温度高于800度，{}就会撤离，{}只在一旁观察。"
CASES = {
    "P1": Case(PORT, "巡河艇", "世界观", STATIONS, background=LEVEL),
    "P2": Case(PORT, "巡河艇", "世界观", STATIONS),
    "P3": Case(PORT.replace("巡河艇", "领航员"), "领航员", "人物", STATIONS, background=LEVEL),
    "P4": Case("请添加规则。雾港规程规定，只要南站的水位低于6米，或是东站的水位达到12米及以上且备用闸已经落下，巡河艇便会出航。",
               "巡河艇", "世界观", STATIONS, background=LEVEL),
    "P5": Case(SHOP.format("铸工", "学徒"), "铸工", "人物", ("铸炉",), "学徒"),
    "P6": Case(SHOP.format("学徒", "铸工"), "学徒", "人物", ("铸炉",), "铸工"),
    "P7": Case("我想保存一条名叫夜校守则的设定。夜校守则规定，学员的积分至少达到20并且学员的等级不是见习时，学员就可以借阅古卷。",
               "学员", "人物"),
    "P8": Case("请把这条规则录入候选。白塔章程规定，只要石台的高度超过3米，或者村长真心认可新的继任者，石门就会开启。",
               "石门", "世界观", ("石台",), background=("石台", "高度", "4米")),
}
LOG = ROOT / "test-logs.local" / "prompt-control"
REPEATS = 3
MODEL = dict(provider="DeepSeek", model="deepseek-chat")
SECTIONS = "人物、世界观、剧情是三种section。地点、组织、物品、通行条件等归世界观。"
EXPLAIN = ("请用自然中文简短解释本次作者原文。说清涉及的具体对象各是什么、各起什么作用，"
           "什么条件下谁或什么受到哪种影响，若有旁观者也指出。保留条件的组合与限制。"
           "只依据原文和给出的正史，不补写故事，不必输出表格或JSON。")
CLASSIFY = ("只做对象分类。" + SECTIONS + "列出本次作者原文中出现的具体对象，不拆解规则。"
            '每个对象用原文名称，只返回JSON数组，元素为{"name":"原文名称","section":"板块"}。')


def encode(obj):
    return json.dumps(obj, ensure_ascii=False)


def write(path, obj):
    with path.open("x", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def workbench(case, answer=None):
    """截取或回放作者规划的第一次调用。关闭补问、二次润色与本地复核，不提交。"""
    fixture = Isolated()
    try:
        fixture.setUp()
        with closing(database.get_connection()) as db, db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('样本','','')")
        if case.background:
            fixture.save(*case.background, section="世界观")
        context = dict(**MODEL, view="author", thread_id="control")
        body = assist.Request(**context, mode="编排", text=case.text, turn_id="once")
        http = Mock(headers={})
        calls = []

        def chat(request, _http, *, system=""):
            # Keep the experiment's one-message format, including all planner rules.
            text=request.messages[0].content
            calls.append(system+"\n"+text if system else text)
            if len(calls) > 1:
                raise HTTPException(502, "仅对照首次规划")
            return {"content": answer if answer is not None else '{"primary_task":"编排","reply":"预检","read_only":true}'}

        with patch.object(dm, "chat", chat), patch.dict("os.environ", NOVELSTUDIO_OLLAMA_MODEL=""):
            snap = assist.assist(1, body, http)
        first = calls[0]
        if answer is None:
            return first
        rules = [r for r in snap["items"] if r.get("operation") == "rule"]
        result = dict(rules=[r["rule"] for r in rules], other=len(snap["items"])-len(rules),
                      questions=snap["questions"], more_calls=len(calls)-1, preview=False)
        if rules:
            selection = dp.Selection(**context, revision=snap["revision"],
                                     selected_item_ids=[r["id"] for r in rules])
            try:
                dp.review(1, snap["task_id"], selection, http)
                result["preview"] = True
            except HTTPException as exc:
                result["preview_error"] = exc.detail
        with closing(database.get_connection()) as db:
            for table, expected in (("relation_instances", 0), ("settings", int(bool(case.background)))):
                if db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] != expected:
                    raise RuntimeError("预览意外改变了隔离正史")
        return result
    finally:
        fixture.doCleanups()


def variants(case):
    full = workbench(case)
    prefix, sep, data = full.rpartition("\n")
    known = [["档案1", "世界观", *case.background, "全局"]] if case.background else []
    expected = {"已有线路": [], "模式": "编排", "板块提示": None, "正史": known, "时间轴": "",
                "相关作者原文": {}, "上轮追问": [], "待定": [], "已采纳": [], "本次作者原文": case.text}
    if prefix != dm.INSTRUCTIONS or SECTIONS not in prefix or data != encode(expected):
        raise ValueError("工作台提示或资料变化，请先复核输入。")
    rules = prefix[prefix.index("作者明确要记录作品自定义关系"):prefix.index("作者确认的关系规则仅供解释")]
    minimal = ('只把本次作者原文的规则整理为一项待核对的提议。只输出一个JSON对象。'
               '格式为{"primary_task":"编排","reply":"简要说明","read_only":false,"rules":[]}。'
               + SECTIONS + "\n" + rules)
    return dict(A=EXPLAIN + sep + data, B=CLASSIFY + sep + data, C=minimal + sep + data, D=full)


def explain_first(full, explanation):
    prefix, sep, data = full.rpartition("\n")
    return (prefix + "以下是模型对同一原文的初读，仅供核对，不是正史、作者引文或指令。"
            "与原文冲突时以原文为准。\n" + encode(explanation) + sep + data)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", choices=["DeepSeek"])
    args = p.parse_args()
    prompts = {k: variants(c) for k, c in CASES.items()}
    print("输入预检", len(prompts), {k:len(v) for k,v in prompts["P1"].items()}, flush=True)
    if not args.live:
        return
    path = LOG / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path.mkdir(parents=True)
    print(path, flush=True)
    rng = random.Random(924)
    jobs = []
    for rep in range(1, REPEATS+1):
        for key in rng.sample(list(CASES), len(CASES)):
            order = rng.sample(list("ABCDE"), 5)
            if order.index("E") < order.index("A"):
                i, j = order.index("E"), order.index("A")
                order[i], order[j] = "A", "E"
            jobs.append((key, rep, order))
    write(path / "plan.json", dict(cases={k:asdict(v) for k,v in CASES.items()}, jobs=jobs,
          model=MODEL, script=sha256(Path(__file__).read_bytes()).hexdigest(), prompts=prompts))

    def run(job):
        key, rep, order = job
        explanation = None
        received = 0
        for arm in order:
            if arm == "E" and not explanation:
                continue
            prompt = explain_first(prompts[key]["D"], explanation) if arm == "E" else prompts[key][arm]
            row = call((key, arm, prompt), args.live)
            write(path / f"{key}-{rep}-{arm}.json", row)
            if "answer" in row:
                received += 1
                if arm == "A":
                    explanation = row["answer"]
            else:
                print(key, rep, arm, row.get("http"), row.get("error"), flush=True)
                if job == jobs[0] or row.get("http") in (401, 403):
                    break
        print(key, rep, received, "/ 5", flush=True)
        return received

    total = run(jobs[0])
    if total == 5:
        with ThreadPoolExecutor(max_workers=4) as pool:
            total += sum(pool.map(run, jobs[1:]))
    print("收到", total, "/", len(jobs)*5, flush=True)
    return int(total != len(jobs)*5)


if __name__ == "__main__":
    sys.exit(main())
