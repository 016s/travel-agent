import base64
import json
import os
from dataclasses import asdict
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from typing import Annotated, Literal

import logging
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel, Field, ValidationError, model_validator

from .guard import (
    check_deploy_config,
    client_owner,
    code_is_valid,
    limit_chat,
    limit_export,
    limit_map,
    public_mode,
    require_access,
)
from .itinerary import Itinerary
from .agent import AgentContext, ItineraryUpdate, ToolActivity
from .llm import (
    ContextLengthError,
    LLMConfig,
    LLMError,
    build_chat_model,
    is_context_overflow,
)
from .maps import MapProvider, TencentMapProvider
from .meituan import MeituanSearch, MeituanTravel
from .notes import NoteBook, NoteSaved
from .pdf_export import itinerary_to_pdf
from .routemap import ATTRIBUTION, day_places, draw_itinerary_maps, draw_route_map, locate_route_points
from .sync import describe_changes
from .turns import (
    TurnConflict,
    TurnManager,
    TurnNotRetryable,
    describe_model_error,
    error_data,
    is_context_exceeded,
    stream_events,
)
from .websearch import DeepSeekSearch, WebSearch
from .httpdiag import redact
from .store import ConversationStore
from .weather import (
    TencentWeatherProvider,
    FallbackWeatherProvider,
    WeatherProvider,
)
from .weather_mcp import McpToolClient, McpWeatherProvider, tencent_resolver

logger = logging.getLogger(__name__)

# 按文件位置定位 backend/.env,不依赖启动时的工作目录;已存在的环境变量优先
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

# 日志:本项目自己的记录(搜索、来源被改成「未确认」的原因……)默认输出 INFO,否则线上看不到;
# 别的库保持 WARNING。httpx / httpcore 在 INFO 级别会把完整请求地址写进日志,而地图 Key、天气通
# 地址就在请求地址里,所以它们必须停在 WARNING 以上。LOG_LEVEL 可以改本项目的级别(如 WARNING)
logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("app").setLevel((os.environ.get("LOG_LEVEL") or "INFO").upper())
for _noisy in ("httpx", "httpcore", "mcp"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
check_deploy_config()  # 容器里没配口令就拒绝启动,见 guard.check_deploy_config

# require_access 对所有接口生效:公开部署模式(配了 ACCESS_CODE)下没有口令一律 401,没配时什么都不拦(见 guard.py)
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """进程启动时把上次没跑完的轮次从 checkpoint 续上(ADR-0012)。"""
    try:
        store = _resolved(get_store)
        manager = _manager_for(store)
        await manager.resume_unfinished(_lazy_context_factory)
    except Exception:
        logger.exception("启动时恢复未完成的轮次失败")
    yield


app = FastAPI(title="Voyage 行程助理", version="2.0.0", dependencies=[Depends(require_access)], lifespan=_lifespan)


def _cors_origins() -> list[str]:
    """本机开发的前端地址,加上 CORS_ORIGINS(逗号分隔)里额外允许的。
    用 nginx 把前端和后端放在同一个域名下(docker-compose 的做法)时不需要配:同源没有跨域。"""
    extra = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or "").split(",") if o.strip()]
    return ["http://localhost:5173", "http://127.0.0.1:5173", *extra]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/access")
async def access(request: Request) -> dict[str, bool]:
    """前端启动时问一次:要不要口令(required),手里的口令对不对(ok)。不需要口令时 ok 总是 true。
    输错太多次会被锁(429),见 guard.code_is_valid。"""
    return {"required": public_mode(), "ok": code_is_valid(request)}


_model: BaseChatModel | None = None


def get_chat_model() -> BaseChatModel:
    """模型在整个进程里只造一次:ChatDeepSeek 持有一个 HTTP 连接池,每个请求造一个会漏连接。"""
    global _model
    if _model is None:
        try:
            config = LLMConfig.from_env(os.environ)
        except ValueError as e:
            raise HTTPException(status_code=503, detail=f"模型未配置:{e}") from e
        _model = build_chat_model(config)
    return _model


_weather: WeatherProvider | None = None


