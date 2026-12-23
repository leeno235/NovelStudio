"""Checked, local SQLite snapshots. The MVP runs one uvicorn worker."""
import hashlib
import re
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import database
from .credentials import check_origin

router = APIRouter(prefix="/api/storage")
SNAP = re.compile(r"(manual|daily|safety)-(\d{8}-\d{6})-([a-f0-9]{64})\.sqlite3")
mutex = Lock()
state = {"active":0, "restoring":False, "epoch":"initial","warning":""}


def folder():
    return database.DB_PATH.parent.parent / "backups" / "snapshots" if database.DB_PATH.parent.name == "data" else database.DB_PATH.parent / "snapshots"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def schema(c):
    return c.execute("SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()


def check(c):
    if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or c.execute("PRAGMA foreign_key_check").fetchone():
        raise HTTPException(422,"数据库完整性或关联校验失败")


def create_snapshot(reason):
    root=folder()
    root.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=root) as tmp:
        temp=Path(tmp)/"check.db"
        with closing(sqlite3.connect(database.DB_PATH)) as src, closing(sqlite3.connect(temp)) as dst:
            src.backup(dst)
            check(dst)
        name=f"{reason}-{datetime.now():%Y%m%d-%H%M%S}-{digest(temp)}.sqlite3"
        temp.replace(root/name)
        return name


def initialize_storage():
    with closing(sqlite3.connect(database.DB_PATH)) as c,c:
        c.execute("CREATE TABLE IF NOT EXISTS storage_state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch TEXT NOT NULL)")
        c.execute("INSERT OR IGNORE INTO storage_state VALUES (1,'initial')")
        state["epoch"]=c.execute("SELECT epoch FROM storage_state").fetchone()[0]
        populated=c.execute("SELECT EXISTS(SELECT 1 FROM projects) OR EXISTS(SELECT 1 FROM writing_chapters) OR EXISTS(SELECT 1 FROM workspace_documents)").fetchone()[0]
    if populated:
        try:
            if not any(folder().glob(f"daily-{datetime.now():%Y%m%d}-*.sqlite3")):
                create_snapshot("daily")
        except (OSError, sqlite3.Error, HTTPException):
            state["warning"]="启动备份失败，请检查磁盘空间并手动备份。"


async def storage_guard(request, call_next):
    if not request.url.path.startswith("/api/") or request.method=="OPTIONS":
        return await call_next(request)
    restore=request.url.path=="/api/storage/restore" and request.method=="POST"
    if state["restoring"] or (restore and state["active"]):
        return JSONResponse({"detail":"有任务正在执行，稍后重试。"},status_code=409)
    if request.method!="GET" and request.headers.get("X-Novel-Epoch","initial")!=state["epoch"]:
        return JSONResponse({"detail":"资料库已恢复，当前窗口已过期，请刷新。"},status_code=409)
    state["active"]+=1
    if restore:
        state["restoring"]=True
    try:
        return await call_next(request)
    finally:
        state["active"]-=1
        if restore:
            state["restoring"]=False


def snapshot_file(name):
    match=SNAP.fullmatch(name)
    path=folder()/name
    if not match or path.is_symlink() or not path.is_file():
        raise HTTPException(404,"找不到该备份")
    if digest(path)!=match[3]:
        raise HTTPException(422,"备份校验码不匹配，已停止操作")
    return path


@router.get("")
def storage_info(request:Request):
    check_origin(request)
    items=[]
    for path in folder().glob("*.sqlite3"):
        m=SNAP.fullmatch(path.name)
        if m and path.is_file() and not path.is_symlink():
            items.append(dict(name=path.name,reason=m[1],time=m[2],size=path.stat().st_size))
    return dict(epoch=state["epoch"],path=str(database.DB_PATH),folder=str(folder()),
                size=database.DB_PATH.stat().st_size,free=shutil.disk_usage(database.DB_PATH.parent).free,
                warning=state["warning"],items=sorted(items,key=lambda item:item["time"],reverse=True))


@router.post("/backup")
def manual_backup(request:Request):
    check_origin(request)
    with mutex:
        try:
            name=create_snapshot("manual")
            state["warning"]=""
            return {"name":name}
        except (OSError, sqlite3.Error):
            raise HTTPException(500,"备份失败，请检查磁盘空间和目录权限") from None


@router.get("/download/{name}")
def download(name:str,request:Request):
    check_origin(request)
    return FileResponse(snapshot_file(name),filename=name,media_type="application/octet-stream")


class Restore(BaseModel):
    name:str
    confirm:str


@router.post("/restore")
def restore(body:Restore,request:Request):
    check_origin(request)
    if body.confirm!="恢复全部作品":
        raise HTTPException(400,"需要明确确认整库恢复")
    with mutex:
        try:
            path=snapshot_file(body.name)
            with TemporaryDirectory(dir=folder()) as tmp:
                staged=Path(tmp)/"restore.db"
                shutil.copyfile(path,staged)
                if digest(staged)!=SNAP.fullmatch(body.name)[3]:
                    raise HTTPException(422,"备份在读取期间发生变化")
                with closing(sqlite3.connect(staged)) as src, closing(sqlite3.connect(database.DB_PATH)) as dst:
                    src.execute("PRAGMA trusted_schema=OFF")
                    # Upgrade only the staged copy of a compatible MVP 1 snapshot.
                    from .timeline import create_timeline_tables
                    from .grounding import create_review_schema
                    create_timeline_tables(src)
                    create_review_schema(src)
                    from .setting_schema import migrate_dialogue
                    migrate_dialogue(src)
                    if schema(src)!=schema(dst):
                        raise HTTPException(422,"数据库结构与当前版本不一致，未执行恢复")
                    check(src)
                    epoch=uuid.uuid4().hex
                    with src:
                        src.execute("UPDATE storage_state SET epoch=? WHERE singleton=1",(epoch,))
                        if src.total_changes!=1:
                            raise HTTPException(422,"备份缺少资料库标识")
                    safety=create_snapshot("safety")
                    src.backup(dst)
                    state["epoch"]=epoch
                    return {"safety":safety,"epoch":epoch}
        except (OSError,sqlite3.Error):
            raise HTTPException(500,"无法完成恢复，请检查磁盘空间和备份文件") from None
