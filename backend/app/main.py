
from contextlib import closing

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .database import get_connection, get_current_time
from .storage import router as storage_router, initialize_storage, storage_guard
from .setting_schema import create_setting_tables, migrate_dialogue
from .storylines import router as storylines_router
from .story_plan import router as story_plan_router
from .timeline_plan import router as timeline_plan_router
from .timeline import create_timeline_tables, router as timeline_router
from .settings import router as settings_router
from .assist import router as assist_router
from .dialogue_plan import router as dialogue_router
from .chat import router as chat_router
from .workspace import create_workspace_tables, router as workspace_router


def init_database():
    with closing(get_connection()) as conn, conn:
        # Serialize startup migrations and commit schema changes together.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '创作中',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        # 兼容旧数据库：如果没有 deleted_at 字段，就自动添加
        columns = [
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(projects)"
            ).fetchall()
        ]

        if "deleted_at" not in columns:
            conn.execute("""
                ALTER TABLE projects
                ADD COLUMN deleted_at TEXT DEFAULT NULL
            """)

        create_setting_tables(conn)
        create_workspace_tables(conn)
        create_timeline_tables(conn)
        migrate_dialogue(conn)
    initialize_storage()


init_database()


# =========================
# 数据模型
# =========================

class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)


# =========================
# 应用配置
# =========================

app = FastAPI(
    title="NovelStudio API",
    version="0.3.0"
)
app.middleware("http")(storage_guard)
app.include_router(storage_router)
app.include_router(timeline_router)
app.include_router(timeline_plan_router)
app.include_router(story_plan_router)
app.include_router(storylines_router)
app.include_router(settings_router)
app.include_router(chat_router)
app.include_router(workspace_router)
app.include_router(assist_router)
app.include_router(dialogue_router)

app.add_middleware(
    CORSMiddleware,
    # The built workspace is served from the same port; keep both host names
    # allowed so opening http://localhost:8000 also reaches the API.
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =========================
# 健康检查
# =========================

@app.get("/api/health")
async def health_check():
    return {
        "status": "ok",
        "app": "NovelStudio",
        "version": "0.3.0"
    }


# =========================
# 作品管理接口
# =========================

# 查询正常作品
@app.get("/api/projects")
async def get_projects():
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM projects
            WHERE deleted_at IS NULL
            ORDER BY updated_at DESC
        """).fetchall()

        return [dict(row) for row in rows]


# 新建作品
@app.post("/api/projects")
async def create_project(project: ProjectCreate):
    name = project.name.strip()

    if not name:
        raise HTTPException(
            status_code=400,
            detail="作品名称不能为空"
        )

    now = get_current_time()

    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO projects (
                name,
                description,
                status,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            name,
            project.description.strip(),
            "创作中",
            now,
            now
        ))

        project_id = cursor.lastrowid

        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,)
        ).fetchone()

        return dict(row)


# 编辑作品
@app.patch("/api/projects/{project_id}")
async def update_project(
    project_id: int,
    project: ProjectUpdate
):
    updates = project.model_dump(exclude_unset=True)

    if not updates:
        raise HTTPException(
            status_code=400,
            detail="没有提供需要修改的内容"
        )

    if "name" in updates:
        if updates["name"] is None or not updates["name"].strip():
            raise HTTPException(
                status_code=400,
                detail="作品名称不能为空"
            )

        updates["name"] = updates["name"].strip()

    if "description" in updates:
        if updates["description"] is None:
            updates["description"] = ""

        updates["description"] = updates["description"].strip()

    updates["updated_at"] = get_current_time()

    allowed_fields = {"name", "description", "updated_at"}

    fields = [
        key for key in updates
        if key in allowed_fields
    ]

    assignments = ", ".join(
        f"{field} = ?" for field in fields
    )

    values = [updates[field] for field in fields]
    values.append(project_id)

    with get_connection() as conn:
        cursor = conn.execute(
            f"""
            UPDATE projects
            SET {assignments}
            WHERE id = ?
            AND deleted_at IS NULL
            """,
            values
        )

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="没有找到这个正常状态的作品"
            )

        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,)
        ).fetchone()

        return dict(row)


# =========================
# 回收站接口
# =========================

# 将作品移入回收站
@app.delete("/api/projects/{project_id}")
async def move_project_to_trash(project_id: int):
    now = get_current_time()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE projects
            SET deleted_at = ?
            WHERE id = ?
            AND deleted_at IS NULL
        """, (now, project_id))

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="没有找到这个正常状态的作品"
            )

        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,)
        ).fetchone()

        return {
            "message": "作品已移入回收站",
            "project": dict(row)
        }


# 查看回收站中的作品
@app.get("/api/trash/projects")
async def get_trash_projects():
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT *
            FROM projects
            WHERE deleted_at IS NOT NULL
            ORDER BY deleted_at DESC
        """).fetchall()

        return [dict(row) for row in rows]


# 从回收站恢复作品
@app.post("/api/trash/projects/{project_id}/restore")
async def restore_project(project_id: int):
    now = get_current_time()

    with get_connection() as conn:
        cursor = conn.execute("""
            UPDATE projects
            SET deleted_at = NULL,
                updated_at = ?
            WHERE id = ?
            AND deleted_at IS NOT NULL
        """, (now, project_id))

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="回收站中没有找到这个作品"
            )

        row = conn.execute(
            "SELECT * FROM projects WHERE id = ?",
            (project_id,)
        ).fetchone()

        return {
            "message": "作品已恢复",
            "project": dict(row)
        }


# 永久删除作品
@app.delete("/api/trash/projects/{project_id}/permanent")
async def permanently_delete_project(project_id: int):
    with get_connection() as conn:
        cursor = conn.execute("""
            DELETE FROM projects
            WHERE id = ?
            AND deleted_at IS NOT NULL
        """, (project_id,))

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="回收站中没有找到这个作品"
            )

        return {
            "message": "作品已永久删除",
            "project_id": project_id
        }