def get_weather_provider() -> WeatherProvider | None:
    """天气来源,按配置选择:
    - 配了 WEATHER_MCP_URL:天气通 MCP 为主(中国境内,最多 15 天);同时配了腾讯地图 Key 时,
      天气通失败再用腾讯天气(今天起 7 天)兜底。
    - 只配了腾讯地图 Key:腾讯天气。
    - 都没配:返回 None,agent 不提供天气工具。
    """
    global _weather
    if _weather is None:
        maps = get_map_provider()
        tencent = maps if isinstance(maps, TencentMapProvider) else None
        tencent_weather = TencentWeatherProvider(tencent) if tencent else None
        mcp_url = os.environ.get("WEATHER_MCP_URL", "").strip()
        if mcp_url:
            # 有腾讯地图时用它把城市名解析成行政区划代码,避免天气通按名称查到同名的别处(西安 -> 吉林)
            resolve = tencent_resolver(tencent) if tencent else None
            primary = McpWeatherProvider(McpToolClient(mcp_url), resolve=resolve)
            _weather = FallbackWeatherProvider(primary, tencent_weather) if tencent_weather else primary
        else:
            _weather = tencent_weather
    return _weather


_maps: MapProvider | None = None


def get_map_provider() -> MapProvider | None:
    """没有配置 TENCENT_MAP_KEY 时返回 None,agent 不提供地图工具,按模型知识规划。
    TENCENT_MAP_SK 是可选的:控制台里给这个 Key 开了「签名校验」才需要。"""
    global _maps
    key = (os.environ.get("TENCENT_MAP_KEY") or "").strip()
    if _maps is None and key:
        _maps = TencentMapProvider(key, secret_key=(os.environ.get("TENCENT_MAP_SK") or "").strip() or None)
    return _maps


@app.post("/api/export/pdf", dependencies=[Depends(limit_export)])
async def export_pdf(
    itinerary: Itinerary, maps: MapProvider | None = Depends(get_map_provider)
) -> Response:
    """把面板上的行程排成 PDF 返回。行程由前端直接传来(面板上可能有还没保存的改动),这里不读库,
    所以每天的地名也按传来的行程取。

    先取图、再排版:每天的路线图(腾讯静态图,图由后端取,PDF 里只有图片本身、没有 Key)全部取好以后才开始排版,
    排版过程中不发请求。取图最多等 PDF_MAP_BUDGET 秒;额度用完、被限流、网络错误、没配腾讯 Key、台湾或境外,
    对应那一天就没有图,整份 PDF 照常生成。"""
    route_maps = {}
    if isinstance(maps, TencentMapProvider):
        route_maps = await draw_itinerary_maps(
            maps, itinerary.destination.strip(), [day_places(day) for day in itinerary.days]
        )
    # reportlab 排版是同步的计算,放到线程里,不卡住别的请求
    pdf = await run_in_threadpool(itinerary_to_pdf, itinerary, None, route_maps)
    return Response(pdf, media_type="application/pdf")


class RouteMapRequest(BaseModel):
    city: str = Field(min_length=1, max_length=50)
    # 当天要画的地名,按面板上显示的顺序;解析不到的不画,编号按画出来的点从 1 排
    places: list[Annotated[str, Field(max_length=100)]] = Field(min_length=1, max_length=30)


@app.post("/api/map/route", dependencies=[Depends(limit_map)])
async def route_map(
    req: RouteMapRequest, maps: MapProvider | None = Depends(get_map_provider)
) -> dict:
    """一天的路线图。图由后端向腾讯取,返回的只有图片(base64)和每个地名的编号,不含 Key。
    画不出来(没有足够能定位的地点、没有地图数据、额度用完等)不算错误:image 为空,message 说明原因。
    没配腾讯地图 Key 时这个功能不启用(503)。"""
    if not isinstance(maps, TencentMapProvider):
        raise HTTPException(status_code=503, detail="没有配置腾讯地图 Key,无法生成路线图")
    drawn = await draw_route_map(maps, req.city.strip(), [p.strip() for p in req.places])
    return {
        "image": f"data:{drawn.mime};base64,{base64.b64encode(drawn.image).decode()}" if drawn.image else None,
        "labels": drawn.labels,
        "message": drawn.message,
        "attribution": ATTRIBUTION,
    }


