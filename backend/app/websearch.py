"""联网搜索(#24):DeepSeek 的 Search 接口,以及让模型查询现实信息的 web_search 工具。

用来查开放时间、门票、闭馆通知这类会变的现实信息。服务端把结果整理成"摘要 + 链接 + 日期"
交给模型,并记下本轮搜到过哪些链接:模型之后提交行程时只能引用这些链接(见 itinerary.with_verified_facts),
自己编的来源一律丢掉,改成「未确认」。

Search 接口只覆盖有结果的请求计费(每千次 5 元),所以不做无意义的重复查询。
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from urllib.parse import urlparse

import httpx

from .llm import ToolSpec

logger = logging.getLogger(__name__)

SEARCH_PATH = "/v1/tools/search"
RESULTS_PER_SEARCH = 6  # 给模型看的结果条数上限:够挑,又不至于撑大上下文


class SearchError(Exception):
    """搜索失败(网络、鉴权、限流、服务出错)。文案由我们自己写,不含密钥和上游细节。"""


@dataclass
class SearchResult:
    title: str
    url: str
    summary: str  # 长摘要,给模型读
    snippet: str  # 短摘要,给界面
    site_name: str | None
    date: str | None  # 页面发布日期 YYYY-MM-DD;未知为 None
    authority: int  # 0~4,-1 未知。是网站整体的权威性,不等于官方
    relevance: float = 0.0  # 接口的 rerank_score,0~3:这条结果和搜索词有多相关(综合相关性、权威性、时效性)


class WebSearch(Protocol):
    async def search(self, query: str, count: int = RESULTS_PER_SEARCH) -> list[SearchResult]: ...


WEB_SEARCH_TOOL = ToolSpec(
    name="web_search",
    description=(
        "联网搜索会变化的现实信息:景点的开放时间、门票价格、闭馆或临时调整的通知等。"
        "返回每条结果的摘要、链接和日期。写进行程前先搜索;搜不到可靠来源时,这项信息要写「未确认」,"
        "不能凭印象填。搜索词要具体,带上景点全名和要查的内容,例如「成都博物馆 开放时间 门票」。"
    ),
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string", "description": "搜索词,不超过 60 个字"}},
        "required": ["query"],
    },
)


class DeepSeekSearch:
    def __init__(self, base_url: str, api_key: str, client: httpx.AsyncClient | None = None) -> None:
        self._url = base_url.rstrip("/") + SEARCH_PATH
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=20)

    async def search(self, query: str, count: int = RESULTS_PER_SEARCH) -> list[SearchResult]:
        try:
            response = await self._client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
                json={"query": query[:128], "count": count},
            )
        except httpx.HTTPError as e:
            raise SearchError("联网搜索暂时连不上") from e
        if response.status_code != 200:
            logger.warning("联网搜索返回 HTTP %s", response.status_code)
            raise SearchError(_status_text(response.status_code))
        try:
            rows = response.json()["results"]
        except (ValueError, KeyError, TypeError) as e:
            raise SearchError("联网搜索返回的内容无法解析") from e
        return [_to_result(r) for r in rows]


_CHINA = timezone(timedelta(hours=8))  # 国内旅游助理,页面日期按中国时区算(中国没有夏令时)


def _china_date(stamp: str | None) -> str | None:
    """搜索结果里的发布时间是 UTC 的 RFC 3339,取日期要按中国时区:UTC 的 16:00 在中国已经是第二天。"""
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).astimezone(_CHINA).date().isoformat()
    except ValueError:
        return stamp[:10] or None


def _status_text(status: int) -> str:
    if status == 402:
        return "联网搜索的账号余额不足"
    if status == 401:
        return "联网搜索认证失败,请检查后端配置的 API Key"
    if status == 429:
        return "联网搜索太频繁,请稍后再试"
    return "联网搜索暂时不可用"


def _to_result(row: dict) -> SearchResult:
    return SearchResult(
        title=row.get("title") or "",
        url=row.get("url") or "",
        summary=row.get("summary") or row.get("snippet") or "",
        snippet=row.get("snippet") or "",
        site_name=row.get("site_name"),
        date=_china_date(row.get("date")),
        authority=row.get("authority", -1),
        relevance=float(row.get("rerank_score") or 0.0),
    )


def age_text(page_date: str | None, today: date) -> str:
    """页面日期距今多久,给模型判断新旧用:「约 3 年前」「约 5 个月前」「不到 1 个月前」。日期未知就说未知。"""
    if not page_date:
        return "日期未知"
    try:
        days = (today - date.fromisoformat(page_date)).days
    except ValueError:
        return "日期未知"
    if days < 30:
        return "不到 1 个月前"
    if days < 365:
        return f"约 {days // 30} 个月前"
    return f"约 {days // 365} 年前"


def format_results(query: str, results: list[SearchResult]) -> str:
    """给模型看的搜索结果:每条一块,带链接、页面日期(和距今多久)、相关度。官方来源标「官方」;
    结果里一个官方来源都没有时明确告诉模型,它写进行程时就知道这些不是官方的。
    相关度和新旧只是判断的依据,取舍交给模型:它要自己看这条是不是在说要查的地方、够不够新。"""
    if not results:
        return f"搜索「{query}」没有找到结果。这项信息要写「未确认」,不要凭印象填。"
    blocks = []
    today = date.today()
    for i, r in enumerate(results, 1):
        site = r.site_name or urlparse(r.url).netloc
        when = f"{r.date},{age_text(r.date, today)}" if r.date else "日期未知"
        badge = "【官方】" if is_official(r.url) else ""
        blocks.append(
            f"[{i}] {badge}{r.title}\n来源:{site}({when});相关度 {r.relevance:.1f}/3\n"
            f"链接:{r.url}\n摘要:{r.summary}"
        )
    note = ""
    if not any(is_official(r.url) for r in results):
        note = "没有找到官方来源(政府网站、景区官网),以下都是非官方的;写进行程时在内容里说明是非官方来源。\n"
    return f"搜索「{query}」的结果(今天是 {date.today().isoformat()}):\n{note}\n" + "\n\n".join(blocks)


# 景区、博物馆自己的官网。.gov.cn 之外的官网没法靠域名规则认出来(很多是 .org.cn、.com),
# 这里只收实际搜索里确认过是官网的,宁可少标「官方」也不误标。要加新的,先搜一次确认再加。
OFFICIAL_SITES = frozenset(
    {
        "dpm.org.cn",  # 故宫博物院
        "panda.org.cn",  # 成都大熊猫繁育研究基地
    }
)


def is_official(url: str) -> bool:
    """来源是否官方:政府网站(.gov.cn,含各级文旅局),或名单里确认过的景区官网。
    Search 接口的 authority 只说明网站整体权威,媒体和票务平台也很高,不能当官方用。"""
    host = (urlparse(url).hostname or "").lower()
    return host.endswith(".gov.cn") or host == "gov.cn" or any(
        host == site or host.endswith("." + site) for site in OFFICIAL_SITES
    )


MAX_QUERY_CHARS = 128  # Search 接口对搜索词的长度限制
_OFFICIAL_SUFFIX = " site:gov.cn"


def official_query(query: str) -> str:
    """同一个搜索词限定到政府网站的版本:先搜官方,搜不到再搜全网。
    先截短再加限定,免得接口按长度上限截断时把 site: 切掉。"""
    return query[: MAX_QUERY_CHARS - len(_OFFICIAL_SUFFIX)] + _OFFICIAL_SUFFIX


STRONG_RELEVANCE = 1.5  # 接口自己的说法:相关度 ≥ 1.5 是优质结果
MAX_MERGED_RESULTS = 8  # 官方和全网合并后最多给模型看这么多条,免得撑大上下文


async def search_official_first(web_search: WebSearch, query: str) -> list[SearchResult]:
    """尽量找到最好的来源:先把搜索限定到政府网站(site:gov.cn)搜一次。官方结果里有优质的(相关度够高)
    就只用官方;没有,或者官方结果都不太相关,再搜一遍全网,把全网结果接在官方后面(去重,总数有上限),
    免得政府网站上几条不相关的页面把景区自己的页面、更新的公告挡住。
    模型自己已经写了 site: 时不再限定,按它的意思搜一次。一次搜索最多消耗两次请求。"""
    if "site:" in query:
        return await web_search.search(query)
    try:
        official = [r for r in await web_search.search(official_query(query)) if is_official(r.url)]
    except SearchError:
        official = []  # 官方搜索失败(限流、超时)不该让整次搜索落空:退回搜全网,全网也失败才报错
    if any(r.relevance >= STRONG_RELEVANCE for r in official):
        return official
    try:
        web = await web_search.search(query)
    except SearchError:
        if official:
            return official  # 补搜失败也不丢掉已经有的官方结果
        raise
    seen = {r.url for r in official}
    return [*official, *(r for r in web if r.url not in seen)][:MAX_MERGED_RESULTS]
