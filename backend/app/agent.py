"""agent 图(LangGraph):把对话交给模型;模型调用工具时执行工具、把结果回传给模型,
直到模型给出最终文字回复。

    START --普通消息--> model --有工具调用--> tools -> model -> ... -> END
      |                     \\--没有--> END
      \\--点了「同步」--> sync --模型请求刷新路程--> refresh -> model(进入上面的循环)
                           \\--没有--> END

- sync 节点(ADR-0005):用户点「同步」的短路径。把改动之后的行程和改动说明交给模型,
  回一两句理解就结束;不提供 update_itinerary 和查询工具,不进 model/tools 循环。
  例外:改动让路程不准了、模型请求 refresh_routes 时,转到 refresh 节点,由它告诉模型要查哪些路段,
  再进入 model/tools 循环用 get_route 重新查询、提交更新后的行程。
- model 节点:拼系统提示、按轮次决定提供哪些工具、调用聊天模型。
- tools 节点:按调用顺序逐个执行(地图服务有限流,活动提示的顺序也要稳定),结果写成 ToolMessage。
- 查询(天气、景点、路线)最多 MAX_LOOKUP_ROUNDS 轮;之后只允许提交行程并回复。

对外只有 run_agent:驱动图并把输出翻译成 TextDelta / ToolActivity / ItineraryUpdate 事件,
由 main.py 转成 SSE。文字来自 stream_mode="messages",工具进度和行程更新来自 "custom",
两种输出在同一条流里按产生顺序交错。
"""

import asyncio
import json
import operator
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, TypedDict

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from pydantic import BaseModel

from .itinerary import UPDATE_ITINERARY_TOOL, DayWeather, Itinerary
from .llm.types import LLMError, ToolSpec
from .maps import (
    GET_INTERCITY_ROUTE_TOOL,
    GET_ROUTE_TOOL,
    GET_TRAVEL_MATRIX_TOOL,
    SEARCH_NEARBY_TOOL,
    SEARCH_PLACES_TOOL,
    MapProvider,
)
from .meituan import SEARCH_MEITUAN_TOOL, MeituanSearch
from .notes import (
    NOTES_RULE,
    SAVE_INFERENCE_TOOL,
    SAVE_NOTE_TOOL,
    NoteBook,
    NoteSaved,
    format_notes,
)
from .sync import (
    AUTO_REFRESH_HINT,
    CHANGES_SECTION,
    INFERENCE_HINT,
    REFRESH_INSTRUCTION,
    REFRESH_ROUTES_TOOL,
    ROUTE_REFRESH_HINT,
    SYNC_INSTRUCTION,
    TRAVEL_CONFLICT_NOTICE,
    USER_EDIT_RULE,
    USER_TRAVEL_RULE,
    format_changes,
    format_conflicts,
    format_targets,
    route_targets,
    travel_conflicts,
)
from .tools import (
    ExternalTool,
    ItineraryUpdate,
    ToolActivity,
    TurnFacts,
    external_tool,
    read_pages_for_facts,
    run_external,
    submit_itinerary,
)
from .weather import GET_WEATHER_TOOL, WeatherProvider
from .websearch import FETCH_PAGE_TOOL, WEB_SEARCH_TOOL, SearchResult, WebSearch

# 助手的定位:主要做国内旅游规划,同时是通用 AI 助手(ADR-0007)。不要在这里把它限定成只能聊旅游,
# 否则用户顺口问一句"苹果最新出到什么手机了",它会回答"我是旅游助手,不能完成这个任务"
GENERAL_ASSISTANT_RULE = (
    "你是 Voyage,一个通用的 AI 助手,最擅长的是中国境内的旅游规划。"
    "旅游以外的问题(查资料、新闻、产品和价格、百科、写作、翻译、编程、计算等)也正常回答,"
    "不要说「我只是旅游助手所以不能回答」。"
)

# 一个行程只含一个城市:天气、路线图、路程都按「一个目的地城市」查,多城市行程会让后几个城市的
# 景点被当成第一个城市里的同名地点(洪崖洞被查成成都的某个地点)。用户想去几个城市时,不替他拼在一起
ONE_CITY_RULE = (
    "一个行程只规划一个城市(周边的景点可以算,比如都江堰、乐山属于成都的行程)。"
    "用户想一次去几个城市时,不要把它们排进同一个行程、不要调用 update_itinerary 提交多城市行程:"
    "先问他想先排哪一个,或者替他选出第一站(说明理由)并只规划它,"
    "并告诉他其余的城市可以另开一个新对话继续规划。"
)

