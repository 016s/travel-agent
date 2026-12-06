---
status: accepted
---

# 模型层改用 LangChain 的 ChatDeepSeek,只接 DeepSeek

之前 `app/llm/chat_model.py` 里自己实现了 `OpenAICompatChatModel`:用 httpx 直连 `/chat/completions`,
自己拼消息、自己解析 SSE、自己处理四类厂商怪癖(工具分片没有 `index`、每片重复工具名、参数被截断、
200 响应体或流里夹 error 对象),共 284 行,靠 `LLM_BASE_URL` / `LLM_MODEL` 切换 OpenAI 兼容厂商。

## 决定

- **换成 `langchain_deepseek.ChatDeepSeek`,删除手写实现。** 只接 DeepSeek 一家,所以用它的专用集成而不是
  `ChatOpenAI` + `base_url`:少一层配置,以后要接 R1 那类返回 `reasoning_content` 的模型时也不用另写解析。
  它继承自 langchain-openai 的 `BaseChatOpenAI`,工具调用、流式分片、错误类型都交给上游维护。
- **保留 `LLMConfig` 和 `LLM_BASE_URL`。** 变量名不变;指向代理或镜像时仍然可用。
  补记:之后 `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_MODEL` 三个都改成了必填、没有默认值(`LLMConfig` 里删掉了默认地址和默认模型名),
  README 的环境变量表同步改成「必填」。
- **显式设 `timeout=60` 和 `max_retries=0`。** SDK 默认不设超时、失败自动重试 2 次。在流式聊天里,重试表现为
  「很久没有任何输出」,比直接报错更让人困惑。1 分钟够一次正常的生成,超时就给用户「响应超时」。
- **模型是进程级单例。** 原来 `get_chat_model()` 每个请求都 new 一个模型对象,每个对象各自持有 HTTP 连接池
  且从不关闭(`_weather` / `_maps` 早就是单例,这里补上)。
- **错误识别改为对 SDK 异常分类。** `openai.APITimeoutError` / `APIConnectionError` / `AuthenticationError` /
  `PermissionDeniedError` / `RateLimitError` / `APIError` 各给一条中文提示;上下文超限仍靠
  `is_context_overflow` 匹配错误文字,SSE 的 `code: "context_too_long"` 契约不变(见 ADR-0003)。
- **截断的工具参数另外拦一道。** 手写版对工具参数做严格 `json.loads`,截断就报错。LangChain 不是:它会把截断的
  JSON 补成"看起来合法"的参数(实测 `{"q": "杭` → `{"q": "杭"}`,`invalid_tool_calls` 仍为空),补出来的调用会带着
  残缺数据执行。现在 `call_model` 用 `finish_reason == "length"` 判断输出被截断,此时一律报错、不执行工具。

## Considered Options

- **保留手写实现。** 控制力最强,但 284 行兼容代码和"学 LangGraph"的目标无关,新厂商的怪癖还得自己持续跟进。
- **`ChatOpenAI` + `base_url`。** 和"换环境变量就换厂商"的设计更贴合,但当前只打算接 DeepSeek,多出来的灵活性用不上。
- **`langchain.chat_models.init_chat_model`。** 同样是官方入口,但多一层字符串解析,出错时更绕。

## Consequences

- 少了 284 行要维护的协议代码;`langchain-deepseek`(`langchain-openai`、`openai`、`tiktoken`)进入依赖,
  并把 `langchain-core` 的最低版本抬到当前安装版本。
- **严格校验的覆盖面变窄了。** 现在只能识别"输出被截断"(finish_reason=length)和 LangChain 判定为非法的调用
  (`invalid_tool_calls`);如果厂商截断了输出却没把 finish_reason 标成 length,残参数会被当成正常调用执行。
  手写版对每个参数串做 `json.loads`,没有这个缺口。
- **「每片重复工具名」的处理还给了 SDK。** 实测在分片里重复名字时,ChatDeepSeek 会拼成
  `update_itineraryupdate_itinerary`;旧实现专门防过这一点。DeepSeek 真实响应是否重复名字没有实测过,
  如果以后出现工具名找不到,先查这里。
- 超限报错的措辞仍是猜的(见 ADR-0003 的"没有做的"),换实现没有改善这一点。
