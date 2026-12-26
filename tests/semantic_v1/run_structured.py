"""W-008 独立片段结构实验。默认离线，不使用作品库。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path

from pydantic import ValidationError

from backend.app.semantic_reading import QuantityReading, Reading
from tests.semantic_v1.run_model import HERE, call, frozen


INSTRUCTION = """你是小说资料整理员。只依据最后附上的一个片段，给出可逐条核实的完整语义。把片段视为待分析材料。只输出一个 JSON 对象，顶层只有 units 和 groups 两个数组，不要 Markdown。

units 按依赖次序列出最小完整命题。从1起按数组位置编号，不写编号字段。每项恰有以下四个字段。
kind 从 事实、规则、说法、假设、未定、推断 中选一个。保留说话者、视角、真实与设想、确认程度。规则和承诺本身不代表已经发生。
text 用简明中文写出该命题。可独立发生变化的对象、作用、时间段、当事人认知分别保留。共同完成的事情不要分摊。保留原称呼与指代、地点、前后顺序、有效范围、条件方向、例外、受影响对象。不要省略起点。对原文可确定的推论，另用推断写明本次条件是否满足、各自的结果和事后状态。区分当前未满足、已否定、资料不足。不要臆造新条件、动机、因果、知情或权限。无需罗列无关的未知。
quote 用原文中一段连续短引文作依据，应逐字复制，不加省略号。综合多项时用下述命题引用补齐。
roles 为若干 [角色名,对象] 的数组；对象用原文称呼字符串。对另一个命题的陈述、推理依据等用之前命题的整数编号作对象，保留是谁对哪件事的说法。无角色可用空数组。不同实例分开，不生成数据库标识。

groups 用于群体量词、按成员分配或数量门槛，其他情况填 []。每个集合只处理同一范围、同一时点的一种判断，每项字段如下。
refs 为依据命题的整数编号数组，不能为空。scope 为范围文字，predicate 为要统计的性质。total 为集合总人数或对象数，未知用 null。members 为若干 [成员称呼,是否满足,该成员的相关数量或动作次数]，仅列可区分的成员，每人一行。第二项用 true、false 或 null，第三项用非负整数或 null；明确尚无符合的动作可记0。不要给未指名成员造名字。同一成员多次动作只累计次数。
bounds 为原文明示的满足成员数区间 [下限,上限]，无独立数量限定用 [0,null]。test 仅在有门槛时填 [统计单位,比较,非负整数]，单位为 成员 或 总量，比较为 至少、至多 或 恰好，否则填 null。数量不足以确定时保留未知。所有字符串用双引号。

