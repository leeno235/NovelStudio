import json
import sqlite3
from contextlib import closing
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

from .database import get_connection, get_current_time
from .setting_ai import extract_settings


router = APIRouter(prefix="/api/projects/{project_id}", tags=["settings"])
SubmissionId = Annotated[str, Path(min_length=1, max_length=100)]


Section = Literal["人物", "世界观", "剧情", "正文"]


class SettingInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    section: Section = "人物"
    original_text: str = Field(min_length=1, max_length=16000)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: int = Field(gt=0)
    entity_id: int | None = Field(default=None, ge=0)
    replace_setting_id: int | None = Field(default=None, gt=0)
    expected_version: int | None = Field(default=None, gt=0)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selections: list[Selection] = Field(min_length=1, max_length=30)


def require_project(conn, project_id):
    if conn.execute(
        "SELECT 1 FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,)
    ).fetchone() is None:
        raise HTTPException(404, "没有找到这个正常状态的作品")


def get_setting_input(conn, project_id, input_id):
    require_project(conn, project_id)
    row = conn.execute(
        "SELECT * FROM setting_inputs WHERE project_id = ? AND id = ?",
        (project_id, input_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "没有找到这条原文")
    return dict(row)


def identities(conn, project_id, subject, input_id):
    return conn.execute("""
        SELECT e.id,e.name FROM entities e JOIN setting_inputs i
          ON i.project_id=e.project_id AND i.section=e.section
        WHERE e.project_id=? AND e.name=? AND i.id=? ORDER BY e.id
    """,(project_id,subject,input_id)).fetchall()


def find_setting(conn, project_id, entity_id, attribute):
    return conn.execute("""
        SELECT * FROM settings WHERE project_id=? AND entity_id=?
        AND attribute=? COLLATE NOCASE AND deleted_at IS NULL
    """,(project_id,entity_id,attribute)).fetchone()


def show_input(conn, source):
    candidates = []
    for row in conn.execute(
        "SELECT * FROM setting_candidates WHERE project_id = ? AND input_id = ? ORDER BY id",
        (source["project_id"], source["id"]),
    ):
        candidate = dict(row)
        choices = []
        for entity in identities(conn, source["project_id"], row["subject"], source["id"]):
            match = find_setting(conn,source["project_id"],entity["id"],row["attribute"])
            choices.append({"id":entity["id"],"current":dict(match) if match else None})
        candidate["entities"] = choices
        candidate["existing_setting"] = choices[0]["current"] if len(choices)==1 else None
        candidates.append(candidate)
    return {"input": source, "candidates": candidates}


@router.post("/setting-inputs", status_code=201)
def save_setting_input(project_id: int, request: SettingInput):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        require_project(conn, project_id)
        input_id = conn.execute(
            "INSERT INTO setting_inputs (project_id, original_text, created_at, section) VALUES (?, ?, ?, ?)",
            (project_id, request.original_text, get_current_time(), request.section),
        ).lastrowid
        return get_setting_input(conn, project_id, input_id)


@router.get("/setting-inputs")
def list_setting_inputs(
    project_id: int,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    pending_only: bool = False,
    section: Section = "人物",
):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        rows = conn.execute(
            """SELECT i.id, substr(i.original_text, 1, 100) AS preview, i.extracted_at,
                      count(c.id) AS pending_count
               FROM setting_inputs AS i
               LEFT JOIN setting_candidates AS c
                 ON c.project_id = i.project_id AND c.input_id = i.id AND c.accepted_at IS NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM settings AS s WHERE s.deleted_at IS NULL AND s.project_id = c.project_id
                       AND s.entity_id IN (SELECT min(id) FROM entities WHERE project_id=i.project_id
                           AND section=i.section AND name=c.subject HAVING count(*)=1)
                       AND s.attribute = c.attribute COLLATE NOCASE AND s.value = c.value
                       AND c.clarification IS NULL
                       AND s.input_id IN (SELECT id FROM setting_inputs WHERE project_id = i.project_id AND section = i.section))
               WHERE i.project_id = ? AND i.section = ?
               GROUP BY i.id
               HAVING ? = 0 OR i.extracted_at IS NULL OR count(c.id) > 0
               ORDER BY i.id DESC LIMIT ? OFFSET ?""",
            (project_id, section, pending_only, limit, offset),
        )
        return [dict(row) for row in rows]


@router.get("/setting-inputs/{input_id}")
def read_setting_input(project_id: int, input_id: int):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        return show_input(conn, get_setting_input(conn, project_id, input_id))


def numbered_attribute(n):
    digits = "零一二三四五六七八九"
    if n < 10:
        return "属性" + digits[n]
    if n < 100:
        return "属性" + (digits[n // 10] if n >= 20 else "") + "十" + (digits[n % 10] if n % 10 else "")
    return f"属性{n}"


def allocate_attributes(conn, source, candidates):
    # Reserve names for pending proposals too, inside the write transaction.
    if source["section"] != "人物":
        return
    for item in candidates:
        if item.attribute != "未分类" or not item.subject or not item.value:
            continue
        rows = conn.execute("""
            SELECT c.attribute,c.value FROM setting_candidates c
            JOIN setting_inputs i ON i.id=c.input_id AND i.project_id=c.project_id
            WHERE c.project_id=? AND c.subject=? COLLATE NOCASE AND i.section='人物'
              AND c.attribute LIKE '属性%'
            ORDER BY c.id DESC
        """, (source["project_id"], item.subject)).fetchall()
        used = {r["attribute"] for r in rows}
        used.update(c.attribute for c in candidates if c.subject == item.subject)
        n = 1
        while numbered_attribute(n) in used:
            n += 1
        item.attribute = next((r["attribute"] for r in rows if r["value"] == item.value), numbered_attribute(n))


class ExtractionHints(BaseModel):
    focus: str = Field(default="", max_length=500)


@router.post("/setting-inputs/{input_id}/extract")
def extract_setting_input(project_id: int, input_id: int, hints: ExtractionHints | None = None):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        source = get_setting_input(conn, project_id, input_id)
        if source["extracted_at"] is not None:
            return show_input(conn, source)
        related = [] if source["section"] == "人物" else [
            dict(row)
            for row in conn.execute(
                """SELECT subject, attribute, value FROM settings
                   WHERE deleted_at IS NULL AND project_id = ? AND instr(lower(?), lower(subject)) > 0
                   AND input_id IN (SELECT id FROM setting_inputs WHERE project_id = ? AND section = ?)
                   ORDER BY (instr(lower(?), lower(attribute)) > 0) DESC, id LIMIT 20""",
                (project_id, source["original_text"], project_id, source["section"], source["original_text"]),
            )
        ]

    result = extract_settings(source["original_text"], related, source["section"], hints.focus if hints else "")
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        source = get_setting_input(conn, project_id, input_id)
        if source["extracted_at"] is None:
            allocate_attributes(conn, source, result.candidates)
            conn.executemany(
                """INSERT INTO setting_candidates (project_id, input_id, subject, attribute, value, clarification)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (project_id, input_id, item.subject, item.attribute, item.value, item.clarification)
                    for item in result.candidates
                ],
            )
            source["extracted_at"] = get_current_time()
            conn.execute(
                "UPDATE setting_inputs SET extracted_at = ? WHERE project_id = ? AND id = ?",
                (source["extracted_at"], project_id, input_id),
            )
        return show_input(conn, source)


@router.get("/settings")
def list_settings(
    project_id: int,
    section: Section = "人物",
    subject: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    attribute: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    by_entity: bool = False,
    entity_id: int | None = None,
):
    filters = ["s.deleted_at IS NULL", "s.project_id = ?", "i.section = ?"]
    values = [project_id, section]
    if entity_id is not None:
        filters.append("e.id = ?")
        values.append(entity_id)
    if subject is not None:
        filters.append("e.name = ? COLLATE NOCASE")
        values.append(subject.strip())
    if attribute is not None:
        filters.append("s.attribute = ? COLLATE NOCASE")
        values.append(attribute.strip())
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        rank = "dense_rank() OVER (ORDER BY e.name,e.id)" if by_entity else "row_number() OVER (ORDER BY e.name,e.id,s.id)"
        rows = conn.execute(
            f"""WITH matching AS (
                SELECT s.*,e.name AS entity_name,i.original_text,{rank} AS position
                FROM settings s JOIN entities e ON e.id=s.entity_id AND e.project_id=s.project_id
                JOIN setting_inputs i ON i.project_id=s.project_id AND i.id=s.input_id
                WHERE {" AND ".join(filters)})
                SELECT * FROM matching WHERE position>? AND position<=? ORDER BY position,id""",
            (*values,offset,offset+limit),
        )
        return [dict(row) for row in rows]


@router.get("/settings/{setting_id}/history")
def list_setting_history(project_id: int, setting_id: int):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN")
        require_project(conn, project_id)
        if conn.execute(
            "SELECT 1 FROM settings WHERE project_id = ? AND id = ?", (project_id, setting_id)
        ).fetchone() is None:
            raise HTTPException(404, "没有找到这条设定")
        rows = conn.execute(
            """SELECT h.*, i.original_text FROM setting_history AS h
               JOIN setting_inputs AS i ON i.project_id = h.project_id AND i.id = h.input_id
               WHERE h.project_id = ? AND h.setting_id = ? ORDER BY h.version DESC""",
            (project_id, setting_id),
        )
        return [dict(row) for row in rows]


def verify_target(conn, project_id, plan_item):
    current = find_setting(conn, project_id, plan_item["entity_id"], plan_item["attribute"])
    expected_id = plan_item["replace_setting_id"]
    expected_version = plan_item["expected_version"]
    if current is None and expected_id is None and expected_version is None:
        return None
    if current is not None and current["id"] == expected_id and current["version"] == expected_version:
        if current["value"] == plan_item["value"]:
            raise HTTPException(409, "资料库已有相同设定")
        return current
    raise HTTPException(409, "当前设定与已确认的版本不一致，请查看最新设定后重新确认")


def get_submission(conn, project_id, submission_id):
    row = conn.execute(
        "SELECT * FROM setting_submissions WHERE id = ?", (submission_id,)
    ).fetchone()
    if row is not None and row["project_id"] != project_id:
        raise HTTPException(409, "提交编号已被使用")
    return row


def prepare_submission(conn, project_id, submission_id, selections):
    stored = get_submission(conn, project_id, submission_id)
    if stored is not None:
        prior = json.loads(stored["authorized_plan_json"])["selections"]
        if [dict({"entity_id":None},**v) for v in prior] != selections:
            raise HTTPException(409, "此提交编号已绑定其他变更")
        return

    entries = []
    selected_attributes = set()
    # SQLite NOCASE folds ASCII only. Use the same comparison for a batch.
    ascii_fold = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    for selection in selections:
        candidate = conn.execute(
            """SELECT * FROM setting_candidates WHERE project_id = ? AND id = ?""",
            (project_id, selection["candidate_id"]),
        ).fetchone()
        if candidate is None:
            raise HTTPException(404, "没有找到所选候选命题")
        if candidate["accepted_at"] is not None:
            raise HTTPException(409, "所选候选命题已被采纳")

        subject, attribute, value = (candidate[key] for key in ("subject", "attribute", "value"))
        if candidate["clarification"] or not all((subject, attribute, value)):
            raise HTTPException(409, "所选候选命题仍需澄清")

        options = identities(conn,project_id,subject,candidate["input_id"])
        target = selection.get("entity_id")
        if target is None:
            if len(options)>1:
                raise HTTPException(409,"存在同名对象，请先选择实体")
            target = options[0]["id"] if options else 0
        if target and target not in [o["id"] for o in options]:
            raise HTTPException(409,"目标实体已变化，请重新核对")
        section = get_setting_input(conn,project_id,candidate["input_id"])["section"]
        key = (section, target or subject.translate(ascii_fold), attribute.translate(ascii_fold))
        if key in selected_attributes:
            raise HTTPException(409, "同一批次只能采纳同一主体与属性的一项候选")
        selected_attributes.add(key)
        item = {
            **selection,
            "entity_id": target, "section": section, "explicit_new": selection.get("entity_id")==0,
            "input_id": candidate["input_id"],
            "subject": subject,
            "attribute": attribute,
            "value": value,
        }
        verify_target(conn, project_id, item)
        entries.append(item)

    plan = json.dumps({"selections": selections, "entries": entries}, ensure_ascii=False)
    conn.execute(
        """INSERT INTO setting_submissions (id, project_id, authorized_plan_json, authorized_at)
           VALUES (?, ?, ?, ?)""",
        (submission_id, project_id, plan, get_current_time()),
    )


def apply_submission(conn, project_id, submission):
    if submission["applied_at"] is not None:
        return submission["applied_at"]

    applied_at = get_current_time()
    created = {}
    for item in json.loads(submission["authorized_plan_json"])["entries"]:
        if "entity_id" not in item:
            options = identities(conn,project_id,item["subject"],item["input_id"])
            if len(options)>1:
                raise HTTPException(409,"旧计划主体不明确，请重新核对")
            item["entity_id"] = options[0]["id"] if options else 0
            item["section"] = get_setting_input(conn,project_id,item["input_id"])["section"]
        if not item["entity_id"]:
            key = (item["section"],item["subject"].translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")))
            if key not in created:
                if not item.get("explicit_new") and identities(conn,project_id,item["subject"],item["input_id"]):
                    raise HTTPException(409,"同名档案刚刚建立，请重新确认归属")
                created[key] = conn.execute("INSERT INTO entities(project_id,section,name) VALUES(?,?,?)",
                    (project_id,item["section"],item["subject"])).lastrowid
            item["entity_id"] = created[key]
        current = verify_target(conn, project_id, item)
        fields = (item["input_id"], submission["id"], item["subject"], item["attribute"], item["value"])
        if current is None:
            conn.execute(
                """INSERT INTO settings (project_id, entity_id, input_id, submission_id, subject, attribute, value)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (project_id, item["entity_id"], *fields),
            )
        else:
            conn.execute(
                """INSERT INTO setting_history
                   (project_id, setting_id, version, input_id, submission_id, subject, attribute, value)
                   SELECT project_id, id, version, input_id, submission_id, subject, attribute, value
                   FROM settings WHERE project_id = ? AND id = ?""",
                (project_id, current["id"]),
            )
            conn.execute(
                """UPDATE settings SET input_id = ?, submission_id = ?, subject = ?, attribute = ?,
                       value = ?, version = version + 1 WHERE project_id = ? AND id = ?""",
                (*fields, project_id, current["id"]),
            )
        claimed = conn.execute(
            """UPDATE setting_candidates SET accepted_at = ?
               WHERE project_id = ? AND id = ? AND accepted_at IS NULL""",
            (applied_at, project_id, item["candidate_id"]),
        )
        if claimed.rowcount != 1:
            raise HTTPException(409, "所选候选命题已被处理，请查看最新状态")

    conn.execute(
        "UPDATE setting_submissions SET applied_at = ?, last_error = NULL WHERE id = ?",
        (applied_at, submission["id"]),
    )
    return applied_at


@router.put("/setting-submissions/{submission_id}")
def confirm_setting_changes(project_id: int, submission_id: SubmissionId, request: Confirmation):
    selections = [item.model_dump() for item in request.selections]
    with closing(get_connection()) as conn:
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                require_project(conn, project_id)
                prepare_submission(conn, project_id, submission_id, selections)
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "确认暂时无法保存，请使用同一提交编号重试") from exc

        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                require_project(conn, project_id)
                submission = get_submission(conn, project_id, submission_id)
                if submission is None:
                    raise HTTPException(404, "没有找到这次提交")
                applied_at = apply_submission(conn, project_id, submission)
        except (HTTPException, sqlite3.Error) as exc:
            message = exc.detail if isinstance(exc, HTTPException) else "正式资料暂时无法写入，请使用同一提交编号重试"
            try:
                with conn:
                    conn.execute(
                        """UPDATE setting_submissions SET last_error = ?
                           WHERE id = ? AND project_id = ? AND applied_at IS NULL""",
                        (message, submission_id, project_id),
                    )
            except sqlite3.Error:
                # The previously committed plan remains available for retry.
                pass
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(503, message) from exc

    return {"id": submission_id, "applied_at": applied_at}


@router.delete("/settings/{setting_id}")
def delete_setting(project_id: int, setting_id: int, expected_version: int):
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        require_project(conn, project_id)
        changed = conn.execute(
            """UPDATE settings SET deleted_at = ?
               WHERE project_id = ? AND id = ? AND version = ? AND deleted_at IS NULL""",
            (get_current_time(), project_id, setting_id, expected_version),
        )
        if changed.rowcount != 1:
            raise HTTPException(409, "该属性已变更或删除，请刷新后重新核对")
        return {"deleted": True}

