"""可续跑轮次(ADR-0012):断开后台继续、刷新后接上、失败态与重新生成、启动恢复、并发锁、副作用分步。"""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from pydantic import Field

from app import main as main_module
from app import turns
from app.llm import LLMError
from app.main import app, get_chat_model, get_store

from fakes import ScriptedChatModel, tool_reply
from test_chat_api import make_client, parse_sse, teardown_function  # noqa: F401


class SlowChatModel(ScriptedChatModel):
    """每个文字分片之后停顿 delay 秒,模拟模型正在生成。"""

    delay: float = Field(default=0.3, exclude=True)

    def __init__(self, script, delay: float = 0.3) -> None:
        super().__init__(script)
        self.delay = delay

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        step = self._next(messages, kwargs)
        for part in step if isinstance(step, list) else [step]:
            if isinstance(part, BaseException):
                raise part
            if isinstance(part, str):
                yield ChatGenerationChunk(message=AIMessageChunk(content=part))
                await asyncio.sleep(self.delay)


def wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("等待超时")


def store():
    return app.dependency_overrides[get_store]()


def test_a_disconnected_turn_keeps_running_and_can_be_attached_again():
    fake = SlowChatModel([["前半句", "后半句"]], delay=0.4)
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        with client.stream(
            "POST", "/api/chat", json={"conversation_id": conv["id"], "message": "你好"}
        ) as response:
            lines = response.iter_lines()
            assert next(lines) == "event: delta"
            assert json.loads(next(lines).split(": ", 1)[1]) == {"text": "前半句"}
        # 客户端断开后后台继续跑;重新连上先收到快照(已生成的半截文字),再收到剩下的增量和 done
        events = parse_sse(client.get(f"/api/conversations/{conv['id']}/events").text)
        assert events[0][0] == "snapshot"
        assert events[0][1]["status"] == "running"
        assert events[0][1]["partial_text"] == "前半句"
        assert ("delta", {"text": "后半句"}) in events
        assert events[-1] == ("done", {})
        conversation = client.get(f"/api/conversations/{conv['id']}").json()
        assert conversation["messages"] == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "前半句后半句"},
        ]
        assert conversation["turn"]["status"] == "done"


def test_events_without_an_active_turn_only_returns_the_latest_snapshot():
    fake = ScriptedChatModel(["好的"])
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        client.post("/api/chat", json={"conversation_id": conv["id"], "message": "你好"})

        events = parse_sse(client.get(f"/api/conversations/{conv['id']}/events").text)

        assert len(events) == 1
        assert events[0][0] == "snapshot"
        assert events[0][1]["status"] == "done"


def test_a_failed_turn_is_saved_and_can_be_regenerated():
    fake = ScriptedChatModel([["前半句", LLMError("上游中断")], "恢复了"])
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        first = parse_sse(
            client.post("/api/chat", json={"conversation_id": conv["id"], "message": "你好"}).text
        )
        assert first[-1][0] == "error"

        conversation = client.get(f"/api/conversations/{conv['id']}").json()
        assert conversation["messages"] == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "前半句", "unfinished": True},
        ]
        assert conversation["turn"]["status"] == "failed"
        assert conversation["turn"]["partial_text"] == "前半句"
        assert "模型" in conversation["turn"]["error"]
        saved = store().latest_turn(conv["id"])
        assert saved.status == "failed" and saved.failed_node == "model"

        # 重新生成:从失败的 model 节点继续,不重新追加用户消息
        regenerated = parse_sse(
            client.post(f"/api/conversations/{conv['id']}/regenerate").text
        )
        assert regenerated == [("delta", {"text": "恢复了"}), ("done", {})]
        assert len(fake.calls) == 2
        assert [m.type for m in fake.calls[1]] == ["system", "human"]
        conversation = client.get(f"/api/conversations/{conv['id']}").json()
        assert conversation["messages"] == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "恢复了"},
        ]
        assert conversation["turn"]["status"] == "done"
        assert conversation["turn"]["error"] is None
        assert conversation["turn"]["partial_text"] == ""


def test_regenerate_requires_the_latest_turn_to_be_failed():
    fake = ScriptedChatModel(["好的"])
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        client.post("/api/chat", json={"conversation_id": conv["id"], "message": "你好"})

        response = client.post(f"/api/conversations/{conv['id']}/regenerate")

        assert response.status_code == 409
        assert client.post("/api/conversations/missing/regenerate").status_code == 404


def test_a_concurrent_chat_on_the_same_conversation_is_rejected():
    fake = SlowChatModel([["前半句", "后半句"]], delay=0.5)
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        manager = main_module._manager_for(store())
        first = client.post(
            "/api/chat", json={"conversation_id": conv["id"], "message": "你好"}
        )
        # 上一轮已经结束:再发一条没问题
        assert parse_sse(first.text)[-1] == ("done", {})

        # 用阻塞的模型让第一轮保持运行中,同时发第二个请求
        fake2 = SlowChatModel([["一", "二"]], delay=0.5)
        app.dependency_overrides[get_chat_model] = lambda: fake2
        import threading

        results = []

        def send_first():
            results.append(client.post("/api/chat", json={"conversation_id": conv["id"], "message": "再来"}))

        thread = threading.Thread(target=send_first)
        thread.start()
        wait_until(lambda: manager.is_active(conv["id"]))
        second = client.post("/api/chat", json={"conversation_id": conv["id"], "message": "插队"})
        assert second.status_code == 409
        assert client.post(f"/api/conversations/{conv['id']}/regenerate").status_code == 409
        thread.join(timeout=5)
        assert results and results[0].status_code == 200


