"""
lark-coding-gateway: 飞书远程控制 Coding Agent 的网关

在手机上通过飞书机器人遥控电脑上的 Claude Code。
无需公网 IP，通过 lark-cli WebSocket 接收飞书消息。
"""

import json
import logging
import os
import hashlib
import ast
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any


# ── 日志 ──────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
STATE_DIR = Path(os.environ.get("LARK_GATEWAY_STATE_DIR", str(BASE_DIR / ".lark_gateway")))
DB_PATH = Path(os.environ.get("LARK_GATEWAY_DB", str(STATE_DIR / "gateway.sqlite3")))
LOG_FILE = Path(os.environ.get("LARK_GATEWAY_LOG", str(BASE_DIR / "gateway.log")))

log = logging.getLogger("gateway")
log.setLevel(logging.DEBUG)
if not log.handlers:
    _fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_fh)


# ── 配置 ──────────────────────────────────────────────

ALLOWED_SENDERS: list[str] = [
    item.strip()
    for item in os.environ.get("LARK_ALLOWED_SENDERS", "").split(",")
    if item.strip()
]
WORKING_DIR: str = os.environ.get("CLAUDE_WORKING_DIR", str(Path.cwd()))
MAX_TURNS: int = int(os.environ.get("CLAUDE_MAX_TURNS", "10"))
TIMEOUT: int = int(os.environ.get("CLAUDE_TIMEOUT", "300"))
PLAN_MAX_TURNS: int = int(os.environ.get("CLAUDE_PLAN_MAX_TURNS", "1"))
PLAN_TIMEOUT: int = int(os.environ.get("CLAUDE_PLAN_TIMEOUT", "120"))
PLAN_CONTEXT_MAX_CHARS: int = int(os.environ.get("CLAUDE_PLAN_CONTEXT_MAX_CHARS", "18000"))
WORKER_POLL_INTERVAL: float = float(os.environ.get("LARK_GATEWAY_WORKER_POLL", "0.5"))
WATCHDOG_INTERVAL: float = float(os.environ.get("LARK_GATEWAY_WATCHDOG_INTERVAL", "30"))
WATCHDOG_FAILURE_THRESHOLD: int = int(os.environ.get("LARK_GATEWAY_WATCHDOG_FAILURE_THRESHOLD", "2"))
EVENT_KEY = "im.message.receive_v1"


def _split_env_values(raw: str) -> list[str]:
    parts: list[str] = []
    for chunk in re.split(r"[;,]", raw):
        chunk = chunk.strip().strip('"').strip("'")
        if chunk:
            parts.append(chunk)
    return parts


CLAUDE_ALLOWED_TOOLS: list[str] = _split_env_values(os.environ.get("CLAUDE_ALLOWED_TOOLS", ""))
CLAUDE_MCP_CONFIGS: list[str] = _split_env_values(
    os.environ.get("CLAUDE_MCP_CONFIGS") or os.environ.get("CLAUDE_MCP_CONFIG", "")
)


def _parse_projects(raw: str | None = None) -> dict[str, str]:
    """解析项目白名单。格式：name=path;other=C:\\repo\\other"""
    raw = os.environ.get("LARK_PROJECTS", "") if raw is None else raw
    projects: dict[str, str] = {}

    if raw.strip():
        for item in raw.split(";"):
            item = item.strip()
            if not item:
                continue
            if "=" in item:
                name, path = item.split("=", 1)
                name = name.strip()
                path = path.strip()
            else:
                path = item
                name = Path(path).name or "default"
            if not name or not path:
                continue
            projects[name] = str(Path(path).expanduser().resolve())

    if not projects:
        projects["default"] = str(Path(WORKING_DIR).expanduser().resolve())

    return projects


PROJECTS: dict[str, str] = _parse_projects()


def _resolve_lark_cmd() -> list[str]:
    """Windows 上直接用 node 调用 lark-cli 的 run.js，绕过 cmd.exe 参数解析。"""
    if sys.platform == "win32":
        for suffix in [".CMD", ".cmd", ""]:
            p = shutil.which("lark-cli" + suffix)
            if p:
                npm_dir = Path(p).parent
                run_js = npm_dir / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
                if run_js.exists():
                    return ["node", str(run_js)]
                return [p]
    return ["lark-cli"]


def _resolve_cmd(name: str) -> list[str]:
    if sys.platform == "win32":
        for suffix in [".CMD", ".cmd", ""]:
            p = shutil.which(name + suffix)
            if p:
                return [p]
    return [name]


LARK_CLI = _resolve_lark_cmd()
CLAUDE_CLI = _resolve_cmd("claude")


# ── 编码工具 ──────────────────────────────────────────

def _decode_bytes(data: bytes | str | None) -> str:
    """尝试 UTF-8，失败则用 GBK，再失败则 replace。兼容 str 输入。"""
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _short(text: str, max_len: int = 3600) -> str:
    if len(text) <= max_len:
        return text
    return text[:max_len] + "\n\n... (输出过长，已截断，可用 !logs 查看完整日志)"


def _compact_text(text: Any, max_len: int = 100) -> str:
    compact = " ".join(str(text or "").split())
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 3].rstrip() + "..."


def _display_path(path: str) -> str:
    return path.replace("\\", "/")


def _idempotency_key(key: str, max_len: int = 48) -> str:
    if len(key) <= max_len:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    prefix = key[: max_len - len(digest) - 1].rstrip("-")
    return f"{prefix}-{digest}"


def _stringify_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or item))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def extract_text_content(content: Any) -> str:
    """兼容 lark-cli 可能返回的纯文本或 JSON 文本消息。"""
    if content is None:
        return ""
    if not isinstance(content, str):
        if isinstance(content, dict):
            return str(content.get("text") or content.get("content") or "")
        return str(content)

    text = content.strip()
    if not text:
        return ""

    if text[0] in "{[":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return content
        if isinstance(parsed, dict):
            return str(parsed.get("text") or parsed.get("content") or content)
        return _stringify_content(parsed)

    return content


# ── SQLite 状态 ───────────────────────────────────────

_db_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(recover_running: bool = False) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "jobs").mkdir(parents=True, exist_ok=True)

    with _db_lock, _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                name TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_state (
                sender_id TEXT PRIMARY KEY,
                active_project TEXT NOT NULL,
                active_session_id INTEGER,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                project_name TEXT NOT NULL,
                project_path TEXT NOT NULL,
                session_id INTEGER,
                job_type TEXT NOT NULL DEFAULT 'claude',
                prompt TEXT NOT NULL,
                command TEXT,
                approval_id INTEGER,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                result TEXT,
                error TEXT,
                log_path TEXT,
                retry_of_job_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS job_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                ts TEXT NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS event_dedup (
                event_id TEXT PRIMARY KEY,
                seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL,
                project_name TEXT NOT NULL,
                name TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id TEXT NOT NULL,
                message_id TEXT NOT NULL,
                project_name TEXT NOT NULL,
                action TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                decided_at TEXT,
                result TEXT
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                project_name TEXT,
                action TEXT NOT NULL,
                target_type TEXT,
                target_id INTEGER,
                detail TEXT
            );
            """
        )
        _ensure_column(conn, "user_state", "active_session_id", "INTEGER")
        _ensure_column(conn, "jobs", "session_id", "INTEGER")
        _ensure_column(conn, "jobs", "job_type", "TEXT NOT NULL DEFAULT 'claude'")
        _ensure_column(conn, "jobs", "command", "TEXT")
        _ensure_column(conn, "jobs", "approval_id", "INTEGER")
        _ensure_column(conn, "jobs", "retry_of_job_id", "INTEGER")
        _ensure_column(conn, "sessions", "claude_session_id", "TEXT")
        for name, path in PROJECTS.items():
            conn.execute(
                """
                INSERT INTO projects(name, path, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    path = excluded.path,
                    updated_at = excluded.updated_at
                """,
                (name, path, _now()),
            )
        if recover_running:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'queued', started_at = NULL
                WHERE status IN ('running', 'created')
                """
            )
            conn.execute(
                """
                UPDATE jobs
                SET
                    status = 'cancelled',
                    finished_at = ?,
                    result = '任务 #' || id || ' 已取消（gateway 重启时完成取消收尾）。'
                WHERE status = 'cancelling'
                """
                ,
                (_now(),),
            )
        conn.commit()


def default_project_name() -> str:
    return next(iter(PROJECTS.keys()))


def get_active_project(sender_id: str) -> tuple[str, str]:
    sender_id = sender_id or "_anonymous"
    init_db()
    with _db_lock, _connect() as conn:
        row = conn.execute(
            "SELECT active_project FROM user_state WHERE sender_id = ?",
            (sender_id,),
        ).fetchone()
        if row and row["active_project"] in PROJECTS:
            name = row["active_project"]
            return name, PROJECTS[name]

        name = default_project_name()
        conn.execute(
            """
            INSERT INTO user_state(sender_id, active_project, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(sender_id) DO UPDATE SET
                active_project = excluded.active_project,
                updated_at = excluded.updated_at
            """,
            (sender_id, name, _now()),
        )
        conn.commit()
        return name, PROJECTS[name]


def set_active_project(sender_id: str, project_name: str) -> bool:
    if project_name not in PROJECTS:
        return False
    sender_id = sender_id or "_anonymous"
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO user_state(sender_id, active_project, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(sender_id) DO UPDATE SET
                active_project = excluded.active_project,
                updated_at = excluded.updated_at
            """,
            (sender_id, project_name, _now()),
        )
        conn.commit()
    return True


def log_audit(
    sender_id: str,
    action: str,
    project_name: str | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    detail: str | None = None,
) -> None:
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO audit_logs(ts, sender_id, project_name, action, target_type, target_id, detail)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (_now(), sender_id or "_anonymous", project_name, action, target_type, target_id, detail),
        )
        conn.commit()


def create_session(sender_id: str, project_name: str, name: str) -> int:
    name = name.strip() or f"session-{int(time.time())}"
    init_db()
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO sessions(sender_id, project_name, name, summary, status, created_at, updated_at)
            VALUES (?, ?, ?, '', 'active', ?, ?)
            """,
            (sender_id, project_name, name, _now(), _now()),
        )
        session_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO user_state(sender_id, active_project, active_session_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sender_id) DO UPDATE SET
                active_project = excluded.active_project,
                active_session_id = excluded.active_session_id,
                updated_at = excluded.updated_at
            """,
            (sender_id or "_anonymous", project_name, session_id, _now()),
        )
        conn.commit()
    log_audit(sender_id, "session.create", project_name, "session", session_id, name)
    return session_id


def list_sessions(sender_id: str, project_name: str | None = None, limit: int = 10) -> list[sqlite3.Row]:
    init_db()
    with _db_lock, _connect() as conn:
        if project_name:
            return list(
                conn.execute(
                    """
                    SELECT * FROM sessions
                    WHERE sender_id = ? AND project_name = ?
                    ORDER BY updated_at DESC, id DESC
                    LIMIT ?
                    """,
                    (sender_id, project_name, limit),
                )
            )
        return list(
            conn.execute(
                """
                SELECT * FROM sessions
                WHERE sender_id = ?
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (sender_id, limit),
            )
        )


