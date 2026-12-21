---
status: accepted
---

# 可续跑的轮次:checkpointer、后台执行和自动重试

以前一轮对话绑在 HTTP 请求上:前端每轮发送完整历史,`POST /api/chat` 的流一断,后台的执行也跟着停;进程崩溃或重启后,那一轮就没了。这篇记录把它改成可续跑:客户端断开/刷新不打断执行、进程重启后从最后一个完成的节点续跑、模型瞬时错误自动重试。它推翻了 [ADR-0002](0002-langgraph-agent-runtime.md) 里「会话存储不换成 LangGraph checkpointer」的决定。

## 决定

- **完全切换 checkpointer。** LangGraph 的 SQLite checkpointer 成为 agent 对话状态和消息历史的唯一来源,`thread_id = conversation_id`。前端每轮只发新消息和 `conversation_id`,不再传完整历史。`ConversationStore` 继续管会话列表、owner、`itinerary` / `agent_itinerary`、笔记、标题;去掉 `messages` 表。`GET /api/conversations/{id}` 从 checkpoint 读消息(只给用户和助手的文字,过滤工具结果和内部消息),再合并业务数据。不做老会话迁移。
- **checkpoint 保留完整历史;给模型的窗口在 `model` 节点内截取**(`trim_history`,50k 字符)。`refresh_instruction` 这类只给本次运行看的指令不进对话历史。
- **执行与 HTTP 请求解耦。** 发消息/重新生成时在后台任务里跑图(`asyncio.create_task`),客户端断开只取消 SSE 生成器,不取消执行。`TurnChannel` 保存快照(状态、已生成文字、工具进度、重试信息)并向订阅者推增量;POST 处理器在返回流之前订阅,不会漏事件。单进程部署,活跃轮次状态放内存。
- **接口形态:** `POST /api/chat` 请求体 `{conversation_id?, message?, itinerary?, sync?, create_conversation?}`,直接返回该轮的 SSE 流;`POST /api/conversations/{id}/regenerate` 重跑最新失败轮,也返回 SSE;`GET /api/conversations/{id}/events` 用于刷新/断线后接上活跃轮次,先推 `snapshot`(状态、已生成文字、工具进度、重试信息),再推增量,没有活跃轮次时只发最新一轮快照。新增 `snapshot`、`retry` 事件。同一会话已有活跃轮次时 POST 返回 409。
- **每轮状态落库(`turns` 表):** `running` / `failed` / `done`、错误信息、`error_code`、失败节点、半截输出 `partial_text`、是否同步轮次 `sync`。`GET /api/conversations/{id}` 多返回最后一轮摘要 `turn`。
- **以节点为边界恢复。** 节点失败后 `state.next` 指向失败节点,`graph.astream(None, config)` 从该节点续跑;流式中出错时半截输出不作为权威状态,checkpoint 保留上一个已完成节点。失败轮次的半截文字存在 `turns` 表,在 `messages` 里标 `unfinished` 只读展示「未完成」;只有最新一轮且失败态显示错误和「重新生成」按钮,更早的失败轮次只读。`context_too_long` 继续走「带当前行程开启新对话」引导,不显示重新生成;`sync_failed` 整轮不算开始,消息退回输入框;同步轮次失败不单独给重新生成(再点「同步」即可,`agent_itinerary` 只在成功后更新)。
- **副作用工具拆成每步一个 checkpoint。** 查询批量仍在一个节点(只读、可重跑);`save_note` / `save_inference` / `update_itinerary` 按原顺序一次只执行一个(`tool_state` 记录进度,`_after_tools` 路由回 `tools` 节点),每步完成即落盘,恢复只重跑未完成的那一个。接受「副作用已发生但 checkpoint 未写完」的极小窗口。
- **进程重启恢复:** FastAPI lifespan 启动时扫描 `turns` 表里 `running` 的轮次并在后台续跑;请求路径(`GET conversation` / `GET events`)再兜底检查一遍。续跑前核对 checkpoint 是否已到 END(`state.next` 为空),已到则直接按完成处理,不再调模型。
- **自动重试:** 瞬时性错误自动重试 2 次(退避 1s / 4s);手动「重新生成」不限次数。瞬时性错误 = 模型网络超时、连接失败、限流、5xx、流意外断开、节点内意外异常;不重试 `context_too_long`、`sync_failed`、4xx 校验错误、认证/权限错误、`LLMError`(内容无法解析/截断工具调用)。重试时上一次流出的半截文字作废,前端清掉并显示「正在重试 (1/2)…」。
- **存储位置:** checkpoint 和业务表共用现有 SQLite 文件(`TRAVEL_DB_PATH`,容器 `/data/travel.db`),开启 WAL 和 `busy_timeout`。新增依赖 `langgraph-checkpoint-sqlite`(和 `aiosqlite`)。
- **为什么不用 `AsyncSqliteSaver`:** 它的 aiosqlite 连接绑定在创建它的 event loop 上,而测试里的 TestClient 每个请求可能开一个新 loop;`turns.ThreadedSqliteSaver` 把同步 `SqliteSaver` 的方法放到线程里跑,自带锁,单进程部署跨 loop 没问题。
- **checkpoint 反序列化白名单:** 图状态里的行程 pydantic 模型登记在 `JsonPlusSerializer(allowed_msgpack_modules=…)`,避免未来版本默认阻断。
- **前端重连:** 刷新后若 `turn.status === 'running'` 自动连 `GET events`;收流中断自动重连,退避 1s/2s/4s 最多 3 次,成功时用快照整体替换本地半截文字;用尽后提示「连接中断」并提供「重新连接」按钮。显示「正在恢复连接…」「正在重试 (1/2)…」。运行中输入框、发送、同步、编辑都禁用。重新生成完成后从服务端重新拉取对话消息。

## Considered Options

- **保留前端传历史,只把后台执行和重试加上。** 否决:进程重启后要续跑必须有服务端权威的图状态,checkpointer 正好提供;继续维护两份历史会让恢复和「以服务端落盘为准」变得复杂。
- **在内存里保存事件日志,刷新后精确回放。** 否决:快照(状态 + 已生成文字 + 工具进度)加增量已足够;精确回放要额外持久化事件,收益小。
- **不做启动扫描,等用户打开会话再恢复。** 否决:没人打开会话时那一轮永远停在 running;启动扫描加请求兜底两处都有。
- **把副作用工具也并在一批里执行。** 否决:中途失败会重跑整批,已记的笔记、已提交的行程可能重复;拆成每次调用一个 checkpoint 后只重跑没做完的那个。
- **自动重试次数更多。** 用户明确要一个自动上限、手动不限;2 次(1s/4s)足够覆盖瞬时抖动,又不至于在服务真挂时拖很久。

## Consequences

- 对话历史只存在 checkpoint;`store` 的 `messages` 表删除。旧会话消息不迁移。
- 新依赖 `langgraph-checkpoint-sqlite`、`aiosqlite`(`backend/environment.yml`)。
- 所有请求测试改成每个测试独立 SQLite 文件(`conftest.py`),并用 `thread_helpers.seed_messages` 往线程里预置历史。
- `GET /api/conversations/{id}` 的 `messages` 里,失败轮次的半截文字带 `unfinished: true` 标记(来自 `turns` 表,不是 checkpoint 的权威消息)。
- 前端请求体去掉 `messages`,改为 `message`;新增 `initialTurn`、自动重连、失败态和「重新生成」按钮。
- 单进程部署的假设仍然成立:活跃轮次通道和后台任务都在进程内存里,多进程部署需要额外协调(未做)。