SYSTEM_PROMPT = (
    f"{GENERAL_ASSISTANT_RULE}请用中文回答用户的问题。你规划行程时只规划中国境内的行程(含港澳台)。"
    "用户想让你规划境外行程时:不要规划行程,不要调用 update_itinerary,友好地说明目前只支持国内行程,"
    "并按他想要的风格(海岛、古城、美食、雪景等)推荐 2 到 3 个国内目的地,问他想不想改去其中一个。"
    "当用户想规划或修改行程时,调用 update_itinerary 工具提交完整的最新行程,"
    "不要只在文字里描述行程;仅回答旅游问题(签证、交通、美食、风俗等)或和行程无关的其他问题时,"
    "不要调用该工具,行程保持不变。"
    "用户第一次提出行程需求时,不要先问一堆问题:立即按默认假设(天数、人数、预算档位、出发日期等)"
    "生成一版草稿,并把每条假设写进 assumptions 字段;随后在回复中简短列出这些假设并追问用户确认或更正。"
    "有具体日期时,先调用 get_weather 查询目的地天气,再提交行程;每天的天气由系统按日期自动填入行程,"
    "你不需要也不要自己写天气;查询失败或日期超出预报范围时,在回复里说明缺少天气数据。"
    "目的地在中国境内时,用 search_places 搜索景点、用 get_route 查询相邻地点之间的交通方式和耗时,"
    "把景点填进条目的 place,source 填 map;"
    "每天的条目严格按上午、下午、晚上的顺序写,「下一个条目」就是按这个顺序排在它后面的那一个;"
    "每个条目的 travel 写「从这个条目到当天下一个条目」的路程:from_place 写这个条目自己的地点,"
    "to_place 写下一个条目的地点(两个都要写清楚,和条目的 place 一字不差),mode 是交通方式,"
    "minutes 是 get_route 查到的耗时;当天最后一个条目没有下一个条目,不写 travel;"
    "source=map 条目的 travel.minutes 只能填 get_route 查到的值,没查到就不写这个 travel,"
    "不要自己估算(系统会清掉没有查询依据的数字);"
    "安排吃住时,用 search_nearby 找景点周边的餐厅、酒店;一天的景点较多、拿不准先后顺序时,"
    "用 get_travel_matrix 一次查出它们两两之间的耗时,按顺路程度排序(条目的路程仍要用 get_route 查);"
    f"{ONE_CITY_RULE}"
    "用户只是问两个城市之间怎么去时,用 get_intercity_route 查,告诉他车次和票价时提醒以购票平台为准;"
    "工具返回无实时地图数据时:地点在境内(如台湾)就用你自己的知识规划,source 填 model 并把条目的 "
    "no_map_data 设为 true,回复里说明这部分没有实时地图数据;地点在境外就按上面的规则婉拒;"
    "地图查询失败时,在回复里说明缺少地图数据,不要编造路程耗时。"
    "用户更正假设时,调用工具提交更新后的行程,同步修改 assumptions(已被用户确认或更正的假设可以移除)。"
)