@app.post("/api/map/points", dependencies=[Depends(limit_map)])
async def route_points(
    req: RouteMapRequest, maps: MapProvider | None = Depends(get_map_provider)
) -> dict:
    """一天的地点坐标和编号,给浏览器里可拖动的地图用(地图本身由浏览器向腾讯取,这里不画图、不花静态图额度)。
    没有足够能定位的地点等情况不算错误:points 全是空,message 说明原因。没配腾讯地图 Key 时 503。"""
    if not isinstance(maps, TencentMapProvider):
        raise HTTPException(status_code=503, detail="没有配置腾讯地图 Key,无法生成路线图")
    found = await locate_route_points(maps, req.city.strip(), [p.strip() for p in req.places])
    return {
        "points": [None if p is None else {"lat": p[0], "lng": p[1]} for p in found.points],
        "labels": found.labels,
        "message": found.message,
        "attribution": ATTRIBUTION,
    }


@app.get("/api/map/config")
def map_config() -> dict:
    """浏览器里加载腾讯地图(JavaScript API GL)要用的访问方式:和地图工具、静态图共用同一把 Key
    (TENCENT_MAP_KEY)。这把 Key 会发给浏览器,所以要在腾讯位置服务控制台给它设域名白名单
    (本地开发填 localhost,线上填实际访问的域名/IP)。
    没配时为 null,前端退回后端画的静态图。"""
    key = (os.environ.get("TENCENT_MAP_KEY") or "").strip() or None
    return {"js_key": key}


_meituan: MeituanSearch | None = None


def get_meituan() -> MeituanSearch | None:
    """美团旅行助手(查餐厅、酒店、景点门票,带大众点评链接)。没配置 MEITUAN_API_KEY 时返回 None,
    agent 不提供 search_meituan,其余功能照常。Token 只在后端,不会发给浏览器。"""
    global _meituan
    token = (os.environ.get("MEITUAN_API_KEY") or "").strip()
    if _meituan is None and token:
        _meituan = MeituanTravel(token)
    return _meituan


_web_search: WebSearch | None = None


def get_web_search() -> WebSearch | None:
    """联网搜索用的是 DeepSeek 的 Search 接口,地址和 Key 都跟着模型的配置走(LLM_BASE_URL、LLM_API_KEY):
    项目只接 DeepSeek(ADR-0004),LLM_BASE_URL 指向代理或镜像时搜索走同一个地址。
    模型没配好(缺变量)时返回 None,agent 不提供这个工具,现实信息写「未确认」。"""
    global _web_search
    if _web_search is None:
        try:
            config = LLMConfig.from_env(os.environ)
        except ValueError:
            return None
        _web_search = DeepSeekSearch(config.base_url, config.api_key)
    # 发现搜索接口不存在(代理没转发)之后不再提供:agent 的提示词会告诉模型联网搜索不可用,
    # 不会每一轮都白搜一次、白失败一次。重启后端会重新试
    if getattr(_web_search, "unsupported", False):
        return None
    return _web_search


class ChatRequest(BaseModel):
    # 新消息:每条消息只发一次,历史由服务端的 checkpoint 线程保存(ADR-0012)
    message: str | None = None
    itinerary: Itinerary | None = None  # 面板上当前的行程,供模型在其基础上修改
    conversation_id: str | None = None  # 给出时,在这一会话的线程里继续
    # 没有 conversation_id 时,由后端新建会话并用 conversation 事件告知 id
    create_conversation: bool = False
    # 用户点了「同步」:不是新消息,只让助手知道面板上的改动(见 agent.sync_changes)
    sync: bool = False

    @model_validator(mode="after")
    def _validate_message(self) -> "ChatRequest":
        if not self.sync and not (self.message and self.message.strip()):
            raise ValueError("消息不能为空")
        return self


