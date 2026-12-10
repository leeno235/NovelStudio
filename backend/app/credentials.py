"""Per-Windows-user API keys. Only availability is exposed to the browser."""
import ctypes as ct
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, SecretStr

Provider = Literal["OpenAI", "DeepSeek"]
router = APIRouter()
ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "NovelStudio" / "keys"


class Blob(ct.Structure):
    _fields_ = [("size", ct.c_uint32), ("data", ct.c_void_p)]


def protect(data: bytes, decrypt=False):
    buf = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buf))
    output = Blob()
    api = ct.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ct.byref(source), None, None, None, None, 1, ct.byref(output)):
        raise ct.WinError()
    try:
        return ct.string_at(output.data, output.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(output.data))


def check_origin(request: Request):
    if request.headers.get("origin") not in (None, "http://127.0.0.1:8000", "http://localhost:8000",
                                             "http://127.0.0.1:5173", "http://localhost:5173"):
        raise HTTPException(403, "仅允许本地工作台访问")


def read_key(provider: Provider):
    try:
        return protect((ROOT / provider).read_bytes(), True).decode("ascii")
    except (OSError, UnicodeError, AttributeError):
        raise HTTPException(409, "请在全局模型设置中配置该厂商的密钥") from None


class Credential(BaseModel):
    key: SecretStr


@router.get("/api/keys")
def status(request: Request):
    check_origin(request)
    return {p: (ROOT / p).is_file() for p in ("OpenAI", "DeepSeek")}


@router.put("/api/keys/{provider}")
def update(provider: Provider, body: Credential, request: Request):
    check_origin(request)
    key = body.key.get_secret_value().strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key or len(key) > 4096:
        raise HTTPException(400, "密钥格式无效")
    try:
        ROOT.mkdir(parents=True, exist_ok=True)
        encrypted = protect(key.encode("ascii"))
        with NamedTemporaryFile(dir=ROOT, delete=False) as f:
            f.write(encrypted)
        os.replace(f.name, ROOT / provider)
    except (OSError, AttributeError):
        raise HTTPException(500, "Windows 密钥加密保存失败") from None
    return {"saved": True}


@router.delete("/api/keys/{provider}")
def remove(provider: Provider, request: Request):
    check_origin(request)
    (ROOT / provider).unlink(missing_ok=True)
    return {"saved": False}