# 查询(天气、景点、路线)最多用这么多轮;之后只允许提交行程并回复,否则模型可能把轮数
# 全花在查询上,用户既看不到行程也得不到总结。多出来的 2 轮:提交行程 + 文字回复。
MAX_LOOKUP_ROUNDS = 6
# 同一轮里并发执行的查询个数;美团单次要十几秒、容易被限流,单独压低
MAX_PARALLEL_LOOKUPS = 4
MAX_PARALLEL_MEITUAN = 2
# 提交行程 + 文字回复 + 1 轮纠错:提交时有现实信息因为链接对不上被改成「未确认」,工具结果会告诉模型,
# 它可以用正确的链接重新提交一次。平时提交后直接回复就结束,不会多花这一轮
MAX_TOOL_ROUNDS = MAX_LOOKUP_ROUNDS + 3
MAPS_UNAVAILABLE_NOTICE = (
    "地图工具当前不可用(没有配置):所有条目都按你自己的知识规划,source 填 model,"
    "no_map_data 设为 true,并在回复里告诉用户这份行程没有实时地图数据。"
)
WEATHER_UNAVAILABLE_NOTICE = (
    "天气工具当前不可用(没有配置):不要尝试查询天气,行程里不要写任何天气,"
    "并在回复里告诉用户这份行程没有天气预报。"
)
LOOKUPS_EXHAUSTED_NOTICE = (
    "查询次数已用完,不要再查询。请基于已经查到的信息回复用户:如果这一轮在规划或修改行程,"
    "先调用 update_itinerary 提交完整行程,再回复;如果只是在回答别的问题,直接回答,不要提交行程。"
    "没有查到的数据(天气、路程耗时、搜索结果)如实说明缺失。"
)
LOOKUPS_EXHAUSTED_RESULT = "错误:查询次数已用完,请直接提交行程。"
REFRESH_ONLY_ROUTES_RESULT = "错误:这一步只更新路程,只能用 get_route 查询路程并提交行程,不要调用别的工具。"
WEB_SEARCH_RULE = (
    # 一般问题:旅游以外的、需要最新信息的问题也联网查
    "回答旅游以外的、需要最新信息的问题(新闻、新品、产品和价格、赛事、政策等)时,也先用 web_search 联网查,"
    "general 填 true,再回答;回答里说明信息的来源和日期,查不到就如实说明,凭已有知识回答的要提醒可能不是最新的。"
    # 查什么
    "景点的开放时间、门票价格、闭馆或临时调整这类会变的现实信息,不能凭印象写,要用 web_search 联网查。"
    "哪些条目必须查:博物馆、展馆、收费景点、需要预约或购票的地方、有固定闭馆日的地方、演出和展览。"
    "不需要查的:没有门票、也没有闭馆日的街区、步行街、江边、公园和普通餐厅;这些条目不写 facts,也不要为了凑数写「未确认」。"
    # 写到哪:界面上条目下面有「开放时间、门票、闭馆」三行,每行带来源链接,这是这类信息唯一该出现的位置
    "这类信息只有一个正确的位置:条目的 facts。界面会把 facts 显示成条目下面的「开放时间」「门票」「闭馆」三行,"
    "每行后面附带可以点开的来源;写在别处用户看不到来源,也没法核实。"
    "每条 fact 写一种信息:kind 取 opening_hours(开放时间,含停止入场时间)、"
    "ticket_price(门票价格,含免票政策、是否要预约、在哪里预约购票)、closure(每周闭馆日、节假日和临时调整);"
    "fact 的 text 只写这一项信息本身,简短准确,例如「周二至周日 9:00-17:00,16:00 停止入场」;"
    "url 填你搜到的那条结果的链接:原样复制结果里「链接:」后面的整串地址,不要改、不要截断、不要自己编链接。"
    "优先采用官方来源(结果里标了【官方】的政府网站、景区官网)。"
    "每条 fact 的来源必须是直接讲这个地点的页面:这个地点的名字要出现在那条搜索结果的标题或摘要里。"
    "本轮会搜到几十条结果,给后面的条目挑来源时尤其要核对:不要拿别的景点、别的区、别的活动的页面凑数"
    "(比如拿一篇社区活动的通知当城市规划展示馆的开放时间);没有直接讲它的页面,就老实写「未确认」。"
    # 描述里放什么、不放什么
    "条目的 description 只写这个地方值得去的理由、看点、玩法、推荐顺序和这次的时间安排(如「建议逛 2.5 小时」),"
    "不要在 description 里重复这些数字和日期;"
    "开放时间、停止入场时间、门票价格、免票政策、预约和购票方式、闭馆日、临时调整,一律只写在 facts 里,"
    "不要写进 description,哪怕只是顺带提一句(「周一闭馆」「需预约」「成人票 30 元」都不要写在 description)。"
    "查到了就写进 facts,不要因为已经写在 description 或回复里就省掉 facts。"
    "没有查到来源的信息,description 里同样不能出现具体的时间、价格和日期:只在 facts 里写「未确认」。"
    "不写 facts 的条目(街区、公园、江边等),description 里也不要断言「免费」「免票」「全天开放」「几点闭馆」「要预约」;"
    "「预约」「闭馆早」「下午关门」这类说法同样算门票和闭馆信息,有就写进 facts 的 ticket_price / closure,不要留在 description。"
    # 用户要求补放时
    "用户在对话里要求把门票、开放时间放进条目时:去搜(已经搜到过的直接用),然后调用 update_itinerary,"
    "把它们写进对应条目的 facts,附上来源链接,同时把 description 里重复的那几句删掉;"
    "不要只在回复文字里回答,也不要只改 description。条目的 facts 里已经标着「未确认」的,用户要求补充时要重新搜索,查到后用新的 facts 替换它。"
    # 提交前自检
    "调用 update_itinerary 前逐个条目检查:必须查的条目是不是都写了 facts;每条 fact 的 url 是不是原样复制自搜索结果;"
    "description 里是不是还留着时间、价格、闭馆的内容。"
    "查到的信息和你的印象不一致时,以查到的为准;只有非官方来源时,在这条 fact 的 text 里注明是非官方来源。"
    # 怎么判断结果
    "搜索结果不一定都可信、都相关、都够新,每条都要自己判断:它说的是不是你要查的这个地方"
    "(同名或相邻的别的景点、泛泛的政务页面不算,相关度高也可能说的是别的地方);"
    "页面日期距今多久(开放时间、闭馆这类会变的信息,老页面只能当参考)。"
    # 没搜到好结果:按顺序换着试,别原样重复同一个搜索词
    "没搜到好结果时,换着办法再搜,每种试一两次,不要原样重复同一个搜索词:"
    "换一种说法(别名、简称、旧称);拆开搜(先搜景点名确认它存在,再搜开放时间、门票);"
    "加限定词(「官网」「公告」「预约」、年份、site:域名);景点有英文名就用英文再搜;"
    "摘要不够用,就用 fetch_page 读搜到的那条结果的原文,核对摘要说的是不是真的;"
    "重要的信息(开放时间、闭馆)找两个来源交叉核对,说法不一致就如实告诉用户,不要自己挑一个。"
    # 实在找不到:未确认 + 如实说明 + 下一步
    "试过之后仍没有可靠、相关、够新的来源:这一项的 fact 写「未确认」(text 就是这三个字,不带 url);"
    "只有较旧或非官方的来源时可以写出来,但要在这条 fact 的 text 里注明。回复里要说清楚哪些信息没有查到可靠来源,可以这样讲:"
    "「我查了公开网页,暂时没有找到能确认……的可靠来源,可能是这个信息没有公开、最近有变动,"
    "或者关键词没对上。你可以:①我换关键词再查;②你把官网或公众号上的内容发给我,我按它整理;"
    "③我把官网入口告诉你,出行前你自己到景区官网、官方公众号或打电话核实。」"
    "不要隐瞒没找到的事实,不要把旧信息当成最新信息,不要用低质量的内容硬下结论。"
)
MEITUAN_RULE = (
    "找餐厅、酒店、景点和门票、打卡地点这类真实商家信息时,用 search_meituan 查美团和大众点评"
    "(city 填中国城市名,query 用一句话说清楚要查什么;它只覆盖中国境内)。"
    "景点之间的路程耗时仍然用 get_route。美团结果里价格的 X 是脱敏占位符,原样转述,不要还原成具体数字;"
    "评分、距离也以它给的为准,不要自己改。"
)
LINKS_RULE_WITH_MEITUAN = (
    "给条目写 links(「了解更多」链接,最多 3 个,点开是介绍这个地方的网页)时,只能用你本轮用 search_meituan 或 "
    "web_search 查到过的链接,title 写商家或页面名;没查到就不写,不要编链接,服务端会去掉没有来源的。"
    "链接必须直接介绍这个地方本身:商家页、景点介绍页、购票页、官网;不要放攻略合集、泛泛的新闻或和它不直接相关的页面,"
    "宁可只放一个好的,也不要凑数。"
)
LINKS_RULE_WEB_ONLY = (
    "给条目写 links(「了解更多」链接,最多 3 个,点开是介绍这个地方的网页)时,只能用你本轮用 web_search "
    "查到过的链接,title 写页面名;没查到就不写,不要编链接,服务端会去掉没有来源的。"
    "链接必须直接介绍这个地方本身:景点介绍页、购票页、官网;不要放攻略合集、泛泛的新闻或和它不直接相关的页面,"
    "宁可只放一个好的,也不要凑数。"
)
LINKS_KEPT_NOTE = (
    "条目里的 links 是已经核实过来源的「了解更多」链接(链接地址由服务端另外保存,这里不显示)。"
    "提交行程时不用重新写它们:你没写、写错或换了说法,服务端会保留原来的;只有这次新搜到的才写。"
)
WEB_SEARCH_UNAVAILABLE_NOTICE = (
    "联网搜索当前不可用:开放时间、门票价格、闭馆这类现实信息你查不了,不要凭印象写具体数字或时间。"
    "条目的 facts 里如果要写这类信息,text 一律写「未确认」,并在回复里告诉用户这些没有核实、出行前请自行确认。"
    "回答其他需要最新信息的问题时,也要说明你现在没法联网,凭已有知识回答的内容可能不是最新的。"
)
HISTORY_TRIMMED_NOTICE = (
    "更早的对话因为太长已经省略,你只看得到最近的部分。已确定的信息以上面的当前行程为准;"
    "不要凭印象补充或编造被省略的内容(日期、人数、预算、偏好等),拿不准就向用户确认。"
)
# 送给模型的对话历史最多这么多字(只算消息正文)。按字数粗略估算,不依赖具体的分词器:
# 中文一个字不到 1.5 个 token,5 万字约 7 万 token 以内,加上系统提示、行程和工具定义
# (7 天行程约 1 万 token)也能放进 128K 的上下文。完整历史仍保存在会话里,只是不全部给模型。
MAX_HISTORY_CHARS = 50_000


