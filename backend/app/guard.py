"""公开部署的保护(ADR-0010):访问口令、按浏览器隔离会话、按 IP 限流。

只在配置了环境变量 ACCESS_CODE 时才启用(下面叫「公开部署模式」)。没配置时什么都不拦:
本机开发、测试和以前完全一样。三道保护解决的是同一个问题——网址一旦发给别人,
任何拿到它的人都能花你的 DeepSeek、联网搜索和腾讯地图额度,也能看到别人的行程:

1. 访问口令:除健康检查和口令校验外,所有接口都要带 X-Access-Code。
2. 会话隔离:浏览器自己生成一个随机 id(X-Client-Id),会话记在这个 id 名下,只有它能看到、改、删。
   这不是登录,id 只是「谁的」的标记;它是 128 位随机数,别人猜不到。
3. 限流:按 IP 限制聊天、导出 PDF、路线图的频率和每天次数,聊天另有全站每天的总数,
   额度和费用有上限,不会被一个人刷光。

限流记在进程内存里,所以后端只能跑一个进程(重启后计数清零)。IP 取自 request.client.host:
前面有 nginx 时,要让 uvicorn 带 --proxy-headers,并且 nginx 用 $remote_addr 覆盖 X-Forwarded-For,
不能把客户端自己发来的值接着往后传(否则谁都能伪造 IP 绕过限流)。
"""

import hmac
import logging
import os
import re
import time
from collections import deque

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

ACCESS_HEADER = "X-Access-Code"
CLIENT_HEADER = "X-Client-Id"
# 这两个接口不要口令:健康检查给部署探活用;口令校验就是用来问「这个口令对不对」的
OPEN_PATHS = frozenset({"/api/health", "/api/access"})
_CLIENT_ID = re.compile(r"[0-9a-f]{32}")

# 口令输错这么多次,这个 IP 就被锁一段时间(连对的口令也不收):防止一个个试
MAX_WRONG_CODES = 10
WRONG_CODE_WINDOW = 600.0

MINUTE = 60.0
DAY = 86400.0

# 每个 IP 每分钟 / 每天的次数上限。聊天一轮可能连查好几个外部服务,所以最严;
# 导出 PDF 每次最多花「天数」次静态图额度;路线图每次花一次静态图或一批地点解析额度
DEFAULT_LIMITS = {
    "chat": (8, 80),
    "export": (5, 40),
    "map": (20, 300),
}
DEFAULT_CHAT_PER_DAY_TOTAL = 400  # 全站每天最多这么多轮聊天(所有访客加起来)


def _access_code() -> str:
    return (os.environ.get("ACCESS_CODE") or "").strip()


MIN_CODE_LENGTH = 8  # 口令太短的话,即使有锁定也容易被猜到


def check_deploy_config() -> None:
    """部署用的 docker-compose 设了 REQUIRE_ACCESS_CODE=1:这时没配口令或口令太短就拒绝启动。
    不然忘了配 ACCESS_CODE 的演示站会悄悄变成谁都能用、谁都能花你额度的站。本机开发不设它,不受影响。"""
    if not os.environ.get("REQUIRE_ACCESS_CODE"):
        return
    code = _access_code()
    if not code:
        raise RuntimeError("公开部署必须配置 ACCESS_CODE(访问口令),没有配置所以拒绝启动。写在 backend/.env 里。")
    if len(code) < MIN_CODE_LENGTH:
        raise RuntimeError(f"ACCESS_CODE 太短(至少 {MIN_CODE_LENGTH} 个字符),拒绝启动。")


def public_mode() -> bool:
    """是否在公开部署模式:配了 ACCESS_CODE 就是。每次都读环境变量,测试里改了马上生效。"""
    return bool(_access_code())


