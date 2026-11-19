"""LLM 层的共用类型:模型报错、工具规格。消息、工具调用、模型接口都直接用 LangChain 的。"""

from typing import Any

from pydantic import BaseModel


class LLMError(Exception):
    """模型返回了无法解析的内容,或流中途报错。"""


class ContextLengthError(LLMError):
    """对话超出了模型的上下文长度。重试没有用:同样的历史还会再失败。消息不含上游原文。"""


class ToolSpec(BaseModel):
    """提供给模型的工具:名字、说明和参数的 JSON Schema。bind_tools 时转成 OpenAI 函数格式。"""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema
