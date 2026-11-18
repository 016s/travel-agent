"""会话存储层:SQLite 保存会话、消息和当前行程。单用户,无登录。
其他模块只通过 ConversationStore 访问数据库。"""

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

TITLE_MAX = 20
DEFAULT_TITLE = "新行程"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    itinerary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
"""


@dataclass
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str
    messages: list[dict] = field(default_factory=list)
    itinerary: dict | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _title_from(messages: list[dict]) -> str | None:
    for m in messages:
        if m["role"] == "user" and m["content"].strip():
            return m["content"].strip()[:TITLE_MAX]
    return None


class ConversationStore:
    def __init__(self, path: str | Path):
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        with self._session() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """一次操作一个独立连接:请求可能落在不同线程,SQLite 连接不能跨线程共享。
        正常退出时提交,抛异常时回滚,无论如何都会关闭连接。"""
        conn = sqlite3.connect(self._path)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn
        finally:
            conn.close()

    def create(self) -> Conversation:
        conv = Conversation(
            id=uuid.uuid4().hex, title=DEFAULT_TITLE, created_at=_now(), updated_at=_now()
        )
        with self._session() as conn:
            conn.execute(
                "INSERT INTO conversations (id, title, itinerary, created_at, updated_at)"
                " VALUES (?, ?, NULL, ?, ?)",
                (conv.id, conv.title, conv.created_at, conv.updated_at),
            )
        return conv

    def get(self, conv_id: str) -> Conversation | None:
        with self._session() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
            if row is None:
                return None
            msgs = conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
                (conv_id,),
            ).fetchall()
        return Conversation(
            id=row["id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            messages=[{"role": m["role"], "content": m["content"]} for m in msgs],
            itinerary=json.loads(row["itinerary"]) if row["itinerary"] else None,
        )

    def save(self, conv_id: str, messages: list[dict], itinerary: dict | None) -> bool:
        """整体替换会话的消息和当前行程;会话不存在时返回 False。"""
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE conversations SET itinerary = ?, updated_at = ?,"
                " title = COALESCE(?, title) WHERE id = ?",
                (
                    json.dumps(itinerary, ensure_ascii=False) if itinerary else None,
                    _now(),
                    _title_from(messages),
                    conv_id,
                ),
            )
            if cur.rowcount == 0:
                return False
            conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
            conn.executemany(
                "INSERT INTO messages (conversation_id, role, content) VALUES (?, ?, ?)",
                [(conv_id, m["role"], m["content"]) for m in messages],
            )
            return True

    def list(self) -> list[Conversation]:
        """按最近更新倒序,只含摘要(不带消息和行程)。"""
        with self._session() as conn:
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM conversations"
                " ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
        return [Conversation(**dict(r)) for r in rows]

    def delete(self, conv_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            return cur.rowcount > 0
