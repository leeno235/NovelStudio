"""Application-issued references for local, read-only reviews."""
import hashlib
import hmac
import json
import secrets

# Restart expires unsigned drafts. Persisted confirmations have their own
# stored references and are checked against the current records on retry.
_key = secrets.token_bytes(32)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def reference(conn, purpose, value):
    epoch = conn.execute("SELECT epoch FROM storage_state WHERE singleton=1").fetchone()[0]
    return hmac.digest(_key, fingerprint([purpose, epoch, value]).encode(), "sha256").hex()


def revision(conn, pid):
    row = conn.execute("SELECT revision FROM story_revisions WHERE project_id=?", (pid,)).fetchone()
    return row[0] if row else 0