class TextDelta(BaseModel):
    """模型回复的一段文字。"""

    text: str


AgentEvent = TextDelta | ItineraryUpdate | ToolActivity | NoteSaved


class AgentState(TypedDict, total=False):
    # 对话消息(不含系统提示:系统提示每次调用模型时现拼)。add_messages 按 id 追加
    messages: Annotated[list[AnyMessage], add_messages]
    # 本轮第一条消息在 messages 里的下标;之前的是以前轮次的对话。给模型看历史时只取之前的
    # 用户/助手文字并裁剪,本轮的消息(含工具调用和结果)原样保留(见 history_for_model)
    turn_start: int
    itinerary: Itinerary | None  # 请求带来的、面板上当前的行程;本轮提交的新行程不写回这里
    latest_itinerary: Itinerary | None  # 本轮已经提交过的最新行程(没提交过就是 None)
    rounds: int  # 本轮已经调用过模型的次数
    sync: bool  # 用户点了「同步」:走 sync 节点的短路径,不进 model/tools 循环
    changes: list[str]  # 用户在面板里改了什么(同步时、或带着未同步改动发消息时才有)
    refresh: bool  # 同步时模型请求重新查询受影响的路段:从 sync 节点转到 refresh 节点
    refresh_instruction: str | None  # 刷新节点写给模型的说明,只在本次运行里用,不写进对话历史
    # 本轮查到的事实,同一轮里的多个工具步骤之间合并(每轮开始时由 turns.py 重置)
    weather: dict[str, DayWeather]
    route_minutes: set[int]
    sources: dict[str, SearchResult]  # 链接 -> 本轮 web_search 搜到过的结果
    links: dict[str, tuple[str, str | None]]  # 链接 -> (标题, 站点名):本轮 search_meituan 搜到过的
    pages: dict[str, str]  # 链接 -> 本轮 fetch_page 读过的原文
    # 一条模型回复里的多个工具调用的执行进度(副作用工具一次只执行一个,每个完成后都 checkpoint)
    tool_state: dict[str, Any] | None


@dataclass
class AgentContext:
    """一次运行的依赖。它们不能序列化、也不属于对话状态,所以放运行时上下文而不是 state。"""

    model: BaseChatModel
    weather: WeatherProvider | None = None
    maps: MapProvider | None = None
    notes: NoteBook | None = None  # 对话保存在会话里时才有;没有就不提供 save_note
    web_search: WebSearch | None = None  # 没有联网搜索(不是 DeepSeek,或没配 Key)就不提供 web_search
    meituan: MeituanSearch | None = None  # 没配 MEITUAN_API_KEY 就不提供 search_meituan


_WEEKDAYS = "一二三四五六日"


def _today_line() -> str:
    """模型不知道当前日期,用户说"11月20号""下周三"时没法确定年份和具体日子。"""
    today = date.today()
    return f"今天是 {today.isoformat()}(星期{_WEEKDAYS[today.weekday()]});用户没说年份时按最近的将来日期理解。"


def trim_history(
    history: list[BaseMessage], max_chars: int = MAX_HISTORY_CHARS
) -> tuple[list[BaseMessage], bool]:
    """只留最近的消息,总字数不超过 max_chars;返回 (留下的消息, 是否省略了更早的)。

    最新的一条总是保留(哪怕它自己就超过预算);留下的第一条一定是用户消息,
    不从助手回复中间开始。
    """
    kept: list[BaseMessage] = []
    used = 0
    for message in reversed(history):
        size = len(message.content) if isinstance(message.content, str) else 0
        if kept and used + size > max_chars:
            break
        kept.append(message)
        used += size
    kept.reverse()
    while len(kept) > 1 and kept[0].type != "human":
        kept.pop(0)
    return kept, len(kept) < len(history)


def _plain_history(messages: list[BaseMessage]) -> list[BaseMessage]:
    """以前轮次的对话只留用户和助手的文字(2.0 之前前端发来的历史就是这样)。

    工具调用和工具结果只在发生它们的那一轮里给模型看,不跨轮带进后面的请求:否则每轮的
    联网搜索、地图、美团结果都会一直堆在历史里,请求越来越大、变慢,甚至超出上下文。
    同一轮里分几次说的文字合成一条(2.0 之前前端也是把流式文字拼成一条助手消息)。
    """
    plain: list[BaseMessage] = []
    for message in messages:
        if not isinstance(message.content, str) or not message.content.strip():
            continue
        if isinstance(message, HumanMessage):
            _append_text(plain, HumanMessage(content=message.content), "\n")
        elif isinstance(message, AIMessage):
            # 只有工具调用、没有说话内容的回复不进历史;有文字的去掉 tool_calls 只留文字
            _append_text(plain, AIMessage(content=message.content), "")
    return plain


