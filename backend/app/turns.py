"""可续跑的 agent 轮次(ADR-0012)。

- 执行与 HTTP 请求解耦:发消息/重新生成时在后台任务里跑图,客户端断开不会取消执行;
  事件通过 TurnChannel 推给订阅者(正在连接的 POST 流,或刷新/断线后接上的 GET events)。
- 状态用 LangGraph 的 SQLite checkpointer 持久化(thread_id = conversation_id),每个节点完成即落盘;
  进程崩溃/重启后从最后一个已完成的节点继续跑。
- 每轮在 turns 表里记录状态(running/failed/done)、失败节点、错误信息和半截输出。
- 瞬时错误自动重试 AUTO_RETRIES 次(退避 RETRY_DELAYS),用尽后进入失败态,由用户手动重新生成。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import openai
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from .agent import (
    AgentContext,
    ItineraryUpdate,
    RECURSION_LIMIT,
    TextDelta,
    ToolActivity,
    build_graph,
)
from .httpdiag import redact
from .itinerary import Itinerary
from .llm import ContextLengthError, LLMError, is_context_overflow
from .notes import NoteSaved
from .store import ConversationStore, Turn

logger = logging.getLogger(__name__)

# 自动重试:只对瞬时性错误重试;手动「重新生成」不限次数
AUTO_RETRIES = 2
RETRY_DELAYS = (1.0, 4.0)


def is_context_exceeded(exc: Exception) -> bool:
    """对话是否超出了模型的上下文长度。真实调用抛的是 SDK 异常,靠错误文字识别。"""
    return isinstance(exc, ContextLengthError) or is_context_overflow(exc)


def describe_model_error(exc: Exception) -> str:
    """把模型调用的异常转成用户看得懂、可操作的提示。不含 URL、密钥等上游细节。"""
    if is_context_exceeded(exc):
        # 重试没有用(同样的历史还会再失败),所以不说"稍后重试",而是告诉用户怎么继续
        return "这段对话太长,超出了模型能处理的长度。你的行程已经保留,请从当前行程开启一个新对话继续"
    if isinstance(exc, LLMError):
        return "模型返回了错误或无法解析的内容,请稍后重试"
    # 异常类型按"具体到笼统"的顺序判断:APITimeoutError 是 APIConnectionError 的子类
    if isinstance(exc, openai.APITimeoutError):
        return "模型响应超时,请稍后重试"
    if isinstance(exc, openai.APIConnectionError):
        return "无法连接模型服务,请检查网络后重试"
    if isinstance(exc, (openai.AuthenticationError, openai.PermissionDeniedError)):
        return "模型服务认证失败,请检查后端配置的 API Key"
    if isinstance(exc, openai.RateLimitError):
        return "请求太频繁或额度不足,请稍后重试"
    if isinstance(exc, openai.APIError):
        return "模型服务暂时不可用,请稍后重试"
    return "模型调用失败,请稍后重试"


def error_data(exc: Exception) -> dict[str, str]:
    """给前端和轮次记录用的错误信息;对话超出上下文时带 code。"""
    data: dict[str, str] = {"message": describe_model_error(exc)}
    if is_context_exceeded(exc):
        data["code"] = "context_too_long"
    return data


def is_transient_error(exc: Exception) -> bool:
    """值不值得自动重试。语义性错误(上下文超长、认证/请求错误、模型返回内容无法解析)不重试;
    网络超时、连接失败、限流、5xx 和节点内的意外异常算瞬时性错误。"""
    if is_context_exceeded(exc):
        return False
    if isinstance(exc, LLMError):
        return False
    if isinstance(
        exc,
        (
            openai.AuthenticationError,
            openai.PermissionDeniedError,
            openai.BadRequestError,
            openai.NotFoundError,
            openai.UnprocessableEntityError,
        ),
    ):
        return False
    if isinstance(
        exc,
        (
            openai.APITimeoutError,
            openai.APIConnectionError,
            openai.RateLimitError,
            openai.InternalServerError,
            openai.APIError,
        ),
    ):
        return True
    return True


# 图状态里存的是行程的 pydantic 模型,要显式登记才允许从 checkpoint 反序列化
_CHECKPOINT_TYPES = [
    ("app.itinerary", name)
    for name in (
        "Fact",
        "ItemLink",
        "TravelLeg",
        "ItineraryItem",
        "DayWeather",
        "ItineraryDay",
        "Itinerary",
    )
]


class ThreadedSqliteSaver(SqliteSaver):
    """同步 SqliteSaver 的异步适配:每个异步方法放进线程里跑。

    不用 AsyncSqliteSaver 是因为它的 aiosqlite 连接绑定在创建它的 event loop 上,而测试里的
    TestClient 每个请求会开一个新 loop;同步 saver 自带锁,连接 check_same_thread=False,
    跨 loop 调用没问题(单进程部署)。
    """

    async def aget_tuple(self, config):  # type: ignore[override]
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(self, config, *, filter=None, before=None, limit=None):  # type: ignore[override]
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(self, config, checkpoint, metadata, new_versions):  # type: ignore[override]
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):  # type: ignore[override]
        return await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id):  # type: ignore[override]
        return await asyncio.to_thread(self.delete_thread, thread_id)

    async def acopy_thread(self, source_thread_id, target_thread_id):  # type: ignore[override]
        return await asyncio.to_thread(self.copy_thread, source_thread_id, target_thread_id)

    async def adelete_for_runs(self, run_ids):  # type: ignore[override]
        return await asyncio.to_thread(self.delete_for_runs, run_ids)

    async def aprune(self, thread_ids, *, strategy="keep_latest"):  # type: ignore[override]
        return await asyncio.to_thread(self.prune, thread_ids, strategy=strategy)

    async def aget_delta_channel_history(self, *, config, channels):  # type: ignore[override]
        return await asyncio.to_thread(
            self.get_delta_channel_history, config=config, channels=channels
        )


def _tool_activity_text(running: list[str]) -> str | None:
    if not running:
        return None
    latest = running[-1]
    return latest if len(running) == 1 else f"{latest}(等 {len(running)} 项查询同时进行)"


class TurnChannel:
    """一轮执行的事件通道:保存快照(状态、已生成文字、工具进度、重试信息),向订阅者推送增量。"""

    def __init__(self, turn_id: str, conversation_id: str | None, sync: bool = False):
        self.turn_id = turn_id
        self.conversation_id = conversation_id
        self.sync = sync
        self.status = "running"
        self.partial_text = ""
        self.tool_running: list[str] = []
        self.retry: dict[str, int] | None = None
        self.error: str | None = None
        self.error_code: str | None = None
        self.subscribers: set[asyncio.Queue] = set()

    def snapshot(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "status": self.status,
            "partial_text": self.partial_text,
            "tool_activity": _tool_activity_text(self.tool_running),
            "retry": self.retry,
            "error": self.error,
            "code": self.error_code,
            "sync": self.sync,
        }

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(queue)
        return queue

    def attach(self) -> tuple[asyncio.Queue, dict[str, Any]]:
        """先登记订阅再取快照(同一段同步代码里完成,不会漏掉或重复事件)。"""
        queue = self.subscribe()
        return queue, self.snapshot()

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.subscribers.discard(queue)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        for queue in list(self.subscribers):
            queue.put_nowait((event, data))

    def append_delta(self, text: str) -> None:
        self.partial_text += text
        self.publish("delta", {"text": text})

    def tool_event(self, activity: ToolActivity) -> None:
        if activity.status == "running":
            self.tool_running.append(activity.label)
        elif activity.label in self.tool_running:
            self.tool_running.remove(activity.label)
        self.publish("tool", activity.model_dump())

    def start_retry(self, attempt: int, total: int) -> None:
        """一次自动重试开始:上一次失败尝试流出的半截文字作废,通知前端清掉临时展示。"""
        self.partial_text = ""
        self.tool_running = []
        self.retry = {"attempt": attempt, "total": total}
        self.publish("retry", {"attempt": attempt, "total": total})

    def finish(self, status: str) -> None:
        self.status = status


class TurnConflict(Exception):
    """同一会话已经有一轮在执行。"""


class TurnNotRetryable(Exception):
    """最新一轮不是失败态,不能重新生成。"""


ContextFactory = Callable[[str | None], AgentContext]


class TurnManager:
    """管理一个 SQLite 库上的图、运行中的轮次和事件订阅。每个库路径一个实例。"""

    def __init__(self, store: ConversationStore, default_context_factory: ContextFactory | None = None):
        self.store = store
        self.default_context_factory = default_context_factory
        path = store.path
        conn = sqlite3.connect(path, check_same_thread=False, timeout=5.0)
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            if path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:  # 只读或内存库:不挡启动
            logger.warning("checkpoint 数据库设置 WAL 失败,继续使用默认日志模式")
        serde = JsonPlusSerializer(allowed_msgpack_modules=_CHECKPOINT_TYPES)
        self.saver = ThreadedSqliteSaver(conn, serde=serde)
        self.saver.setup()
        self.graph = build_graph(checkpointer=self.saver)
        # conversation_id(匿名对话是临时 thread_id)-> 正在执行的轮次通道
        self.active: dict[str, TurnChannel] = {}
        self._key_tasks: dict[str, asyncio.Task] = {}
        self.tasks: set[asyncio.Task] = set()

    # ---------- 启动/请求路径上的恢复 ----------

    async def resume_unfinished(self, context_factory: ContextFactory | None = None) -> None:
        """把库里还标着 running 的轮次重新跑起来(进程启动时调用,或请求路径上兜底)。"""
        factory = context_factory or self.default_context_factory
        if factory is None:
            return
        for turn in self.store.list_running_turns():
            if turn.conversation_id in self.active:
                continue
            channel = TurnChannel(turn.id, turn.conversation_id, sync=turn.sync)
            self._spawn(channel, turn.conversation_id, turn, None, factory)

    def resume_conversation(self, conversation_id: str, context_factory: ContextFactory | None = None) -> None:
        """请求路径兜底:这一会话最新一轮是 running 但没有在跑,就把它续上。"""
        if conversation_id in self.active:
            return
        factory = context_factory or self.default_context_factory
        if factory is None:
            return
        turn = self.store.latest_turn(conversation_id)
        if turn is None or turn.status != "running":
            return
        channel = TurnChannel(turn.id, conversation_id, sync=turn.sync)
        self._spawn(channel, conversation_id, turn, None, factory)

    # ---------- 开始一轮 ----------

    def is_active(self, conversation_id: str) -> bool:
        return conversation_id in self.active

    def start_chat(
        self,
        *,
        conversation_id: str | None,
        message: str | None,
        itinerary: Itinerary | None,
        sync: bool,
        changes: list[str],
        context_factory: ContextFactory,
    ) -> TurnChannel:
        key = conversation_id or f"tmp-{uuid.uuid4().hex}"
        if key in self.active:
            raise TurnConflict
        turn: Turn | None = None
        if conversation_id:
            try:
                turn = self.store.create_turn(conversation_id, sync=sync)
                if message and message.strip():
                    self.store.touch(conversation_id, message)
            except Exception:
                logger.exception("创建轮次记录失败,本轮不持久化状态")
                turn = None
        turn_id = turn.id if turn else uuid.uuid4().hex
        channel = TurnChannel(turn_id, conversation_id, sync=sync)
        input_state: dict[str, Any] = {
            "rounds": 0,
            "sync": sync,
            "changes": changes,
            "refresh": False,
            "refresh_instruction": None,
            "latest_itinerary": itinerary,
            "weather": {},
            "route_minutes": set(),
            "sources": {},
            "links": {},
            "pages": {},
            "tool_state": None,
        }
        if message and message.strip():
            from langchain_core.messages import HumanMessage

            input_state["messages"] = [HumanMessage(message)]
        if itinerary is not None:
            input_state["itinerary"] = itinerary
        self._spawn(channel, key, turn, input_state, context_factory)
        return channel

    def start_regenerate(self, conversation_id: str, context_factory: ContextFactory) -> TurnChannel:
        if conversation_id in self.active:
            raise TurnConflict
        turn = self.store.latest_turn(conversation_id)
        if turn is None or turn.status != "failed":
            raise TurnNotRetryable
        self.store.clear_turn_error(turn.id)
        turn.status = "running"
        turn.error = None
        turn.error_code = None
        turn.failed_node = None
        turn.partial_text = ""
        channel = TurnChannel(turn.id, conversation_id, sync=turn.sync)
        self._spawn(channel, conversation_id, turn, None, context_factory)
        return channel

    def _spawn(
        self,
        channel: TurnChannel,
        key: str,
        turn: Turn | None,
        input_state: dict[str, Any] | None,
        context_factory: ContextFactory,
    ) -> None:
        self.active[key] = channel
        task = asyncio.create_task(self._run(channel, key, turn, input_state, context_factory))
        self._key_tasks[key] = task
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---------- 订阅 ----------

    def attach(self, conversation_id: str) -> tuple[asyncio.Queue | None, dict[str, Any]]:
        """接上当前活跃轮次;没有活跃轮次时返回库里最新一轮的快照(可能为 done/failed)。"""
        channel = self.active.get(conversation_id)
        if channel is not None:
            return channel.attach()
        return None, self.latest_snapshot(conversation_id)

    def latest_snapshot(self, conversation_id: str) -> dict[str, Any]:
        channel = self.active.get(conversation_id)
        if channel is not None:
            return channel.snapshot()
        turn = self.store.latest_turn(conversation_id)
        if turn is None:
            return {
                "turn_id": None,
                "status": "done",
                "partial_text": "",
                "tool_activity": None,
                "retry": None,
                "error": None,
                "code": None,
                "sync": False,
            }
        return {
            "turn_id": turn.id,
            "status": turn.status,
            "partial_text": turn.partial_text,
            "tool_activity": None,
            "retry": None,
            "error": turn.error,
            "code": turn.error_code,
            "sync": turn.sync,
        }

    # ---------- 删除会话 ----------

    async def delete_thread(self, conversation_id: str) -> None:
        task = self._key_tasks.get(conversation_id)
        if task is not None and not task.done():
            task.cancel()
        self.active.pop(conversation_id, None)
        try:
            await self.saver.adelete_thread(conversation_id)
        except Exception:
            logger.exception("删除会话的 checkpoint 失败")

    # ---------- 执行 ----------

    async def _run(
        self,
        channel: TurnChannel,
        key: str,
        turn: Turn | None,
        input_state: dict[str, Any] | None,
        context_factory: ContextFactory,
    ) -> None:
        conversation_id = channel.conversation_id
        config = {"configurable": {"thread_id": key}, "recursion_limit": RECURSION_LIMIT}
        try:
            ctx = context_factory(conversation_id)
        except Exception as exc:  # 依赖没配好(例如模型没配置):当作这一轮失败
            logger.exception("构建 agent 上下文失败")
            await self._finish_failure(channel, turn, exc, None, config)
            self._cleanup(key)
            return
        latest_itinerary: Itinerary | None = (
            input_state.get("itinerary") if input_state is not None else None
        )
        try:
            state = await self.graph.aget_state(config)
            if input_state is not None:
                # 本轮消息从现有消息之后开始;agent 据此把以前轮次的历史只保留用户/助手的文字并裁剪,
                # 本轮消息(含工具调用和结果)原样保留(见 agent.history_for_model)
                existing = (state.values.get("messages") if state and state.values else None) or []
                input_state["turn_start"] = len(existing)
            if state and state.values:
                if latest_itinerary is None:
                    latest_itinerary = state.values.get("latest_itinerary") or state.values.get("itinerary")
                if input_state is None and not state.next:
                    # 图已经跑到 END,只是状态没来得及落盘:直接按完成处理,不再调模型
                    await self._finish_success(
                        channel, turn, latest_itinerary, list(state.values.get("changes") or [])
                    )
                    return
            auto_retry = 0
            pending_input = input_state
            while True:
                try:
                    async for mode, item in self.graph.astream(
                        pending_input,
                        config,
                        context=ctx,
                        stream_mode=["messages", "custom"],
                    ):
                        if mode == "custom":
                            if isinstance(item, TextDelta):
                                channel.append_delta(item.text)
                            elif isinstance(item, ToolActivity):
                                channel.tool_event(item)
                            elif isinstance(item, ItineraryUpdate):
                                latest_itinerary = item.itinerary
                                channel.publish("itinerary", item.itinerary.model_dump(mode="json"))
                            elif isinstance(item, NoteSaved):
                                channel.publish("note", item.model_dump())
                            continue
                        chunk, metadata = item
                        # messages 模式也会带出 tools 节点写入的 ToolMessage、只含工具调用的空分片:只要模型的文字
                        if (
                            isinstance(chunk, AIMessageChunk)
                            and metadata.get("langgraph_node") in ("model", "sync")
                            and isinstance(chunk.content, str)
                            and chunk.content
                        ):
                            channel.append_delta(chunk.content)
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._log_failure(exc)
                    if is_transient_error(exc) and auto_retry < AUTO_RETRIES:
                        auto_retry += 1
                        channel.start_retry(auto_retry, AUTO_RETRIES)
                        delay = RETRY_DELAYS[min(auto_retry - 1, len(RETRY_DELAYS) - 1)]
                        await asyncio.sleep(delay)
                        pending_input = None  # 从最后一个已完成的节点继续
                        continue
                    await self._finish_failure(channel, turn, exc, latest_itinerary, config)
                    return
            final_state = await self.graph.aget_state(config)
            changes: list[str] = []
            if final_state and final_state.values:
                latest_itinerary = final_state.values.get("latest_itinerary") or latest_itinerary
                changes = list(final_state.values.get("changes") or [])
            await self._finish_success(channel, turn, latest_itinerary, changes)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 收尾阶段的意外错误:尽量让这一轮以失败态结束
            logger.exception("聊天轮次收尾失败")
            await self._finish_failure(channel, turn, exc, latest_itinerary, config)
        finally:
            self._cleanup(key)
            if conversation_id is None:
                try:
                    await self.saver.adelete_thread(key)
                except Exception:
                    logger.exception("清理匿名对话的 checkpoint 失败")

    def _cleanup(self, key: str) -> None:
        self.active.pop(key, None)
        self._key_tasks.pop(key, None)

    @staticmethod
    def _log_failure(exc: Exception) -> None:
        secrets = (
            os.environ.get("LLM_API_KEY"),
            os.environ.get("TENCENT_MAP_KEY"),
            os.environ.get("TENCENT_MAP_SK"),
            os.environ.get("MEITUAN_API_KEY"),
        )
        if isinstance(exc, LLMError):
            # 消息里是服务商的错误正文或模型的原始输出,可能回显 key:只记日志(脱敏)
            logger.warning("模型返回错误或无法解析的内容:%s", redact(str(exc), secrets))
        else:
            logger.exception("聊天轮次中途失败")

    async def _finish_success(
        self,
        channel: TurnChannel,
        turn: Turn | None,
        latest_itinerary: Itinerary | None,
        changes: list[str],
    ) -> None:
        conversation_id = channel.conversation_id
        itinerary_dict = latest_itinerary.model_dump(mode="json") if latest_itinerary else None
        if conversation_id:
            try:
                if itinerary_dict is not None:
                    self.store.save_itinerary(conversation_id, itinerary_dict)
                self.store.mark_informed(conversation_id, itinerary_dict)
                self.store.touch(conversation_id)
                if turn is not None:
                    self.store.update_turn(turn.id, status="done", partial_text="")
            except Exception:
                logger.exception("保存会话状态失败")
        channel.finish("done")
        channel.retry = None
        if changes:
            channel.publish("synced", {})
        channel.publish("done", {})

    async def _finish_failure(
        self,
        channel: TurnChannel,
        turn: Turn | None,
        exc: Exception,
        latest_itinerary: Itinerary | None,
        config: dict[str, Any],
    ) -> None:
        data = error_data(exc)
        failed_node: str | None = None
        try:
            state = await self.graph.aget_state(config)
            if state and state.next:
                failed_node = ",".join(state.next)
        except Exception:
            logger.exception("读取失败节点失败")
        conversation_id = channel.conversation_id
        itinerary_dict = latest_itinerary.model_dump(mode="json") if latest_itinerary else None
        if conversation_id:
            try:
                if itinerary_dict is not None:
                    self.store.save_itinerary(conversation_id, itinerary_dict)
                self.store.touch(conversation_id)
                if turn is not None:
                    self.store.update_turn(
                        turn.id,
                        status="failed",
                        error=data["message"],
                        error_code=data.get("code"),
                        failed_node=failed_node,
                        partial_text=channel.partial_text,
                    )
            except Exception:
                logger.exception("保存失败轮次状态失败")
        channel.status = "failed"
        channel.error = data["message"]
        channel.error_code = data.get("code")
        channel.publish("error", data)


async def stream_events(channel_queue: asyncio.Queue | None) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """从订阅队列里取事件,直到这一轮结束(done/error)。"""
    if channel_queue is None:
        return
    while True:
        event, data = await channel_queue.get()
        yield event, data
        if event in ("done", "error"):
            return