def error_event(exc: Exception) -> str:
    """错误事件。对话超出上下文时带 code,前端据此给出"从当前行程开启新对话"的入口。"""
    return sse("error", error_data(exc))


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


_store: ConversationStore | None = None


def get_store() -> ConversationStore:
    global _store
    if _store is None:
        default = Path(__file__).resolve().parent.parent / "data" / "travel.db"
        _store = ConversationStore(os.environ.get("TRAVEL_DB_PATH") or default)
    return _store


_managers: dict[str, TurnManager] = {}


def _manager_for(store: ConversationStore) -> TurnManager:
    """每个 SQLite 库路径一个 TurnManager(checkpointer 和业务表共用一个文件,见 ADR-0012)。"""
    manager = _managers.get(store.path)
    if manager is None:
        manager = TurnManager(store, default_context_factory=_lazy_context_factory)
        _managers[store.path] = manager
    return manager


def get_turn_manager(store: ConversationStore = Depends(get_store)) -> TurnManager:
    return _manager_for(store)


def _resolved(dependency):
    """取依赖的实现(测试里用 dependency_overrides 换掉的也算)。"""
    return app.dependency_overrides.get(dependency, dependency)()


def _build_context_factory(
    model: BaseChatModel,
    weather: WeatherProvider | None,
    maps: MapProvider | None,
    web_search: WebSearch | None,
    meituan: MeituanSearch | None,
    store: ConversationStore,
):
    def factory(conv_id: str | None) -> AgentContext:
        return AgentContext(
            model=model,
            weather=weather,
            maps=maps,
            notes=NoteBook(store, conv_id) if conv_id else None,
            web_search=web_search,
            meituan=meituan,
        )

    return factory


def _try_context_factory():
    """启动恢复/请求兜底时用:按当前配置现造依赖;模型没配置等情况返回 None,不挡启动。"""
    try:
        return _build_context_factory(
            _resolved(get_chat_model),
            _resolved(get_weather_provider),
            _resolved(get_map_provider),
            _resolved(get_web_search),
            _resolved(get_meituan),
            _resolved(get_store),
        )
    except Exception:
        logger.warning("构建 agent 依赖失败,暂时无法恢复未完成的轮次")
        return None


def _lazy_context_factory(conv_id: str | None) -> AgentContext:
    """真正要恢复一轮时才去解析依赖(不要在普通 GET 里提前把模型造出来)。"""
    factory = _try_context_factory()
    if factory is None:
        raise RuntimeError("agent 依赖未配置,无法恢复轮次")
    return factory(conv_id)


def _require_own(store: ConversationStore, conv_id: str, owner: str | None) -> None:
    """公开部署模式下,会话只有创建它的浏览器能碰。别人的会话和不存在的会话一样回 404:不透露它存在。
    不隔离(owner 为 None)时什么都不查。"""
    if owner is not None and store.owner_of(conv_id) != owner:
        raise HTTPException(status_code=404, detail="行程不存在")


@app.post("/api/conversations", status_code=201)
def create_conversation(
    store: ConversationStore = Depends(get_store), owner: str | None = Depends(client_owner)
) -> dict:
    return asdict(store.create(owner or ""))


@app.get("/api/conversations")
def list_conversations(
    store: ConversationStore = Depends(get_store), owner: str | None = Depends(client_owner)
) -> list[dict]:
    return [asdict(c) for c in store.list(owner)]


