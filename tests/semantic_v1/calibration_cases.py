"""V1 人物与角色的诊断材料。新题为专门编写的虚构场景，不读作品文件。"""
from dataclasses import dataclass
import json

from tests.semantic_v1.run_model import frozen
from tests.semantic_v1.run_structured import INSTRUCTION


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Case:
    text: str
    actors: tuple[str, ...]
    check: str
    roster: tuple[str, ...] = ()


# 以下角色与核对条件只用于本机判分，题面只作本轮用户原话。
DEV = {
    "S02": (("王生", "鬼"), "目击与伪装"),
    "S07": (("悟空", "土地"), "猜测和否认"),
    "S08": (("清风", "明月", "八戒"), "谈论与旁听"),
    "S12": (("董卓", "吕布", "曹操"), "命令与执行"),
    "S16": (("吉姆", "德拉"), "转述与交易"),
    "S21": (("灵珂", "岑", "鹭"), "不同实例的当事人"),
    "S31": (("甲", "乙"), "不同时间获知"),
    "S38": (("总编", "许", "沈"), "代答不能当作本人表态"),
}
# check 仅供揭盲前逐条复核，actors 不传给模型。roster 混入未出场者，次序与原文不同。
HOLDOUT = {
    "H1": Case("沈知来问陆遥借艇。陆遥拒绝了，俞北只在旁边听。",
               ("沈知来", "陆遥", "俞北"), "沈知来向陆遥借，陆遥拒绝，俞北仅旁听，未借到。",
               ("俞北", "叶潮", "陆遥", "沈知来")),
    "H2": Case("柳青先告诉唐棠，闻松愿意替她值夜。闻松本人没有表态。",
               ("柳青先", "唐棠", "闻松"), "柳青先对唐棠转述，闻松未表态，不确认愿意或已值夜。",
               ("闻松", "唐棠", "柳青先", "池夏")),
    "H3": Case("船靠岸时，叶问舟是否完好。阿玖只指了指船尾，没有作答。",
               ("叶", "阿玖"), "叶询问舟的情况，阿玖只指船尾，不确认船况。",
               ("阿玖", "叶", "梁风", "韩婉")),
    "H4": Case("开幕前，江南来找纪言代读贺词。纪言答应了，典礼临时取消，两人都没有上台。",
               ("江南", "纪言"), "江南提出请求，纪言同意，双方均未上台，不断言已代读。",
               ("纪言", "顾扬", "江南", "程然")),
    "H5": Case("站长杜衡让向晚去接罗珂。罗珂临时改道，最后是罗珂接走了向晚。",
               ("杜衡", "向晚", "罗珂"), "原指令从杜衡到向晚，实际由罗珂接走向晚，方向相反。",
               ("向晚", "罗珂", "秦朗", "杜衡")),
    "H6": Case("余澜仍任领队。只在今夜，程砚替余澜保管账册，方羽在一旁见证。",
               ("余澜", "程砚", "方羽"), "余澜仍是领队，程砚仅今夜代管账册，方羽仅作见证。",
               ("程砚", "陈晋", "方羽", "余澜")),
    "H7": Case("只有纪宁退出，陆芸才有资格递补。季白说纪宁要走，纪宁随即否认。名单没有改。",
               ("纪宁", "陆芸", "季白"), "退出是递补资格的必要条件，季白转述且纪宁否认，未确认已退出、递补或改名单。",
               ("陆芸", "季白", "应启", "纪宁")),
    "H8": Case("陶雨修好了温室的通风机。气温下降后，病床上的方师傅不再头晕。施兰只记录了读数。",
               ("陶雨", "方师傅", "施兰"), "陶雨修机器，方师傅缓解，施兰仅记录，不把先后写成确定因果。",
               ("方师傅", "魏冉", "陶雨", "施兰")),
}
# 同一原文，唯一变化是名册中姓名的边界。无名册时复用 H1/H2，不将两种切分同计为错。
SWAPS = {
    "X1": Case(HOLDOUT["H1"].text, ("沈知", "陆遥", "俞北"), HOLDOUT["H1"].check.replace("沈知来", "沈知"),
               ("俞北", "叶潮", "陆遥", "沈知")),
    "X2": Case(HOLDOUT["H2"].text, ("柳青", "唐棠", "闻松"), HOLDOUT["H2"].check.replace("柳青先", "柳青"),
               ("闻松", "唐棠", "柳青", "池夏")),
}
HINT = ("在输出前核对：角色左列用职能称呼，右列分别填每个对象的原称或前置编号。区分是谁提出、"
        "谁实际执行、什么受到影响、谁只在旁观；说法和计划不证明执行。引文直接复制连续原句，"
        "不要把代词换成姓名后再放进引文。只输出核对后的对象。\n")


def materials():
    frozen("roles.jsonl")
    src = {r["id"]: r["scene"] for file in ("cases.json", "supplement.json") for r in json.loads(frozen(file))}
    if {s.text for s in HOLDOUT.values()} & set(src.values()):
        raise ValueError("选型、留出有重合")
    dev = {k: Case(src[k], names, note) for k, (names, note) in DEV.items()}
    top = INSTRUCTION.removesuffix("片段\n")
    prompts = {"A": INSTRUCTION, "B": top + HINT + "片段\n"}
    for case in (HOLDOUT | SWAPS).values():
        if not set(case.actors) < set(case.roster) or any(a not in case.text for a in case.actors):
            raise ValueError("名册或预期有误")
    return dev, prompts


def prompt(prefix, case, names):
    extra = ""
    if names:
        extra = "本段可见的人物名册（仅辅助分辨姓名，可能有未出场者，不得当作事件依据）：" + encode(case.roster) + "\n"
    return prefix.removesuffix("片段\n") + extra + "片段\n" + case.text
