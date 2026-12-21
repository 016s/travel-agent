---
status: accepted
---

# agent 运行时用 LangGraph,但会话存储和 HTTP 契约保持不变

2026-11-19 把手写的 agent 循环(自研消息类型、自研 LLMClient 协议、自研 OpenAI 兼容客户端)换成 LangGraph 状态图 + LangChain 的消息和聊天模型。图是 `model` 与 `tools` 两个节点加两条条件边(见 `backend/app/agent.py`),查询预算、"预算用完只许提交行程"、一轮结束的判断都落在图的状态和路由上。

## 决定

- **会话存储不换成 LangGraph checkpointer。** 前端每轮发送完整历史,`ConversationStore`(SQLite)保存用户看到的对话。换 checkpointer 会让服务端成为对话历史的来源,要改前后端契约,超出这次迁移的范围。图因此不带 checkpointer,编译一次、所有请求共用。
- **HTTP 接口和 SSE 事件不变,前端不动。** 文字来自 `stream_mode="messages"`,工具进度和行程更新来自 `"custom"`,两者在同一条流里按产生顺序到达,`run_agent` 把它们翻译回原来的事件。
- **tools 节点手写,不用 `ToolNode`。** 同一条模型回复里的多个工具调用必须按顺序逐个执行:地图服务的个人 Key 限流(每秒并发 5),活动提示的顺序要稳定,而且同一轮里先查到的天气要能被后面的提交行程用到。工具的失败仍然降级成回传给模型的文字,不抛出。
- **自写 `OpenAICompatChatModel`,不引入 `langchain-openai`。** 现有 httpx 代码处理了几种厂商怪癖(工具调用分片不带 index、每片重复工具名、截断的 JSON 参数要报错、200 响应体或流里带 error),都有测试;换成通用客户端会回退这些。截断的参数在模型层就抛 `LLMError`,不让 LangChain 当成 `invalid_tool_calls` 悄悄吞掉。HTTP 和超时异常从图里原样传出,`describe_model_error` 的类型判断不变。
- **模型、天气、地图这些不可序列化的依赖放运行时上下文**(`AgentContext`),不放 state。
- 追踪:LangSmith 追踪默认关闭,只有设置 `LANGSMITH_TRACING` 等环境变量才会开启;不要在 `backend/.env` 里设置,否则对话内容会发往第三方。

## Considered Options

- **用 `ToolNode` 或 `create_react_agent`**:`ToolNode` 并发执行一条回复里的多个工具调用,不满足顺序要求;预置智能体也没有"查询预算 + 只许提交行程"这种分阶段的工具提供。
- **checkpointer 保存对话**:见上。
- **`langchain-openai`**:见上;另外这台机器访问 PyPI 不稳定,多一个依赖要多一份风险。

## Consequences

- 依赖增加 `langgraph`、`langchain-core`(`backend/environment.yml`)。
- 测试用 `ScriptedChatModel`(`backend/tests/fakes.py`)脚本化模型回复,可以写一段文字后抛异常来模拟流到一半失败,并记录每次调用收到的消息和提供的工具名。
- 以后想让服务端保存对话历史,改成 checkpointer 即可复用现有的图,但要同时改前端的请求契约,需要推翻上面第一条决定。

> 后续:图在 1.1 起增加了条件边(行程同步见 ADR-0005),不再只有 `model` 与 `tools` 两个节点。本文原文不改。
>
> 后续:「会话存储不换成 LangGraph checkpointer」这条决定已被 [ADR-0012](0012-resumable-turns.md) 推翻。对话历史和 agent 状态改由 LangGraph 的 SQLite checkpointer 保存(`thread_id = conversation_id`),前端每轮只发新消息;会话元数据、行程、笔记和轮次状态仍在 `ConversationStore`。
