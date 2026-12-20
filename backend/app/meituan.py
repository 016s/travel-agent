"""美团旅行助手(skill):查餐厅、酒店、景点和门票、打卡地点,结果带大众点评链接。

美团官方给的是一个命令行工具(npm 包 `@meituan-travel/ht-ai`,说明见「api-docs/美团Skill_12_Markdown」),
它做的事只有一件:向 MEITUAN_URL 发一个 HTTP 请求。读过包里的代码(只读文本,没有运行)之后,后端直接发同样的
请求,不需要装 Node 和那个包,也就不会让第三方的 npm 代码碰到我们的 Token:

    POST MEITUAN_URL
    Authorization: <Token>             (官方 CLI 就是这样放的,没有 Bearer)
    {"city": ..., "query": ..., "originQuery": ..., "channel": "meituan-developer"}

输入是一句自然语言,返回 {code, msg, data}:data 是一段 Markdown,商家名是带大众点评短链接的链接,
价格里的 X 是对方的脱敏占位符(原样保留,不能还原)。这个路径来自官方 CLI,不是公开文档里写明的接口,
所以出错时要如实告诉模型,不能假装成功。

只做只读查询。这份 Token 对应的服务还能订酒店、机票,这里一概不接。

不展示图片:结果里的图片被去掉,只留链接,点开是介绍这个地方的网页(ADR-0009);
美团的短链接在电脑上只会唤起 App,所以换成搜索链接(见 placelinks)。
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .httpdiag import describe_http_error, redact
from .llm import ToolSpec
from .placelinks import is_app_short_link, is_product_title, search_link
from .websearch import OUTSIDE_MATERIAL_NOTE

logger = logging.getLogger(__name__)

MEITUAN_URL = "https://mcp-open-cater.meituan.com/v1/api/voyage/openapi/query"
CHANNEL = "meituan-developer"
# 实际常常十几秒;官方文档说最长 1~2 分钟,官方 CLI 的超时是 120 秒
TIMEOUT_SECONDS = 100


class MeituanError(Exception):
    """美团查询失败。文案由我们自己写、不含 Token 和上游细节,是写给模型看的:说清楚出了什么事、该怎么办。

    kind:auth 认证失败(配置问题,别再试)/ rate_limit 被限流 / timeout 超时 / network 连不上 /
    unavailable 服务出错 / empty 没有结果 / bad_response 返回内容无法解析。"""

    def __init__(self, message: str, kind: str = "unavailable") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass
class PlaceLink:
    title: str
    url: str


@dataclass
class MeituanResult:
    text: str  # 去掉图片之后的 Markdown
    links: list[PlaceLink] = field(default_factory=list)  # 文中出现的链接,按出现顺序、去重


class MeituanSearch(Protocol):
    async def query(self, city: str, query: str) -> MeituanResult: ...


SEARCH_MEITUAN_TOOL = ToolSpec(
    name="search_meituan",
    description=(
        "查美团和大众点评上的真实商家信息(只限中国境内):餐厅和美食、酒店、景点和门票、打卡地点、周边玩乐。"
        "输入一句自然语言,越具体越好,带上地点和需求,例如「宽窄巷子附近评分高的火锅」「春熙路附近 500 元以内的酒店」"
        "「成都大熊猫基地的门票怎么买」。返回推荐、距离、评分、价格,每个商家带一个大众点评链接。"
        "价格里的 X 是对方的脱敏占位符,原样转述,不要还原成具体数字。一次查询要十几秒,不要为一个问题反复查。"
        "景点之间的路程耗时用 get_route,不要用这个。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "city": {"type": "string", "description": "要查的中国城市名,如「成都」"},
            "query": {"type": "string", "description": "一句自然语言的问题,不超过 100 个字"},
        },
        "required": ["city", "query"],
    },
)

PRICE_NOTE = (
    "价格里的 X(如 ￥1XX起/晚)是美团对数字做的脱敏占位符:原样转述,不要还原、猜测或写成具体数字。"
    "评分、距离等数字也都以这里的为准,不要自己改。"
)
LINK_NOTE = (
    "文中的链接是电脑上点得开的搜索链接(点开是搜「店名 城市 大众点评」,结果里就是大众点评的网页),"
    "不是商家页本身:介绍给用户时说「点开搜索大众点评」,不要说成直达商家页。"
    "购票、商品类的链接美团只能在 App 里买、没有网页版,已经去掉,只留下名称和价格;用户想买请他到美团或大众点评 App 里买。"
)

_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"(?<!!)\[([^\]]+)\]\((https?://[^\s)]+)\)")
_NOISE = re.compile(r"</?answer>")
_BLANK_RUN = re.compile(r"\n{3,}")


def _clean_title(raw: str) -> str:
    """链接标题去掉加粗标记和 Markdown 转义,如 **艺龙安云酒店\\(成都店\\)** -> 艺龙安云酒店(成都店)"""
    title = raw.replace("**", "").replace("\\(", "(").replace("\\)", ")")
    return " ".join(title.split())


def parse_answer(data: str, city: str = "") -> MeituanResult:
    """把美团返回的 Markdown 整理成给模型看的文本和链接清单:
    - 去掉图片(不展示图片)和多余的标签;
    - 美团的 dpurl.cn 短链接只会唤起 App,电脑上打不开:地点换成「搜 店名 城市 大众点评」的搜索链接
      (见 placelinks);购票、商品类的链接去掉地址、留下文字。文字里的链接和清单里的一起换,
      模型在聊天里复述时用户点开的也是能用的。"""
    text = _NOISE.sub("", _IMAGE.sub("", data))
    text = _BLANK_RUN.sub("\n\n", "\n".join(line.rstrip() for line in text.splitlines())).strip()
    links: list[PlaceLink] = []
    seen: set[str] = set()

    def convert(match: re.Match[str]) -> str:
        raw, url = match.group(1), match.group(2)
        title = _clean_title(raw)
        if is_app_short_link(url):
            replacement = None if is_product_title(title) else search_link(title, city)
            if replacement is None:
                return raw  # 只留文字
            url = replacement
        if url not in seen:
            seen.add(url)
            links.append(PlaceLink(title, url))
        return f"[{raw}]({url})"

    return MeituanResult(_LINK.sub(convert, text), links)


def format_meituan(city: str, query: str, result: MeituanResult) -> str:
    """给模型看的结果:外部内容的提醒、价格占位符的提醒,然后是美团的回答。"""
    return f"在美团和大众点评查「{city}」的「{query}」:\n{OUTSIDE_MATERIAL_NOTE}\n{PRICE_NOTE}\n{LINK_NOTE}\n\n{result.text}"


# JSON 里的失败信息(msg)带这些词,说明是 Token 的问题(官方 SKILL 里的鉴权失败关键词)
_AUTH_WORDS = ("鉴权", "令牌", "token", "Token", "未设置", "access", "无效", "key")


class MeituanTravel:
    def __init__(self, token: str, client: httpx.AsyncClient | None = None, timeout: float = TIMEOUT_SECONDS) -> None:
        self._token = token
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._timeout = timeout

    async def query(self, city: str, query: str) -> MeituanResult:
        payload = {"city": city, "query": query, "originQuery": query, "channel": CHANNEL}
        headers = {"Authorization": self._token, "Content-Type": "application/json"}
        try:
            response = await self._client.post(MEITUAN_URL, json=payload, headers=headers, timeout=self._timeout)
        except httpx.TimeoutException:
            logger.warning("美团查询超时")
            raise MeituanError("美团查询超时了(这类查询偶尔要一两分钟),可以换个问法或稍后再试", "timeout") from None
        except httpx.HTTPError as e:
            logger.warning("美团请求失败:%s", describe_http_error(e))  # 不带上异常正文
            raise MeituanError("连不上美团服务,请稍后再试", "network") from None

        status = response.status_code
        if status in (401, 403):
            logger.warning("美团认证失败 HTTP %s", status)
            raise MeituanError("美团认证失败:后端配置的 MEITUAN_API_KEY 无效或没有权限。这是配置问题,这一轮不要再查了", "auth")
        if status == 429:
            raise MeituanError("美团查询太频繁被限流了,稍后再试,这一轮先用别的办法", "rate_limit")
        if status != 200:
            logger.warning("美团返回 HTTP %s", status)
            raise MeituanError("美团服务暂时不可用,请稍后再试", "unavailable")

        try:
            data = response.json()
            code, message, answer = data["code"], str(data.get("msg") or ""), data.get("data")
        except (ValueError, KeyError, TypeError):
            raise MeituanError("美团返回了无法识别的内容", "bad_response") from None
        if code != 0:
            logger.warning("美团返回错误 code=%s msg=%s", code, redact(message, [self._token]))
            if any(word in message for word in _AUTH_WORDS):
                raise MeituanError("美团认证失败:后端配置的 MEITUAN_API_KEY 无效或没有权限。这是配置问题,这一轮不要再查了", "auth")
            raise MeituanError("美团查询没有成功,可以换个问法再试", "unavailable")
        if not isinstance(answer, str) or not answer.strip():
            raise MeituanError("美团没有找到相关结果,可以换个问法或把范围说得更具体", "empty")
        return parse_answer(answer, city)
