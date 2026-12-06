"""偏好笔记(ADR-0005):agent 的 save_note 工具、笔记写进系统提示的格式。

存储规则(同一件事互相覆盖、明说压过推测、推测有上限、用户删掉的不补回)都在 store.py,
这里只负责把它们接到模型:提供工具、执行工具调用、把清单排进系统提示。
"""

from typing import Any

from pydantic import BaseModel

from .llm.types import ToolSpec
from .store import ConversationStore, Note, NoteSource

SAVE_NOTE_TOOL = ToolSpec(
    name="save_note",
    description=(
        "记下用户在对话里明确说出的、对这趟旅行的具体偏好或限制,例如不吃辣、带着老人、"
        "每天最多两个景点。只记用户亲口说的,不要把你的猜测当成他说的;"
        "不要记行程本身的安排(那是 update_itinerary 的事);笔记里已经有的不要重复记。"
        "调用后照常回复用户,不需要为此多说一轮。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "一句简短的话,用户的原意,如「不吃辣」"},
            "topic": {
                "type": "string",
                "description": (
                    "这条笔记说的是哪一件事,用两三个字,如「口味」「同行人」「节奏」。"
                    "同一件事每次都用同一个 topic:用户改了主意,新的会覆盖旧的"
                ),
            },
        },
        "required": ["text", "topic"],
    },
)

SAVE_INFERENCE_TOOL = ToolSpec(
    name="save_inference",
    description=(
        "用户在面板里改了行程之后,如果这些改动明显透露了他的偏好,记一条简短的「推测」"
        "(例如反复删掉博物馆 → 可能不喜欢博物馆)。这是你猜的,不是用户说的:只在改动确实有信号时才记,"
        "随手改字不用记;一句话,别写成结论。用户明说过的偏好用 save_note,不要用这个。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "一句简短的推测,如「可能不喜欢博物馆」"},
            "topic": {
                "type": "string",
                "description": "这条推测说的是哪一件事,两三个字,如「景点类型」「节奏」。同一件事每次用同一个 topic",
            },
        },
        "required": ["text", "topic"],
    },
)

NOTES_RULE = (
    "用户的偏好笔记在系统提示的「偏好笔记」一节里:规划和回答时要照顾到它们;"
    "标了(推测)的是你或系统猜的,不一定对,与用户明说的内容冲突时以明说为准。"
)


class NoteSaved(BaseModel):
    """模型记下了一条笔记,供前端在对话里显示「已记住:……」。"""

    id: int
    text: str
    topic: str
    source: NoteSource  # 工具只记明说的,所以总是 stated;带上它让前端和 GET 会话里的笔记同形


class NoteBook:
    """一个会话的偏好笔记,agent 通过它读写。没有会话(没保存对话)时不会创建。"""

    def __init__(self, store: ConversationStore, conv_id: str):
        self._store = store
        self._conv_id = conv_id

    def current(self) -> list[Note]:
        return self._store.list_notes(self._conv_id)

    def dismissed(self) -> list[str]:
        return self._store.dismissed_texts(self._conv_id)

    def save_stated(self, args: dict[str, Any]) -> tuple[NoteSaved | None, str]:
        """执行 save_note:返回 (给前端的事件, 回传给模型的文字)。工具只记明说的笔记。"""
        return self._save(args, "stated")

    def save_inferred(self, args: dict[str, Any]) -> tuple[NoteSaved | None, str]:
        """执行 save_inference:记一条推测。推测压不过明说,同一件事上已有明说就不记。"""
        return self._save(args, "inferred")

    def _save(self, args: dict[str, Any], source: NoteSource) -> tuple[NoteSaved | None, str]:
        text, topic = str(args.get("text") or "").strip(), str(args.get("topic") or "").strip()
        if not text or not topic:
            return None, "错误:text 和 topic 都要填。"
        result = self._store.add_note(self._conv_id, text=text, topic=topic, source=source)
        if result.reason == "stated_exists":
            return None, "用户在这件事上已经明说过了,以他说的为准,不用再记推测。"
        if result.reason == "conversation_missing":
            return None, "这个会话已经不存在,笔记没有保存;继续正常回复。"
        if result.note is None:
            # 用户在笔记里删掉或改掉过这句话:不要再记,也不要为此打扰用户
            return None, "用户之前删除或改掉了这条偏好,不要再记它;继续正常回复。"
        note = result.note
        event = NoteSaved(id=note.id, text=note.text, topic=note.topic, source=note.source)
        return event, f"已记住:{note.text}"


def format_notes(notes: list[Note], dismissed: list[str]) -> str:
    """笔记的精简清单,写进系统提示。没有笔记也没有被删的内容时返回空串。推测的条目带「(推测)」。"""
    lines: list[str] = []
    if notes:
        lines.append("偏好笔记(用户这趟旅行的偏好,规划时要照顾到;冲突时以明说为准):")
        lines += [f"- {n.text}{'(推测)' if n.source == 'inferred' else ''}" for n in notes]
    if dismissed:
        lines.append(f"用户删除或改掉过这些说法,不要再记:{'、'.join(dismissed)}")
    return "\n".join(lines)