def _append_text(plain: list[BaseMessage], message: HumanMessage | AIMessage, sep: str) -> None:
    if plain and plain[-1].type == message.type:
        plain[-1] = message.__class__(content=f"{plain[-1].content}{sep}{message.content}")
    else:
        plain.append(message)


def _split_turn(messages: list[BaseMessage], turn_start: Any) -> tuple[list[BaseMessage], list[BaseMessage]]:
    """把消息分成 (以前轮次的历史, 本轮的消息)。

    turn_start 由 turns.py / run_agent 在本轮开始时记下;旧 checkpoint 或直接调用图时没有这个字段,
    退回到最后一条用户消息作为本轮起点。
    """
    start = turn_start if isinstance(turn_start, int) and 0 <= turn_start <= len(messages) else None
    if start is None:
        start = 0
        for i in range(len(messages) - 1, -1, -1):
            if isinstance(messages[i], HumanMessage):
                start = i
                break
    return messages[:start], messages[start:]


def history_for_model(state: AgentState) -> tuple[list[BaseMessage], list[BaseMessage], bool]:
    """给模型的 (裁剪后的以前轮次纯文字历史, 本轮消息, 历史是否被裁剪)。

    只对以前轮次的历史做字数裁剪;本轮的消息(用户这句话、工具调用和结果)全部保留,
    和 2.0 之前 run_agent 在开始时裁剪历史、本轮消息不裁剪的做法一致。
    """
    messages = list(state.get("messages") or [])
    past, current = _split_turn(messages, state.get("turn_start"))
    kept, trimmed = trim_history(_plain_history(past))
    return kept, current, trimmed


FACTS_KEPT_NOTE = (
    "条目里的 facts 是已经核实过来源的现实信息(来源链接等由服务端另外保存,这里不显示)。"
    "提交行程时不用重新写它们:你没写、写错或换了说法,服务端会保留原来核实过的;"
    "只有这次重新联网查过,才写新的 facts。条目的 description 里不要再复述开放时间、门票、闭馆。"
)


def _itinerary_for_prompt(itinerary: Itinerary) -> str:
    """写进系统提示的当前行程。facts 只留种类和内容:链接、站点名、日期会让 7 天的行程变成
    原来的 6 倍长(每一轮都要带),而模型用不着它们,来源由服务端保管(见 with_verified_facts)。"""
    data = itinerary.model_dump(mode="json", exclude_none=True)
    for day in data["days"]:
        for item in day["items"]:
            if "facts" in item:
                item["facts"] = [
                    {"kind": f["kind"], "text": f["text"], **({"unconfirmed": True} if f.get("unconfirmed") else {})}
                    for f in item["facts"]
                ]
            item.pop("links", None)  # 链接地址又长又多,不每轮都带着;由服务端保管(见 with_verified_links)
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _system_prompt(
    current: Itinerary | None,
    maps_available: bool = True,
    weather_available: bool = True,
    history_trimmed: bool = False,
    notes: NoteBook | None = None,
    changes: list[str] | None = None,
    sync: bool = False,
    web_search_available: bool | None = True,
    meituan_available: bool = False,
) -> str:
    base = f"{_today_line()}\n{SYSTEM_PROMPT}"
    # None = 这一轮不涉及联网(刷新路程期间只许查路程),既不说能用也不说不可用
    if web_search_available is not None:
        base += f"\n{WEB_SEARCH_RULE if web_search_available else WEB_SEARCH_UNAVAILABLE_NOTICE}"
    if meituan_available:
        base += f"\n{MEITUAN_RULE}"
    if meituan_available or web_search_available:
        base += f"\n{LINKS_RULE_WITH_MEITUAN if meituan_available else LINKS_RULE_WEB_ONLY}"
    if notes is not None:
        base += f"\n{NOTES_RULE}"
        if block := format_notes(notes.current(), notes.dismissed()):
            base += f"\n\n{block}"
    if not maps_available:
        base += f"\n{MAPS_UNAVAILABLE_NOTICE}"
    if not weather_available:
        base += f"\n{WEATHER_UNAVAILABLE_NOTICE}"
    if history_trimmed:
        base += f"\n{HISTORY_TRIMMED_NOTICE}"
    if current is None:
        return base
    marks = ""
    if any(item.period_label or item.user_edited for day in current.days for item in day.items):
        marks = (
            "\n条目上的 period_label 是旧数据遗留的时段显示名,请原样保留;"
            "user_edited 表示这条是用户手动写或改过的。提交行程时不需要填写 user_edited。"
        )
        if any(item.user_edited for day in current.days for item in day.items):
            marks += USER_EDIT_RULE
    prompt = (
        f"{base}\n\n"
        "当前行程(用户面板上正在显示的内容,修改时在此基础上调整,未被要求改动的部分保持不变):"
        f"{marks}\n"
        f"{_itinerary_for_prompt(current)}"
    )
    if any(item.facts for day in current.days for item in day.items):
        prompt += "\n" + FACTS_KEPT_NOTE
    if any(item.links for day in current.days for item in day.items):
        prompt += "\n" + LINKS_KEPT_NOTE
    if any(item.travel and item.travel.user_edited for day in current.days for item in day.items):
        prompt += "\n" + USER_TRAVEL_RULE
    # 严重问题:用户手填的路程对不上了。不管这一轮有没有新改动、是不是点同步,每一轮都带着,直到解决
    if conflicts := travel_conflicts(current):
        prompt += "\n\n" + TRAVEL_CONFLICT_NOTICE.format(conflicts=format_conflicts(conflicts))
    # 点「同步」时改动说明放在对话末尾的通知里,这里只在"带着改动发消息"时写
    if changes and not sync:
        prompt += "\n\n" + CHANGES_SECTION.format(changes=format_changes(changes))
        if notes is not None:
            prompt += INFERENCE_HINT
        if maps_available and (targets := route_targets(current)):
            prompt += "\n\n" + AUTO_REFRESH_HINT.format(targets=format_targets(targets))
    return prompt