def _int_env(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


class SlidingWindow:
    """滑动窗口计数:最近 window 秒内同一个 key 出现了几次。只在事件循环里用(依赖都写成 async),不用加锁。"""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = {}

    def _recent(self, key: str, window: float, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - window:
            hits.popleft()
        return hits

    def count(self, key: str, window: float, now: float | None = None) -> int:
        return len(self._recent(key, window, time.monotonic() if now is None else now))

    def allow(self, key: str, limit: int, window: float, now: float | None = None) -> bool:
        """还没超过 limit 就记一次并返回 True;超过了返回 False(不记)。"""
        now = time.monotonic() if now is None else now
        hits = self._recent(key, window, now)
        if len(hits) >= limit:
            return False
        hits.append(now)
        if len(self._hits) > 10_000:  # 访客很多时清掉已经过期的 key,免得内存一直涨
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - DAY}
        return True

    def record(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        self._recent(key, DAY, now).append(now)

    def clear(self) -> None:
        self._hits.clear()


_limiter = SlidingWindow()
_wrong_codes = SlidingWindow()


def reset() -> None:
    """清空所有计数(测试用)。"""
    _limiter.clear()
    _wrong_codes.clear()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _too_many(message: str, retry_after: float) -> HTTPException:
    return HTTPException(
        status_code=429, detail=message, headers={"Retry-After": str(max(1, int(retry_after)))}
    )


def code_is_valid(request: Request) -> bool:
    """请求带的口令对不对。没配 ACCESS_CODE 总是对。口令输错太多次的 IP 先被锁(抛 429)。
    比较用 hmac.compare_digest:耗时和错在第几位无关,不能靠响应时间一位位猜。"""
    expected = _access_code()
    if not expected:
        return True
    ip = client_ip(request)
    if _wrong_codes.count(ip, WRONG_CODE_WINDOW) >= MAX_WRONG_CODES:
        logger.warning("访问口令输错次数太多,暂时锁定 %s", ip)
        raise _too_many("口令输错次数太多,请稍后再试", WRONG_CODE_WINDOW)
    given = request.headers.get(ACCESS_HEADER, "").strip()
    if not given:
        return False  # 没带口令只是还没输入,不算输错
    if hmac.compare_digest(given.encode(), expected.encode()):
        return True
    _wrong_codes.record(ip)
    return False


async def require_access(request: Request) -> None:
    """所有接口的全局依赖:公开部署模式下没有正确的口令就 401。"""
    if not public_mode() or request.url.path in OPEN_PATHS:
        return
    if not code_is_valid(request):
        raise HTTPException(status_code=401, detail="需要访问口令")


async def client_owner(request: Request) -> str | None:
    """这个浏览器的 id,会话记在它名下。不在公开部署模式时返回 None:不隔离,所有会话大家都看得到。"""
    if not public_mode():
        return None
    value = request.headers.get(CLIENT_HEADER, "")
    if not _CLIENT_ID.fullmatch(value):
        raise HTTPException(status_code=400, detail="缺少或无法识别的浏览器标识")
    return value


def _limit(request: Request, name: str) -> None:
    if not public_mode():
        return
    per_minute, per_day = DEFAULT_LIMITS[name]
    if name == "chat":
        per_minute = _int_env("LIMIT_CHAT_PER_MINUTE", per_minute)
        per_day = _int_env("LIMIT_CHAT_PER_DAY", per_day)
    ip = client_ip(request)
    if not _limiter.allow(f"{name}/min/{ip}", per_minute, MINUTE):
        raise _too_many("请求太频繁,请稍等一会儿再试", MINUTE)
    if not _limiter.allow(f"{name}/day/{ip}", per_day, DAY):
        raise _too_many("你今天的使用次数已经用完,请明天再试", DAY)
    if name == "chat" and not _limiter.allow(
        "chat/day/*", _int_env("LIMIT_CHAT_PER_DAY_TOTAL", DEFAULT_CHAT_PER_DAY_TOTAL), DAY
    ):
        raise _too_many("今天这个演示站的总使用次数已经用完,请明天再试", DAY)


async def limit_chat(request: Request) -> None:
    _limit(request, "chat")


async def limit_export(request: Request) -> None:
    _limit(request, "export")


async def limit_map(request: Request) -> None:
    _limit(request, "map")
