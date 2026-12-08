"""「了解更多」链接怎么在电脑上点开(ADR-0009 的补充)。

美团给的链接是 dpurl.cn 短链接。点开它会先到一个「唤起美团 App」的中转页,页面里只有 imeituan:// 开头的
App 内部地址,没有网页版的备用地址,所以在电脑上只会去开 App、打不开网页。

大众点评的网页版(店铺页、搜索页)没登录时都会跳到登录页;App 地址里的店铺编号是美团自己的编号,和大众点评
网页上的店铺编号是不是同一个数,没法证实,拼出来的网址可能指到别的店。所以不拼店铺页地址,改成搜索链接:
点开是用浏览器搜「店名 城市 大众点评」,结果里就是大众点评的网页。任何电脑浏览器都能用,不需要登录,不会指错店,
代价是多点一下。

搜索引擎用 360 搜索。2026-12-08 拿「蜀大侠火锅 成都 大众点评」等真实查询逐个试过:百度对脚本请求弹「安全验证」
(而且发几次请求之后,同一网络下的浏览器也可能碰到),必应搜出来的是「蜀(汉字)_百度百科」之类完全不相关的,
搜狗直接拦截;360 没有拦截,结果对得上(餐厅和景点搜到大众点评的页面,酒店搜到携程、艺龙上这家酒店的页面)。
引擎只写在 SEARCH_URL 里,想换改这一处和 _ENGINES。

购票、商品这类链接(标题带价格,如「【成人票】上午场 ¥55」)是美团自己的商品,没有网页版,也没有对应的搜索,
链接去掉,文字留着,让助手还能转述价格。
"""

import re
from urllib.parse import parse_qs, urlparse

SEARCH_URL = "https://www.so.com/s?q="
# 认得出是我们自己拼的搜索链接的引擎:域名 -> 放搜索词的参数名
_ENGINES = {"so.com": "q", "baidu.com": "wd"}  # baidu 是为了认得出以前可能生成过的
NAME_LIMIT = 60

# 标题里带价格、以【开头(【成人票】)、或者是「其他符合要求的商品」的,是商品,不是一个地方
_PRODUCT = re.compile(r"[¥￥]|^\s*【|商品")
# 链接里会截断 Markdown 或改变含义的符号转义掉;中文原样保留,模型复制链接时不容易抄错
_ESCAPE = re.compile(r"[%&#+()\[\]<>\"'\\?=;/]")


def is_app_short_link(url: str) -> bool:
    """美团的 dpurl.cn 短链接(点开只会唤起 App)。"""
    host = (urlparse(url.strip()).hostname or "").lower()
    return host == "dpurl.cn"


def is_product_title(title: str) -> bool:
    return bool(_PRODUCT.search(title))


def search_link(name: str, city: str = "") -> str | None:
    """搜「店名 城市 大众点评」的链接;名字是空的就没有链接。名字里已经有城市名时不重复。"""
    name = " ".join(name.split())[:NAME_LIMIT]
    if not name:
        return None
    words = [name]
    if city and city not in name:
        words.append(city)
    words.append("大众点评")
    query = _ESCAPE.sub(lambda m: f"%{ord(m.group()):02X}", " ".join(words))
    return SEARCH_URL + query.replace(" ", "+")


def is_search_link(url: str) -> bool:
    """是不是上面的搜索链接(用来标站点名:这是一个搜索,不是大众点评网页本身)。"""
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.path != "/s":
        return False
    for domain, param in _ENGINES.items():
        if host == domain or host.endswith("." + domain):
            return "大众点评" in " ".join(parse_qs(parts.query).get(param, []))
    return False
