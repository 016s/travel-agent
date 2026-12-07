"""LangGraph Studio 用的图(backend/studio.py):依赖由「上下文工厂」现造,而不是调用时传入。
它必须和线上聊天跑出同样的结果,否则在 Studio 里调试看到的就不是真实的行为。"""

import importlib.util
import json
import random
import re
import string
import sys
from pathlib import Path

from langchain_core.messages import HumanMessage

from app.agent import GRAPH, RECURSION_LIMIT, AgentContext, ItineraryUpdate, ToolActivity, build_graph

from fakes import DAY1, FakeWeather, ScriptedChatModel, tool_reply
from test_itinerary_api import ITINERARY, tool_call_response

SCRIPT = [
    tool_reply(("w1", "get_weather", {"city": "成都", "start_date": DAY1, "days": 1})),
    tool_call_response(ITINERARY, "u1"),
    "排好了",
]
START_STATE = {
    "messages": [HumanMessage("想去成都")],
    "itinerary": None,
    "history_trimmed": False,
    "sync": False,
    "changes": [],
}


async def drain(stream) -> tuple[list, dict]:
    """图跑完后:自定义事件(工具进度、行程更新)和最终状态。"""
    events, final = [], {}
    async for mode, item in stream:
        if mode == "custom":
            events.append(item)
        else:
            final = item
    return events, final


async def test_the_studio_graph_runs_like_the_chat_graph():
    config = {"recursion_limit": RECURSION_LIMIT}
    modes = ["custom", "values"]
    chat = await drain(
        GRAPH.astream(
            START_STATE,
            config=config,
            stream_mode=modes,
            context=AgentContext(model=ScriptedChatModel(list(SCRIPT)), weather=FakeWeather()),
        )
    )
    model = ScriptedChatModel(list(SCRIPT))
    studio_graph = build_graph(context_factory=lambda: AgentContext(model=model, weather=FakeWeather()))
    studio = await drain(studio_graph.astream(START_STATE, config=config, stream_mode=modes))

    chat_events, chat_final = chat
    studio_events, studio_final = studio
    # 工具进度和行程更新都经过 stream_writer 发出来:包一层之后不能丢
    assert [type(e).__name__ for e in studio_events] == [type(e).__name__ for e in chat_events]
    assert any(isinstance(e, ToolActivity) and e.status == "done" for e in studio_events)
    updates = [e for e in studio_events if isinstance(e, ItineraryUpdate)]
    assert updates and updates[0].itinerary.destination == "成都"
    assert studio_final["messages"][-1].content == chat_final["messages"][-1].content == "排好了"
    assert studio_final["itinerary"] == chat_final["itinerary"]


async def test_the_context_is_built_when_a_node_runs_and_the_caller_passes_none():
    built = []
    model = ScriptedChatModel(["好"])

    def factory() -> AgentContext:
        built.append(1)
        return AgentContext(model=model)

    graph = build_graph(context_factory=factory)

    await drain(graph.astream({"messages": [HumanMessage("你好")]}, stream_mode=["values"]))

    assert built  # 节点执行时现造
    assert graph.context_schema is None  # 不要求调用方(Studio)传 context,它传不了模型


def test_the_chat_graph_still_requires_the_caller_to_pass_the_context():
    assert GRAPH.context_schema is AgentContext  # 线上聊天不受影响


def test_the_graph_has_the_same_shape_with_or_without_a_context_factory():
    studio = build_graph(context_factory=lambda: AgentContext(model=ScriptedChatModel([])))

    def shape(graph):
        g = graph.get_graph()
        return set(g.nodes), {(e.source, e.target, e.conditional) for e in g.edges}

    assert shape(studio) == shape(GRAPH)
    assert shape(GRAPH)[0] == {"__start__", "__end__", "model", "tools", "sync", "refresh"}


def test_the_studio_entry_file_loads_by_path_with_a_random_module_name(monkeypatch):
    """Studio 按文件路径、随机模块名加载入口文件,且工作目录不在 backend/ 下。"""
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    path = Path(__file__).resolve().parent.parent / "studio.py"
    name = "".join(random.choice(string.ascii_letters) for _ in range(24))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)

    assert set(module.graph.get_graph().nodes) >= {"model", "tools", "sync", "refresh"}
    assert module.studio_context().notes is None  # Studio 里没有保存的会话,不提供笔记工具


LANGGRAPH_JSON = Path(__file__).resolve().parents[2] / "langgraph.json"


def test_langgraph_json_points_at_the_studio_entry_that_exists():
    config = json.loads(LANGGRAPH_JSON.read_text(encoding="utf-8"))

    for target in config["graphs"].values():
        file, variable = target.rsplit(":", 1)
        entry = LANGGRAPH_JSON.parent / file
        assert entry.is_file(), f"{target} 指向的文件不存在"
        assert re.search(rf"^{variable} = ", entry.read_text(encoding="utf-8"), re.MULTILINE)


def test_langgraph_json_keeps_langsmith_tracing_off_so_conversations_are_not_sent_to_a_third_party():
    # ADR-0002:追踪默认关闭。`langgraph dev` 看到 LangSmith 的 Key 会默认上报,这里显式关掉
    config = json.loads(LANGGRAPH_JSON.read_text(encoding="utf-8"))

    assert config["env"] == {"LANGSMITH_TRACING": "false"}
