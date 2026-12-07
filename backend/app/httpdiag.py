"""记录外部服务失败原因用的辅助函数。

只给出状态码或异常类型,绝不输出异常正文或 URL:地图服务的 key 在请求参数里,
httpx 的异常消息会带上完整 URL。
"""

import re
from collections.abc import Iterable


def describe_http_error(exc: Exception) -> str:
    """只给状态码或异常类型。不限 httpx:MCP 库用的是另一个 HTTP 库,异常也带 response。"""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return f"HTTP {status}"
    return type(exc).__name__


_SECRET_PATTERNS = (
    re.compile(r"sk-[\w*.\-]{6,}"),  # OpenAI 兼容服务商的 key,包括被部分打码的
    re.compile(r"Bearer\s+\S+", re.IGNORECASE),
)


def redact(text: str, secrets: Iterable[str | None] = (), limit: int = 300) -> str:
    """写日志前去掉密钥并截断:服务商的错误正文可能回显 key,也可能很长。"""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("***", text)
    return text if len(text) <= limit else text[:limit] + "…"
