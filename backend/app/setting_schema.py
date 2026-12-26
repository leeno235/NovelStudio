import sqlite3


def create_setting_tables(conn: sqlite3.Connection) -> None:
    """Create the first MVP's setting tables in the caller's transaction."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS setting_inputs (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            original_text TEXT NOT NULL CHECK (length(trim(original_text)) > 0),
            created_at TEXT NOT NULL,
            UNIQUE (project_id, id)
        )
    """)

    # Candidates can still require clarification, so extracted fields may be absent.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS setting_candidates (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            input_id INTEGER NOT NULL,
            subject TEXT,
            attribute TEXT,
            value TEXT,
            clarification TEXT,
            FOREIGN KEY (project_id, input_id)
                REFERENCES setting_inputs(project_id, id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS setting_candidates_by_input
        ON setting_candidates (project_id, input_id)
    """)

    from .grounding import create_review_schema
    create_review_schema(conn)

    # Commit the authorized plan before applying it so recovery can reuse its ID.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS setting_submissions (
            id TEXT PRIMARY KEY NOT NULL,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            authorized_plan_json TEXT NOT NULL,
            authorized_at TEXT NOT NULL,
            applied_at TEXT,
            last_error TEXT,
            UNIQUE (project_id, id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            input_id INTEGER NOT NULL,
            submission_id TEXT NOT NULL,
            subject TEXT NOT NULL CHECK (length(trim(subject)) > 0),
            attribute TEXT NOT NULL CHECK (length(trim(attribute)) > 0),
            value TEXT NOT NULL CHECK (length(trim(value)) > 0),
            version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
            UNIQUE (project_id, id),
            FOREIGN KEY (project_id, input_id)
                REFERENCES setting_inputs(project_id, id),
            FOREIGN KEY (project_id, submission_id)
                REFERENCES setting_submissions(project_id, id)
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS setting_history (
            project_id INTEGER NOT NULL,
            setting_id INTEGER NOT NULL,
            version INTEGER NOT NULL CHECK (version >= 1),
            input_id INTEGER NOT NULL,
            submission_id TEXT NOT NULL,
            subject TEXT NOT NULL,
            attribute TEXT NOT NULL,
            value TEXT NOT NULL,
            PRIMARY KEY (project_id, setting_id, version),
            FOREIGN KEY (project_id, setting_id)
                REFERENCES settings(project_id, id) ON DELETE CASCADE,
            FOREIGN KEY (project_id, input_id)
                REFERENCES setting_inputs(project_id, id),
            FOREIGN KEY (project_id, submission_id)
                REFERENCES setting_submissions(project_id, id)
        )
    """)

    if "section" not in {row[1] for row in conn.execute("PRAGMA table_info(setting_inputs)")}:
        conn.execute("ALTER TABLE setting_inputs ADD COLUMN section TEXT NOT NULL DEFAULT '人物'")

    # These columns also upgrade databases initialized before extraction was added.
    if "extracted_at" not in {row[1] for row in conn.execute("PRAGMA table_info(setting_inputs)")}:
        conn.execute("ALTER TABLE setting_inputs ADD COLUMN extracted_at TEXT")
    if "accepted_at" not in {row[1] for row in conn.execute("PRAGMA table_info(setting_candidates)")}:
        conn.execute("ALTER TABLE setting_candidates ADD COLUMN accepted_at TEXT")

    conn.execute("""
        CREATE INDEX IF NOT EXISTS settings_by_subject_and_attribute
        ON settings (project_id, subject COLLATE NOCASE, attribute COLLATE NOCASE)
    """)

    if "deleted_at" not in {row[1] for row in conn.execute("PRAGMA table_info(settings)")}:
        conn.execute("ALTER TABLE settings ADD COLUMN deleted_at TEXT")

    # Entity identity is independent of the spelling recorded in a proposition.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            section TEXT NOT NULL,
            name TEXT NOT NULL COLLATE NOCASE,
            UNIQUE(project_id,id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS entity_names ON entities(project_id,section,name)")
    if "entity_id" not in {r[1] for r in conn.execute("PRAGMA table_info(settings)")}:
        conn.execute("ALTER TABLE settings ADD COLUMN entity_id INTEGER REFERENCES entities(id)")
        conn.execute("""
            INSERT INTO entities(project_id,section,name)
            SELECT s.project_id,i.section,s.subject FROM settings s
            JOIN setting_inputs i ON i.id=s.input_id AND i.project_id=s.project_id
            GROUP BY s.project_id,i.section,s.subject COLLATE NOCASE
        """)
        conn.execute("""
            UPDATE settings SET entity_id=(
                SELECT e.id FROM entities e JOIN setting_inputs i ON i.section=e.section
                WHERE e.project_id=settings.project_id AND i.id=settings.input_id
                AND e.name=settings.subject
            )
        """)
        if conn.execute("SELECT 1 FROM settings WHERE entity_id IS NULL").fetchone():
            raise sqlite3.IntegrityError("Unresolved legacy subject")
    for action in ("INSERT", "UPDATE"):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS validate_entity_{action}
            BEFORE {action} ON settings
            WHEN NOT EXISTS (
                SELECT 1 FROM entities e JOIN setting_inputs i
                ON i.project_id=e.project_id AND i.section=e.section
                WHERE e.project_id=NEW.project_id AND e.id=NEW.entity_id AND i.id=NEW.input_id
            )
            BEGIN SELECT RAISE(ABORT,'invalid entity binding'); END
        """)


def migrate_dialogue(conn):
    for table, fields in {
        "settings": {"series_id": "INTEGER NOT NULL DEFAULT 0", "global_end": "INTEGER"},
        "setting_history": {"series_id": "INTEGER NOT NULL DEFAULT 0", "global_end": "INTEGER"},
        "setting_candidates": {"task_id": "TEXT", "revision": "INTEGER", "unit_id": "TEXT"},
    }.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in fields.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute("""CREATE TABLE IF NOT EXISTS dialogue_tasks (
        project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
        thread_id TEXT NOT NULL, task_id TEXT NOT NULL, scope TEXT NOT NULL,
        revision INTEGER NOT NULL, status TEXT NOT NULL,
        PRIMARY KEY(project_id,task_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS dialogue_turns (
        project_id INTEGER NOT NULL, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
        thread_id TEXT NOT NULL, turn_id TEXT, digest TEXT, snapshot TEXT NOT NULL,
        PRIMARY KEY(project_id,task_id,revision), UNIQUE(project_id,thread_id,turn_id),
        FOREIGN KEY(project_id,task_id) REFERENCES dialogue_tasks ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS dialogue_submissions (
        project_id INTEGER NOT NULL, submission_id TEXT NOT NULL, task_id TEXT NOT NULL,
        digest TEXT NOT NULL, authorization TEXT NOT NULL, receipt TEXT,
        PRIMARY KEY(project_id,submission_id),
        FOREIGN KEY(project_id,task_id) REFERENCES dialogue_tasks ON DELETE CASCADE)""")
    # Also runs against a staged snapshot before restoration. No old rows are rewritten.
    conn.execute("""CREATE TABLE IF NOT EXISTS relation_definitions (
        project_id INTEGER NOT NULL, definition_id TEXT NOT NULL,
        version INTEGER NOT NULL CHECK(version>0), name TEXT NOT NULL, meaning TEXT NOT NULL,
        task_id TEXT NOT NULL, revision INTEGER NOT NULL, source_ref TEXT NOT NULL,
        PRIMARY KEY(project_id,definition_id,version),
        FOREIGN KEY(project_id,task_id,revision) REFERENCES dialogue_turns ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS relation_instances (
        project_id INTEGER NOT NULL, instance_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
        definition_id TEXT, definition_version INTEGER, relation_json TEXT NOT NULL,
        task_id TEXT NOT NULL, revision INTEGER NOT NULL, item_id TEXT NOT NULL,
        source_ref TEXT NOT NULL, evidence TEXT NOT NULL, quote_start INTEGER NOT NULL CHECK(quote_start>=0),
        submission_id TEXT NOT NULL, approved_at TEXT NOT NULL,
        PRIMARY KEY(project_id,instance_id,version),
        UNIQUE(project_id,task_id,revision,item_id),
        CHECK((definition_id IS NULL)=(definition_version IS NULL)),
        FOREIGN KEY(project_id,definition_id,definition_version) REFERENCES relation_definitions,
        FOREIGN KEY(project_id,task_id,revision) REFERENCES dialogue_turns ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS setting_sources (
        project_id INTEGER NOT NULL, setting_id INTEGER NOT NULL, version INTEGER NOT NULL,
        input_id INTEGER NOT NULL, source_ref TEXT NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(setting_id,version,input_id,source_ref),
        FOREIGN KEY(project_id,setting_id) REFERENCES settings(project_id,id) ON DELETE CASCADE,
        FOREIGN KEY(project_id,input_id) REFERENCES setting_inputs(project_id,id))""")
    conn.execute("""INSERT OR IGNORE INTO setting_sources
        SELECT s.project_id,s.id,s.version,s.input_id,'input-'||s.input_id,i.original_text
        FROM settings s JOIN setting_inputs i ON i.id=s.input_id
        WHERE NOT EXISTS (SELECT 1 FROM setting_sources x WHERE x.setting_id=s.id)""")