async def _conversation_messages(manager: TurnManager, conv_id: str) -> list[dict]:
    """从 checkpointer 的线程状态里取用户看到的对话:只要用户和助手的文字,
    过滤掉工具结果和内部消息。失败轮次的半截输出只存在于 turns 表,按轮次顺序补成
    标了 unfinished 的助手消息(只读展示「未完成」,见 ADR-0012)。"""
    try:
        state = await manager.graph.aget_state({"configurable": {"thread_id": conv_id}})
    except Exception:
        logger.exception("读取会话的 checkpoint 失败")
        return []
    values = state.values if state else {}
    shown: list[dict] = []
    for message in values.get("messages") or []:
        if message.additional_kwargs.get("internal"):
            continue
        if isinstance(message, HumanMessage):
            if isinstance(message.content, str) and message.content.strip():
                shown.append({"role": "user", "content": message.content})
        elif isinstance(message, AIMessage):
            if isinstance(message.content, str) and message.content.strip():
                shown.append({"role": "assistant", "content": message.content})
    try:
        turns = manager.store.list_turns(conv_id)
    except Exception:
        logger.exception("读取轮次记录失败")
        turns = []
    # 每条发消息的轮次对应一条用户消息;失败轮次的半截文字插在它自己那条用户消息之后
    # (同步轮次没有用户消息,沿用最近一条用户消息之后的位置)
    partials: dict[int, list[str]] = {}
    chat_turns = 0
    for turn in turns:
        if not turn.sync:
            chat_turns += 1
        if turn.status == "failed" and turn.partial_text:
            partials.setdefault(chat_turns, []).append(turn.partial_text)

    def add_partials(entries: list[dict], after: int) -> None:
        for text in partials.get(after, []):
            last = entries[-1] if entries else None
            if last and last["role"] == "assistant" and last["content"] == text:
                last["unfinished"] = True
            else:
                entries.append({"role": "assistant", "content": text, "unfinished": True})

    messages: list[dict] = []
    seen_users = 0
    for entry in shown:
        if entry["role"] == "user":
            add_partials(messages, seen_users)
            seen_users += 1
        messages.append(dict(entry))
    add_partials(messages, seen_users)
    return messages


@app.get("/api/conversations/{conv_id}")
async def get_conversation(
    conv_id: str,
    store: ConversationStore = Depends(get_store),
    owner: str | None = Depends(client_owner),
    manager: TurnManager = Depends(get_turn_manager),
) -> dict:
    _require_own(store, conv_id, owner)
    conv = store.get(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="行程不存在")
    # 请求路径兜底:进程重启后如果启动扫描还没跑到(或漏了),打开会话时把未完成的轮次续上
    manager.resume_conversation(conv_id, _lazy_context_factory)
    data = asdict(conv)
    data["messages"] = await _conversation_messages(manager, conv_id)
    data["turn"] = manager.latest_snapshot(conv_id)
    # 库里可能是旧格式(路程写在到达条目上、条目没排序):读出来时按现在的结构迁移,前端只认新结构。
    # 读不懂的原样返回,不让它挡住打开会话
    if migrated := _stored_itinerary(data["itinerary"]):
        data["itinerary"] = migrated.model_dump(mode="json")
    return data


@app.delete("/api/conversations/{conv_id}", status_code=204)
async def delete_conversation(
    conv_id: str,
    store: ConversationStore = Depends(get_store),
    owner: str | None = Depends(client_owner),
    manager: TurnManager = Depends(get_turn_manager),
) -> Response:
    _require_own(store, conv_id, owner)
    if not store.delete(conv_id):
        raise HTTPException(status_code=404, detail="行程不存在")
    await manager.delete_thread(conv_id)
    return Response(status_code=204)


class NotePatch(BaseModel):
    text: str


@app.patch("/api/conversations/{conv_id}/notes/{note_id}")
def update_note(
    conv_id: str,
    note_id: int,
    patch: NotePatch,
    store: ConversationStore = Depends(get_store),
    owner: str | None = Depends(client_owner),
) -> dict:
    _require_own(store, conv_id, owner)
    try:
        note = store.update_note(conv_id, note_id, patch.text)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if note is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return asdict(note)


@app.delete("/api/conversations/{conv_id}/notes/{note_id}", status_code=204)
def delete_note(
    conv_id: str,
    note_id: int,
    store: ConversationStore = Depends(get_store),
    owner: str | None = Depends(client_owner),
) -> Response:
    _require_own(store, conv_id, owner)
    if not store.delete_note(conv_id, note_id):
        raise HTTPException(status_code=404, detail="笔记不存在")
    return Response(status_code=204)


def _stored_itinerary(raw: dict | None) -> Itinerary | None:
    """库里存的行程。旧数据不再合法时当作"助手没有这份行程",不让校验错误挡住聊天。"""
    if not raw:
        return None
    try:
        return Itinerary.model_validate(raw)
    except ValidationError:
        logger.warning("库里的行程无法解析,按没有处理")
        return None