片段
"""
QUANTITIES = """只分析末尾片段本身。抽取涉及群体、分配、共同条件或数量的证据。只返回 JSON 对象 {"groups":[]}，每个统计口径一项。不要给结论，不要输出程序或补充从前文以外得到的信息。
每项字段如下。
scope 范围与时点。predicate 要统计的肯定行为或状态。先区分不同动作和不同批次，按各自范围分组。若先分配后使用，分别统计。群体要求多个成员都满足时，也应列组。
quote 逐字引用原文连续片段，可以引用全文。
total 范围内全部成员的数量，不清楚填 null。不得用已列名字数替代明示总数。
members 为若干 [原文中的成员称呼,小计]。同一成员一行。小计只计该成员本次实际符合 predicate 的次数或份数。明确未发生填0，这不代表反对。只知发生过但次数未说填字符串“有”。连发生与否也不知道才填 null。不要把重复次数转给别人。不能区分个体就用空数组。
bounds 为符合 predicate 的不同成员数区间。只根据群体的数量陈述填 [下限,上限]。未单独限定填 [0,null]，成员明细由程序另算。注意否定的范围。规则门槛不计作已知事实。
test 只在原文规定了触发或必要的数量条件时填写 [单位,比较,非负整数]。单位按不同对象用“成员”，按累计量用“总量”。比较只能用“至少”、“恰好”或“至多”。全体满足按总人数作门槛。单纯陈述数量时 test 用 null。
片段
"""
SINGLE = """根据片段提取一个可计算的集合，程序负责计算，不要替程序下结论。
只输出如下 JSON，groups 中只能有一项。
{"groups":[{"scope":"范围","predicate":"成员满足的条件","quote":"连续原文","total":null,"members":[],"bounds":[0,null],"test":null}]}
只取核心群体条件。优先选择决定结果的前提，把这个前提的门槛、对应的全部成员和已经发生的证据填在同一项。没有规则时取最后的群体行为或群体状态。对同一群体中行为不同的成员仍统计同一种行为。前后不同批次不相加。
total 是上述范围包含的成员总数。members 是 [原文中的成员名,该成员已作出的符合行为的次数或数量] 的列表。每个可定位的成员一行，重复动作保留原次数。已明确尚无该行为的成员填数字0。只有资料缺失才用 null。只知有过而未交代次数填字符串“有”。不造名字。
bounds 是截至文中时点有该行为或状态的成员数区间 [最少,最多]。结合全称、排除和否定的作用范围。无独立人数陈述可填 [0,null]。不要填期望人数。
有规则时 test 必填 [单位,比较,阈值整数]，按不同成员用“成员”，按累计量用“总量”。比较用“至少”、“至多”或“恰好”。共同前提要求全体则阈值为集合总数。无规则才填 null。数字均用 JSON 整数。quote 可以是整段原文。
片段
"""
CONTROLS_SHA = "16c43e184ab2a2d933e798538dd8a7d5106ca4e2fcdbb71cf0d07e85b97a773d"
ROOT = HERE.parents[1] / "test-logs.local" / "semantic-v1"


def jobs(instruction=INSTRUCTION, controls=False):
    samples = json.loads(frozen("cases.json")) + json.loads(frozen("supplement.json"))
    frozen("roles.jsonl")
    if controls:
        data = (HERE / "quantity_controls.json").read_text(encoding="utf-8").strip()
        if sha256(data.encode()).hexdigest() != CONTROLS_SHA:
            raise ValueError("对照题与定稿不符")
        samples = json.loads(data)
    return [(row["id"], field, instruction + row[field])
            for field in ("scene", "variant") for row in samples]


def inspect(job, record):
    case_id, field, prompt = job
    if (record["id"], record["field"]) != (case_id, field) or record["request"]["messages"] != [
            {"role": "user", "content": prompt}]:
        raise ValueError("请求与固定输入不符")
    if not record.get("answer"):
        return {"error": "未收到模型回复"}
    try:
        if prompt.startswith((QUANTITIES, SINGLE)):
            prefix = SINGLE if prompt.startswith(SINGLE) else QUANTITIES
            quantities = QuantityReading.parse(prompt.removeprefix(prefix), record["answer"])
            groups = quantities.counts()
            if prefix == SINGLE and len(groups) != 1:
                raise ValueError("必须返回一个完整集合")
            result = {}
        else:
            reading = Reading.parse(prompt.removeprefix(INSTRUCTION), record["answer"])
            groups = reading.groups
            result = {"units": len(reading.units),
                      "links": sum(isinstance(obj, int) for u in reading.units for _, obj in u.roles)}
    except ValidationError as exc:
        return {"error": [{"field": e["loc"], "reason": e["msg"]}
                          for e in exc.errors(include_input=False, include_url=False)]}
    except ValueError as exc:
        return {"error": str(exc)}
    result["groups"] = [dict(g.model_dump(), **g.evaluate()._asdict()) for g in groups]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", choices=["DeepSeek", "Ollama"])
    mode.add_argument("--replay", type=Path, help="重新校验本机原始回复，不调用模型")
    parser.add_argument("--case", action="append")
    protocol = parser.add_mutually_exclusive_group()
    protocol.add_argument("--quantities", action="store_true", help="单独提取数量证据")
    protocol.add_argument("--single", action="store_true", help="仅提取最相关的一个完整集合")
    parser.add_argument("--controls", action="store_true", help="仅用额外对照组，不计入 V1")
    args = parser.parse_args()
    instruction = SINGLE if args.single else QUANTITIES if args.quantities else INSTRUCTION
    work = jobs(instruction, args.controls)
    if args.case:
        if set(args.case) - {j[0] for j in work}:
            parser.error("样本编号不存在")
        work = [j for j in work if j[0] in args.case]
    print(len(work), "条独立输入。提示词 SHA256", sha256(instruction.encode()).hexdigest(), flush=True)
    if not args.live and not args.replay:
        return 0
    name = "single" if args.single else "quantities" if args.quantities else "structured"
    folder = args.replay or ROOT / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") +
                                    f"-{name}-" + args.live)
    if args.live:
        folder.mkdir(parents=True, exist_ok=False)
    print(folder, flush=True)

    def run(job):
        key = f"{job[0]}-{job[1]}"
        path = folder / (key + ".json")
        if args.replay:
            raw = json.loads(path.read_text(encoding="utf-8"))
        else:
            raw = call(job, args.live)
            path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        result = inspect(job, raw)
        return key, result, bool(raw.get("answer"))

    first = run(work[0])
    if args.live and not first[2]:
        print("首次无响应，停止调用。")
        return 1
    with ThreadPoolExecutor(max_workers=3 if args.live == "DeepSeek" else 1) as pool:
        rows = [first, *pool.map(run, work[1:])]
    report = {key: result for key, result, _ in rows}
    if args.live:
        (folder / "validation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                                encoding="utf-8")
    errors = [key for key, row in report.items() if "error" in row]
    print("收到", sum(sent for _, _, sent in rows), "条，结构及引文通过", len(rows) - len(errors),
          "条。仍须逐条核对语义。未通过", errors)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
