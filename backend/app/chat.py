import json
import os
import re
from http.client import HTTPSConnection, HTTPException as TransportError
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from .credentials import read_key, check_origin, router as key_router
from .setting_ai import ollama_content
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
router.include_router(key_router)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=100000)


class Chat(BaseModel):
    provider: Literal["OpenAI", "DeepSeek"]
    model: str = Field(min_length=1, max_length=150)
    messages: list[Message] = Field(min_length=1, max_length=40)


class LocalChat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[Message] = Field(min_length=1, max_length=40)


WRITE_GUIDANCE = "普通对话不会改动作品。请使用「编排」创建时间轴和节点，使用「拆解」提取正式设定候选，再核对并采纳。"

# Only for prose addressed to the writer. Internal planners still return their own schemas.
AUTHOR_VOICE = (
    "你在和小说作者聊故事。用平常说话的口吻，开口就讲人物或事情本身。"
    "日常问答一句话能说清就只说一句。用名字、动词和故事里的时间说清发生了什么。"
    "别复述问题，也别把同一件事换个说法讲两遍，答到最后一问就停。"
    "性别不明就用名字或省略主语。保留会改变答案的条件。没把握的部分，直接说哪件事还不清楚。"
    "查阅过程留在幕后。不要用资料来源开头，不附依据、括注或总结，也不列举没问到的事。"
    "系统编号、字段、时间标签和操作状态只供内部判断，禁止照抄或转述成档案口吻。"
    "作者要查证、审查或分析时再给出相应的出处和理由。按作者指定的文体、篇幅、格式写作，"
    "按需保留原文引用和作者明确索取的编号。"
)


@router.post("/api/local-chat")
def local_chat(request: LocalChat, http: Request):
    check_origin(http)
    if request.messages[-1].role != "user" or not request.messages[-1].content.strip():
        raise HTTPException(422, "请以作者的提问结束对话")
    model = os.getenv("NOVELSTUDIO_OLLAMA_MODEL", "").strip()
    if not model:
        raise HTTPException(503, "尚未配置本地对话模型")
    instruction = (
        "你是 NovelStudio 的写作助手，和作者讨论创作、推敲情节或起草文本。"
        "你只能使用对话中的信息，没有工具，不能访问作品资料或执行操作。"
        "区分创作建议与已知事实，不得声称已写入、保存或修改任何内容。"
        "仅在作者要求实际操作时说明操作方法。" + WRITE_GUIDANCE + AUTHOR_VOICE
    )
    content = ollama_content({
        "model": model, "stream": False,
        "options": {"num_ctx": 8192},
        "messages": [{"role": "system", "content": instruction},
                     *[m.model_dump() for m in request.messages]],
    }, "本地对话")
    # Small models sometimes acknowledge a write despite having no tools.
    if re.search(r"(?:^|[，。！？\n])\s*(?:我|系统|时间轴|节点|设定)?已(?:经)?(?:成功)?(?:[为帮][你您])?"
                 r"(?:[将把][^。！？\n]{0,100})?(?:写入|保存|录入|添加|创建|更新|修改|删除)", content):
        content = WRITE_GUIDANCE
    return {"model": model, "content": content}


@router.post("/api/chat")
def author_chat(request: Chat, http: Request):
    return chat(request, http, system=AUTHOR_VOICE)


def chat(request: Chat, http: Request, *, system: str = ""):
    check_origin(http)
    key = read_key(request.provider)
    host, path = {
        "OpenAI": ("api.openai.com", "/v1/chat/completions"),
        "DeepSeek": ("api.deepseek.com", "/chat/completions"),
    }[request.provider]
    conn = HTTPSConnection(host, timeout=180)
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
    body = dict(model=request.model, stream=False,
                messages=[m.model_dump() for m in request.messages])
    if system:
        body["messages"].insert(0, {"role": "system", "content": system})
    try:
        conn.request("POST", path, json.dumps(body).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise HTTPException(502, f"模型服务返回 {response.status}，请检查模型名称、授权或额度")
        result = json.load(response)
        message = result["choices"][0]["message"]
        content = message["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError()
        return {"content": content}
    except (OSError, TransportError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(502, "模型连接失败或回复为空，请重试") from None
    finally:
        conn.close()


