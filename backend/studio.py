"""LangGraph Studio(`langgraph dev`)的入口:把 agent 图暴露给调试界面。

线上聊天(app/main.py)每次请求都用 context= 把模型、地图、天气等依赖传给图;Studio 只能传 JSON,
所以这里给图一个「上下文工厂」,每个节点执行时按 backend/.env 的配置现造一份(和聊天接口用的是同一批
单例:同一个模型、同一个地图客户端,额度也是同一份)。

和线上聊天的两处区别:
- 没有偏好笔记:笔记属于某个保存的会话,Studio 里没有会话,所以不提供 save_note、save_inference。
- 输入是图的状态(messages、itinerary 等),不是聊天接口的请求体;Studio 里的每一次运行都会真的
  调用模型和地图接口,消耗额度(地点搜索个人每天只有 200 次)。

运行:在仓库根目录 `langgraph dev`(配置见 langgraph.json)。需要先装 `langgraph-cli[inmem]`。
LangSmith 追踪在 langgraph.json 里显式关了(ADR-0002:对话内容不发往第三方)。
"""

import sys
from pathlib import Path

# Studio 按文件路径加载本文件:先把 backend/ 放进模块搜索路径,和 `uvicorn app.main:app` 的做法一致
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.agent import AgentContext, build_graph  # noqa: E402
from app.main import (  # noqa: E402
    get_chat_model,
    get_map_provider,
    get_meituan,
    get_weather_provider,
    get_web_search,
)


def studio_context() -> AgentContext:
    return AgentContext(
        model=get_chat_model(),
        weather=get_weather_provider(),
        maps=get_map_provider(),
        notes=None,
        web_search=get_web_search(),
        meituan=get_meituan(),
    )


graph = build_graph(context_factory=studio_context)
