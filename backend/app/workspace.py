"""Local workspace documents. Scope zero is the independent free-chat workspace."""
import json
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError, FiniteFloat
import re

from .credentials import check_origin
from .database import get_connection, get_current_time
from .settings import require_project

router = APIRouter()
Kind = Literal["history", "draft"]


def create_workspace_tables(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workspace_documents (
            scope INTEGER NOT NULL,
            project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('history','draft')),
            revision INTEGER NOT NULL,
            content TEXT NOT NULL,
            PRIMARY KEY(scope,kind),
            CHECK ((scope=0 AND project_id IS NULL) OR
                   (scope>0 AND project_id IS NOT NULL AND scope=project_id))
        )
    """)


    conn.execute("""
        CREATE TABLE IF NOT EXISTS writing_chapters (
            scope INTEGER NOT NULL,
            project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            revision INTEGER NOT NULL,
            content TEXT NOT NULL,
            PRIMARY KEY(scope,kind),
            CHECK ((scope=0 AND project_id IS NULL) OR
                   (scope>0 AND project_id IS NOT NULL AND scope=project_id))
        )
    """)


    for table in ("writing_chapters","workspace_documents"):
        if "updated_at" not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN updated_at TEXT")


class Chapter(BaseModel):
    title: str = Field(max_length=200)
    text: str
    area: Literal["draft","body"]
    position: FiniteFloat
    removed: bool = False


class Update(BaseModel):
    revision: int = Field(ge=0)
    content: dict | str


@router.get("/api/workspaces/{scope}")
def read_workspace(scope: int, request: Request):
    check_origin(request)
    with closing(get_connection()) as conn:
        if scope:
            require_project(conn, scope)
        return {r["kind"]: {"revision":r["revision"], "content":json.loads(r["content"])}
                for r in conn.execute("""SELECT * FROM workspace_documents WHERE scope=?
                    UNION ALL SELECT * FROM writing_chapters WHERE scope=?""", (scope,scope))}


@router.put("/api/workspaces/{scope}/{kind}")
def write_workspace(scope: int, kind: str, update: Update, request: Request):
    check_origin(request)
    table = "workspace_documents"
    if re.fullmatch(r"chapter:(legacy|[0-9a-f-]{36})", kind):
        table = "writing_chapters"
        try:
            Chapter.model_validate(update.content)
        except ValidationError:
            raise HTTPException(422,"章节格式错误") from None
    elif kind not in ("draft","history"):
        raise HTTPException(422,"未知的文档类型")
    if kind == "draft" and not isinstance(update.content,str):
        raise HTTPException(422,"正文格式错误")
    if kind == "history" and (not isinstance(update.content,dict)
            or not isinstance(update.content.get("threads"),list)
            or not isinstance(update.content.get("current"),str)):
        raise HTTPException(422,"对话格式错误")
    content = json.dumps(update.content, ensure_ascii=False, separators=(",",":"))
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if scope:
            require_project(conn, scope)
        last = conn.execute(f"SELECT revision,content FROM {table} WHERE scope=? AND kind=?",
                            (scope,kind)).fetchone()
        revision = last["revision"] if last else 0
        if last and last["content"] == content:
            return {"revision":revision}
        if revision != update.revision:
            raise HTTPException(409,"另一窗口已更新，未覆盖新版本")
        conn.execute(f"""INSERT INTO {table}(scope,project_id,kind,revision,content,updated_at)
                        VALUES(?,?,?,?,?,?) ON CONFLICT(scope,kind) DO UPDATE
                        SET revision=excluded.revision,content=excluded.content,updated_at=excluded.updated_at""",
                     (scope,scope or None,kind,revision+1,content,get_current_time()))
        return {"revision":revision+1}

@router.get("/api/library")
def recent_library(request: Request):
    check_origin(request)
    with closing(get_connection()) as conn:
        conn.execute("BEGIN")
        rows = conn.execute("""
            WITH removed AS (
                SELECT entity_id,max(deleted_at) AS last_removed FROM settings
                WHERE deleted_at IS NOT NULL GROUP BY entity_id
            ), ranked AS (
                SELECT e.id AS entity_id, e.name AS title, e.section,
                       p.id AS project_id, p.name AS project, max(sub.applied_at,coalesce(d.last_removed,'')) AS updated,
                       s.attribute || ' · ' || substr(s.value,1,90) AS summary,
                       count(*) OVER (PARTITION BY e.id) AS amount,
                       row_number() OVER (PARTITION BY e.id ORDER BY sub.applied_at DESC,s.id DESC) AS n
                FROM settings s JOIN entities e ON e.id=s.entity_id AND e.project_id=s.project_id
                LEFT JOIN removed d ON d.entity_id=e.id
                JOIN projects p ON p.id=e.project_id
                JOIN setting_submissions sub ON sub.id=s.submission_id AND sub.project_id=p.id
                WHERE p.deleted_at IS NULL AND s.deleted_at IS NULL AND e.section IN ('人物','世界观','剧情')
            )
            SELECT * FROM ranked WHERE n=1 ORDER BY updated DESC
        """)
        items = [dict(row) for row in rows]
        for row in conn.execute("""
            SELECT p.id AS project_id,p.name AS project,c.kind,c.content,c.updated_at
            FROM writing_chapters c JOIN projects p ON p.id=c.project_id
            WHERE p.deleted_at IS NULL AND NOT json_extract(c.content,'$.removed')
            UNION ALL
            SELECT p.id,p.name,'chapter:legacy',d.content,d.updated_at
            FROM workspace_documents d JOIN projects p ON p.id=d.project_id
            WHERE d.kind='draft' AND p.deleted_at IS NULL AND NOT EXISTS
            (SELECT 1 FROM writing_chapters c WHERE c.scope=d.scope AND c.kind='chapter:legacy')
        """):
            chapter = json.loads(row["content"])
            if isinstance(chapter,str):
                if not chapter.strip():
                    continue
                chapter = {"title":"原有草稿","area":"draft","text":chapter}
            text = chapter["text"]
            items.append(dict(project_id=row["project_id"],project=row["project"],
                              section="正文",title=chapter["title"].strip() or "未命名章节",
                              chapter=row["kind"],area=chapter["area"],updated=row["updated_at"],
                              amount=len("".join(text.split())),summary=text[:90]))
        return sorted(items,key=lambda r:r["updated"] or "",reverse=True)

