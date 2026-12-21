"""会话存储层:SQLite 保存会话元数据、当前行程、偏好笔记和每轮执行的状态。
其他模块只通过 ConversationStore 访问这些业务表;对话消息和执行状态由 LangGraph checkpointer
存在同一个 SQLite 文件里(见 turns.py)。单用户,无登录。"""

# 类里有个方法就叫 list,会遮住内置的 list:注解延迟求值,写在它后面的方法才能继续用 list[...]
from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

TITLE_MAX = 20
DEFAULT_TITLE = "新行程"
# 一个会话里最多留这么多条"推测"的笔记:推测可能是错的,不能无限堆进系统提示。超出时淘汰最旧的。
# 明说的笔记不设上限也不会被淘汰,只能被用户自己删改,或被同一件事上更新的明说覆盖
MAX_INFERRED_NOTES = 5
# 系统提示里最多列出这么多条"用户删掉过的偏好"(取最近的),免得提示无限变长;
# 更早删掉的仍然拦着,只是不再逐条告诉模型
MAX_DISMISSED_SHOWN = 20

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    itinerary TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS turns (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    error TEXT,
    error_code TEXT,
    failed_node TEXT,
    partial_text TEXT NOT NULL DEFAULT '',
    sync INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turns_conv ON turns(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notes_conv ON notes(conversation_id, id);
-- 用户删掉过的笔记原文:agent 不得再把它记回来
CREATE TABLE IF NOT EXISTS dismissed_notes (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    PRIMARY KEY (conversation_id, text)
);
"""


NoteSource = Literal["stated", "inferred"]
# 没存成的原因:用户删改过这句话 / 这件事上已有明说(推测压不过它)/ 会话已经不存在
NoteRefusal = Literal["deleted_by_user", "stated_exists", "conversation_missing"]


@dataclass
class Note:
    """偏好笔记的一条(GLOSSARY)。topic 是这条笔记说的"哪一件事",同一 topic 的新旧笔记互相覆盖。"""

    id: int
    topic: str
    text: str
    source: NoteSource  # stated=明说,inferred=推测


@dataclass
class AddNoteResult:
    note: Note | None = None
    reason: NoteRefusal | None = None  # 没存成的原因;存成了是 None


@dataclass
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str
    itinerary: dict | None = None
    notes: list[Note] = field(default_factory=list)


TurnStatus = Literal["running", "failed", "done"]


@dataclass
class Turn:
    """一轮执行的状态(消息轮、同步轮都是)。id 同时也是 checkpointer 里的 turn_id 标记。"""

    id: str
    conversation_id: str
    status: TurnStatus
    error: str | None = None
    error_code: str | None = None
    failed_node: str | None = None
    partial_text: str = ""
    sync: bool = False  # 这一轮是点「同步」触发的,不是用户发消息
    created_at: str = ""
    updated_at: str = ""


def _turn_from_row(row: sqlite3.Row) -> Turn:
    data = dict(row)
    data["sync"] = bool(data.get("sync"))
    return Turn(**data)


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
            # 后加的列:老数据库里没有,补上(新数据库也走这里)
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(conversations)")}
            if "agent_itinerary" not in columns:
                conn.execute("ALTER TABLE conversations ADD COLUMN agent_itinerary TEXT")
            # 公开部署时会话记在某个浏览器名下(见 guard.py);旧会话和本机使用时是空串
            if "owner" not in columns:
                conn.execute("ALTER TABLE conversations ADD COLUMN owner TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conversations_owner ON conversations(owner)")
            # 后加的列:同步轮次标记(老数据库里没有,补上)
            turn_columns = {r["name"] for r in conn.execute("PRAGMA table_info(turns)")}
            if "sync" not in turn_columns:
                conn.execute("ALTER TABLE turns ADD COLUMN sync INTEGER NOT NULL DEFAULT 0")
        # checkpoint 写入和业务读写共用一个文件:WAL 让读写可以并发(设置是持久的,写一次就行)
        if self._path != ":memory:":
            with self._session() as conn:
                conn.execute("PRAGMA journal_mode=WAL")

    @property
    def path(self) -> str:
        return self._path

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """一次操作一个独立连接:请求可能落在不同线程,SQLite 连接不能跨线程共享。
        正常退出时提交,抛异常时回滚,无论如何都会关闭连接。"""
        conn = sqlite3.connect(self._path, timeout=5.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn
        finally:
            conn.close()

    def create(self, owner: str = "") -> Conversation:
        """新建会话。owner:公开部署时是浏览器的 id,会话只有它能看到;本机使用时不填。"""
        conv = Conversation(
            id=uuid.uuid4().hex, title=DEFAULT_TITLE, created_at=_now(), updated_at=_now()
        )
        with self._session() as conn:
            conn.execute(
                "INSERT INTO conversations (id, title, itinerary, created_at, updated_at, owner)"
                " VALUES (?, ?, NULL, ?, ?, ?)",
                (conv.id, conv.title, conv.created_at, conv.updated_at, owner),
            )
        return conv

    def owner_of(self, conv_id: str) -> str | None:
        """会话属于谁;会话不存在返回 None(本机使用时创建的会话是空串)。"""
        with self._session() as conn:
            row = conn.execute("SELECT owner FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        return None if row is None else row["owner"]

    def get(self, conv_id: str) -> Conversation | None:
        """会话元数据、当前行程和笔记(消息从 checkpointer 读,见 main.get_conversation)。"""
        with self._session() as conn:
            row = conn.execute("SELECT * FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        if row is None:
            return None
        return Conversation(
            id=row["id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            itinerary=json.loads(row["itinerary"]) if row["itinerary"] else None,
            notes=self.list_notes(conv_id),
        )

    def touch(self, conv_id: str, title_from: str | None = None) -> bool:
        """一轮开始/结束时更新会话的活跃时间;标题还是默认值时用第一条用户消息填上。"""
        title = None
        if title_from and title_from.strip():
            title = title_from.strip()[:TITLE_MAX]
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE conversations SET updated_at = ?,"
                " title = CASE WHEN title = ? AND ? IS NOT NULL THEN ? ELSE title END"
                " WHERE id = ?",
                (_now(), DEFAULT_TITLE, title, title, conv_id),
            )
            return cur.rowcount > 0

    def save_itinerary(self, conv_id: str, itinerary: dict) -> bool:
        """只保存当前行程(同步用):不动标题。会话不存在时返回 False。
        落库不等于助手知道了:"助手知道的行程"要等模型成功回复后才更新(mark_informed)。"""
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE conversations SET agent_itinerary = COALESCE(agent_itinerary, itinerary),"
                " itinerary = ?, updated_at = ? WHERE id = ?",
                (json.dumps(itinerary, ensure_ascii=False), _now(), conv_id),
            )
            return cur.rowcount > 0

    def agent_itinerary(self, conv_id: str) -> dict | None:
        """助手最近一次确实知道的行程:对比用户改动的基准。没记过(老数据)时用当前行程。"""
        with self._session() as conn:
            row = conn.execute(
                "SELECT COALESCE(agent_itinerary, itinerary) AS known FROM conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
        return json.loads(row["known"]) if row and row["known"] else None

    def mark_informed(self, conv_id: str, itinerary: dict | None) -> None:
        """模型成功回复之后调用:助手现在知道的就是这份行程。模型失败时不调用,
        这样用户的改动下次还会被当成"没告诉过助手"。"""
        with self._session() as conn:
            conn.execute(
                "UPDATE conversations SET agent_itinerary = ? WHERE id = ?",
                (json.dumps(itinerary, ensure_ascii=False) if itinerary else None, conv_id),
            )

    def list(self, owner: str | None = None) -> list[Conversation]:
        """按最近更新倒序,只含摘要(不带消息和行程)。owner 给了就只列这个浏览器的,不给就全列。"""
        where, args = ("WHERE owner = ?", (owner,)) if owner is not None else ("", ())
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT id, title, created_at, updated_at FROM conversations {where}"
                " ORDER BY updated_at DESC, rowid DESC",
                args,
            ).fetchall()
        return [Conversation(**dict(r)) for r in rows]

    def delete(self, conv_id: str) -> bool:
        with self._session() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            return cur.rowcount > 0

    # ---------- 轮次状态 ----------

    def create_turn(self, conv_id: str, *, sync: bool = False) -> Turn:
        now = _now()
        turn = Turn(
            id=uuid.uuid4().hex, conversation_id=conv_id, status="running", sync=sync,
            created_at=now, updated_at=now,
        )
        with self._session() as conn:
            conn.execute(
                "INSERT INTO turns (id, conversation_id, status, sync, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (turn.id, conv_id, turn.status, int(sync), now, now),
            )
        return turn

    def get_turn(self, turn_id: str) -> Turn | None:
        with self._session() as conn:
            row = conn.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
        return _turn_from_row(row) if row else None

    def latest_turn(self, conv_id: str) -> Turn | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM turns WHERE conversation_id = ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (conv_id,),
            ).fetchone()
        return _turn_from_row(row) if row else None

    def list_turns(self, conv_id: str) -> list[Turn]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM turns WHERE conversation_id = ? ORDER BY created_at, rowid",
                (conv_id,),
            ).fetchall()
        return [_turn_from_row(r) for r in rows]

    def list_running_turns(self) -> list[Turn]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM turns WHERE status = 'running' ORDER BY created_at, rowid"
            ).fetchall()
        return [_turn_from_row(r) for r in rows]

    def update_turn(
        self,
        turn_id: str,
        *,
        status: TurnStatus | None = None,
        error: str | None = None,
        error_code: str | None = None,
        failed_node: str | None = None,
        partial_text: str | None = None,
    ) -> bool:
        sets, args = ["updated_at = ?"], [_now()]
        if status is not None:
            sets.append("status = ?"); args.append(status)
        if error is not None:
            sets.append("error = ?"); args.append(error)
        if error_code is not None:
            sets.append("error_code = ?"); args.append(error_code)
        if failed_node is not None:
            sets.append("failed_node = ?"); args.append(failed_node)
        if partial_text is not None:
            sets.append("partial_text = ?"); args.append(partial_text)
        args.append(turn_id)
        with self._session() as conn:
            cur = conn.execute(f"UPDATE turns SET {', '.join(sets)} WHERE id = ?", args)
            return cur.rowcount > 0

    def clear_turn_error(self, turn_id: str) -> bool:
        """手动重新生成时把失败态改回 running,清掉上一次的错误信息。"""
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE turns SET status = 'running', error = NULL, error_code = NULL,"
                " failed_node = NULL, partial_text = '', updated_at = ? WHERE id = ?",
                (_now(), turn_id),
            )
            return cur.rowcount > 0

    def add_note(
        self, conv_id: str, *, text: str, topic: str, source: NoteSource
    ) -> AddNoteResult:
        text, topic = text.strip(), topic.strip()
        with self._session() as conn:
            # 回复进行中用户可能删了这个会话:不存,也不抛,免得整轮对话因此报错
            if conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conv_id,)).fetchone() is None:
                return AddNoteResult(reason="conversation_missing")
            dismissed = conn.execute(
                "SELECT 1 FROM dismissed_notes WHERE conversation_id = ? AND text = ?",
                (conv_id, text),
            ).fetchone()
            if dismissed:
                return AddNoteResult(reason="deleted_by_user")
            if source == "inferred":
                # 推测永远不压过明说
                stated = conn.execute(
                    "SELECT 1 FROM notes WHERE conversation_id = ? AND topic = ? AND source = 'stated'",
                    (conv_id, topic),
                ).fetchone()
                if stated:
                    return AddNoteResult(reason="stated_exists")
            # 同一件事上的旧笔记被新的覆盖:明说盖过明说和推测;走到这里的推测说明没有明说,盖的是更早的推测
            conn.execute("DELETE FROM notes WHERE conversation_id = ? AND topic = ?", (conv_id, topic))
            cur = conn.execute(
                "INSERT INTO notes (conversation_id, topic, text, source) VALUES (?, ?, ?, ?)",
                (conv_id, topic, text, source),
            )
            if source == "inferred":
                conn.execute(
                    "DELETE FROM notes WHERE conversation_id = ? AND source = 'inferred' AND id NOT IN"
                    " (SELECT id FROM notes WHERE conversation_id = ? AND source = 'inferred'"
                    "  ORDER BY id DESC LIMIT ?)",
                    (conv_id, conv_id, MAX_INFERRED_NOTES),
                )
            return AddNoteResult(note=Note(cur.lastrowid, topic, text, source))

    def update_note(self, conv_id: str, note_id: int, text: str) -> Note | None:
        """用户改一条笔记的内容。改过的内容出自用户,所以推测改过之后就算明说。笔记不存在返回 None。
        被改掉的旧原文和被删掉的一样,agent 之后不能再记回来,免得盖掉用户的修改。"""
        text = text.strip()
        if not text:
            raise ValueError("笔记内容不能为空;要去掉请删除")
        with self._session() as conn:
            old = conn.execute(
                "SELECT text FROM notes WHERE id = ? AND conversation_id = ?", (note_id, conv_id)
            ).fetchone()
            if old is None:
                return None
            conn.execute(
                "UPDATE notes SET text = ?, source = 'stated' WHERE id = ?", (text, note_id)
            )
            if old["text"] != text:
                conn.execute(
                    "INSERT OR IGNORE INTO dismissed_notes (conversation_id, text) VALUES (?, ?)",
                    (conv_id, old["text"]),
                )
            row = conn.execute(
                "SELECT id, topic, text, source FROM notes WHERE id = ?", (note_id,)
            ).fetchone()
        return Note(**dict(row))

    def delete_note(self, conv_id: str, note_id: int) -> bool:
        """用户删一条笔记;同时记下原文,agent 之后不能再把它记回来。"""
        with self._session() as conn:
            row = conn.execute(
                "SELECT text FROM notes WHERE id = ? AND conversation_id = ?", (note_id, conv_id)
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.execute(
                "INSERT OR IGNORE INTO dismissed_notes (conversation_id, text) VALUES (?, ?)",
                (conv_id, row["text"]),
            )
            return True

    def dismissed_texts(self, conv_id: str) -> list[str]:
        """用户删掉或改掉的笔记原文,最近的 MAX_DISMISSED_SHOWN 条,按先后。写进系统提示,让模型别再记。
        更早的仍然会被 add_note 拦住,只是不再列出来。"""
        with self._session() as conn:
            rows = conn.execute(
                "SELECT text FROM dismissed_notes WHERE conversation_id = ?"
                " ORDER BY rowid DESC LIMIT ?",
                (conv_id, MAX_DISMISSED_SHOWN),
            ).fetchall()
        return [r["text"] for r in reversed(rows)]

    def list_notes(self, conv_id: str) -> list[Note]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT id, topic, text, source FROM notes WHERE conversation_id = ?"
                " ORDER BY source = 'inferred', id",  # 明说在前,推测在后
                (conv_id,),
            ).fetchall()
        return [Note(**dict(r)) for r in rows]
