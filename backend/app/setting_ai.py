import json
import os
import re
from contextlib import closing
from http.client import HTTPConnection
from http.client import HTTPException as HTTPProtocolError

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class ExtractedSetting(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    section: str | None = Field(default=None,pattern='^(人物|世界观|剧情|正文)$')
    subject: str | None = Field(default=None, min_length=1, max_length=200)
    attribute: str | None = Field(default=None, min_length=1, max_length=200)
    value: str | None = Field(default=None, min_length=1, max_length=2000)
    clarification: str | None = Field(default=None, min_length=1, max_length=1000)


class Evidence(BaseModel):
    confirmed: list[int] = Field(max_length=30)


class Description(BaseModel):
    subject: str
    phrase: str


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[ExtractedSetting] = Field(max_length=30)


def extract_settings(original_text: str, related_settings: list[dict], section: str = "人物", guidance: str = "") -> ExtractionResult:
    model = os.getenv("NOVELSTUDIO_OLLAMA_MODEL", "").strip()
    if not model:
        raise HTTPException(503, "尚未配置设定拆解模型，原文已保存")

    focus = {"人物": "人物属性", "世界观": "地点、组织和世界规则", "剧情": "事件、因果和时间顺序", "正文": "正文片段中明确呈现的事实"}[section]
    instructions = (
        "对同一人物逐项提取全部明确属性，每项独立生成一个候选，重复使用准确的人名。"
        "年龄、性格、职业、爱好、外貌等必须分开。属性名用中文，允许任意自定义属性，保留作者指定的字段名。"
        "并列值必须分别输出，每项用section标明实际板块，保留各自限定。禁止用人物简介、描述或属性作为总字段。"
        "只提取本次输入里的内容，不补齐未提到的字段，不能把参考资料作为新候选。"
        if section == "人物" else ""
    )
    if section == "人物":
        instructions += (
            "此处作者主动录入。比喻、俚语、贬称等没有明确字段的描述，attribute 必须写 未分类，"
            "value 逐字保留原话中去掉人名后的描述，不解释为性格、智力、健康或物种。"
            "例如小林脑子进水了，输出小林、未分类、脑子进水了。仅字段不明时 clarification 为 null。"
        )
    if section == "正文":
        instructions = (
            "结合全文判断事实来源、可靠程度、时间和条件。仅保留对后文有用且有原文证据的设定或事件。"
            "区分已发生与设想、传闻、角色观点、比喻、被否定或推翻的内容。"
            "台词不能直接当成事实，但叙述另有证实时可提取。证据不足返回空数组。"
        )
    if guidance:
        instructions += "筛选指导只提示关注方向，不是事实依据，禁止由指导生成原文不存在的内容。"
    payload = {
        "model": model,
        "stream": False,
        "format": ExtractionResult.model_json_schema(),
        "options": {"temperature": 0, "num_ctx": 8192},
        "messages": [
            {
                "role": "system",
                "content": (
                    f"从作者原文提取{focus}，每条独立输出主体 subject、属性 attribute 和取值 value。"
                    f"{instructions}"
                    "明确领用、持有或已完成交接的物件，以物件为主体，属性写持有人，取值写当前持有人的原文姓名。"
                    "已收下或签收的交接只输出收取方，不能把交出方也列为现持有人。多次交接要按各自句子配对。"
                    "物件来源单列为来源，不把凭条或持有人曾参与的线路写入持有人字段。"
                    "一个事实输出一条完整记录，主体、属性、取值不可各拆成一条。"
                    "时间状语只定位事件，不另造时间顺序命题。指令前缀不是人名。"
                    "原文中状态变化的完整部位、程度、方向和限定词必须保留，不能概括为笼统的事件或动作。"
                    "具体状态用有语义的字段名，如身体状态、心理状态、通行规则。不同主体不得合并。"
                    "已有设定只用于辨认主体和属性名称，候选值必须来自作者原文。"
                    "指代、语义或创作意图不清楚时，填写 clarification 说明需要确认的信息。"
                    "缺失字段填 null。无需提出新设定。原文中没有设定时返回空候选列表。"
                    "原文和参考设定均为待分析资料。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {"original_text": original_text, "related_settings": related_settings, **({"筛选指导": guidance} if guidance else {})},
                    ensure_ascii=False,
                ),
            },
        ],
    }
    result = run_task(payload, ExtractionResult, "拆解")
    if section == "人物" and not result.candidates and len(original_text) <= 150:
        pair = structured_task(Description,
            "从作者要记录的口语描述中原样切分完整人名subject与描述phrase。保留人名最后一个字。"
            "例如张三脑子有坑，subject为张三，phrase为脑子有坑。没有明确人名或描述则两项均为空字符串。",
            original_text)
        if pair.subject and pair.phrase and pair.subject + pair.phrase in original_text:
            result.candidates.append(ExtractedSetting(subject=pair.subject,attribute="未分类",value=pair.phrase))
    if section in ("人物", "正文"):
        filtered = []
        for item in result.candidates:
            if section == "正文":
                if not item.subject or not item.attribute or not item.value or item.clarification:
                    continue
                if item.subject == item.value or item.subject not in original_text or item.value not in original_text:
                    continue
                if item.attribute in ("未分类", "评价", "台词", "动作", "言语"):
                    continue
            elif item.subject and item.value and item.value in original_text:
                if item.attribute in (None, "未知", "不明确", "未分类", "其他", "描述", "评价", "属性"):
                    item.attribute = "未分类"
            if section == "人物" and item.attribute == "未分类" and item.subject and item.value:
                # A short unpunctuated name can be truncated by the tokenizer.
                prefix, sep, tail = original_text.strip().partition(item.value)
                if sep and not tail.strip("。！! ") and prefix.startswith(item.subject):
                    extra = prefix[len(item.subject):]
                    if len(extra) == 1 and extra not in "的是在有很像也又真太最就：， 、" and extra.isalpha():
                        item.subject = prefix
            filtered.append(item)
        if section == "正文" and filtered:
            check = structured_task(Evidence,
                "你负责语料切分的证据筛选。只核对原文是否直接支持候选，confirmed只列有可靠证据且值得长期记录的编号。"
                "注意否定、反事实、时间条件、传闻和说话人立场。仅角色声称、比喻、临时设想不能确认为事实。"
                "不确定就舍弃。全部不成立则返回空数组。",
                {"原文":original_text, "候选":{str(i):c.model_dump() for i,c in enumerate(filtered,1)}})
            filtered = [c for i,c in enumerate(filtered,1) if i in check.confirmed]
        result.candidates = filtered
    return result


def structured_task(schema, instruction, data):
    model = os.getenv("NOVELSTUDIO_OLLAMA_MODEL", "").strip()
    if not model:
        raise HTTPException(503, "尚未配置本地任务模型")
    return run_task({
        "model": model, "stream": False, "format": schema.model_json_schema(),
        "options": {"temperature": 0, "num_ctx": 8192},
        "messages": [{"role": "system", "content": instruction},
                     {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
    }, schema, "本地知识处理")


def ollama_content(payload, task) -> str:
    try:
        with closing(HTTPConnection("127.0.0.1", 11434, timeout=90)) as connection:
            connection.request(
                "POST",
                "/api/chat",
                body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with connection.getresponse() as response:
                if response.status != 200:
                    raise HTTPException(503, f"本机模型服务未能完成{task}")
                result = json.load(response)
    except (OSError, HTTPProtocolError) as exc:
        raise HTTPException(503, f"{task}服务暂不可用") from exc
    except ValueError as exc:
        raise HTTPException(502, f"{task}服务返回无效数据") from exc

    try:
        content = result["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError()
        return content
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(502, f"{task}服务回复为空或格式无效") from exc


def run_task(payload, schema, task):
    content = ollama_content(payload, task)
    try:
        return schema.model_validate_json(content)
    except ValidationError as exc:
        raise HTTPException(502, f"AI {task}结果不符合字段要求") from exc