def get_session(session_id: int) -> sqlite3.Row | None:
    init_db()
    with _db_lock, _connect() as conn:
        return conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()


def set_session_claude_session_id(session_id: int, claude_session_id: str) -> None:
    if not claude_session_id:
        return
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            "UPDATE sessions SET claude_session_id = ?, updated_at = ? WHERE id = ?",
            (claude_session_id, _now(), session_id),
        )
        conn.commit()


def get_active_session(sender_id: str, project_name: str | None = None) -> sqlite3.Row | None:
    sender_id = sender_id or "_anonymous"
    active_project = project_name or get_active_project(sender_id)[0]
    init_db()
    with _db_lock, _connect() as conn:
        row = conn.execute(
            "SELECT active_session_id FROM user_state WHERE sender_id = ?",
            (sender_id,),
        ).fetchone()
        if row and row["active_session_id"]:
            session = conn.execute(
                "SELECT * FROM sessions WHERE id = ? AND sender_id = ? AND status = 'active'",
                (row["active_session_id"], sender_id),
            ).fetchone()
            if session and session["project_name"] == active_project:
                return session
    return None


def set_active_session(sender_id: str, session_id: int) -> bool:
    session = get_session(session_id)
    if not session or session["sender_id"] != sender_id or session["status"] != "active":
        return False
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO user_state(sender_id, active_project, active_session_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sender_id) DO UPDATE SET
                active_project = excluded.active_project,
                active_session_id = excluded.active_session_id,
                updated_at = excluded.updated_at
            """,
            (sender_id, session["project_name"], session_id, _now()),
        )
        conn.commit()
    log_audit(sender_id, "session.switch", session["project_name"], "session", session_id, session["name"])
    return True


def find_session(sender_id: str, project_name: str, token: str) -> sqlite3.Row | None:
    token = token.strip()
    if not token:
        return None
    session_id = _parse_job_id(token)
    init_db()
    with _db_lock, _connect() as conn:
        if session_id is not None:
            return conn.execute(
                """
                SELECT * FROM sessions
                WHERE id = ? AND sender_id = ? AND project_name = ? AND status = 'active'
                """,
                (session_id, sender_id, project_name),
            ).fetchone()
        return conn.execute(
            """
            SELECT * FROM sessions
            WHERE name = ? AND sender_id = ? AND project_name = ? AND status = 'active'
            ORDER BY id DESC
            LIMIT 1
            """,
            (token, sender_id, project_name),
        ).fetchone()


def close_active_session(sender_id: str) -> sqlite3.Row | None:
    session = get_active_session(sender_id)
    if not session:
        return None
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            "UPDATE sessions SET status = 'closed', updated_at = ? WHERE id = ?",
            (_now(), session["id"]),
        )
        conn.execute(
            "UPDATE user_state SET active_session_id = NULL, updated_at = ? WHERE sender_id = ?",
            (_now(), sender_id),
        )
        conn.commit()
    log_audit(sender_id, "session.close", session["project_name"], "session", int(session["id"]), session["name"])
    return session


def update_session_from_job(job_id: int, result: str) -> None:
    job = get_job(job_id)
    if not job or not job["session_id"]:
        return
    session = get_session(int(job["session_id"]))
    if not session:
        return
    entry = f"- #{job_id} {job['prompt'][:160]} => {result[:360].replace(chr(10), ' ')}"
    summary = (session["summary"] + "\n" + entry).strip()
    if len(summary) > 5000:
        summary = summary[-5000:]
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            "UPDATE sessions SET summary = ?, updated_at = ? WHERE id = ?",
            (summary, _now(), session["id"]),
        )
        conn.commit()


def create_approval(
    sender_id: str,
    message_id: str,
    project_name: str,
    action: str,
    payload: dict[str, Any],
) -> int:
    init_db()
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO approvals(sender_id, message_id, project_name, action, payload_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            """,
            (sender_id, message_id, project_name, action, json.dumps(payload, ensure_ascii=False), _now()),
        )
        approval_id = int(cur.lastrowid)
        conn.commit()
    log_audit(sender_id, "approval.create", project_name, "approval", approval_id, action)
    return approval_id


def get_approval(approval_id: int) -> sqlite3.Row | None:
    init_db()
    with _db_lock, _connect() as conn:
        return conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()


def list_pending_approvals(sender_id: str | None = None, limit: int = 10) -> list[sqlite3.Row]:
    init_db()
    with _db_lock, _connect() as conn:
        if sender_id:
            return list(
                conn.execute(
                    """
                    SELECT * FROM approvals
                    WHERE sender_id = ? AND status = 'pending'
                    ORDER BY id DESC LIMIT ?
                    """,
                    (sender_id, limit),
                )
            )
        return list(
            conn.execute(
                "SELECT * FROM approvals WHERE status = 'pending' ORDER BY id DESC LIMIT ?",
                (limit,),
            )
        )


def update_approval(approval_id: int, status: str, result: str | None = None) -> None:
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            """
            UPDATE approvals
            SET status = ?, decided_at = ?, result = ?
            WHERE id = ?
            """,
            (status, _now(), result, approval_id),
        )
        conn.commit()


def mark_event_seen(event_id: str) -> bool:
    if not event_id:
        return True
    if event_id in seen_events:
        return False

    init_db()
    with _db_lock, _connect() as conn:
        try:
            conn.execute(
                "INSERT INTO event_dedup(event_id, seen_at) VALUES (?, ?)",
                (event_id, _now()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            return False

    seen_events.add(event_id)
    return True


def append_job_event(job_id: int, level: str, message: str) -> None:
    init_db()
    with _db_lock, _connect() as conn:
        conn.execute(
            "INSERT INTO job_events(job_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (job_id, _now(), level, message),
        )
        conn.commit()


def create_job(
    sender_id: str,
    message_id: str,
    prompt: str,
    project_name: str,
    project_path: str,
    job_type: str = "claude",
    command: Any | None = None,
    session_id: int | None = None,
    approval_id: int | None = None,
    retry_of_job_id: int | None = None,
    status: str = "queued",
) -> int:
    init_db()
    if status not in {"created", "queued"}:
        raise ValueError(f"unsupported initial job status: {status}")
    command_json = json.dumps(command, ensure_ascii=False) if command else None
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO jobs(
                sender_id, message_id, project_name, project_path,
                session_id, job_type, prompt, command, approval_id,
                retry_of_job_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sender_id,
                message_id,
                project_name,
                project_path,
                session_id,
                job_type,
                prompt,
                command_json,
                approval_id,
                retry_of_job_id,
                status,
                _now(),
            ),
        )
        job_id = int(cur.lastrowid)
        log_path = STATE_DIR / "jobs" / f"job-{job_id}.log"
        conn.execute(
            "UPDATE jobs SET log_path = ? WHERE id = ?",
            (str(log_path), job_id),
        )
        conn.commit()

    append_job_event(job_id, "info", f"{status} in project {project_name}")
    return job_id


def release_job(job_id: int) -> bool:
    init_db()
    with _db_lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE jobs SET status = 'queued' WHERE id = ? AND status = 'created'",
            (job_id,),
        )
        conn.commit()
        released = cur.rowcount == 1
    if released:
        append_job_event(job_id, "info", "queued after creation reply")
    return released


def get_job(job_id: int) -> sqlite3.Row | None:
    init_db()
    with _db_lock, _connect() as conn:
        return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def list_recent_jobs(sender_id: str | None = None, limit: int = 5) -> list[sqlite3.Row]:
    init_db()
    with _db_lock, _connect() as conn:
        if sender_id:
            return list(
                conn.execute(
                    "SELECT * FROM jobs WHERE sender_id = ? ORDER BY id DESC LIMIT ?",
                    (sender_id, limit),
                )
            )
        return list(conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)))


def retry_children(job_id: int) -> list[sqlite3.Row]:
    init_db()
    seen: set[int] = set()
    children: list[sqlite3.Row] = []
    event_message = f"retried from job #{job_id}"
    with _db_lock, _connect() as conn:
        rows = list(
            conn.execute(
                """
                SELECT * FROM jobs
                WHERE retry_of_job_id = ?
                ORDER BY id DESC
                """,
                (job_id,),
            )
        )
        rows.extend(
            list(
                conn.execute(
                    """
                    SELECT j.* FROM jobs j
                    JOIN job_events e ON e.job_id = j.id
                    WHERE e.message = ?
                    ORDER BY j.id DESC
                    """,
                    (event_message,),
                )
            )
        )
    for row in rows:
        child_id = int(row["id"])
        if child_id not in seen:
            seen.add(child_id)
            children.append(row)
    return children


def retry_chain_has_success(job_id: int, max_depth: int = 20) -> bool:
    pending = [job_id]
    seen: set[int] = set()
    depth = 0
    while pending and depth < max_depth:
        current = pending.pop(0)
        if current in seen:
            continue
        seen.add(current)
        for child in retry_children(current):
            child_id = int(child["id"])
            if child["status"] == "succeeded":
                return True
            if child_id not in seen:
                pending.append(child_id)
        depth += 1
    return False


def job_has_newer_equivalent_success(row: sqlite3.Row) -> bool:
    target = normalize_plan_goal(row["prompt"])
    if not target:
        return False
    init_db()
    with _db_lock, _connect() as conn:
        candidates = list(
            conn.execute(
                """
                SELECT id, prompt FROM jobs
                WHERE sender_id = ?
                  AND project_name = ?
                  AND id > ?
                  AND status = 'succeeded'
                ORDER BY id DESC
                LIMIT 20
                """,
                (row["sender_id"], row["project_name"], int(row["id"])),
            )
        )
    return any(normalize_plan_goal(candidate["prompt"]) == target for candidate in candidates)


def is_unresolved_failed_job(row: sqlite3.Row) -> bool:
    return (
        row["status"] == "failed"
        and not retry_chain_has_success(int(row["id"]))
        and not job_has_newer_equivalent_success(row)
    )


