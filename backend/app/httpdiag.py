"""记录外部服务失败原因用的辅助函数。

只给出状态码或异常类型,绝不输出异常正文或 URL:高德的 key 在请求参数里,
httpx 的异常消息会带上完整 URL。
"""

import httpx


def describe_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__