def _describe(before: Itinerary | None, after: Itinerary) -> list[str]:
    """用户改了什么,给模型看。助手之前没见过这份行程,或改动只涉及标记时也给一句说明。"""
    if before is None:
        return ["用户带来了一份行程,此前你还没有见过"]
    return describe_changes(before, after) or ["行程有细微改动(只涉及条目的标记或路程等细节)"]


def _save_itinerary(store: ConversationStore, conversation_id: str, itinerary: dict | None) -> bool:
    try:
        return itinerary is not None and store.save_itinerary(conversation_id, itinerary)
    except Exception:
        logger.exception("同步时保存行程失败")
        return False


def _sync_failed_text(clicked: bool) -> str:
    if clicked:
        return "同步失败:无法保存你的改动,请稍后重试"
    return "同步失败:无法保存你的改动,这条消息没有发送,请稍后重试"


async def _sse_events(events: list[tuple[str, dict]]) -> AsyncIterator[str]:
    for event, data in events:
        yield sse(event, data)


async def _stream_turn(
    prefix: list[tuple[str, dict]], channel, queue
) -> AsyncIterator[str]:
    """把一轮的事件推成 SSE。客户端断开只是取消这个生成器,后台执行不受影响。"""
    try:
        for event, data in prefix:
            yield sse(event, data)
        async for event, data in stream_events(queue):
            yield sse(event, data)
    finally:
        channel.unsubscribe(queue)


def _request_context_factory(
    model: BaseChatModel,
    weather: WeatherProvider | None,
    maps: MapProvider | None,
    web_search: WebSearch | None,
    meituan: MeituanSearch | None,
    store: ConversationStore,
):
    return _build_context_factory(model, weather, maps, web_search, meituan, store)


@app.post("/api/chat", dependencies=[Depends(limit_chat)])
async def chat(
    req: ChatRequest,
    owner: str | None = Depends(client_owner),
    model: BaseChatModel = Depends(get_chat_model),
    store: ConversationStore = Depends(get_store),
    manager: TurnManager = Depends(get_turn_manager),
    weather: WeatherProvider | None = Depends(get_weather_provider),
    maps: MapProvider | None = Depends(get_map_provider),
    web_search: WebSearch | None = Depends(get_web_search),
    meituan: MeituanSearch | None = Depends(get_meituan),
) -> StreamingResponse:
    if req.conversation_id:
        _require_own(store, req.conversation_id, owner)
    stored = store.get(req.conversation_id) if req.conversation_id else None
    if req.conversation_id and stored is None:
        raise HTTPException(status_code=404, detail="行程不存在")
    if req.sync and (stored is None or req.itinerary is None):
        raise HTTPException(status_code=422, detail="同步需要一个已保存的行程")
    conversation_id = req.conversation_id
    created = False
    if conversation_id is None and req.create_conversation:
        try:
            conversation_id = store.create(owner or "").id
            created = True
        except Exception:
            # 存储出问题不能挡住聊天:本轮不保存,只记日志
            logger.exception("创建会话失败")
    if conversation_id and manager.is_active(conversation_id):
        raise HTTPException(status_code=409, detail="上一轮还在进行中,请稍候")
    # 同步:和"助手最近一次确实知道的行程"对比,面板上有助手还不知道的改动时,
    # 发给模型之前先落库。失败就整轮不进行:不调模型,也不保存这条消息(用户之后可以原样重发)。
    # 落库不等于助手知道了:助手知道的行程要等模型成功回复后才更新(见 turns._finish_success),
    # 所以模型失败时这些改动下次还会被当成没告诉过助手
    changes: list[str] = []
    if stored is not None and req.itinerary is not None:
        itinerary = req.itinerary.model_dump(mode="json")
        known = _stored_itinerary(store.agent_itinerary(stored.id))
        if known != req.itinerary:
            changes = _describe(known, req.itinerary)
        if changes or _stored_itinerary(stored.itinerary) != req.itinerary:
            if not _save_itinerary(store, stored.id, itinerary):
                return StreamingResponse(
                    _sse_events([("error", {"message": _sync_failed_text(req.sync), "code": "sync_failed"})]),
                    media_type="text/event-stream",
                )
    if req.sync and not changes:
        # 助手已经知道面板上的行程(按钮状态落后于后端):没有要告诉它的,不必调用模型,
        # 但仍然告诉用户同步好了,免得点了没有任何反应
        return StreamingResponse(
            _sse_events([("synced", {}), ("done", {})]), media_type="text/event-stream"
        )
    try:
        channel = manager.start_chat(
            conversation_id=conversation_id,
            message=None if req.sync else req.message,
            itinerary=req.itinerary,
            sync=req.sync,
            changes=changes,
            context_factory=_request_context_factory(
                model, weather, maps, web_search, meituan, store
            ),
        )
    except TurnConflict as exc:
        raise HTTPException(status_code=409, detail="上一轮还在进行中,请稍候") from exc
    # 在处理器返回前就订阅:后台任务还没开始跑,不会漏掉事件
    queue = channel.subscribe()
    prefix = [("conversation", {"id": conversation_id})] if created else []
    return StreamingResponse(_stream_turn(prefix, channel, queue), media_type="text/event-stream")