def _offered_tools(
    ctx: AgentContext, lookups_allowed: bool, has_changes: bool = False, refreshing: bool = False
) -> list[ToolSpec]:
    """提供给模型的工具:提交行程总是可用;记笔记要有会话;有用户改动时可以记推测;
    查询工具取决于服务有没有配置,且受查询轮数限制。
    刷新路程期间(同步时模型请求的)只给 get_route 和提交行程:不让它借机搜景点、重排行程。"""
    if refreshing:
        return [UPDATE_ITINERARY_TOOL, *([GET_ROUTE_TOOL] if lookups_allowed and ctx.maps else [])]
    always = [
        UPDATE_ITINERARY_TOOL,
        *([SAVE_NOTE_TOOL] if ctx.notes else []),
        *([SAVE_INFERENCE_TOOL] if ctx.notes and has_changes else []),
    ]
    if not lookups_allowed:
        return always
    return [
        *always,
        *([GET_WEATHER_TOOL] if ctx.weather else []),
        *(
            [
                SEARCH_PLACES_TOOL,
                SEARCH_NEARBY_TOOL,
                GET_ROUTE_TOOL,
                GET_TRAVEL_MATRIX_TOOL,
                GET_INTERCITY_ROUTE_TOOL,
            ]
            if ctx.maps
            else []
        ),
        *([WEB_SEARCH_TOOL, FETCH_PAGE_TOOL] if ctx.web_search else []),
        *([SEARCH_MEITUAN_TOOL] if ctx.meituan else []),
    ]


