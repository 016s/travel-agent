"""LLM 层的共用类型:模型报错、工具规格。消息、工具调用、模型接口都直接用 LangChain 的。"""

from typing import Any

from pydantic import BaseModel


class LLMError(Exception):
    """模型返回了无法解析的内容,或流中途报错。"""


class ContextLengthError(LLMError):
    """对话超出了模型的上下文长度。重试没有用:同样的历史还会再失败。消息不含上游原文。

    真实调用返回的是 SDK 的 BadRequestError,由 is_context_overflow 识别;这个异常留给
    对外接口层的测试直接模拟"上下文超限"这一种失败。
    """


class ToolSpec(BaseModel):
    """提供给模型的工具:名字、说明和参数的 JSON Schema。bind_tools 时转成 OpenAI 函数格式。"""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


# 厂商报"超出上下文长度"的常见措辞(OpenAI 兼容服务大多沿用)。DeepSeek 的确切报错文字还没有
# 实测过,所以多放几种;识别不出来时退回通用的"服务暂时不可用"提示,不会更糟。
_CONTEXT_MARKERS = (
    "context_length_exceeded",
    "context length",
    "context window",
    "maximum context",
    "too many tokens",
    "token limit",
    "tokens exceed",
    "exceeds the limit",
)


def is_context_overflow(exc: BaseException) -> bool:
    """这个错误是不是"超出了上下文长度"。按错误文字里的关键词识别,认不出来就当不是。"""
    code = getattr(exc, "code", None)
    if isinstance(code, str) and "context" in code.lower():
        return True
    lowered = str(exc).lower()
    return any(marker in lowered for marker in _CONTEXT_MARKERS)
