"""聊天模型:LangChain 的 ChatDeepSeek。本项目只接 DeepSeek 一家厂商。

它继承自 langchain-openai 的 BaseChatOpenAI,所以 OpenAI 兼容的 chat/completions、工具调用、
流式分片、错误类型都由官方维护,我们不再自己解析报文。换厂商时才会考虑 ChatOpenAI + base_url。
"""

import httpx
from langchain_deepseek import ChatDeepSeek

from .config import LLMConfig

# 一次调用的上限。SDK 默认不设超时,上游卡住会把整条聊天流挂在那里
TIMEOUT_SECONDS = 60.0


def build_chat_model(
    config: LLMConfig, *, http_async_client: httpx.AsyncClient | None = None  #这里的*表示后面的参数传入时需要表明参数名
) -> ChatDeepSeek:                            #http_async_client这个参数只能是：后面的两种类型，默认为None,也就是可以不传入这个参数
    """按配置造模型。http_async_client 用于测试注入假传输层,生产环境传 None。"""
    return ChatDeepSeek(
        model=config.model,
        base_url=config.base_url,
        api_key=config.api_key,
        timeout=TIMEOUT_SECONDS,
        # 不用 SDK 的自动重试:429/5xx 时它会静默退避重试几十秒,聊天流那边只是一直没有输出。
        # 失败要尽快变成一条用户看得懂的提示(见 main.describe_model_error)
        max_retries=0, #请求失败后最多自动重试几次
        http_async_client=http_async_client, #
    )