async def call_model(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    rounds = state.get("rounds", 0)
    kept, current, trimmed = history_for_model(state)
    system = SystemMessage(
        _system_prompt(
            state.get("itinerary"),
            ctx.maps is not None,
            ctx.weather is not None,
            trimmed,
            ctx.notes,
            state.get("changes"),
            web_search_available=None if state.get("refresh") else ctx.web_search is not None,
            meituan_available=ctx.meituan is not None and not state.get("refresh"),
        )
    )
    tools = _offered_tools(
        ctx,
        lookups_allowed=rounds < MAX_LOOKUP_ROUNDS,
        has_changes=bool(state.get("changes")),
        refreshing=bool(state.get("refresh")),
    )
    prompt: list[BaseMessage] = [system, *kept, *current]
    if rounds >= MAX_LOOKUP_ROUNDS:
        # 查询轮数用完后每轮都提醒模型(不写进对话历史,免得跨轮累积)
        prompt.append(SystemMessage(LOOKUPS_EXHAUSTED_NOTICE))
    if instruction := state.get("refresh_instruction"):
        prompt.append(HumanMessage(instruction))
    response = await ctx.model.bind_tools([t.model_dump() for t in tools]).ainvoke(prompt)
    _require_complete_tool_calls(response)
    return {"messages": [response], "rounds": rounds + 1}


def _require_complete_tool_calls(response: AIMessage) -> None:
    """工具调用的参数必须完整。LangChain 会把被截断的 JSON 悄悄补齐成"看起来合法"的参数
    (parse_partial_json),补出来的调用会带着残缺的数据执行,比报错更糟。区分不了补过的参数,
    所以按信号判断:finish_reason=length 说明输出被截断,这时的工具调用一律不可信。"""
    truncated = response.response_metadata.get("finish_reason") == "length"
    if response.invalid_tool_calls or (truncated and response.tool_calls):
        broken = [*(c.get("name") or "?" for c in response.invalid_tool_calls)]
        broken += [c["name"] for c in response.tool_calls] if truncated else []
        raise LLMError(f"模型返回的工具调用参数不完整(输出可能被截断):{'、'.join(dict.fromkeys(broken))}")


async def sync_changes(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """点「同步」的短路径:把改动之后的行程和改动说明交给模型,让它回一两句理解。

    不提供 update_itinerary 和查询工具(不自己改行程、不查天气和地图)。可用的只有两个:
    - save_inference:记一条推测笔记,在这里执行一次;
    - refresh_routes:模型认为改动让路程不准了,请求转到 refresh 节点重新查询(见 prepare_refresh)。
      只在配了地图、且确实有路段可能不准时才提供。
    模型常常只调工具、不说话,这时把工具结果交还给它再调一次(不带工具)让它回话,
    所以这个节点最多调用两次模型。
    """
    ctx = runtime.context
    itinerary = state.get("itinerary")
    kept, _current, trimmed = history_for_model(state)
    can_refresh = ctx.maps is not None and itinerary is not None and bool(route_targets(itinerary))
    system = SystemMessage(
        _system_prompt(
            itinerary,
            ctx.maps is not None,
            ctx.weather is not None,
            trimmed,
            ctx.notes,
            state.get("changes"),
            sync=True,
            web_search_available=ctx.web_search is not None,
        )
    )
    text = SYNC_INSTRUCTION.format(changes=format_changes(state.get("changes") or []))
    if ctx.notes is not None:
        text += INFERENCE_HINT
    if can_refresh:
        text += ROUTE_REFRESH_HINT
    prompt = [system, *kept, HumanMessage(text)]
    offered = [
        *([SAVE_INFERENCE_TOOL] if ctx.notes is not None else []),
        *([REFRESH_ROUTES_TOOL] if can_refresh else []),
    ]
    model = ctx.model.bind_tools([t.model_dump() for t in offered]) if offered else ctx.model
    response = await model.ainvoke(prompt)
    _require_complete_tool_calls(response)

    results: list[ToolMessage] = []
    refresh = False
    for call in response.tool_calls:
        content = f"错误:未知工具 {call['name']}"
        if call["name"] == SAVE_INFERENCE_TOOL.name and ctx.notes is not None:
            saved, content = ctx.notes.save_inferred(call["args"])
            if saved is not None:
                runtime.stream_writer(saved)
        elif call["name"] == REFRESH_ROUTES_TOOL.name and can_refresh:
            refresh = True
            content = "好的,系统会让你重新查询受影响的路段。"
        results.append(ToolMessage(content, tool_call_id=call["id"], name=call["name"]))
    messages: list[AnyMessage] = [response, *results]
    if refresh:
        return {"messages": messages, "refresh": True}

    spoke = isinstance(response.content, str) and response.content.strip() != ""
    if response.tool_calls and not spoke:
        # 只调了工具、没有说话:带着工具结果再问一次,不再提供工具,让它回话
        reply = await ctx.model.ainvoke([*prompt, response, *results])
        messages.append(reply)
    return {"messages": messages}


async def prepare_refresh(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """刷新节点:模型在同步时请求重新查询路程,这里告诉它要查哪些路段,然后交给 model/tools 循环
    (有 get_route 和 update_itinerary)去查询、提交。受影响的路段由服务端算出,不让模型自己数。"""
    itinerary = state.get("itinerary")
    targets = route_targets(itinerary) if itinerary is not None else []
    spoke = any(
        isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.strip()
        for m in state["messages"][-3:]
    )
    if spoke:
        # 同步节点已经说过话了:接下来的总结另起一段
        runtime.stream_writer(TextDelta(text="\n\n"))
    return {"refresh_instruction": REFRESH_INSTRUCTION.format(targets=format_targets(targets))}


def _route_start(state: AgentState) -> str:
    return "sync" if state.get("sync") else "model"


def _after_sync(state: AgentState) -> str:
    return "refresh" if state.get("refresh") else END


_LOCAL_TOOLS = (UPDATE_ITINERARY_TOOL.name, SAVE_NOTE_TOOL.name, SAVE_INFERENCE_TOOL.name)


def _facts_from_state(state: AgentState) -> TurnFacts:
    return TurnFacts(
        weather=dict(state.get("weather") or {}),
        route_minutes=set(state.get("route_minutes") or ()),
        sources=dict(state.get("sources") or {}),
        pages=dict(state.get("pages") or {}),
        links=dict(state.get("links") or {}),
    )


def _facts_update(facts: TurnFacts) -> dict[str, Any]:
    return {
        "weather": facts.weather,
        "route_minutes": facts.route_minutes,
        "sources": facts.sources,
        "pages": facts.pages,
        "links": facts.links,
    }


async def run_tools(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """执行模型这一条回复里的工具调用。

    第一次进入时分类并并发执行所有只读查询;副作用工具(save_note、save_inference、
    update_itinerary)按原来的顺序一次只执行一个,执行完返回,由 _after_tools 路由回本节点继续
    下一个——这样每个副作用调用都单独成为一个 checkpoint,进程崩溃/重试时只重跑没做完的那一个。
    """
    ctx = runtime.context
    emit = runtime.stream_writer
    last = state["messages"][-1]
    assert isinstance(last, AIMessage)
    calls = last.tool_calls
    # 发出这些工具调用的那一轮是否还允许查询
    lookups_allowed = state["rounds"] - 1 < MAX_LOOKUP_ROUNDS
    current = state.get("itinerary")
    facts = _facts_from_state(state)
    progress = state.get("tool_state")
    if not progress or progress.get("ai_id") != last.id:
        # 第一遍:按顺序分类。不需要联网的(记笔记、提交行程)留到查询都做完之后;被拒绝的当场有结果;外部查询攒起来
        contents: dict[str, str] = {}
        pending: list[int] = []
        lookups: list[tuple[int, ExternalTool]] = []  # (这是第几个调用, 要执行的外部查询)
        for i, call in enumerate(calls):
            name = call["name"]
            if state.get("refresh") and name not in (UPDATE_ITINERARY_TOOL.name, GET_ROUTE_TOOL.name):
                # 刷新路程期间只许查路程和提交行程,模型硬调别的也不执行
                contents[str(i)] = REFRESH_ONLY_ROUTES_RESULT
            elif name not in _LOCAL_TOOLS and not lookups_allowed:
                contents[str(i)] = LOOKUPS_EXHAUSTED_RESULT
            elif (
                (name == SAVE_NOTE_TOOL.name and ctx.notes is not None)
                # 只在用户有改动的这一轮才有记推测的工具;模型凭空调用就当没有
                or (name == SAVE_INFERENCE_TOOL.name and ctx.notes is not None and state.get("changes"))
                or name == UPDATE_ITINERARY_TOOL.name
            ):
                pending.append(i)
            elif (external := external_tool(name, call["args"], ctx.weather, ctx.maps, facts, ctx.web_search, ctx.meituan)) is not None:
                lookups.append((i, external))
            else:
                contents[str(i)] = f"错误:未知工具 {name}"
        # 第二遍:同一轮里的查询互不依赖,并发执行(串行的话,几个各要十几秒的美团查询要排队几十秒)。
        # 地图接口自己有间隔和限流重试(maps.TencentMapProvider),并发不会撞上每秒上限;
        # 美团单独限制并发,免得被限流。run_external 不抛异常,失败都变成给模型的文字
        pools = {SEARCH_MEITUAN_TOOL.name: asyncio.Semaphore(MAX_PARALLEL_MEITUAN)}
        shared = asyncio.Semaphore(MAX_PARALLEL_LOOKUPS)

        async def run_lookup(tool: ExternalTool) -> str:
            async with pools.get(tool.name, shared):
                return await run_external(tool, emit)

        for (i, _), content in zip(lookups, await asyncio.gather(*(run_lookup(t) for _, t in lookups))):
            contents[str(i)] = content
        progress = {"ai_id": last.id, "contents": contents, "pending": pending}
    contents = dict(progress["contents"])
    pending = list(progress["pending"])
    submitted: ItineraryUpdate | None = None
    if pending:
        # 第三遍:按原来的顺序处理记笔记和提交行程,一次只做一个
        i = pending.pop(0)
        name, args = calls[i]["name"], calls[i]["args"]
        if name == SAVE_NOTE_TOOL.name:
            saved, content = ctx.notes.save_stated(args)
            if saved is not None:
                emit(saved)
        elif name == SAVE_INFERENCE_TOOL.name:
            saved, content = ctx.notes.save_inferred(args)
            if saved is not None:
                emit(saved)
        else:  # update_itinerary
            await read_pages_for_facts(args, facts, ctx.web_search)
            submitted, content = submit_itinerary(
                args, facts, current, ctx.maps is not None, routes_only=bool(state.get("refresh"))
            )
            if submitted is not None:
                emit(submitted)
        contents[str(i)] = content
    result: dict[str, Any] = _facts_update(facts)
    if submitted is not None:
        result["latest_itinerary"] = submitted.itinerary
    if pending:
        result["tool_state"] = {"ai_id": last.id, "contents": contents, "pending": pending}
        return result
    results = [
        ToolMessage(contents.get(str(i), ""), tool_call_id=call["id"], name=call["name"])
        for i, call in enumerate(calls)
    ]
    result["messages"] = results
    result["tool_state"] = None
    return result


def _after_model(state: AgentState) -> str:
    last = state["messages"][-1]
    return "tools" if isinstance(last, AIMessage) and last.tool_calls else END


def _after_tools(state: AgentState) -> str:
    # 副作用工具还没做完:回到 tools 节点继续下一个
    if state.get("tool_state"):
        return "tools"
    # 轮数用完就结束:最后一轮的工具调用已经执行过,不再调用模型
    return "model" if state["rounds"] < MAX_TOOL_ROUNDS else END


def build_graph(
    context_factory: Callable[[], AgentContext] | None = None,
    *,
    checkpointer: Any = None,
):
    """编译 agent 图。

    平时(context_factory 为空):依赖由调用方在每次运行时通过 context= 传入,见 turns.TurnManager。
    checkpointer 给出时,每个节点执行完都把对话状态落盘,进程崩溃/重试后可以从中断的节点继续跑。
    LangGraph Studio 用的是另一种:调试界面只能传 JSON,造不出模型、地图这类对象,所以给一个
    context_factory,每个节点执行时现造一份上下文(见 backend/studio.py)。图的结构只有这一份。
    """

    def node(fn):
        if context_factory is None:
            return fn

        async def with_context(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
            return await fn(state, Runtime(context=context_factory(), stream_writer=get_stream_writer()))

        with_context.__name__ = fn.__name__
        return with_context

    graph = StateGraph(AgentState, context_schema=None if context_factory else AgentContext)
    graph.add_node("model", node(call_model))
    graph.add_node("tools", node(run_tools))
    graph.add_node("sync", node(sync_changes))
    graph.add_conditional_edges(START, _route_start, ["model", "sync"])
    graph.add_node("refresh", node(prepare_refresh))
    graph.add_conditional_edges("sync", _after_sync, ["refresh", END])
    graph.add_edge("refresh", "model")
    graph.add_conditional_edges("model", _after_model, ["tools", END])
    graph.add_conditional_edges("tools", _after_tools, ["tools", "model", END])
    return graph.compile(checkpointer=checkpointer)


# 没有 checkpointer 的图(Studio 调试、smoke 脚本、图结构测试用);线上聊天由 turns.TurnManager 编译带
# checkpointer 的图,每次运行的 thread_id 是会话 id
GRAPH = build_graph()
# 每一轮 = model + tools 两步,留出余量
RECURSION_LIMIT = 2 * MAX_TOOL_ROUNDS + 5


async def run_agent(
    model: BaseChatModel,
    history: list[BaseMessage],
    current: Itinerary | None = None,
    weather: WeatherProvider | None = None,
    maps: MapProvider | None = None,
    notes: NoteBook | None = None,
    changes: list[str] | None = None,
    sync: bool = False,
    web_search: WebSearch | None = None,
    meituan: MeituanSearch | None = None,
) -> AsyncIterator[AgentEvent]:
    """无 checkpointer 的一次运行(Studio 之外供 smoke 脚本用);线上聊天见 turns.TurnManager。"""
    stream = GRAPH.astream(
        {
            "messages": history,
            "turn_start": len(history),
            "itinerary": current,
            "latest_itinerary": current,
            "rounds": 0,
            "sync": sync,
            "changes": changes or [],
            "refresh": False,
            "refresh_instruction": None,
            "weather": {},
            "route_minutes": set(),
            "sources": {},
            "links": {},
            "pages": {},
            "tool_state": None,
        },
        context=AgentContext(model, weather, maps, notes, web_search, meituan),
        config={"recursion_limit": RECURSION_LIMIT},
        stream_mode=["messages", "custom"],
    )
    async for mode, item in stream:
        if mode == "custom":
            yield item  # ToolActivity / ItineraryUpdate / NoteSaved
            continue
        chunk, metadata = item
        # messages 模式也会带出 tools 节点写入的 ToolMessage、只含工具调用的空分片:只要模型的文字
        if (
            isinstance(chunk, AIMessageChunk)
            and metadata.get("langgraph_node") in ("model", "sync")
            and isinstance(chunk.content, str)
            and chunk.content
        ):
            yield TextDelta(text=chunk.content)