@app.post("/api/conversations/{conv_id}/regenerate", dependencies=[Depends(limit_chat)])
async def regenerate(
    conv_id: str,
    owner: str | None = Depends(client_owner),
    model: BaseChatModel = Depends(get_chat_model),
    store: ConversationStore = Depends(get_store),
    manager: TurnManager = Depends(get_turn_manager),
    weather: WeatherProvider | None = Depends(get_weather_provider),
    maps: MapProvider | None = Depends(get_map_provider),
    web_search: WebSearch | None = Depends(get_web_search),
    meituan: MeituanSearch | None = Depends(get_meituan),
) -> StreamingResponse:
    """重跑最新一轮失败态:从最后一个已完成的节点继续,不重新追加用户消息。"""
    _require_own(store, conv_id, owner)
    if store.get(conv_id) is None:
        raise HTTPException(status_code=404, detail="行程不存在")
    if manager.is_active(conv_id):
        raise HTTPException(status_code=409, detail="上一轮还在进行中,请稍候")
    try:
        channel = manager.start_regenerate(
            conv_id,
            _request_context_factory(model, weather, maps, web_search, meituan, store),
        )
    except TurnConflict as exc:
        raise HTTPException(status_code=409, detail="上一轮还在进行中,请稍候") from exc
    except TurnNotRetryable as exc:
        raise HTTPException(status_code=409, detail="没有可重新生成的失败轮次") from exc
    queue = channel.subscribe()
    return StreamingResponse(_stream_turn([], channel, queue), media_type="text/event-stream")


@app.get("/api/conversations/{conv_id}/events")
async def conversation_events(
    conv_id: str,
    owner: str | None = Depends(client_owner),
    store: ConversationStore = Depends(get_store),
    manager: TurnManager = Depends(get_turn_manager),
) -> StreamingResponse:
    """刷新/断线后接上当前活跃轮次:先发快照(状态、已生成文字、工具进度),再推增量。
    没有活跃轮次时只发一份最新一轮的快照就结束。"""
    _require_own(store, conv_id, owner)
    if store.get(conv_id) is None:
        raise HTTPException(status_code=404, detail="行程不存在")
    manager.resume_conversation(conv_id, _lazy_context_factory)
    channel = manager.active.get(conv_id)
    if channel is not None:
        queue, snapshot = channel.attach()
    else:
        queue, snapshot = None, manager.latest_snapshot(conv_id)

    async def events() -> AsyncIterator[str]:
        try:
            yield sse("snapshot", snapshot)
            if queue is not None and snapshot["status"] == "running":
                async for event, data in stream_events(queue):
                    yield sse(event, data)
        finally:
            if channel is not None and queue is not None:
                channel.unsubscribe(queue)

    return StreamingResponse(events(), media_type="text/event-stream")
