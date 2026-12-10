import json
from http.client import HTTPSConnection, HTTPException as TransportError
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from .credentials import read_key, check_origin, router as key_router
from pydantic import BaseModel, Field

router = APIRouter()
router.include_router(key_router)


class Message(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=100000)


class Chat(BaseModel):
    provider: Literal["OpenAI", "DeepSeek"]
    model: str = Field(min_length=1, max_length=150)
    messages: list[Message] = Field(min_length=1, max_length=40)




@router.post("/api/chat")
def chat(request: Chat, http: Request):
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