def test_an_unfinished_turn_is_resumed_when_the_process_starts_again(monkeypatch):
    # 第一轮在 model 节点失败(非瞬时错误,不自动重试),留下 failed 轮次和 next=('model',) 的 checkpoint
    first = ScriptedChatModel([LLMError("坏输出")])
    with make_client(first) as client:
        conv = client.post("/api/conversations").json()
        events = parse_sse(
            client.post("/api/chat", json={"conversation_id": conv["id"], "message": "你好"}).text
        )
        assert events[-1][0] == "error"
    # 模拟进程在失败落盘前崩溃:轮次在库里仍然是 running
    turn = store().latest_turn(conv["id"])
    store().update_turn(turn.id, status="running", error=None, failed_node=None, partial_text="")
    # 重启:内存里的 manager 全部丢掉,换一个能正常回复的模型
    main_module._managers.clear()
    resumed = ScriptedChatModel(["重启后接着答"])
    app.dependency_overrides[get_chat_model] = lambda: resumed
    with TestClient(app) as client:
        wait_until(lambda: store().latest_turn(conv["id"]).status == "done")
        conversation = client.get(f"/api/conversations/{conv['id']}").json()
        assert conversation["messages"] == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "重启后接着答"},
        ]
        assert conversation["turn"]["status"] == "done"
    assert len(resumed.calls) == 1  # 从失败的 model 节点续跑,没有重新发用户消息


def test_a_turn_whose_checkpoint_already_reached_end_is_completed_without_calling_the_model():
    with make_client(ScriptedChatModel(["好的"])) as client:
        conv = client.post("/api/conversations").json()
        client.post("/api/chat", json={"conversation_id": conv["id"], "message": "你好"})
    # 模拟图已跑到 END 但轮次状态没来得及更新
    turn = store().latest_turn(conv["id"])
    store().update_turn(turn.id, status="running")
    main_module._managers.clear()
    unused = ScriptedChatModel([])
    app.dependency_overrides[get_chat_model] = lambda: unused
    with TestClient(app) as client:
        wait_until(lambda: store().latest_turn(conv["id"]).status == "done")
    assert unused.calls == []


def test_a_failed_turn_keeps_the_itinerary_submitted_before_the_failure():
    itinerary = {
        "destination": "成都",
        "start_date": "2027-05-01",
        "travelers": 2,
        "budget_level": "中等",
        "assumptions": [],
        "days": [
            {
                "day": 1,
                "date": "2027-05-01",
                "weather": None,
                "items": [
                    {
                        "period": "morning",
                        "place": "武侯祠",
                        "description": "参观",
                        "source": "model",
                        "no_map_data": False,
                    }
                ],
            }
        ],
    }
    fake = ScriptedChatModel(
        [
            tool_reply(("c1", "update_itinerary", itinerary)),
            LLMError("后面挂了"),
        ]
    )
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        events = parse_sse(
            client.post("/api/chat", json={"conversation_id": conv["id"], "message": "排一下"}).text
        )
        assert any(name == "itinerary" for name, _ in events)
        assert events[-1][0] == "error"
        conversation = client.get(f"/api/conversations/{conv['id']}").json()
        assert conversation["itinerary"]["destination"] == "成都"
        assert conversation["turn"]["status"] == "failed"


def test_side_effect_tools_are_checkpointed_one_at_a_time():
    fake = ScriptedChatModel(
        [
            tool_reply(
                ("n1", "save_note", {"topic": "饮食", "text": "不吃辣"}),
                ("n2", "save_note", {"topic": "交通", "text": "坐高铁"}),
            ),
            "记好了",
        ]
    )
    with make_client(fake) as client:
        conv = client.post("/api/conversations").json()
        notes = store()
        original = notes.add_note
        calls = []

        def flaky_add_note(conv_id, *, text, topic, source):
            calls.append(text)
            if text == "坐高铁" and calls.count(text) == 1:
                raise RuntimeError("写库时崩了一下")
            return original(conv_id, text=text, topic=topic, source=source)

        notes.add_note = flaky_add_note
        try:
            events = parse_sse(
                client.post("/api/chat", json={"conversation_id": conv["id"], "message": "记住"}).text
            )
        finally:
            notes.add_note = original
        # 第一个副作用执行完就落了 checkpoint;重试只重跑没做完的第二个,第一个不会再执行一遍
        assert calls == ["不吃辣", "坐高铁", "坐高铁"]
        assert [name for name, _ in events][-1] == "done"
        assert [n.text for n in notes.list_notes(conv["id"])] == ["不吃辣", "坐高铁"]
        assert len(fake.calls) == 2