def claim_next_job() -> sqlite3.Row | None:
    init_db()
    with _db_lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY id ASC LIMIT 1"
        ).fetchone()
        if not row:
            return None
        cur = conn.execute(
            """
            UPDATE jobs
            SET status = 'running', started_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (_now(), row["id"]),
        )
        conn.commit()
        if cur.rowcount != 1:
            return None
        return get_job(int(row["id"]))


def update_job(job_id: int, **fields: Any) -> None:
    if not fields:
        return
    init_db()
    names = list(fields.keys())
    values = [fields[name] for name in names]
    set_clause = ", ".join(f"{name} = ?" for name in names)
    with _db_lock, _connect() as conn:
        conn.execute(
            f"UPDATE jobs SET {set_clause} WHERE id = ?",
            (*values, job_id),
        )
        conn.commit()


def write_job_log(job_id: int, text: str) -> None:
    row = get_job(job_id)
    if not row or not row["log_path"]:
        return
    path = Path(row["log_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", errors="replace") as fh:
        fh.write(text)
        if text and not text.endswith("\n"):
            fh.write("\n")


def read_log_tail(job_id: int, max_chars: int = 3500) -> str:
    row = get_job(job_id)
    if not row or not row["log_path"]:
        return "没有日志。"
    path = Path(row["log_path"])
    if not path.exists():
        return "没有日志。"
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[-max_chars:] if len(text) > max_chars else text


def run_readonly_command(cmd: list[str], cwd: str, timeout: int = 20) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout)
        return r.returncode, _decode_bytes(r.stdout), _decode_bytes(r.stderr)
    except FileNotFoundError as e:
        return 127, "", str(e)
    except subprocess.TimeoutExpired:
        return 124, "", f"Command timed out after {timeout}s"


def lark_event_bus_health() -> tuple[bool, str]:
    rc, out, err = run_readonly_command(LARK_CLI + ["event", "status", "--json"], WORKING_DIR, timeout=10)
    if rc != 0:
        detail = (err or out).strip() or f"exit={rc}"
        return False, f"event status failed: {_compact_text(detail, 160)}"
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return False, f"event status returned non-json: {_compact_text(out or err, 160)}"

    apps = data.get("apps", []) if isinstance(data, dict) else []
    if not apps:
        return False, "event bus not found"

    details: list[str] = []
    for app in apps:
        if not isinstance(app, dict):
            continue
        app_id = str(app.get("app_id") or "?")
        running = bool(app.get("running") or app.get("status") == "running")
        consumers = app.get("consumers") or []
        for consumer in consumers:
            if not isinstance(consumer, dict):
                continue
            if consumer.get("event_key") == EVENT_KEY:
                if running:
                    received = consumer.get("received", 0)
                    dropped = consumer.get("dropped", 0)
                    return True, f"{app_id} consumer pid={consumer.get('pid')} received={received} dropped={dropped}"
                details.append(f"{app_id} has consumer but bus is not running")
        if running:
            details.append(f"{app_id} running without {EVENT_KEY} consumer")
        else:
            details.append(f"{app_id} not running")

    return False, "; ".join(details) if details else f"no {EVENT_KEY} consumer"


def claude_cli_health() -> tuple[bool, str]:
    rc, out, err = run_readonly_command(CLAUDE_CLI + ["--version"], WORKING_DIR, timeout=10)
    detail = (out or err).strip()
    if rc == 0:
        return True, _compact_text(detail or "available", 120)
    return False, _compact_text(detail or f"exit={rc}", 120)


def git_current_branch(project_path: str) -> str:
    rc, out, _ = run_readonly_command(["git", "branch", "--show-current"], project_path)
    return out.strip() if rc == 0 and out.strip() else "HEAD"


def git_worktree_summary(project_path: str) -> tuple[bool, str, int]:
    rc, out, err = run_readonly_command(["git", "status", "--short"], project_path, timeout=10)
    if rc == 128:
        return False, "not a git repo", 0
    if rc != 0:
        return False, _compact_text(err or out or f"exit={rc}", 80), 0
    changed = [line for line in out.splitlines() if line.strip()]
    if not changed:
        return True, "clean", 0
    return False, f"{len(changed)} changed file(s)", len(changed)


def _filter_git_noise(text: str) -> str:
    noisy_patterns = (
        "LF will be replaced by CRLF",
        "CRLF will be replaced by LF",
    )
    lines = [
        line for line in text.splitlines()
        if not any(pattern in line for pattern in noisy_patterns)
    ]
    return "\n".join(lines).strip()


def git_diff_summary(project_path: str) -> str:
    rc_status, status, status_err = run_readonly_command(["git", "status", "--short"], project_path)
    rc_stat, stat, stat_err = run_readonly_command(["git", "diff", "--stat"], project_path)
    rc_cached, cached, cached_err = run_readonly_command(["git", "diff", "--cached", "--stat"], project_path)
    rc_untracked, untracked, untracked_err = run_readonly_command(
        ["git", "ls-files", "--others", "--exclude-standard"],
        project_path,
    )
    status_err = _filter_git_noise(status_err)
    stat_err = _filter_git_noise(stat_err)
    cached_err = _filter_git_noise(cached_err)
    untracked_err = _filter_git_noise(untracked_err)

    if rc_status not in {0, 1, 128} and status_err:
        return f"无法读取 git 状态：\n```\n{status_err.strip()}\n```"
    if rc_status == 128:
        return "当前项目不是 git 仓库，无法查看 diff。"

    lines = [f"分支：`{git_current_branch(project_path)}`"]
    lines.append("")
    lines.append("工作区状态：")
    lines.append("```")
    lines.append(status.strip() or "clean")
    lines.append("```")
    lines.append("")
    lines.append("未暂存 diff：")
    lines.append("```")
    lines.append(stat.strip() or "无")
    lines.append("```")
    lines.append("")
    lines.append("新增文件：")
    lines.append("```")
    if rc_untracked == 0:
        untracked_lines = [line for line in untracked.splitlines() if line.strip()]
        lines.append("\n".join(untracked_lines[:40]) if untracked_lines else "无")
        if len(untracked_lines) > 40:
            lines.append(f"... 还有 {len(untracked_lines) - 40} 个新增文件")
    else:
        lines.append(untracked_err.strip() or f"exit={rc_untracked}")
    lines.append("```")
    lines.append("")
    lines.append("已暂存 diff：")
    lines.append("```")
    lines.append(cached.strip() or "无")
    if stat_err.strip():
        lines.append(stat_err.strip())
    if cached_err.strip():
        lines.append(cached_err.strip())
    lines.append("```")
    return "\n".join(lines)


def detect_test_command(project_path: str) -> list[str] | None:
    path = Path(project_path)
    if (path / "pyproject.toml").exists() or (path / "pytest.ini").exists() or (path / "tests").exists():
        return [sys.executable, "-m", "pytest", "-q"]
    if (path / "package.json").exists():
        return ["npm", "test"]
    if (path / "go.mod").exists():
        return ["go", "test", "./..."]
    if (path / "Cargo.toml").exists():
        return ["cargo", "test"]
    return None


def parse_command_arg(arg: str) -> list[str]:
    # Mobile commands are intentionally simple; custom shell features require approval later.
    import shlex

    return shlex.split(arg, posix=False)


# ── lark-cli ─────────────────────────────────────────

def _run_lark(args: list[str], input_text: str | None = None) -> subprocess.CompletedProcess:
    """执行 lark-cli 命令，处理 Windows 编码。"""
    cmd = LARK_CLI + args
    input_bytes = input_text.encode("utf-8") if isinstance(input_text, str) else input_text
    return subprocess.run(cmd, capture_output=True, timeout=30, input=input_bytes)


def add_reaction(message_id: str, emoji: str = "THUMBSUP") -> None:
    """给消息添加 emoji 表情回复。"""
    try:
        r = _run_lark([
            "im", "reactions", "create",
            "--params", json.dumps({"message_id": message_id}),
            "--data", json.dumps({"reaction_type": {"emoji_type": emoji}}),
            "--as", "bot",
        ])
        if r.returncode != 0:
            print(f"[warn] reaction failed: {_decode_bytes(r.stderr).strip()}", file=sys.stderr)
    except Exception as e:
        print(f"[warn] reaction failed: {e}", file=sys.stderr)


def send_reply(
    message_id: str,
    text: str,
    use_markdown: bool = True,
    idempotency_key: str | None = None,
) -> bool:
    content_flag = "--markdown" if use_markdown else "--text"
    key = _idempotency_key(idempotency_key or "r-" + message_id)
    cmd_args = [
        "im", "+messages-reply",
        "--message-id", message_id,
        "--as", "bot",
        content_flag, text,
        "--idempotency-key", key,
    ]
    log.info("SEND_REPLY text_len=%d", len(text))
    try:
        r = _run_lark(cmd_args)
        stdout_text = _decode_bytes(r.stdout).strip()
        stderr_text = _decode_bytes(r.stderr).strip()
        log.info("SEND_REPLY rc=%d stdout=%s", r.returncode, stdout_text[:200])
        if r.returncode != 0:
            if use_markdown:
                fallback_args = [
                    "im", "+messages-reply",
                    "--message-id", message_id,
                    "--as", "bot",
                    "--text", text,
                    "--idempotency-key", key,
                ]
                log.warning("SEND_REPLY markdown failed; retrying as text: %s", stderr_text[:300])
                fallback = _run_lark(fallback_args)
                fallback_stdout = _decode_bytes(fallback.stdout).strip()
                fallback_stderr = _decode_bytes(fallback.stderr).strip()
                log.info("SEND_REPLY fallback rc=%d stdout=%s", fallback.returncode, fallback_stdout[:200])
                if fallback.returncode == 0:
                    print("[info] reply sent ok", file=sys.stderr)
                    return True
                print(f"[error] reply fallback failed (rc={fallback.returncode}): {fallback_stderr}", file=sys.stderr)
                return False
            print(f"[error] reply failed (rc={r.returncode}): {stderr_text}", file=sys.stderr)
            return False
        print("[info] reply sent ok", file=sys.stderr)
        return True
    except Exception as e:
        log.error("SEND_REPLY exception=%s", e)
        print(f"[error] reply failed: {e}", file=sys.stderr)
        return False


# ── Claude Runner ────────────────────────────────────

def _parse_claude_output(returncode: int, stdout: bytes | str, stderr: bytes | str) -> str:
    stdout_text = _decode_bytes(stdout).strip()
    stderr_text = _decode_bytes(stderr).strip()
    if returncode != 0:
        return f"Claude Code 执行出错:\n```\n{stderr_text[-2000:]}\n```"

    if not stdout_text:
        return "Claude Code 无输出"

    try:
        data = json.loads(stdout_text)
    except json.JSONDecodeError:
        return stdout_text[-4000:]

    if isinstance(data, list):
        texts: list[str] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "assistant":
                texts.append(_stringify_content(item.get("message", {}).get("content", "")))
            elif item.get("type") == "result":
                texts.append(_stringify_content(item.get("result", "")))
        return "\n".join(part for part in texts if part) if texts else stdout_text[-4000:]

    if isinstance(data, dict):
        return _stringify_content(data.get("result", data))

    return str(data)


def extract_claude_session_id(stdout: bytes | str) -> str | None:
    stdout_text = _decode_bytes(stdout).strip()
    if not stdout_text:
        return None
    try:
        data = json.loads(stdout_text)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        value = data.get("session_id")
        return str(value) if value else None
    if isinstance(data, list):
        for item in reversed(data):
            if isinstance(item, dict) and item.get("session_id"):
                return str(item["session_id"])
    return None


def _extend_claude_runtime_flags(cmd: list[str]) -> None:
    if CLAUDE_MCP_CONFIGS:
        cmd.extend(["--mcp-config", *CLAUDE_MCP_CONFIGS])
    if CLAUDE_ALLOWED_TOOLS:
        cmd.extend(["--allowedTools", *CLAUDE_ALLOWED_TOOLS])


def call_claude(prompt: str, cwd: str | None = None) -> str:
    cmd = CLAUDE_CLI + [
        "-p", prompt,
        "--output-format", "json",
        "--max-turns", str(MAX_TURNS),
    ]
    _extend_claude_runtime_flags(cmd)
    run_cwd = cwd or WORKING_DIR
    log.info("CLAUDE prompt=%s cwd=%s", prompt[:200], run_cwd)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, cwd=run_cwd)
        stdout = _decode_bytes(r.stdout).strip()
        stderr = _decode_bytes(r.stderr).strip()
        log.info("CLAUDE rc=%d stdout_len=%d", r.returncode, len(stdout))
        if stderr:
            log.debug("CLAUDE stderr=%s", stderr[:500])
        return _parse_claude_output(r.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        return f"Claude Code 执行超时（{TIMEOUT}秒），任务可能仍在后台运行"


def build_claude_prompt(job: sqlite3.Row) -> str:
    prompt = job["prompt"]
    if not job["session_id"]:
        return prompt
    session = get_session(int(job["session_id"]))
    if not session or not session["summary"].strip():
        return prompt
    return (
        "你正在一个远程手机控制的 Claude Code 会话中继续工作。\n"
        f"会话：{session['name']} / 项目：{session['project_name']}\n"
        "以下是本会话的滚动摘要，请用它保持上下文，但仍以仓库真实代码为准：\n"
        f"{session['summary']}\n\n"
        "用户本轮请求：\n"
        f"{prompt}"
    )


def _extract_file_mentions(prompt: str) -> list[str]:
    pattern = r"(?<![\w./\\-])[\w./\\-]+\.(?:py|js|jsx|ts|tsx|md|go|rs|java|kt|rb|php|cs|cpp|c|h|hpp|yaml|yml|toml|json|sql|sh|ps1)"
    seen: set[str] = set()
    mentions: list[str] = []
    for match in re.finditer(pattern, prompt, flags=re.IGNORECASE):
        name = match.group(0).strip("`'\"，。；:：")
        if name not in seen:
            seen.add(name)
            mentions.append(name)
    return mentions[:3]


def _safe_project_file(project_path: str, mention: str) -> Path | None:
    root = Path(project_path).resolve()
    candidate = (root / mention).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    return candidate


def _python_outline(text: str) -> str:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ""
    lines = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            lines.append(f"L{node.lineno}: {node.__class__.__name__} {node.name}")
    return "\n".join(lines[:80])


def _plan_keywords(prompt: str) -> list[str]:
    lowered = prompt.lower()
    keywords = ["def handle_command", "if command", "format_help"] if any(
        token in lowered for token in ("命令", "路由", "command", "route", "router")
    ) else []
    for token in ("session", "approval", "worker", "cancel", "diff", "test", "commit", "pr", "morning"):
        if token in lowered:
            keywords.append(token)
    return list(dict.fromkeys(keywords))


def _snippet_around_matches(lines: list[str], keywords: list[str], radius: int = 8, limit: int = 6) -> str:
    ranges: list[tuple[int, int]] = []
    lowered_keywords = [kw.lower() for kw in keywords if kw.strip()]
    for idx, line in enumerate(lines):
        lower = line.lower()
        if any(keyword in lower for keyword in lowered_keywords):
            start = max(0, idx - radius)
            end = min(len(lines), idx + radius + 1)
            if ranges and start <= ranges[-1][1]:
                ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end))
            else:
                ranges.append((start, end))
            if len(ranges) >= limit:
                break

    blocks = []
    for start, end in ranges:
        body = "\n".join(f"{line_no + 1}: {lines[line_no]}" for line_no in range(start, end))
        blocks.append(f"lines {start + 1}-{end}:\n{body}")
    return "\n\n".join(blocks)


def collect_plan_context(project_path: str, prompt: str, max_chars: int = PLAN_CONTEXT_MAX_CHARS) -> str:
    mentions = _extract_file_mentions(prompt)
    if not mentions and Path(project_path, "README.md").is_file():
        mentions = ["README.md"]

    sections: list[str] = []
    remaining = max_chars
    for mention in mentions:
        path = _safe_project_file(project_path, mention)
        if path is None:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        rel = path.relative_to(Path(project_path).resolve()).as_posix()
        parts = [f"## {rel}"]
        outline = _python_outline(text) if path.suffix == ".py" else ""
        if outline:
            parts.append("Top-level outline:\n" + outline)
        snippets = _snippet_around_matches(lines, _plan_keywords(prompt))
        if snippets:
            parts.append("Relevant snippets:\n" + snippets)
        else:
            parts.append("File head:\n" + "\n".join(lines[:160]))
        section = "\n\n".join(parts)
        if len(section) > remaining:
            section = section[:remaining].rstrip() + "\n... (context truncated)"
        sections.append(section)
        remaining -= len(section)
        if remaining <= 0:
            break

    if not sections:
        return "未能自动定位明确文件；请基于用户目标给出保守、只读的下一步计划。"
    return "\n\n---\n\n".join(sections)


def normalize_plan_goal(prompt: str) -> str:
    prompt = (prompt or "").strip()
    legacy_prefix = "只读分析并输出实施计划，不要修改文件、不要运行会改变仓库状态的命令。"
    marker = "目标："
    if prompt.startswith(legacy_prefix) and marker in prompt:
        return prompt.rsplit(marker, 1)[-1].strip()
    return prompt


def build_plan_prompt(job: sqlite3.Row) -> str:
    goal = normalize_plan_goal(job["prompt"])
    context = collect_plan_context(job["project_path"], goal)
    return (
        "你是远程开发的快速规划助手。网关已经只读提取了少量上下文；本次不要调用工具、不要修改文件、不要运行命令。\n"
        "请只输出下一步改进计划，最多 8 条 bullet，每条不超过 40 个汉字，优先指出最高价值的 1-3 个动作。\n\n"
        "用户目标：\n"
        f"{goal}\n\n"
        "只读上下文：\n"
        f"{context}"
    )


def _quote_cmd_part(part: str) -> str:
    if part == "":
        return '""'
    if any(ch.isspace() for ch in part):
        return '"' + part.replace('"', '\\"') + '"'
    return part


def _redacted_claude_command(cmd: list[str]) -> str:
    shown: list[str] = []
    skip_prompt = False
    for part in cmd:
        if skip_prompt:
            shown.append("<prompt>")
            skip_prompt = False
            continue
        shown.append(part)
        if part == "-p":
            skip_prompt = True
    return " ".join(_quote_cmd_part(part) for part in shown)


_worker_thread: threading.Thread | None = None
_worker_stop = threading.Event()
_running_processes: dict[int, subprocess.Popen] = {}
_cancel_events: dict[int, threading.Event] = {}
_worker_lock = threading.RLock()
_watchdog_thread: threading.Thread | None = None
_watchdog_stop = threading.Event()
_consumer_lock = threading.RLock()
_consumer_restart = threading.Event()
_shutdown_requested = threading.Event()
_current_consumer_proc: subprocess.Popen | None = None


def is_worker_running() -> bool:
    return _worker_thread is not None and _worker_thread.is_alive()


def _popen_claude(cmd: list[str], cwd: str) -> subprocess.Popen:
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def _send_prompt_to_proc(proc: subprocess.Popen, prompt: str, job_id: int) -> bool:
    if proc.stdin is None:
        return True
    try:
        proc.stdin.write(prompt.encode("utf-8"))
        proc.stdin.close()
        proc.stdin = None  # communicate() must not try to flush a closed stdin.
        return True
    except Exception as e:
        append_job_event(job_id, "error", f"failed to send prompt to Claude Code: {e}")
        try:
            _kill_process_tree(proc, job_id)
        except Exception:
            pass
        return False


def _popen_command(cmd: list[str], cwd: str) -> subprocess.Popen:
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def _kill_process_tree(proc: subprocess.Popen, job_id: int | None = None) -> None:
    """Best-effort terminate for wrapper commands that spawn child processes."""
    if proc.poll() is not None:
        return

    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
            )
        except Exception as e:
            if job_id is not None:
                append_job_event(job_id, "warn", f"taskkill failed: {e}")
            try:
                proc.kill()
            except Exception:
                pass
        return

    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass

    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _communicate_safely(proc: subprocess.Popen, job_id: int) -> tuple[bytes | str, bytes | str]:
    try:
        out = proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        append_job_event(job_id, "warn", "communicate timed out; killing process tree")
        _kill_process_tree(proc, job_id)
        try:
            out = proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            append_job_event(job_id, "error", "communicate still timed out after kill")
            return b"", b""

    if isinstance(out, tuple) and len(out) == 2:
        return out
    return b"", b""


def run_claude_for_job(job: sqlite3.Row, cancel_event: threading.Event) -> tuple[str, bool]:
    job_id = int(job["id"])
    is_plan = (job["job_type"] or "claude") == "plan"
    runtime_prompt = build_plan_prompt(job) if is_plan else build_claude_prompt(job)
    bound_session = get_session(int(job["session_id"])) if job["session_id"] and not is_plan else None
    cmd = CLAUDE_CLI + [
        "--print",
        "--input-format", "text",
        "--output-format", "json",
        "--max-turns", str(PLAN_MAX_TURNS if is_plan else MAX_TURNS),
    ]
    if not is_plan:
        _extend_claude_runtime_flags(cmd)
    if is_plan:
        cmd.extend(["--bare", "--no-session-persistence"])
    if bound_session and bound_session["claude_session_id"]:
        cmd.extend(["--resume", str(bound_session["claude_session_id"])])
    elif bound_session:
        cmd.extend(["--name", str(bound_session["name"])])
    if is_plan:
        cmd.extend([
            "--permission-mode", "plan",
            "--tools", "",
            "--effort", "low",
            "--max-budget-usd", "0.10",
        ])
    append_job_event(job_id, "info", "starting Claude Code")
    write_job_log(job_id, f"$ {_redacted_claude_command(cmd)}")
    write_job_log(job_id, f"cwd: {job['project_path']}")
    write_job_log(job_id, f"prompt:\n{runtime_prompt}\n")

    try:
        proc = _popen_claude(cmd, job["project_path"])
    except Exception as e:
        append_job_event(job_id, "error", f"failed to start Claude Code: {e}")
        return f"Claude Code 启动失败:\n```\n{e}\n```", False

    if not _send_prompt_to_proc(proc, runtime_prompt, job_id):
        return "Claude Code 输入失败，已终止进程。", False

    with _worker_lock:
        _running_processes[job_id] = proc

    timed_out = False
    cancelled = False
    timeout_seconds = PLAN_TIMEOUT if is_plan else TIMEOUT
    deadline = time.monotonic() + timeout_seconds
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                cancelled = True
                append_job_event(job_id, "warn", "cancel requested")
                _kill_process_tree(proc, job_id)
                break
            if time.monotonic() > deadline:
                timed_out = True
                append_job_event(job_id, "error", f"timeout after {timeout_seconds}s")
                _kill_process_tree(proc, job_id)
                break
            time.sleep(0.2)

        if cancel_event.is_set():
            cancelled = True
        stdout, stderr = _communicate_safely(proc, job_id)
    finally:
        with _worker_lock:
            _running_processes.pop(job_id, None)
            _cancel_events.pop(job_id, None)

    stdout_text = _decode_bytes(stdout)
    stderr_text = _decode_bytes(stderr)
    if stdout_text:
        write_job_log(job_id, "\n[stdout]\n" + stdout_text)
    if stderr_text:
        write_job_log(job_id, "\n[stderr]\n" + stderr_text)

    claude_session_id = extract_claude_session_id(stdout_text)
    if claude_session_id and bound_session:
        set_session_claude_session_id(int(bound_session["id"]), claude_session_id)
        append_job_event(job_id, "info", f"bound Claude session {claude_session_id}")

    if cancelled:
        return f"任务 #{job_id} 已取消。", True
    if timed_out:
        return f"任务 #{job_id} 执行超时（{timeout_seconds}秒），已终止 Claude Code 进程。", False

    return _parse_claude_output(proc.returncode or 0, stdout_text, stderr_text), (proc.returncode == 0)


def run_command_for_job(job: sqlite3.Row, cancel_event: threading.Event) -> tuple[str, bool]:
    job_id = int(job["id"])
    try:
        cmd = json.loads(job["command"] or "[]")
    except json.JSONDecodeError:
        return "命令格式损坏，无法执行。", False
    if not isinstance(cmd, list) or not cmd or not all(isinstance(part, str) for part in cmd):
        return "命令格式无效，无法执行。", False

    append_job_event(job_id, "info", f"starting command: {' '.join(cmd)}")
    write_job_log(job_id, f"$ {' '.join(cmd)}")
    write_job_log(job_id, f"cwd: {job['project_path']}")
    write_job_log(job_id, f"purpose:\n{job['prompt']}\n")

    try:
        proc = _popen_command(cmd, job["project_path"])
    except Exception as e:
        append_job_event(job_id, "error", f"failed to start command: {e}")
        return f"命令启动失败：\n```\n{e}\n```", False

    with _worker_lock:
        _running_processes[job_id] = proc

    timed_out = False
    cancelled = False
    deadline = time.monotonic() + TIMEOUT
    try:
        while proc.poll() is None:
            if cancel_event.is_set():
                cancelled = True
                append_job_event(job_id, "warn", "cancel requested")
                _kill_process_tree(proc, job_id)
                break
            if time.monotonic() > deadline:
                timed_out = True
                append_job_event(job_id, "error", f"timeout after {TIMEOUT}s")
                _kill_process_tree(proc, job_id)
                break
            time.sleep(0.2)
        if cancel_event.is_set():
            cancelled = True
        stdout, stderr = _communicate_safely(proc, job_id)
    finally:
        with _worker_lock:
            _running_processes.pop(job_id, None)
            _cancel_events.pop(job_id, None)

    stdout_text = _decode_bytes(stdout)
    stderr_text = _decode_bytes(stderr)
    if stdout_text:
        write_job_log(job_id, "\n[stdout]\n" + stdout_text)
    if stderr_text:
        write_job_log(job_id, "\n[stderr]\n" + stderr_text)

    if cancelled:
        return f"任务 #{job_id} 已取消。", True
    if timed_out:
        return f"任务 #{job_id} 执行超时（{TIMEOUT}秒），已终止命令进程。", False

    ok = proc.returncode == 0
    output = (stdout_text + ("\n" + stderr_text if stderr_text else "")).strip()
    if not output:
        output = "命令无输出。"
    status = "通过" if ok else f"失败（exit {proc.returncode}）"
    return f"命令 {status}：`{' '.join(cmd)}`\n\n{_short(output, 3000)}", ok


def run_job_payload(job: sqlite3.Row, cancel_event: threading.Event) -> tuple[str, bool]:
    job_type = job["job_type"] or "claude"
    if job_type in {"claude", "plan"}:
        return run_claude_for_job(job, cancel_event)
    if job_type == "test":
        return run_command_for_job(job, cancel_event)
    return f"未知任务类型 `{job_type}`。", False


def worker_loop() -> None:
    log.info("worker started")
    while not _worker_stop.is_set():
        job = claim_next_job()
        if not job:
            _worker_stop.wait(WORKER_POLL_INTERVAL)
            continue

        job_id = int(job["id"])
        cancel_event = threading.Event()
        with _worker_lock:
            _cancel_events[job_id] = cancel_event

        append_job_event(job_id, "info", "job running")
        send_reply(
            job["message_id"],
            f"任务 #{job_id} 开始执行。\n项目：`{job['project_name']}`\n可发送 `!status {job_id}` 查看状态，或 `!cancel {job_id}` 取消。",
            idempotency_key=f"job-{job_id}-start",
        )

        try:
            result, ok = run_job_payload(job, cancel_event)
        except Exception as e:
            log.exception("job %s worker exception", job_id)
            append_job_event(job_id, "error", f"worker exception: {e}")
            result = f"任务 #{job_id} 执行器异常：\n```\n{e}\n```"
            ok = False

        current = get_job(job_id)
        was_cancelling = bool(current and current["status"] == "cancelling")
        final_status = "cancelled" if cancel_event.is_set() or was_cancelling else ("succeeded" if ok else "failed")
        update_job(
            job_id,
            status=final_status,
            finished_at=_now(),
            result=result,
            error=None if ok else result,
        )
        append_job_event(job_id, "info", f"job {final_status}")
        if final_status == "succeeded":
            update_session_from_job(job_id, result)

        send_reply(
            job["message_id"],
            format_job_completion(job_id),
            idempotency_key=f"job-{job_id}-done",
        )
    log.info("worker stopped")


def start_worker() -> None:
    global _worker_thread
    init_db()
    if is_worker_running():
        return
    _worker_stop.clear()
    _worker_thread = threading.Thread(target=worker_loop, name="lark-gateway-worker", daemon=True)
    _worker_thread.start()


def stop_worker(timeout: float = 5) -> None:
    _worker_stop.set()
    with _worker_lock:
        for proc in list(_running_processes.values()):
            if proc.poll() is None:
                _kill_process_tree(proc)
    if _worker_thread and _worker_thread.is_alive():
        _worker_thread.join(timeout=timeout)


def _terminate_lark_consumer(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        poll_value = proc.poll()
    except Exception:
        poll_value = None
    if isinstance(poll_value, int):
        return
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T"], capture_output=True, timeout=10)
        except Exception:
            pass
        try:
            poll_value = proc.poll()
        except Exception:
            poll_value = None
        if not isinstance(poll_value, int):
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:
            pass


def request_consumer_restart(reason: str) -> None:
    log.warning("watchdog requesting lark consumer restart: %s", reason)
    print(f"[watchdog] restarting lark consumer: {reason}", file=sys.stderr)
    _consumer_restart.set()
    with _consumer_lock:
        proc = _current_consumer_proc
    _terminate_lark_consumer(proc)


def watchdog_check_once(proc: subprocess.Popen | None, restart_callback: Any = request_consumer_restart) -> bool:
    restarted = False
    if not is_worker_running():
        log.warning("watchdog restarting stopped worker")
        start_worker()

    if proc is None:
        restart_callback("lark consumer missing")
        return True
    if proc.poll() is not None:
        restart_callback(f"lark consumer exited rc={proc.returncode}")
        return True

    ok, detail = lark_event_bus_health()
    if not ok:
        restart_callback(f"event bus unhealthy: {detail}")
        restarted = True
    return restarted


def watchdog_loop() -> None:
    failures = 0
    while not _watchdog_stop.wait(WATCHDOG_INTERVAL):
        with _consumer_lock:
            proc = _current_consumer_proc
        if not is_worker_running():
            log.warning("watchdog restarting stopped worker")
            start_worker()
        if proc is None or proc.poll() is not None:
            failures = WATCHDOG_FAILURE_THRESHOLD
            reason = "lark consumer missing" if proc is None else f"lark consumer exited rc={proc.returncode}"
        else:
            ok, detail = lark_event_bus_health()
            if ok:
                failures = 0
                continue
            failures += 1
            reason = f"event bus unhealthy: {detail}"
        log.warning("watchdog health failure %s/%s: %s", failures, WATCHDOG_FAILURE_THRESHOLD, reason)
        if failures >= WATCHDOG_FAILURE_THRESHOLD:
            failures = 0
            request_consumer_restart(reason)


def start_watchdog() -> None:
    global _watchdog_thread
    if is_watchdog_running():
        return
    _watchdog_stop.clear()
    _watchdog_thread = threading.Thread(target=watchdog_loop, name="lark-gateway-watchdog", daemon=True)
    _watchdog_thread.start()


def stop_watchdog(timeout: float = 5) -> None:
    _watchdog_stop.set()
    if _watchdog_thread and _watchdog_thread.is_alive():
        _watchdog_thread.join(timeout=timeout)


def is_watchdog_running() -> bool:
    return _watchdog_thread is not None and _watchdog_thread.is_alive()


def cancel_job(job_id: int, sender_id: str | None = None) -> str:
    row = get_job(job_id)
    if not row:
        return f"没有找到任务 #{job_id}。"
    if sender_id and row["sender_id"] != sender_id:
        return f"任务 #{job_id} 不属于当前用户。"

    status = row["status"]
    if status in {"created", "queued"}:
        update_job(job_id, status="cancelled", finished_at=_now(), result=f"任务 #{job_id} 已取消。")
        append_job_event(job_id, "warn", "cancelled while queued")
        return f"任务 #{job_id} 已从队列中取消。"
    if status == "running":
        with _worker_lock:
            event = _cancel_events.get(job_id)
            proc = _running_processes.get(job_id)
            if event:
                event.set()
            if proc and proc.poll() is None:
                _kill_process_tree(proc, job_id)
        update_job(job_id, status="cancelling")
        append_job_event(job_id, "warn", "cancelling")
        return f"任务 #{job_id} 正在取消。"
    if status == "cancelling":
        return f"任务 #{job_id} 已在取消中。"
    return f"任务 #{job_id} 已结束，当前状态：{status}。"


def latest_active_job_id(sender_id: str) -> int | None:
    init_db()
    with _db_lock, _connect() as conn:
        row = conn.execute(
            """
            SELECT id FROM jobs
            WHERE sender_id = ? AND status IN ('running', 'queued', 'created', 'cancelling')
            ORDER BY id DESC
            LIMIT 1
            """,
            (sender_id,),
        ).fetchone()
        if row:
            return int(row["id"])
    return None


def retry_job(sender_id: str, message_id: str, original_job_id: int) -> tuple[int | None, str]:
    original = get_job(original_job_id)
    if not original:
        return None, f"没有找到任务 #{original_job_id}。"
    if original["sender_id"] != sender_id:
        return None, f"任务 #{original_job_id} 不属于当前用户。"
    if original["status"] in {"created", "queued", "running", "cancelling"}:
        return None, f"任务 #{original_job_id} 仍在进行中，不需要重试。"

    job_type = original["job_type"] or "claude"
    if job_type not in {"claude", "plan", "test"}:
        return None, f"任务 #{original_job_id} 的类型 `{job_type}` 已不属于网关核心能力，不能重试。"

    command: Any | None = None
    if original["command"]:
        try:
            command = json.loads(original["command"])
        except json.JSONDecodeError:
            return None, f"任务 #{original_job_id} 的命令记录已损坏，不能重试。"

    job_id = create_job(
        sender_id,
        message_id,
        original["prompt"],
        original["project_name"],
        original["project_path"],
        job_type=job_type,
        command=command,
        session_id=original["session_id"],
        retry_of_job_id=original_job_id,
        status="created",
    )
    append_job_event(job_id, "info", f"retried from job #{original_job_id}")
    log_audit(sender_id, "job.retry", original["project_name"], "job", job_id, f"from #{original_job_id}")
    return job_id, (
        f"已重试任务 #{original_job_id}，创建新任务 #{job_id}。\n"
        f"项目：`{original['project_name']}`\n"
        f"类型：`{job_type}`\n\n"
        f"发送 `!status {job_id}` 查看进度，`!cancel {job_id}` 取消。"
    )


# ── 命令路由 ──────────────────────────────────────────

seen_events: set[str] = set()
GATEWAY_PREFIXES = ("!", "！")
GATEWAY_PREFIX = "!"


def _parse_job_id(text: str) -> int | None:
    text = text.strip().lstrip("#")
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def format_job_line(row: sqlite3.Row) -> str:
    return f"#{row['id']} `{row['status']}` {row['project_name']} - {_compact_text(row['prompt'], 90)}"


def format_next_actions(row: sqlite3.Row) -> list[str]:
    job_id = int(row["id"])
    status = row["status"]
    job_type = row["job_type"] or "claude"
    if status == "failed":
        detail = f"{row['result'] or ''}\n{row['error'] or ''}".lower()
        if job_type == "plan" and ("timeout" in detail or "超时" in detail):
            return [
                "缩小目标：`!plan <更具体目标>`",
                f"重试：`!retry {job_id}`",
                f"看日志：`!logs {job_id}`",
                "健康检查：`!doctor`",
            ]
        return [f"重试：`!retry {job_id}`", f"看日志：`!logs {job_id}`", "健康检查：`!doctor`"]
    if status == "cancelled":
        return [f"重试：`!retry {job_id}`", "回工作台：`!dashboard`"]
    if status == "succeeded" and job_type == "plan":
        return ["执行计划：直接发送下一步任务", "看工作区：`!diff`"]
    if status == "succeeded" and job_type == "test":
        return ["看改动：`!diff`", "回工作台：`!dashboard`"]
    if status == "succeeded":
        return ["看改动：`!diff`", "跑测试：`!test`", "回工作台：`!dashboard`"]
    return [f"查看状态：`!status {job_id}`", f"取消：`!cancel {job_id}`"]


def format_job_completion(job_id: int) -> str:
    row = get_job(job_id)
    if not row:
        return f"任务 #{job_id} 已结束，但状态记录丢失。"
    result = row["result"] or row["error"] or ""
    lines = [
        f"任务 #{job_id} {row['status']}。",
        f"项目：`{row['project_name']}`",
        "",
        _short(result),
        "",
        f"完整日志：`!logs {job_id}`",
    ]
    actions = format_next_actions(row)
    if actions:
        lines.extend(["", "下一步建议："])
        lines.extend(actions)
    return "\n".join(lines).strip()


def format_job_detail(job_id: int) -> str:
    row = get_job(job_id)
    if not row:
        return f"没有找到任务 #{job_id}。"
    lines = [
        f"任务 #{job_id}",
        f"状态：`{row['status']}`",
        f"项目：`{row['project_name']}`",
        f"类型：`{row['job_type']}`",
        f"创建：{row['created_at']}",
    ]
    if row["session_id"]:
        session = get_session(int(row["session_id"]))
        if session:
            lines.append(f"会话：`{session['name']}` #{session['id']}")
    if row["started_at"]:
        lines.append(f"开始：{row['started_at']}")
    if row["finished_at"]:
        lines.append(f"结束：{row['finished_at']}")
    lines.extend(["", f"Prompt：{row['prompt']}"])
    if row["result"]:
        lines.extend(["", _short(row["result"], 2200)])
    return "\n".join(lines)


def format_status(sender_id: str) -> str:
    project_name, project_path = get_active_project(sender_id)
    init_db()
    with _db_lock, _connect() as conn:
        counts = {
            row["status"]: row["n"]
            for row in conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
        }
    recent = list_recent_jobs(sender_id, limit=5)
    lines = [
        "Gateway online",
        f"Worker：`{'running' if is_worker_running() else 'stopped'}`",
        f"当前项目：`{project_name}`",
        f"路径：`{_display_path(project_path)}`",
        f"任务统计：{counts or '{}'}",
    ]
    if recent:
        lines.extend(["", "最近任务："])
        lines.extend(format_job_line(row) for row in recent)
    return "\n".join(lines)


def format_projects(sender_id: str) -> str:
    active, _ = get_active_project(sender_id)
    lines = ["可用项目："]
    for name, path in PROJECTS.items():
        mark = "*" if name == active else " "
        lines.append(f"{mark} `{name}` - `{_display_path(path)}`")
    lines.append("")
    lines.append("使用 `!project <name>` 切换。")
    return "\n".join(lines)


def format_sessions(sender_id: str) -> str:
    project_name, _ = get_active_project(sender_id)
    active = get_active_session(sender_id, project_name)
    sessions = list_sessions(sender_id, project_name, limit=10)
    lines = [f"项目 `{project_name}` 的会话："]
    if not sessions:
        lines.append("暂无会话。使用 `!new-session <name>` 创建。")
        return "\n".join(lines)
    for session in sessions:
        mark = "[active]" if active and active["id"] == session["id"] else "[ ]"
        claude_state = "bound" if session["claude_session_id"] else "new"
        lines.append(
            f"{mark} #{session['id']} `{session['name']}` {session['status']} "
            f"claude={claude_state} updated={session['updated_at']}"
        )
    lines.append("")
    lines.append("使用 `!session <id|name>` 切换，`!close-session` 关闭当前会话。")
    return "\n".join(lines)


def format_approval(approval_id: int) -> str:
    approval = get_approval(approval_id)
    if not approval:
        return f"审批 #{approval_id} 不存在。"
    payload = json.loads(approval["payload_json"])
    lines = [
        f"需要审批 #{approval_id}",
        f"动作：`{approval['action']}`",
        f"项目：`{approval['project_name']}`",
        f"状态：`{approval['status']}`",
        "",
    ]
    if approval["action"] == "custom_test":
        lines.append(f"command：`{' '.join(payload.get('command', []))}`")
    else:
        lines.append(json.dumps(payload, ensure_ascii=False, indent=2))
    lines.extend(["", f"批准：`!approve {approval_id}`", f"拒绝：`!reject {approval_id}`"])
    return "\n".join(lines)


def format_dashboard(sender_id: str) -> str:
    project_name, project_path = get_active_project(sender_id)
    session = get_active_session(sender_id, project_name)
    recent_jobs = list_recent_jobs(sender_id, limit=12)
    active_jobs = [row for row in recent_jobs if row["status"] in {"created", "queued", "running", "cancelling"}]
    failed_jobs = [row for row in recent_jobs if is_unresolved_failed_job(row)]
    latest_completed = next((row for row in recent_jobs if row["status"] in {"succeeded", "failed", "cancelled"}), None)
    latest_test = next((row for row in recent_jobs if row["job_type"] == "test"), None)
    approvals = list_pending_approvals(sender_id, limit=5)
    worktree_ok, worktree_detail, dirty_count = git_worktree_summary(project_path)

    recommendations: list[str] = []
    if approvals:
        recommendations.append("处理审批：`!approvals`")
    if active_jobs:
        recommendations.append(f"查看任务：`!status {active_jobs[0]['id']}`")
    if failed_jobs:
        recommendations.append(f"重试失败：`!retry {failed_jobs[0]['id']}`")
    if dirty_count:
        recommendations.append("查看改动：`!diff`")
        recommendations.append("验证改动：`!test`")
    if not recommendations:
        recommendations.append("直接发送下一步任务，或用 `!plan <目标>` 快速规划")

    lines = [
        "Mobile Coding Dashboard",
        f"项目：`{project_name}`",
        f"分支：`{git_current_branch(project_path)}`",
        f"会话：`{session['name']}` #{session['id']}" if session else "会话：无",
        f"Worker：`{'running' if is_worker_running() else 'stopped'}` / Watchdog：`{'running' if is_watchdog_running() else 'stopped'}`",
        f"工作区：`{worktree_detail}`" if worktree_ok else f"工作区：`{worktree_detail}`",
    ]
    lines.extend(["", "活动任务："])
    lines.extend(format_job_line(row) for row in active_jobs) if active_jobs else lines.append("无")
    lines.extend(["", "最近完成："])
    lines.append(format_job_line(latest_completed) if latest_completed else "无")
    lines.extend(["", "最近失败："])
    lines.extend(format_job_line(row) for row in failed_jobs[:3]) if failed_jobs else lines.append("无")
    lines.extend(["", "最近测试："])
    lines.append(format_job_line(latest_test) if latest_test else "无")
    lines.extend(["", "待审批："])
    if approvals:
        for approval in approvals:
            lines.append(f"#{approval['id']} `{approval['action']}` {approval['created_at']}")
    else:
        lines.append("无")
    lines.extend(["", "建议下一步："])
    lines.extend(recommendations[:4])
    lines.extend(["", "快捷命令：`!doctor` `!diff` `!test` `!retry <id>` `!sessions`"])
    return "\n".join(lines)


def _status_mark(ok: bool) -> str:
    return "[ok]" if ok else "[warn]"


def format_doctor(sender_id: str) -> str:
    project_name, _ = get_active_project(sender_id)
    lines = [f"Gateway Doctor - `{project_name}`", ""]

    worker_ok = is_worker_running()
    lines.append(f"{_status_mark(worker_ok)} Worker：{'running' if worker_ok else 'stopped'}")

    watchdog_ok = is_watchdog_running()
    lines.append(f"{_status_mark(watchdog_ok)} Watchdog：{'running' if watchdog_ok else 'stopped'}")

    db_ok = False
    db_detail = _display_path(str(DB_PATH))
    try:
        init_db()
        with _db_lock, _connect() as conn:
            conn.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception as e:
        db_detail = f"{db_detail} - {_compact_text(e, 100)}"
    lines.append(f"{_status_mark(db_ok)} SQLite：{db_detail}")

    lark_ok, lark_detail = lark_event_bus_health()
    lines.append(f"{_status_mark(lark_ok)} 飞书事件：{lark_detail}")

    claude_ok, claude_detail = claude_cli_health()
    lines.append(f"{_status_mark(claude_ok)} Claude Code：{claude_detail}")
    mcp_detail = f"显式透传 {len(CLAUDE_MCP_CONFIGS)} 个配置" if CLAUDE_MCP_CONFIGS else "使用 Claude Code 默认配置"
    tools_detail = "、".join(CLAUDE_ALLOWED_TOOLS) if CLAUDE_ALLOWED_TOOLS else "未显式允许额外工具"
    lines.append(f"Claude MCP：{mcp_detail}")
    lines.append(f"Claude 工具权限：{tools_detail}")

    lines.append(f"{_status_mark(bool(ALLOWED_SENDERS))} 发送者白名单：{'已配置' if ALLOWED_SENDERS else '未配置，当前允许所有发送者'}")

    missing_projects = [
        f"{name}={_display_path(path)}"
        for name, path in PROJECTS.items()
        if not Path(path).exists()
    ]
    if missing_projects:
        lines.append(f"[warn] 项目白名单：缺失 {', '.join(missing_projects)}")
    else:
        lines.append(f"[ok] 项目白名单：{', '.join(PROJECTS.keys())}")

    init_db()
    with _db_lock, _connect() as conn:
        active_count = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('created', 'queued', 'running', 'cancelling')"
        ).fetchone()["n"]
        failed_count = conn.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE status = 'failed'"
        ).fetchone()["n"]
        pending_approvals = conn.execute(
            "SELECT COUNT(*) AS n FROM approvals WHERE status = 'pending'"
        ).fetchone()["n"]
    lines.append(f"[ok] 状态库：active_jobs={active_count} failed_jobs={failed_count} pending_approvals={pending_approvals}")

    if all(line.startswith("[ok]") for line in lines if line.startswith("[")):
        lines.extend(["", "结论：网关健康，可以继续手机远程开发。"])
    else:
        lines.extend(["", "结论：存在警告。watchdog 会尝试自愈事件监听与 worker；如持续异常，请重启 gateway。"])
    return "\n".join(lines)


def format_morning_report(sender_id: str) -> str:
    project_name, _ = get_active_project(sender_id)
    init_db()
    with _db_lock, _connect() as conn:
        jobs = list(
            conn.execute(
                """
                SELECT * FROM jobs
                WHERE sender_id = ?
                ORDER BY id DESC
                LIMIT 12
                """,
                (sender_id,),
            )
        )
        audits = list(
            conn.execute(
                """
                SELECT * FROM audit_logs
                WHERE sender_id = ?
                ORDER BY id DESC
                LIMIT 8
                """,
                (sender_id,),
            )
        )
    lines = [f"晨间远程开发报告 - `{project_name}`", ""]
    lines.append("最近任务：")
    if jobs:
        lines.extend(format_job_line(row) for row in jobs)
    else:
        lines.append("无")
    lines.extend(["", "最近审计："])
    if audits:
        for row in audits:
            lines.append(f"{row['ts']} `{row['action']}` {_compact_text(row['detail'], 120)}".strip())
    else:
        lines.append("无")
    lines.extend(["", "建议明早手机验收：`!dashboard`、`!diff`、`!test`、`!sessions`。"])
    return "\n".join(lines)


def format_help() -> str:
    return "\n".join([
        "交互规则：",
        "直接发送自然语言需求 -> 交给 Claude Code",
        "`/xxx` -> 原样交给 Claude Code（例如 `/plan`、`/insights`）",
        "`!xxx` -> 网关控制命令",
        "",
        "常用网关命令：",
        "`!dashboard` 手机工作台",
        "`!status [id]` 查看网关或任务状态",
        "`!logs <id>` 查看任务日志尾部",
        "`!cancel [id]` 取消任务",
        "`!retry <id>` 重试失败或已取消任务",
        "`!test [command]` 运行测试；自定义命令需审批",
        "`!doctor` 健康检查与自愈状态",
        "`!sessions` 查看会话",
        "`!new-session <name>` 创建并切换会话",
        "`!session <id|name>` 切换会话",
        "`!close-session` 关闭当前会话",
        "`!diff` 查看 git diff 摘要",
        "`!projects` / `!project <name>` 查看或切换项目白名单",
        "`!approve <id>` / `!reject <id>` 处理审批",
        "",
        "可选：`!plan <目标>` 是网关快速只读规划；Claude Code 原生 `/plan` 请直接发送 `/plan`。",
    ])


def enqueue_prompt(
    sender_id: str,
    message_id: str,
    prompt: str,
    job_type: str = "claude",
    command: list[str] | None = None,
) -> tuple[int, str]:
    project_name, project_path = get_active_project(sender_id)
    session = get_active_session(sender_id, project_name) if job_type == "claude" else None
    job_id = create_job(
        sender_id,
        message_id,
        prompt,
        project_name,
        project_path,
        job_type=job_type,
        command=command,
        session_id=int(session["id"]) if session else None,
        status="created",
    )
    append_job_event(job_id, "info", "created from Feishu message")
    log_audit(sender_id, "job.create", project_name, "job", job_id, f"{job_type}: {prompt[:120]}")
    worker_note = "" if is_worker_running() else "\n\n注意：worker 当前未运行，任务会保持 queued。"
    session_note = f"\n会话：`{session['name']}` #{session['id']}" if session else ""
    return job_id, (
        f"已创建任务 #{job_id}。\n"
        f"项目：`{project_name}`\n"
        f"类型：`{job_type}`\n"
        f"状态：`queued`{session_note}\n\n"
        f"发送 `!status {job_id}` 查看进度，`!cancel {job_id}` 取消。"
        f"{worker_note}"
    )


def send_enqueued_reply(
    message_id: str,
    job_id: int,
    text: str,
    *,
    idempotency_key: str,
    use_markdown: bool = True,
) -> bool:
    try:
        return send_reply(message_id, text, use_markdown=use_markdown, idempotency_key=idempotency_key)
    finally:
        release_job(job_id)


def approve_request(sender_id: str, message_id: str, approval_id: int) -> tuple[int | None, str]:
    approval = get_approval(approval_id)
    if not approval:
        return None, f"审批 #{approval_id} 不存在。"
    if approval["sender_id"] != sender_id:
        return None, f"审批 #{approval_id} 不属于当前用户。"
    if approval["status"] != "pending":
        return None, f"审批 #{approval_id} 已处理，状态：{approval['status']}。"

    payload = json.loads(approval["payload_json"])
    project_name = approval["project_name"]
    project_path = PROJECTS.get(project_name)
    if not project_path:
        update_approval(approval_id, "rejected", "project no longer exists")
        return None, f"审批 #{approval_id} 的项目 `{project_name}` 不存在，已拒绝。"

    action = approval["action"]
    if action == "custom_test":
        job_id = create_job(
            sender_id,
            message_id,
            f"custom test: {' '.join(payload.get('command', []))}",
            project_name,
            project_path,
            job_type="test",
            command=payload.get("command", []),
            approval_id=approval_id,
            status="created",
        )
    else:
        update_approval(approval_id, "rejected", "unsupported approval action")
        return None, f"审批 #{approval_id} 的动作 `{action}` 已不属于网关核心能力，请直接发送自然语言需求，让 Claude Code 按项目原生流程处理。"

    update_approval(approval_id, "approved", f"created job #{job_id}")
    append_job_event(job_id, "info", f"created from approval #{approval_id}")
    log_audit(sender_id, "approval.approve", project_name, "approval", approval_id, f"job #{job_id}")
    return job_id, f"已批准审批 #{approval_id}，创建任务 #{job_id}。\n发送 `!status {job_id}` 查看进度。"


def reject_request(sender_id: str, approval_id: int) -> str:
    approval = get_approval(approval_id)
    if not approval:
        return f"审批 #{approval_id} 不存在。"
    if approval["sender_id"] != sender_id:
        return f"审批 #{approval_id} 不属于当前用户。"
    if approval["status"] != "pending":
        return f"审批 #{approval_id} 已处理，状态：{approval['status']}。"
    update_approval(approval_id, "rejected", "rejected by user")
    log_audit(sender_id, "approval.reject", approval["project_name"], "approval", approval_id)
    return f"已拒绝审批 #{approval_id}。"


def handle_command(sender_id: str, message_id: str, text: str) -> bool:
    stripped = text.strip()
    if not stripped.startswith(GATEWAY_PREFIXES):
        return False

    parts = stripped[1:].split(maxsplit=1)
    command = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    display_command = f"{GATEWAY_PREFIX}{command}"

    if command in {"help", "h"}:
        send_reply(message_id, format_help(), idempotency_key=f"cmd-help-{message_id}")
        return True

    if command == "doctor":
        send_reply(message_id, format_doctor(sender_id), idempotency_key=f"cmd-doctor-{message_id}")
        return True

    if command in {"dashboard", "dash"}:
        send_reply(message_id, format_dashboard(sender_id), idempotency_key=f"cmd-dashboard-{message_id}")
        return True

    if command == "status":
        job_id = _parse_job_id(arg)
        text_out = format_job_detail(job_id) if job_id is not None else format_status(sender_id)
        send_reply(message_id, text_out, idempotency_key=f"cmd-status-{message_id}")
        return True

    if command == "projects":
        send_reply(message_id, format_projects(sender_id), idempotency_key=f"cmd-projects-{message_id}")
        return True

    if command == "project":
        if not arg:
            send_reply(message_id, format_projects(sender_id), idempotency_key=f"cmd-project-{message_id}")
            return True
        if not set_active_project(sender_id, arg):
            send_reply(
                message_id,
                f"未知项目 `{arg}`。\n\n{format_projects(sender_id)}",
                idempotency_key=f"cmd-project-miss-{message_id}",
            )
            return True
        send_reply(
            message_id,
            f"已切换到项目 `{arg}`。\n路径：`{_display_path(PROJECTS[arg])}`",
            idempotency_key=f"cmd-project-set-{message_id}",
        )
        return True

    if command == "sessions":
        send_reply(message_id, format_sessions(sender_id), idempotency_key=f"cmd-sessions-{message_id}")
        return True

    if command == "new-session":
        if not arg:
            send_reply(message_id, "请指定会话名，例如：`!new-session fix-login`。", idempotency_key=f"cmd-new-session-help-{message_id}")
            return True
        project_name, _ = get_active_project(sender_id)
        session_id = create_session(sender_id, project_name, arg)
        send_reply(
            message_id,
            f"已创建并切换到会话 #{session_id} `{arg}`。\n后续 Claude 任务会携带这个会话的滚动摘要。",
            use_markdown=False,
            idempotency_key=f"cmd-new-session-{message_id}",
        )
        return True

    if command == "session":
        project_name, _ = get_active_project(sender_id)
        if not arg:
            send_reply(message_id, format_sessions(sender_id), idempotency_key=f"cmd-session-list-{message_id}")
            return True
        session = find_session(sender_id, project_name, arg)
        if not session:
            send_reply(message_id, f"没有找到会话 `{arg}`。\n\n{format_sessions(sender_id)}", idempotency_key=f"cmd-session-miss-{message_id}")
            return True
        set_active_session(sender_id, int(session["id"]))
        send_reply(message_id, f"已切换到会话 #{session['id']} `{session['name']}`。", idempotency_key=f"cmd-session-set-{message_id}")
        return True

    if command == "close-session":
        session = close_active_session(sender_id)
        if not session:
            send_reply(message_id, "当前没有活动会话。", idempotency_key=f"cmd-close-session-none-{message_id}")
        else:
            send_reply(message_id, f"已关闭会话 #{session['id']} `{session['name']}`。", idempotency_key=f"cmd-close-session-{message_id}")
        return True

    if command in {"run", "new"}:
        if not arg:
            send_reply(message_id, "直接发送任务内容即可交给 Claude Code，例如：`修复登录超时问题`。")
            return True
        job_id, reply_text = enqueue_prompt(sender_id, message_id, arg)
        send_enqueued_reply(message_id, job_id, reply_text, idempotency_key=f"job-create-{message_id}")
        return True

    if command == "plan":
        if not arg:
            send_reply(message_id, "请在命令后写快速规划目标，例如：`!plan 重构认证模块`。Claude Code 原生 `/plan` 请直接发送 `/plan`。")
            return True
        job_id, reply_text = enqueue_prompt(sender_id, message_id, arg, job_type="plan")
        send_enqueued_reply(
            message_id,
            job_id,
            reply_text,
            idempotency_key=f"job-plan-{message_id}",
        )
        return True

    if command == "diff":
        project_name, project_path = get_active_project(sender_id)
        log_audit(sender_id, "git.diff", project_name, detail="readonly")
        send_reply(message_id, git_diff_summary(project_path), idempotency_key=f"cmd-diff-{message_id}")
        return True

    if command == "test":
        project_name, project_path = get_active_project(sender_id)
        if arg:
            custom_command = parse_command_arg(arg)
            approval_id = create_approval(
                sender_id,
                message_id,
                project_name,
                "custom_test",
                {"command": custom_command},
            )
            send_reply(message_id, format_approval(approval_id), idempotency_key=f"approval-test-{message_id}")
            return True
        command_args = detect_test_command(project_path)
        if not command_args:
            send_reply(message_id, "未能自动识别测试命令。可使用 `!test <command>` 发起自定义测试审批。", idempotency_key=f"cmd-test-missing-{message_id}")
            return True
        job_id, reply_text = enqueue_prompt(
            sender_id,
            message_id,
            f"run tests: {' '.join(command_args)}",
            job_type="test",
            command=command_args,
        )
        send_enqueued_reply(
            message_id,
            job_id,
            reply_text,
            idempotency_key=f"job-test-{message_id}",
        )
        return True

    if command == "approvals":
        approvals = list_pending_approvals(sender_id)
        if not approvals:
            send_reply(message_id, "当前没有待审批项。", idempotency_key=f"cmd-approvals-empty-{message_id}")
        else:
            send_reply(
                message_id,
                "\n\n".join(format_approval(int(row["id"])) for row in approvals),
                idempotency_key=f"cmd-approvals-{message_id}",
        )
        return True

    if command == "approve":
        approval_id = _parse_job_id(arg)
        if approval_id is None:
            send_reply(message_id, "请指定审批 id，例如：`!approve 3`。", idempotency_key=f"cmd-approve-help-{message_id}")
            return True
        job_id, reply_text = approve_request(sender_id, message_id, approval_id)
        if job_id is None:
            send_reply(message_id, reply_text, idempotency_key=f"cmd-approve-{message_id}")
        else:
            send_enqueued_reply(message_id, job_id, reply_text, idempotency_key=f"cmd-approve-{message_id}")
        return True

    if command == "reject":
        approval_id = _parse_job_id(arg)
        if approval_id is None:
            send_reply(message_id, "请指定审批 id，例如：`!reject 3`。", idempotency_key=f"cmd-reject-help-{message_id}")
            return True
        send_reply(message_id, reject_request(sender_id, approval_id), idempotency_key=f"cmd-reject-{message_id}")
        return True

    if command == "morning":
        send_reply(message_id, format_morning_report(sender_id), idempotency_key=f"cmd-morning-{message_id}")
        return True

    if command == "cancel":
        job_id = _parse_job_id(arg) if arg else latest_active_job_id(sender_id)
        if job_id is None:
            send_reply(message_id, "没有可取消的运行中或排队任务。", idempotency_key=f"cmd-cancel-none-{message_id}")
            return True
        send_reply(message_id, cancel_job(job_id, sender_id), idempotency_key=f"cmd-cancel-{message_id}")
        return True

    if command == "retry":
        job_id = _parse_job_id(arg)
        if job_id is None:
            send_reply(message_id, "请指定任务 id，例如：`!retry 42`。", idempotency_key=f"cmd-retry-help-{message_id}")
            return True
        new_job_id, reply_text = retry_job(sender_id, message_id, job_id)
        if new_job_id is None:
            send_reply(message_id, reply_text, idempotency_key=f"cmd-retry-{message_id}")
        else:
            send_enqueued_reply(message_id, new_job_id, reply_text, idempotency_key=f"cmd-retry-{message_id}")
        return True

    if command == "logs":
        job_id = _parse_job_id(arg)
        if job_id is None:
            send_reply(message_id, "请指定任务 id，例如：`!logs 42`。", idempotency_key=f"cmd-logs-help-{message_id}")
            return True
        send_reply(
            message_id,
            f"任务 #{job_id} 日志尾部：\n```\n{read_log_tail(job_id)}\n```",
            idempotency_key=f"cmd-logs-{message_id}",
        )
        return True

    send_reply(
        message_id,
        f"未知网关命令 `{display_command}`。\n\n普通需求请直接发送；Claude Code 原生命令请用 `/...`。\n\n{format_help()}",
        idempotency_key=f"cmd-unknown-{message_id}",
    )
    return True


def handle_event(raw_line: bytes | str) -> None:
    line = _decode_bytes(raw_line).strip()
    log.info("EVENT raw_bytes_len=%d decoded=%s", len(line), line[:300])
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        print(f"[warn] invalid json: {line[:200]}", file=sys.stderr)
        return

    event_id = event.get("event_id", "") or event.get("message_id", "")
    message_id = event.get("message_id", "")
    chat_type = event.get("chat_type", "")
    sender_id = event.get("sender_id", "")
    content = event.get("content", "")
    message_type = event.get("message_type", "")

    if not mark_event_seen(event_id):
        return

    if message_type == "interactive":
        return
    if chat_type != "p2p":
        return
    if ALLOWED_SENDERS and sender_id not in ALLOWED_SENDERS:
        send_reply(message_id, "未授权", use_markdown=False)
        return

    text = extract_text_content(content)
    if not text.strip():
        return

    print(f"[info] received: {text[:100]}", file=sys.stderr)
    add_reaction(message_id, "OK")

    if handle_command(sender_id, message_id, text):
        return

    job_id, reply_text = enqueue_prompt(sender_id, message_id, text)
    send_enqueued_reply(message_id, job_id, reply_text, idempotency_key=f"job-create-{message_id}")


# ── 主循环 ────────────────────────────────────────────

def start_lark_consumer() -> subprocess.Popen:
    proc = subprocess.Popen(
        LARK_CLI + ["event", "consume", EVENT_KEY, "--as", "bot"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    ready = False
    assert proc.stderr is not None
    for raw_line in proc.stderr:
        line = _decode_bytes(raw_line).strip()
        print(f"[lark-cli] {line}", file=sys.stderr)
        if f"ready event_key={EVENT_KEY}" in line:
            ready = True
            break
        if "Error:" in line:
            _terminate_lark_consumer(proc)
            raise RuntimeError(f"lark-cli failed: {line}")
        if proc.poll() is not None:
            break

    if not ready:
        _terminate_lark_consumer(proc)
        raise RuntimeError("never received ready marker")

    return proc


def drain_consumer_stderr(proc: subprocess.Popen) -> None:
    if proc.stderr is None:
        return
    for raw_line in proc.stderr:
        print(f"[lark-cli] {_decode_bytes(raw_line).strip()}", file=sys.stderr)


def main() -> None:
    global _current_consumer_proc
    init_db(recover_running=True)
    start_worker()
    start_watchdog()

    print("lark-coding-gateway starting...", file=sys.stderr)
    print(f"  lark_cli:    {' '.join(LARK_CLI)}", file=sys.stderr)
    print(f"  claude_cli:  {' '.join(CLAUDE_CLI)}", file=sys.stderr)
    print(f"  projects:    {', '.join(PROJECTS.keys())}", file=sys.stderr)
    print(f"  max_turns:   {MAX_TURNS}", file=sys.stderr)
    print(f"  timeout:     {TIMEOUT}s", file=sys.stderr)
    print(f"  allowed:     {ALLOWED_SENDERS or '(any)'}", file=sys.stderr)

    def shutdown(signum, frame):
        _shutdown_requested.set()
        print("\n[info] shutting down...", file=sys.stderr)
        stop_watchdog()
        stop_worker()
        with _consumer_lock:
            proc = _current_consumer_proc
        _terminate_lark_consumer(proc)
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    while not _shutdown_requested.is_set():
        try:
            proc = start_lark_consumer()
        except Exception as e:
            print(f"[error] lark consumer startup failed: {e}", file=sys.stderr)
            log.exception("lark consumer startup failed")
            stop_watchdog()
            stop_worker()
            sys.exit(1)
            return

        with _consumer_lock:
            _current_consumer_proc = proc
        _consumer_restart.clear()
        print("[info] gateway ready - waiting for messages...", file=sys.stderr)
        threading.Thread(target=drain_consumer_stderr, args=(proc,), daemon=True).start()

        if proc.stdout is not None:
            for raw_line in proc.stdout:
                if _shutdown_requested.is_set() or _consumer_restart.is_set():
                    break
                if raw_line.strip():
                    handle_event(raw_line)

        exit_code: int | None = None
        try:
            wait_result = proc.wait(timeout=2)
            exit_code = wait_result if isinstance(wait_result, int) else None
        except subprocess.TimeoutExpired:
            _terminate_lark_consumer(proc)
        if exit_code is None and isinstance(getattr(proc, "returncode", None), int):
            exit_code = proc.returncode
        with _consumer_lock:
            if _current_consumer_proc is proc:
                _current_consumer_proc = None
        if _shutdown_requested.is_set():
            break
        if not _consumer_restart.is_set() and exit_code == 0:
            break
        reason = "watchdog requested restart" if _consumer_restart.is_set() else f"consumer exited rc={exit_code}"
        print(f"[warn] lark consumer stopped: {reason}; restarting...", file=sys.stderr)
        log.warning("lark consumer stopped: %s", reason)
        _consumer_restart.clear()
        time.sleep(1)

    stop_watchdog()
    stop_worker()
    print("[info] lark-cli exited", file=sys.stderr)


if __name__ == "__main__":
    main()
